"""Core evals: how well the claims logic does on Justin's real data.

Tests prove rules on fixtures; these score the same code paths against the live
corpus, so a change that passes the suite but picks a worse invoice, predicts
Petcover worse, or misses a vet charge shows up as a lower number.

Hermetic and read-only: the live DB is copied with SQLite's backup API from a
read-only open, every LLM key is blanked (cached extractions only, no tokens
spent), and nothing is written except one summary line appended to
/data/evals/history.jsonl. Run inside the app container:

    docker compose exec -T app python - < app/evals/core_evals.py

Three evals, each with what counts as ground truth:

1. invoice_match -- for every claim Justin SENT (status past `matched`), replay
   invoice_matching._pick_invoice over that email's cached extraction. Truth:
   the invoice amount on the claim he submitted.
2. settlement -- for every Petcover letter stating a paid amount, replay
   claim_status._validate_settlement. Truth: Petcover's letter. A flag means our
   model of their payout (65% after excess, capped) disagrees with what they
   paid.
3. vet_detection -- rerun the keyword classifier over every bank transaction.
   Truth: the stored vet_flag, which Justin's denylist corrections have shaped.
   This is a regression eval, not an independent one: it catches a keyword-list
   change that silently drops or adds vet charges.
"""

import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime, timezone

LIVE_DB = "/data/openclaw.db"
HISTORY = "/data/evals/history.jsonl"

scratch = tempfile.mkdtemp(prefix="evals-")
copy_path = os.path.join(scratch, "openclaw.db")
src = sqlite3.connect(f"file:{LIVE_DB}?mode=ro", uri=True)
dst = sqlite3.connect(copy_path)
src.backup(dst)
src.close()
dst.close()
os.environ["DATABASE_PATH"] = copy_path
for key in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "CEREBRAS_API_KEY"):
    os.environ[key] = ""
sys.path.insert(0, "/app")

from openclaw import claim_status, db, invoice_matching, vet_detection  # noqa: E402


def eval_invoice_match() -> dict:
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT vc.id, vc.matched_email_id, vc.invoice_data, bt.amount, bt.date "
            "FROM vet_claims vc JOIN bank_transactions bt ON bt.id = vc.transaction_id "
            "WHERE vc.matched_email_id IS NOT NULL AND vc.invoice_data IS NOT NULL "
            "AND vc.status NOT IN ('pending_match', 'matched')"
        ).fetchall()
        cache = {
            r["message_id"]: json.loads(r["extracted_json"])
            for r in conn.execute("SELECT message_id, extracted_json FROM email_extractions")
        }
    cases, misses = 0, []
    for r in rows:
        extracted = cache.get(r["matched_email_id"])
        if extracted is None:
            continue  # extracted before the cache existed; nothing to replay
        truth = json.loads(r["invoice_data"]).get("amount")
        cases += 1
        # ponytail: no email text, so the paid-on-charge-date gate can't fire; a
        # miss on a receipt paid days after the visit may be that, not a regression.
        picked = invoice_matching._pick_invoice(
            extracted, r["amount"], date.fromisoformat(r["date"]), claim_id=r["id"]
        )
        got = picked.get("amount") if picked else None
        if got is None or truth is None or abs(float(got) - float(truth)) > 0.005:
            misses.append({"claim": r["id"], "expected": truth, "picked": got})
    return {"cases": cases, "correct": cases - len(misses), "misses": misses}


def eval_settlement() -> dict:
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT e.claim_id, e.detail, bt.date AS txn_date FROM claim_status_events e "
            "JOIN vet_claims vc ON vc.id = e.claim_id "
            "JOIN bank_transactions bt ON bt.id = vc.transaction_id "
            "WHERE e.event_type IN ('settled', 'approved') AND e.detail LIKE '%paid_amount%'"
        ).fetchall()
    cases, disagreements = 0, []
    for r in rows:
        detail = json.loads(r["detail"] or "{}")
        if detail.get("paid_amount") is None:
            continue
        with db.get_connection() as conn:
            claim = conn.execute(
                "SELECT vet_claims.*, ? AS _txn_date FROM vet_claims WHERE id = ?",
                (r["txn_date"], r["claim_id"]),
            ).fetchone()
        cases += 1
        flag = claim_status._validate_settlement(claim, detail, r["txn_date"])
        if flag:
            disagreements.append({"claim": r["claim_id"], "flag": flag[:160]})
    return {"cases": cases, "agree": cases - len(disagreements), "disagreements": disagreements}


def eval_vet_detection() -> dict:
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT merchant, vet_flag FROM bank_transactions WHERE vet_flag IS NOT NULL"
        ).fetchall()
    tp = fp = fn = tn = 0
    changed = []
    for r in rows:
        predicted = vet_detection.classify(r["merchant"])  # no category: never calls the LLM
        actual = bool(r["vet_flag"])
        tp += predicted and actual
        fp += predicted and not actual
        fn += actual and not predicted
        tn += not predicted and not actual
        if predicted != actual:
            changed.append({"merchant": r["merchant"], "stored": actual, "now": predicted})
    return {
        "cases": len(rows),
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "changed": changed[:20],
    }


results = {
    "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "app_version": os.environ.get("APP_VERSION", "unknown"),
    "invoice_match": eval_invoice_match(),
    "settlement": eval_settlement(),
    "vet_detection": eval_vet_detection(),
}

im, st, vd = results["invoice_match"], results["settlement"], results["vet_detection"]
print(f"invoice_match  {im['correct']}/{im['cases']} correct")
for m in im["misses"]:
    print(f"   miss #{m['claim']}: expected {m['expected']}, picked {m['picked']}")
print(f"settlement     {st['agree']}/{st['cases']} agree with Petcover")
for d in st["disagreements"]:
    print(f"   #{d['claim']}: {d['flag']}")
print(
    f"vet_detection  precision {vd['precision']} recall {vd['recall']} over {vd['cases']} transactions"
)
for c in vd["changed"]:
    print(f"   {c['merchant']}: stored {c['stored']}, now {c['now']}")

os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
with open(HISTORY, "a", encoding="utf-8") as f:
    f.write(json.dumps(results) + "\n")
print(f"appended to {HISTORY}")
