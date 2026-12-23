"""Runnable smoke checks for the Telegram claim actions — no live network calls,
no telegram Update objects (pure handler functions only). Run with:
python tests/test_telegram.py"""

import asyncio
import base64
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmpdir = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_tmpdir, "test_telegram.db")
os.environ.setdefault("GEMINI_API_KEY", "")
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")

from openclaw import (  # noqa: E402
    claim_forms,
    claim_status,
    config,
    db,
    internal_api,
    invoice_matching,
    pipeline,
    telegram_bot,
)

AUTHORIZED_USER = "jagberg"
UNAUTHORIZED_USER = "someone_else"


class _FakeCsvRequest:
    """Enough of a `Request` for `internal_api.transactions_csv`: `.client.host`
    and an async `.json()`."""

    def __init__(self, body, host="127.0.0.1"):
        self._body = body
        self.client = type("c", (), {"host": host})()

    async def json(self):
        return self._body


def _seed_matched_claim(
    merchant: str, condition_text: str | None = "ear infection", pet_name: str = "Aari"
) -> int:
    db.init_db()
    now = datetime.now(timezone.utc).isoformat()
    with db.get_connection() as conn:
        pet = conn.execute("SELECT * FROM pets WHERE name = ?", (pet_name,)).fetchone()
        if pet is None:  # unique pet per notification test → isolates its message in the shared DB
            conn.execute(
                "INSERT INTO pets (name, insurer, claim_email, claim_process_defined) "
                "VALUES (?, 'Petcover', 'claims.au@petcovergroup.com', 1)",
                (pet_name,),
            )
            pet = conn.execute("SELECT * FROM pets WHERE name = ?", (pet_name,)).fetchone()
        txn_id = conn.execute(
            "INSERT INTO bank_transactions (date, amount, merchant, category, vet_flag, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            ("2026-07-01", -100.0, merchant, "medical", now),
        ).lastrowid
        # The invoice PDF has to be ON FILE before a claim can draft (Petcover
        # requires it attached), so a seed without one can only ever reach
        # `awaiting invoice` — which silently broke every draft assertion in
        # this file. A stub file is enough: create_claim_draft is stubbed too.
        invoice_path = Path(_tmpdir) / f"invoice-{merchant.replace(' ', '-')}.pdf"
        invoice_path.write_text("stub invoice")
        claim_id = conn.execute(
            "INSERT INTO vet_claims (transaction_id, pet_id, invoice_data, invoice_file_path, "
            "condition_text, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'matched', ?, ?)",
            (
                txn_id,
                pet["id"],
                json.dumps({"date": "2026-07-01", "amount": 100.0, "services": ["consult"]}),
                str(invoice_path),
                condition_text,
                now,
                now,
            ),
        ).lastrowid
    return claim_id


def _seed_drafted_claim(merchant: str, draft_id: str = "draft-abc", pet_name: str = "Aari") -> int:
    claim_id = _seed_matched_claim(merchant, pet_name=pet_name)
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET status = 'drafted', draft_id = ? WHERE id = ?",
            (draft_id, claim_id),
        )
    return claim_id


def _with_stubbed_claim_fill(fn):
    """Swaps claim_forms' PDF-fill and Gmail-draft calls for stubs so
    process_claim can run without a real template file or Gmail credentials."""
    original_fill = claim_forms.fill_petcover_form
    original_draft = claim_forms.create_claim_draft
    claim_forms.fill_petcover_form = lambda data, output_path: (
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        or Path(output_path).write_text("stub")
    )
    claim_forms.create_claim_draft = lambda **kwargs: "draft-stub-id"
    try:
        fn()
    finally:
        claim_forms.fill_petcover_form = original_fill
        claim_forms.create_claim_draft = original_draft


def test_start_registers_matching_username():
    db.init_db()
    with db.get_connection() as conn:
        conn.execute("DELETE FROM telegram_registrations")
    telegram_bot.handle_start(AUTHORIZED_USER, 111222)
    assert telegram_bot.get_registered_chat_id() == 111222


def test_start_ignores_non_matching_username():
    db.init_db()
    with db.get_connection() as conn:
        conn.execute("DELETE FROM telegram_registrations")
    telegram_bot.handle_start(UNAUTHORIZED_USER, 999999)
    assert telegram_bot.get_registered_chat_id() is None


def test_command_rejected_for_unauthorized_user():
    claim_id = _seed_matched_claim("UNAUTHORIZED TEST VET")
    result = telegram_bot.handle_mark(UNAUTHORIZED_USER, claim_id, "should not apply")
    assert result["ok"] is False
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT condition_text FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
    assert row["condition_text"] == "ear infection", "unauthorized /mark must not change the claim"


def test_mark_condition_matches_dashboard_path():
    claim_id = _seed_matched_claim("CONDITION TEST VET", condition_text=None)

    def run():
        claim_forms.set_condition_text(claim_id, "broken leg")

    _with_stubbed_claim_fill(run)
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT condition_text FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
    assert row["condition_text"] == "broken leg"


def test_process_advances_ready_claim():
    claim_id = _seed_matched_claim("PROCESS READY VET")

    def run():
        result = claim_forms.process_and_report(claim_id)
        assert result["ok"] is True
        with db.get_connection() as conn:
            row = conn.execute("SELECT status FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
        assert row["status"] == "drafted"

    _with_stubbed_claim_fill(run)


def test_process_leaves_incomplete_claim_matched():
    claim_id = _seed_matched_claim("PROCESS INCOMPLETE VET", condition_text=None)
    result = claim_forms.process_and_report(claim_id)
    assert result["ok"] is False
    assert "condition" in result["message"].lower()
    with db.get_connection() as conn:
        row = conn.execute("SELECT status FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
    assert row["status"] == "matched"


def test_notification_dedup():
    # notify_claim_states scans the whole table by design (correct for real
    # use) — the shared test DB may hold other un-notified claims from earlier
    # tests, so filter sent messages down to this test's own claim.
    claim_id = _seed_matched_claim("DEDUP VET", pet_name="DedupPet")
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET flag = ? WHERE id = ?", ("condition text missing", claim_id)
        )
    sent = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    own_sent = [t for t in sent if "DedupPet" in t]
    assert len(own_sent) == 1, "unchanged state must not notify twice"


def test_notification_fires_on_new_state():
    claim_id = _seed_matched_claim("NEW STATE VET", pet_name="NewStatePet")
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET flag = ? WHERE id = ?", ("condition text missing", claim_id)
        )
    sent = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET flag = ? WHERE id = ?",
            ("invoice missing itemized services", claim_id),
        )
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    own_sent = [t for t in sent if "NewStatePet" in t]
    assert len(own_sent) == 2, "a genuinely new flag/status must notify again"


def test_reviewed_mark_requires_drafted():
    claim_id = _seed_matched_claim("REVIEW GUARD VET")
    result = claim_forms.mark_reviewed(claim_id)
    assert result["ok"] is False
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT reviewed_at FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
    assert row["reviewed_at"] is None


def test_reviewed_mark_sets_timestamp_on_drafted():
    claim_id = _seed_drafted_claim("REVIEW OK VET")

    original_draft = claim_forms.create_claim_draft

    def _fail_if_called(**kwargs):
        raise AssertionError("mark_reviewed must never call create_claim_draft")

    claim_forms.create_claim_draft = _fail_if_called
    try:
        result = claim_forms.mark_reviewed(claim_id)
    finally:
        claim_forms.create_claim_draft = original_draft

    assert result["ok"] is True
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT reviewed_at FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
    assert row["reviewed_at"] is not None


def test_notification_skipped_when_unregistered():
    db.init_db()
    with db.get_connection() as conn:
        conn.execute("DELETE FROM telegram_registrations")
    telegram_bot.send_message_sync("should be skipped, no registered chat")  # must not raise


def test_vetemail_upserts_contact():
    db.init_db()
    telegram_bot.handle_vetemail(AUTHORIZED_USER, "TEST VET CLINIC SYDNEY", "vet@example.com")
    telegram_bot.handle_vetemail(AUTHORIZED_USER, "TEST VET CLINIC SYDNEY", "reception@example.com")
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT email FROM vet_contacts WHERE merchant = 'TEST VET CLINIC SYDNEY'"
        ).fetchall()
    assert len(rows) == 1, "second /vetemail for the same merchant must update, not duplicate"
    assert rows[0]["email"] == "reception@example.com"


def test_vetemail_rejected_for_unauthorized_user():
    db.init_db()
    result = telegram_bot.handle_vetemail(UNAUTHORIZED_USER, "SNEAKY VET", "evil@example.com")
    assert result["ok"] is False
    with db.get_connection() as conn:
        row = conn.execute("SELECT 1 FROM vet_contacts WHERE merchant = 'SNEAKY VET'").fetchone()
    assert row is None


def test_notification_fires_on_info_requested():
    claim_id = _seed_matched_claim("INFO REQ VET", pet_name="InfoPet")
    with db.get_connection() as conn:
        conn.execute("UPDATE vet_claims SET status = 'info_requested' WHERE id = ?", (claim_id,))
    sent = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    own_sent = [t for t in sent if "InfoPet" in t]
    assert len(own_sent) == 1, "info_requested must notify exactly once"
    # Nobody recorded as owing the document — neutral, no claim about who acts.
    assert "Petcover needs info" in own_sent[0]
    assert "suspend" not in own_sent[0].lower(), "a request is not a suspension"


def _seed_unanswered_vet_request(
    pet_name: str,
    *,
    owed_by="vet",
    document="Consultation notes dated 18/05/2026",
    txn_date="2026-07-01",
    resolved=False,
) -> int:
    """A claim sitting on an unresolved information request, as the Monday nudge
    sees it. `resolved=True` adds the confirm-resolved that must remove it."""
    claim_id = _seed_matched_claim(f"{pet_name} VET", pet_name=pet_name)
    now = datetime.now(timezone.utc).isoformat()
    detail = {
        "owed_by": owed_by,
        "clinic": f"{pet_name} Clinic",
        "clinic_email": f"info@{pet_name.lower()}.example",
        "requested_document": document,
    }
    with db.get_connection() as conn:
        conn.execute("UPDATE vet_claims SET status = 'info_requested' WHERE id = ?", (claim_id,))
        conn.execute(
            "UPDATE bank_transactions SET date = ? WHERE id = "
            "(SELECT transaction_id FROM vet_claims WHERE id = ?)",
            (txn_date, claim_id),
        )
        # The invoice's own service date has to move with the charge: the deadline
        # is anchored on TREATMENT, so a claim whose charge is old but whose
        # invoice says last week is not past the deadline — and shouldn't look it.
        conn.execute(
            "UPDATE vet_claims SET invoice_data = ? WHERE id = ?",
            (json.dumps({"date": txn_date, "amount": 100.0}), claim_id),
        )
        conn.execute(
            "INSERT INTO claim_status_events (claim_id, event_type, raw_email_id, detail, created_at) "
            "VALUES (?, 'info_requested', ?, ?, ?)",
            (claim_id, f"m-{pet_name}", json.dumps(detail), now),
        )
        if resolved:
            conn.execute(
                "INSERT INTO claim_status_events (claim_id, event_type, raw_email_id, detail, created_at) "
                "VALUES (?, 'confirmed_resolved', NULL, '{}', ?)",
                (claim_id, now),
            )
    return claim_id


def test_monday_nudge_lists_every_unanswered_vet_request():
    """Two live requests (19 and 27 July) sat a week and produced no message,
    because the daily nudge reports only the oldest action by charge age. This one
    names the clinic, the document and the days left on the treatment-anchored
    deadline — the things a chase actually needs."""
    kings = _seed_unanswered_vet_request("Kingspet")
    shire = _seed_unanswered_vet_request("Shirepet", document="Itemised invoice")
    sent = []
    result = pipeline.nudge_unanswered_vet_requests(
        send_fn=lambda text, markup=None: sent.append(text)
    )
    assert result["sent"] is True and len(sent) == 1, "one message, not one per claim"
    body = sent[0]
    for claim_id in (kings, shire):
        assert f"#{claim_id}" in body, "Justin acts by claim id"
    assert "Consultation notes dated 18/05/2026" in body, (
        "the full phrase, where there is room for it"
    )
    assert "Itemised invoice" in body
    assert "info@kingspet.example" in body, "the address he has to write to"
    assert "deadline" in body.lower()
    # The date the letter names has no invoice on file in this fixture, and saying
    # so beats silence — a clinic given only a date has to go searching.
    assert "18/05/2026" in body or "2026-05-18" in body


def test_monday_nudge_names_the_invoice_the_requested_date_belongs_to():
    """The visit is usually on a DIFFERENT claim from the one the letter is about
    (live: request on claim #8, a 2 April charge; the date is claim #6's invoice
    1000229). An invoice number is what a clinic can look up."""
    asked = _seed_unanswered_vet_request("Xraypet")
    with db.get_connection() as conn:
        pet = conn.execute("SELECT id FROM pets WHERE name = 'Xraypet'").fetchone()["id"]
        txn = conn.execute(
            "INSERT INTO bank_transactions (date, amount, merchant, vet_flag, created_at) "
            "VALUES ('2026-05-18', -351.5, 'Xraypet VET', 1, ?)",
            (datetime.now(timezone.utc).isoformat(),),
        ).lastrowid
        holds = conn.execute(
            "INSERT INTO vet_claims (transaction_id, pet_id, status, invoice_data, created_at, updated_at) "
            "VALUES (?, ?, 'settled', ?, ?, ?)",
            (
                txn,
                pet,
                json.dumps({"date": "2026-05-18", "invoice_number": "1000229", "amount": 351.5}),
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        ).lastrowid
    sent = []
    pipeline.nudge_unanswered_vet_requests(send_fn=lambda text, markup=None: sent.append(text))
    assert "invoice 1000229" in sent[-1], sent[-1]
    assert f"claim #{holds}" in sent[-1], "names the claim that holds the visit"
    assert f"#{asked}" in sent[-1], "and still names the claim the request is about"


def test_monday_nudge_is_silent_and_selective():
    """Silent when there is nothing: a weekly "nothing to do" trains the channel
    to be ignored. And it is a VET chase — a request addressed to Justin, one he
    has confirmed resolved, or one past the submission deadline is not one."""
    # The silent branch, isolated from what other tests have seeded into the
    # shared DB (asserting global silence here made this test depend on file order).
    original = claim_status.unanswered_vet_requests
    claim_status.unanswered_vet_requests = lambda: []
    try:
        assert pipeline.nudge_unanswered_vet_requests(send_fn=lambda *a, **k: None)["sent"] is False
    finally:
        claim_status.unanswered_vet_requests = original

    mine = _seed_unanswered_vet_request("Minepet", owed_by="justin")
    done = _seed_unanswered_vet_request("Donepet", resolved=True)
    late = _seed_unanswered_vet_request("Latepet", txn_date="2024-01-01")  # treatment > 1 year ago
    live = _seed_unanswered_vet_request("Realpet")

    chased = {r["claim_id"] for r in claim_status.unanswered_vet_requests()}
    assert live in chased, "a genuine vet chase must be listed"
    assert mine not in chased, "addressed to Justin, not the vet"
    assert done not in chased, "he has confirmed it resolved"
    assert late not in chased, "past the one-year submission deadline"

    sent = []
    pipeline.nudge_unanswered_vet_requests(send_fn=lambda text, markup=None: sent.append(text))
    assert f"#{live}" in sent[-1]
    assert not any(f"#{cid}" in sent[-1] for cid in (mine, done, late))


def test_monday_nudge_still_names_a_claim_whose_document_is_unstated():
    """The vet cover note's detail lives in an attachment we get no text for, so
    the document is often absent. Dropping the claim would hide a live chase."""
    claim = _seed_unanswered_vet_request("Vaguepet", document=None)
    sent = []
    pipeline.nudge_unanswered_vet_requests(send_fn=lambda text, markup=None: sent.append(text))
    assert f"#{claim}" in sent[-1] and "not stated" in sent[-1]


def test_info_request_notification_says_the_vet_was_asked():
    """Petcover asks the vet for consult notes as often as it asks Justin, and
    he is only Cc'd on the vet's copy (live, 2026-07-27). A message that reads
    like he owes the document is how the chase never happens."""
    claim_id = _seed_matched_claim("CHASE VET", pet_name="ChasePet")
    with db.get_connection() as conn:
        conn.execute("UPDATE vet_claims SET status = 'info_requested' WHERE id = ?", (claim_id,))
        conn.execute(
            "INSERT INTO claim_status_events (claim_id, event_type, raw_email_id, detail, created_at) "
            "VALUES (?, 'info_requested', 'm-inforeq', ?, ?)",
            (
                claim_id,
                '{"owed_by": "vet", "clinic_email": "info@kingsvet.com.au"}',
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    sent = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    own_sent = [t for t in sent if "ChasePet" in t]
    assert len(own_sent) == 1
    assert "Chase vet" in own_sent[0], own_sent[0]


def test_settled_notification_includes_amounts():
    claim_id = _seed_matched_claim("SETTLED VET", pet_name="SettledPet")
    now = datetime.now(timezone.utc).isoformat()
    with db.get_connection() as conn:
        conn.execute("UPDATE vet_claims SET status = 'settled' WHERE id = ?", (claim_id,))
        conn.execute(
            "INSERT INTO claim_status_events (claim_id, event_type, detail, created_at) VALUES (?, 'settled', ?, ?)",
            (claim_id, json.dumps({"claimed_amount": 100.0, "paid_amount": 80.0}), now),
        )
    sent = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: sent.append(text))
    own_sent = [t for t in sent if "SettledPet" in t]
    assert len(own_sent) == 1
    assert "100.00" in own_sent[0] and "80.00" in own_sent[0]


def test_sent_command_advances_batch():
    claim_a = _seed_drafted_claim("BATCH VET A", draft_id="draft-batch-1")
    claim_b = _seed_drafted_claim("BATCH VET B", draft_id="draft-batch-1")
    result = telegram_bot.handle_sent(AUTHORIZED_USER, claim_a)
    assert result["ok"] is True
    with db.get_connection() as conn:
        statuses = [
            r["status"]
            for r in conn.execute(
                "SELECT status FROM vet_claims WHERE id IN (?, ?)", (claim_a, claim_b)
            ).fetchall()
        ]
    assert statuses == ["sent", "sent"], "one /sent must advance every claim sharing the draft"


def test_second_tap_on_a_sent_batch_reads_as_a_no_op():
    """The first tap advances every member, so any second tap — sibling card, old
    push, dashboard button — lands on an already-sent claim. It used to answer
    "isn't drafted (status: sent)", which read as a failure when the send had
    actually worked."""
    a = _seed_drafted_claim("NOOP VET A", draft_id="draft-noop-1", pet_name="NoopPet")
    b = _seed_drafted_claim("NOOP VET B", draft_id="draft-noop-1", pet_name="NoopPet")
    first = telegram_bot.handle_sent(AUTHORIZED_USER, a)
    assert first["ok"] is True
    gid = claim_status.submission_group_id([a, b])
    assert gid in first["message"] and f"#{a}" in first["message"]

    second = telegram_bot.handle_sent(AUTHORIZED_USER, b)
    assert second["ok"] is False, "nothing was done — but that isn't a failure"
    assert "already marked sent" in second["message"]
    assert gid in second["message"] and f"#{b}" in second["message"]
    assert "isn't drafted" not in second["message"]

    # a claim that moved PAST sent must report where it really is
    with db.get_connection() as conn:
        conn.execute("UPDATE vet_claims SET status = 'acknowledged' WHERE id = ?", (a,))
    moved_on = telegram_bot.handle_sent(AUTHORIZED_USER, a)
    assert moved_on["ok"] is False
    assert (
        "acknowledged" in moved_on["message"] and "already marked sent" not in moved_on["message"]
    )


def test_batch_action_card_is_one_card_naming_every_member():
    """One card, one Mark sent button, and the members itemised — they differ in amount and
    condition, so a single summary line would hide what's in the email."""
    a = _seed_drafted_claim("CARD VET A", draft_id="draft-card-1", pet_name="CardPet")
    b = _seed_drafted_claim("CARD VET B", draft_id="draft-card-1", pet_name="CardPet")
    sends = [
        x
        for x in claim_status.pending_actions()
        if x["kind"] == "mark_sent" and set(x["claim_ids"]) == {a, b}
    ]
    assert len(sends) == 1, "a 2-claim batch must produce exactly one actionable card"
    action = sends[0]
    text = telegram_bot._action_card_text(action)
    assert claim_status.submission_group_id([a, b]) in text
    assert f"#{a}" in text and f"#{b}" in text, (
        "group id supplements the claim ids, never replaces them"
    )
    keyboard = telegram_bot._action_keyboard(action)
    buttons = [btn for row in keyboard.inline_keyboard for btn in row]
    # `cmd:` wraps the gateway's own command string — one card builder, two
    # renderings, so the PTB tap and the gateway tap cannot diverge.
    # One tap sends the submission; each member's condition can still be corrected.
    assert [btn.callback_data for btn in buttons] == [
        f"cmd:/mark {min(a, b)}",
        f"cmd:/mark {max(a, b)}",
        f"cmd:/mark {min(a, b)} sent",
    ]
    telegram_bot.handle_sent(AUTHORIZED_USER, int(buttons[-1].callback_data.split(" ")[1]))
    with db.get_connection() as conn:
        statuses = [
            r["status"]
            for r in conn.execute(
                "SELECT status FROM vet_claims WHERE id IN (?, ?)", (a, b)
            ).fetchall()
        ]
    assert statuses == ["sent", "sent"], "the single tap advances the whole submission"


def test_resolved_records_event():
    claim_id = _seed_drafted_claim("RESOLVED VET", draft_id="draft-resolved-1")
    # confirm_resolved clears an OUTSTANDING needs-action event and is a no-op
    # without one (ADR-0008, idempotent under replay) — so the request has to
    # exist before it can be confirmed.
    claim_status._record_event(claim_id, "info_requested", None, {"subject": "more info please"})
    result = telegram_bot.handle_resolved(AUTHORIZED_USER, claim_id)
    assert result["ok"] is True
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM claim_status_events WHERE claim_id = ? AND event_type = 'confirmed_resolved'",
            (claim_id,),
        ).fetchone()
    assert row is not None


def test_drafted_batch_notifies_once_with_button():
    a = _seed_drafted_claim("BTN VET A", draft_id="draft-btn-1", pet_name="BtnPet")
    b = _seed_drafted_claim("BTN VET B", draft_id="draft-btn-1", pet_name="BtnPet")
    captured = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: captured.append((text, markup)))
    mine = [(t, m) for t, m in captured if "BtnPet" in t]
    assert len(mine) == 1, "a 2-claim batch must produce exactly one message"
    text, markup = mine[0]
    assert markup is not None, "drafted batch must carry a mark-sent button"
    # Buttons are built in the GATEWAY's shape everywhere now: a command string,
    # not a bespoke callback token. The PTB path wraps it as `cmd:` until the
    # cutover, so the 58-byte budget and the registered-verb rule are exercised
    # on every send from today rather than first thing on the risky day.
    command = markup[-1]["command"]
    assert command.startswith("/mark ") and command.endswith(" sent"), markup
    assert len(command.encode("utf-8")) <= 58, command
    # tapping the button (its command's claim id) advances the whole batch
    telegram_bot.handle_sent(AUTHORIZED_USER, int(command.split(" ")[1]))
    with db.get_connection() as conn:
        statuses = [
            r["status"]
            for r in conn.execute(
                "SELECT status FROM vet_claims WHERE id IN (?, ?)", (a, b)
            ).fetchall()
        ]
    assert statuses == ["sent", "sent"]


def test_condition_prompt_lists_items_and_offers_prior_conditions():
    # a past claim gives this pet a known condition to offer as a button
    _seed_matched_claim("PRIOR VET", condition_text="Arthritis", pet_name="CondPet")
    cid = _seed_matched_claim("NEW COND VET", condition_text=None, pet_name="CondPet")
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET flag = 'condition text missing — enter manually on dashboard' WHERE id = ?",
            (cid,),
        )
        pet_id = conn.execute("SELECT pet_id FROM vet_claims WHERE id = ?", (cid,)).fetchone()[
            "pet_id"
        ]
    captured = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: captured.append((text, markup)))
    mine = [(t, m) for t, m in captured if "CondPet" in t and "What condition?" in t]
    assert len(mine) == 1, "matched-needs-condition claim must prompt once"
    text, markup = mine[0]
    assert "•" in text  # lists the claimed item(s)
    labels = [b["label"] for b in markup]
    assert "Arthritis" in labels, labels
    # New condition is on every condition card, in the gateway's own button shape.
    assert markup[-1]["command"] == f"/mark {cid}", markup
    ptb = telegram_bot._action_keyboard(
        {"kind": "set_condition", "claim_id": cid, "pet_id": pet_id}
    )
    assert any("New condition" in b.text for row in ptb.inline_keyboard for b in row), ptb
    # tapping the Arthritis button (its index) applies that condition
    conds = telegram_bot.prior_conditions(pet_id)
    _with_stubbed_claim_fill(
        lambda: claim_forms.set_condition_text(cid, conds[conds.index("Arthritis")])
    )
    with db.get_connection() as conn:
        assert (
            conn.execute("SELECT condition_text FROM vet_claims WHERE id = ?", (cid,)).fetchone()[0]
            == "Arthritis"
        )


def test_suspicious_match_explains_why_and_offers_unmatch():
    cid = _seed_matched_claim("MISMATCH VET", pet_name="MisPet")
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET matched_email_id = 'wrongemail123', "
            "flag = 'possible additional invoice — unexplained $500.00' WHERE id = ?",
            (cid,),
        )
    captured = []
    pipeline.notify_claim_states(send_fn=lambda text, markup=None: captured.append((text, markup)))
    mine = [(t, m) for t, m in captured if "$500.00" in t]
    assert len(mine) == 1
    text, markup = mine[0]
    assert "more than the matched invoice" in text  # explains the unexplained gap
    assert markup[0]["command"] == f"/unmatch {cid}", markup
    # unmatch resets to pending_match and remembers the rejected email
    result = invoice_matching.unmatch(cid)
    assert result["ok"] is True
    with db.get_connection() as conn:
        r = conn.execute(
            "SELECT status, matched_email_id, rejected_email_ids FROM vet_claims WHERE id = ?",
            (cid,),
        ).fetchone()
    assert r["status"] == "pending_match" and r["matched_email_id"] is None
    assert "wrongemail123" in r["rejected_email_ids"]


def test_invoice_items_reads_itemised_lines():
    cid = _seed_matched_claim("ITEMS VET", pet_name="ItemsPet")
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET invoice_data = ? WHERE id = ?",
            (
                json.dumps(
                    {
                        "items": [
                            {"description": "Consult", "amount": 140.0},
                            {"description": "Blood Profile", "amount": 135.0},
                        ]
                    }
                ),
                cid,
            ),
        )
    items = telegram_bot._invoice_items(cid)  # split-callback path — must not NameError on json
    assert [i["description"] for i in items] == ["Consult", "Blood Profile"]
    assert items[0]["amount"] == 140.0


def test_apply_item_conditions_groups_and_fills_rows():
    cid = _seed_matched_claim("MULTI VET", condition_text=None, pet_name="MultiPet")
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET invoice_data = ? WHERE id = ?",
            (
                json.dumps(
                    {
                        "date": "2026-06-19",
                        "amount": 580.74,
                        "services": "x",
                        "items": [
                            {"description": "Arthritis Package", "amount": 250.0},
                            {"description": "Blood Profile", "amount": 135.0},
                            {"description": "Consult", "amount": 140.0},
                        ],
                    }
                ),
                cid,
            ),
        )
    # Arthritis Package + Consult → Arthritis; Blood Profile → Raised ALT/ALP
    assignments = [
        {"description": "Arthritis Package", "amount": 250.0, "condition": "Arthritis"},
        {"description": "Blood Profile", "amount": 135.0, "condition": "Raised ALT/ALP"},
        {"description": "Consult", "amount": 140.0, "condition": "Arthritis"},
    ]
    captured = {}

    def stub_fill(data, output_path):
        captured.update(data)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_text("stub")

    orig_fill, orig_draft = claim_forms.fill_petcover_form, claim_forms.create_claim_draft
    claim_forms.fill_petcover_form = stub_fill
    claim_forms.create_claim_draft = lambda **k: "draft-multi"
    try:
        result = claim_forms.apply_item_conditions(cid, assignments)
    finally:
        claim_forms.fill_petcover_form, claim_forms.create_claim_draft = orig_fill, orig_draft
    assert result["ok"] is True
    # two condition rows, Arthritis summed to 390.00, ALT/ALP 135.00
    rows = {captured[f"condition_{i}"]: captured[f"charge_{i}"] for i in (1, 2)}
    assert rows["Arthritis"] == 390.0 and rows["Raised ALT/ALP"] == 135.0
    with db.get_connection() as conn:
        assert (
            conn.execute("SELECT status FROM vet_claims WHERE id = ?", (cid,)).fetchone()[0]
            == "drafted"
        )


def _csv_body(csv_text, username=AUTHORIZED_USER, filename="test.csv", chat_id=4242):
    return {
        "filename": filename,
        "content_b64": base64.b64encode(csv_text.encode("utf-8")).decode("ascii"),
        "username": username,
        "chat_id": chat_id,
    }


def test_transactions_csv_authorized_upload_is_teed_settled_and_imports():
    db.init_db()
    with db.get_connection() as conn:
        conn.execute("DELETE FROM bank_transactions")
    before_secret, before_hosts = config.INTERNAL_API_SECRET, config.INTERNAL_API_ALLOW_HOSTS
    config.INTERNAL_API_SECRET = "s3cret"
    orig_run_once = pipeline.run_once
    pipeline.run_once = lambda: None
    try:
        body = _csv_body('06/07/2026,"-12.00","TEST MERCHANT            SYDNEY      AUS",""\n')
        request = _FakeCsvRequest(body)
        response = asyncio.run(internal_api.transactions_csv(request, "s3cret", "corr-csv-1"))
    finally:
        config.INTERNAL_API_SECRET, config.INTERNAL_API_ALLOW_HOSTS = before_secret, before_hosts
        pipeline.run_once = orig_run_once
    assert response["status"] == "ok", response
    assert "Imported 1 new transaction" in response["result"]
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT correlation_id, direction, processed_at FROM telegram_messages WHERE correlation_id = ?",
            ("corr-csv-1",),
        ).fetchone()
    assert row is not None, "the upload must be teed as an inbound row"
    assert row["direction"] == "in"
    assert row["processed_at"] is not None, "the row must be settled, not left pending"


def test_transactions_csv_unauthorized_sender_is_refused_logged_and_answered():
    before_secret = config.INTERNAL_API_SECRET
    config.INTERNAL_API_SECRET = "s3cret"
    try:
        body = _csv_body('06/07/2026,"-1.00","X SYDNEY AUS",""\n', username=UNAUTHORIZED_USER)
        request = _FakeCsvRequest(body)
        response = asyncio.run(internal_api.transactions_csv(request, "s3cret", "corr-csv-2"))
    finally:
        config.INTERNAL_API_SECRET = before_secret
    assert response["status"] == "ok"
    assert "not authorized" in response["result"].lower()


def test_transactions_csv_malformed_body_is_a_400_not_a_500():
    before_secret = config.INTERNAL_API_SECRET
    config.INTERNAL_API_SECRET = "s3cret"

    class _BrokenJsonRequest(_FakeCsvRequest):
        async def json(self):
            raise ValueError("not json")

    try:
        response = asyncio.run(
            internal_api.transactions_csv(_BrokenJsonRequest({}), "s3cret", "corr-csv-3")
        )
    finally:
        config.INTERNAL_API_SECRET = before_secret
    assert response.status_code == 400


def test_transactions_csv_bad_secret_is_rejected_before_touching_the_db():
    before_secret = config.INTERNAL_API_SECRET
    config.INTERNAL_API_SECRET = "s3cret"
    try:
        request = _FakeCsvRequest(_csv_body('06/07/2026,"-1.00","X SYDNEY AUS",""\n'))
        response = asyncio.run(internal_api.transactions_csv(request, "wrong-secret", "corr-csv-4"))
    finally:
        config.INTERNAL_API_SECRET = before_secret
    assert response.status_code == 403


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"{name} OK")
    print("ALL TESTS PASSED")
