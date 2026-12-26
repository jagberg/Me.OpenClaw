import base64
import json
import logging
import re
import threading
from datetime import datetime, timezone
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parseaddr
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from . import config, db, gmail_client

logger = logging.getLogger(__name__)

# Shared by the single-claim and batch draft guards: Petcover requires the
# itemised invoice attached, so a claim without one on file isn't draftable yet.
_AWAITING_INVOICE_FLAG = (
    "awaiting itemised invoice from vet — not drafting until it can be attached"
)

# Field map for Petcover's real fillable AcroForm (Petcover-AU-Claim-Vet-EN-V20211201),
# verified against the actual file: field names are generic ("Text Field 90")
# so this maps them to logical keys by their on-page position, cross-checked
# against the form's printed labels and, for the radio buttons/checkboxes
# below, each widget's on-page /Rect position relative to the question text.
# Bank details, other-insurer/continuation answers, and the declaration
# tick+date are filled with Justin's explicit values (confirmed 2026-07) —
# previously left blank as "Justin should tick this himself"; he has since
# directly supplied these and asked for them to be filled automatically.
FIELD_MAP = {
    "Text Field 90": "policy_number",
    "Text Field 92": "owner_name",
    "Text Field 91": "owner_phone",
    "Text Field 93": "owner_email",
    "Text Field 117": "owner_address",
    "Text Field 118": "owner_postcode",
    "Combo Box 5": "owner_state",
    "Text Field 94": "pet_name",
    "Text Field 95": "pet_dob",
    "Text Field 98": "condition_1",
    "Text Field 99": "treatment_date_1",
    "Text Field 100": "first_signs_date_1",
    "Text Field 101": "charge_1",
    # Rows 2-4: the form holds up to 4 invoice line items per claim document
    # (confirmed against a real past submission with 3 rows filled).
    "Text Field 102": "condition_2",
    "Text Field 103": "treatment_date_2",
    "Text Field 104": "first_signs_date_2",
    "Text Field 105": "charge_2",
    "Text Field 106": "condition_3",
    "Text Field 107": "treatment_date_3",
    "Text Field 108": "first_signs_date_3",
    "Text Field 109": "charge_3",
    "Text Field 110": "condition_4",
    "Text Field 111": "treatment_date_4",
    "Text Field 112": "first_signs_date_4",
    "Text Field 113": "charge_4",
    # Radio Button 3 sits directly under "Is this pet insured with any other
    # company?" (states left-to-right: /0=Yes, /1=No, matching "Yes No" text order).
    "Radio Button 3": "other_insurer_state",
    # Radio Button 2 sits under "Is this claim a continuation of a previous
    # claim?" (same /0=Yes, /1=No ordering).
    "Radio Button 2": "claim_continuation_state",
    "Check Box 21": "pay_bank_account",
    "Text Field 155": "bank_account_name",
    "Text Field 156": "bank_bsb",
    "Text Field 157": "bank_account_number",
    "Check Box 23": "declaration_ack",
    "Text Field 97": "declaration_date",
}

# NON_CLAIMABLE_KEYWORDS lives in invoice_matching (applied at extraction time,
# stored as invoice_data.claimable_amount) — the claim form just reads it.


class ClaimFillError(Exception):
    """Raised when an expected field name is missing from the template — refuses
    to guess which field is which rather than filling the wrong data in."""


def fill_petcover_form(data: dict, output_path: str) -> None:
    reader = PdfReader(config.PETCOVER_TEMPLATE_PATH)
    available = reader.get_fields() or {}
    missing = [name for name in FIELD_MAP if name not in available]
    if missing:
        raise ClaimFillError(
            f"Petcover template is missing expected field(s) {missing} — "
            "template layout changed, refusing to fill blind."
        )

    # Fields with no value are left untouched (template default) rather than
    # forced to "" — required for checkboxes/radios, where an empty string
    # isn't a valid on-state and would just be ignored by pypdf anyway.
    values = {name: str(data[key]) for name, key in FIELD_MAP.items() if data.get(key) is not None}
    writer = PdfWriter()
    writer.append(reader)
    for page in writer.pages:
        # auto_regenerate defaults to True, which sets /NeedAppearances on the
        # AcroForm — tells viewers (confirmed: Adobe too, not just Gmail/Chrome)
        # to ignore the template's pre-drawn appearance streams and synthesize
        # their own, which renders radio buttons blank regardless of /AS. The
        # template's real streams (confirmed: state "/0" draws a filled dot,
        # "/Off" draws just the outline) are correct — just needed left alone.
        writer.update_page_form_field_values(page, values, auto_regenerate=False)

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "wb") as f:
        writer.write(f)


def _build_mime_message(to: str, subject: str, body: str, attachment_paths: list[str]) -> dict:
    msg = MIMEMultipart()
    msg["to"] = to
    msg["subject"] = subject
    msg.attach(MIMEText(body))

    for attachment_path in attachment_paths:
        with open(attachment_path, "rb") as f:
            part = MIMEApplication(f.read(), Name=Path(attachment_path).name)
        part["Content-Disposition"] = f'attachment; filename="{Path(attachment_path).name}"'
        msg.attach(part)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return {"raw": raw}


def create_claim_draft(to: str, subject: str, body: str, attachment_paths: list[str]) -> str:
    """Creates a Gmail draft with the filled claim form + source invoice(s)
    attached. Sending it is `send_claim_email`'s job, after Justin's tap.
    Petcover's own instructions require
    the itemised invoice(s) attached, not just the completed form. Returns the
    draft's message id (used for the dashboard link)."""
    service = gmail_client.build_service()
    message = _build_mime_message(to, subject, body, attachment_paths)
    draft = service.users().drafts().create(userId="me", body={"message": message}).execute()
    return draft["message"]["id"]


def _find_draft_id(drafts, message_id: str) -> str | None:
    """The DRAFT id for the MESSAGE id we store in `draft_id`: Gmail's delete
    and send both need the former. Every page is read, because this mailbox
    holds more drafts than one page of 500."""
    page = {}
    while True:
        listed = drafts.list(userId="me", maxResults=500, **page).execute()
        for draft in listed.get("drafts", []):
            if (draft.get("message") or {}).get("id") == message_id:
                return draft["id"]
        if not listed.get("nextPageToken"):
            return None
        page = {"pageToken": listed["nextPageToken"]}


def discard_claim_draft(message_id: str) -> None:
    """Delete a draft this app created, by the MESSAGE id we store in
    `draft_id`. Needed when a split makes an existing draft wrong: a draft
    stating the pre-split amount must not be sendable, and `create_claim_draft`
    always creates a new one rather than updating in place. Allowed by the
    gmail.compose scope."""
    drafts = gmail_client.build_service().users().drafts()
    draft_id = _find_draft_id(drafts, message_id)
    if draft_id is None:
        raise ClaimFillError(f"no Gmail draft found for message {message_id}")
    drafts.delete(userId="me", id=draft_id).execute()


def _read_claim_form(path: str) -> dict:
    """The filled form's values by logical key: what Petcover will read."""
    fields = PdfReader(path).get_fields() or {}
    return {key: fields[name].get("/V") for name, key in FIELD_MAP.items() if name in fields}


def claim_email(claim_id: int) -> dict | None:
    """The drafted Petcover email this claim is in: for the card Justin approves
    and for the send itself, so the two cannot disagree. None when the claim is
    not drafted.

    `form` is read back from the PDF that is attached, not rebuilt from the
    database. `problem` says why the email must not go: the claim changed after
    the form was filled (a different pet, invoice or condition)."""
    with db.get_connection() as conn:
        lead = conn.execute(
            "SELECT status, draft_id FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
        if lead is None or lead["status"] != "drafted" or not lead["draft_id"]:
            return None
        claims = [
            dict(r)
            for r in conn.execute(
                "SELECT vc.*, bt.date AS txn_date, bt.amount AS amount, bt.merchant, "
                "p.name AS pet_name, p.claim_email FROM vet_claims vc "
                "JOIN bank_transactions bt ON bt.id = vc.transaction_id "
                "LEFT JOIN pets p ON p.id = vc.pet_id "
                "WHERE vc.draft_id = ? AND vc.status = 'drafted' ORDER BY bt.date, vc.id",
                (lead["draft_id"],),
            )
        ]
    expected = []
    for c in claims:
        c["invoice"] = json.loads(c["invoice_data"]) if c["invoice_data"] else {}
        if len(claims) == 1 and c["item_conditions"]:
            groups = _group_by_condition(json.loads(c["item_conditions"]))
            expected += [(cond, round(amount, 2)) for cond, amount in groups.items()]
        else:
            expected.append((c["condition_text"], round(_charge(c["invoice"], c), 2)))

    form, problem = [], None
    try:
        filled = _read_claim_form(claims[0]["claim_file_path"])
        form = [
            {
                "condition": filled[f"condition_{i}"],
                "date": filled.get(f"treatment_date_{i}"),
                "charge": float(filled[f"charge_{i}"]),
            }
            for i in range(1, 5)
            if filled.get(f"condition_{i}")
        ]
    except Exception as exc:  # noqa: BLE001 — shown on the card, and blocks the send
        problem = f"I can't read the filled claim form ({exc})"
    else:
        pets = {c["pet_name"] for c in claims}
        stated = sorted((row["condition"], round(row["charge"], 2)) for row in form)
        if pets != {filled.get("pet_name")}:
            problem = f"The form is for {filled.get('pet_name')}, but the claim is not"
        elif stated != sorted((cond or "", charge) for cond, charge in expected):
            problem = "The claim changed after this form was filled"
        elif not claims[0]["claim_email"]:
            problem = "No Petcover address is on file for this pet"
    return {
        "message_id": lead["draft_id"],
        "to": claims[0]["claim_email"],
        "subject": _draft_subject(claims[0]["pet_name"], [c["id"] for c in claims]),
        "claims": claims,
        "form": form,
        "files": [
            Path(f).name
            for f in [claims[0]["claim_file_path"], *(c["invoice_file_path"] for c in claims)]
            if f
        ],
        "problem": problem,
    }


def _draft_difference(message: dict, email: dict) -> str | None:
    """How the draft in Gmail differs from the email shown on the card, if it does."""
    payload = message.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    files = sorted(p["filename"] for p in payload.get("parts", []) if p.get("filename"))
    if parseaddr(headers.get("to", ""))[1].lower() != email["to"].lower():
        return f"it is addressed to {headers.get('to') or 'nobody'}, not {email['to']}"
    if headers.get("cc") or headers.get("bcc"):
        return "it copies in somebody else"
    # The ids and not the whole subject: a batch may list them in another order.
    ids = {int(i) for i in re.findall(r"#(\d+)", headers.get("subject", ""))}
    if ids != {c["id"] for c in email["claims"]}:
        return f"its subject is “{headers.get('subject', '')}”"
    if files != sorted(email["files"]):
        return f"it has {len(files)} attachments, not the {len(email['files'])} on the card"
    return None


# Telegram redelivers taps; the second must find the claim already sent.
_send_lock = threading.Lock()


def send_claim_email(claim_id: int, message_id: str) -> dict:
    """Sends (ADR-0034: one of the two permitted send() call sites) the Petcover
    email Justin just approved. Its only caller is the Send button on that
    email's card, `/submit <claim id> <message id>`.

    It sends the existing draft, never a rebuilt one, and only when that draft
    is the one the card showed. Anything else refuses and sends nothing."""
    from . import claim_status  # local: claim_status imports this module

    def refuse(reason: str, **extra) -> dict:
        return {"ok": False, "message": f"⚠️ Nothing was sent. {reason}", **extra}

    with _send_lock:
        email = claim_email(claim_id)
        if email is None:
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT status FROM vet_claims WHERE id = ?", (claim_id,)
                ).fetchone()
            if row is None:
                return refuse(f"There is no claim #{claim_id}.")
            if row["status"] == "sent":
                return refuse(f"Claim #{claim_id} is already sent to Petcover.")
            return refuse(f"Claim #{claim_id} has no email ready (status: {row['status']}).")
        if email["message_id"] != message_id:
            return refuse("That card is out of date. This is the current email.", stale=True)
        if email["problem"]:
            return refuse(f"{email['problem']}.", stale=True)

        try:
            drafts = gmail_client.build_service().users().drafts()
            draft_id = _find_draft_id(drafts, message_id)
            draft = draft_id and drafts.get(userId="me", id=draft_id, format="full").execute()
        except Exception as exc:  # noqa: BLE001 — reported to Justin, nothing has gone out
            logger.exception("claim %s: could not read the draft before sending", claim_id)
            return refuse(f"Gmail did not answer ({exc}). Tap Send again later.")
        if not draft:
            return refuse(
                "This draft is no longer in Gmail: you may have sent, edited or deleted it there. "
                "If it is in your Sent folder, tap “I sent it myself”."
            )
        difference = _draft_difference(draft["message"], email)
        if difference:
            return refuse(f"The draft in Gmail is not what the card shows: {difference}.")

        try:
            sent = drafts.send(userId="me", body={"id": draft_id}).execute()
        except Exception as exc:  # noqa: BLE001 — may or may not have gone; never marked sent
            logger.exception("claim %s: Gmail did not confirm the send", claim_id)
            return {
                "ok": False,
                "message": f"⚠️ Gmail did not confirm the send ({exc}). Check your Sent folder. "
                "If the email is there, tap “I sent it myself”. If not, tap Send again.",
            }
        logger.info("claim %s: Petcover email sent, message %s", claim_id, sent.get("id"))
        marked = claim_status.mark_sent(claim_id, sent_message_id=sent.get("id"))
    return {
        "ok": True,
        "message": f"📧 Sent to {email['to']}: {email['subject']}\n{marked['message']}",
    }


def _draft_subject(pet_name: str, claim_ids) -> str:
    """`Vet claim — Aari (#7, #6)`, one definition for both draft paths.

    Every submission for the same pet used to read `Vet claim — {pet}`, so two
    drafts for one pet were indistinguishable in Gmail. On 2026-07-25 two titled
    `Vet claim — Aari` coexisted — #7+#6 batched, and #12 — and Justin concluded
    #7's draft had been deleted. It had not; it was `r-7259758204005672288` with
    the correct recipient and three attachments. The wrong conclusion then
    produced a "redo claim #7" request that nothing could serve.

    Checked before changing it: this does NOT affect reply correlation.
    `claim_status.classify` and `extract_reference` run against *Petcover's*
    reply subject, which is their own wording, never against the subject we send.
    `commands.DRAFT_SEARCH_LINK` filters drafts on the `Vet claim` prefix alone,
    which this preserves.
    """
    ids = ", ".join(f"#{i}" for i in claim_ids)
    return f"Vet claim — {pet_name} ({ids})"


def _flag(claim_id: int, message: str) -> None:
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET flag = ?, updated_at = ? WHERE id = ?",
            (message, datetime.now(timezone.utc).isoformat(), claim_id),
        )


def _shared_fields(pet, continuation: bool | None) -> dict:
    """Fields that are the same across every claim for a pet (owner/pet/bank
    details, declaration) rather than per-invoice. `continuation` is a
    per-claim judgment call (is this the same ongoing condition as a prior
    submission?) so it's passed in per call, not stored on the pet."""
    fields = {
        "policy_number": pet["policy_number"],
        "owner_name": config.OWNER_NAME,
        "owner_phone": config.OWNER_PHONE,
        "owner_email": config.OWNER_EMAIL,
        "owner_address": config.OWNER_ADDRESS,
        "owner_postcode": config.OWNER_POSTCODE,
        "owner_state": config.OWNER_STATE,
        "pet_name": pet["name"],
        "pet_dob": pet["dob"],
        "other_insurer_state": "/1" if not pet["insured_elsewhere"] else "/0",
        "pay_bank_account": "/Yes",
        "bank_account_name": config.OWNER_BANK_ACCOUNT_NAME,
        "bank_bsb": config.OWNER_BANK_BSB,
        "bank_account_number": config.OWNER_BANK_ACCOUNT_NUMBER,
        "declaration_ack": "/Yes",
        "declaration_date": datetime.now(timezone.utc).date().isoformat(),
    }
    if continuation is not None:
        fields["claim_continuation_state"] = "/0" if continuation else "/1"
    return fields


def _charge(invoice: dict, transaction) -> float:
    """What goes on the claim form: the claimable subtotal (routine-care items
    excluded), not the bank charge — the charge is only the ceiling (it can
    include card surcharge and non-claimable items). Capped at the invoice total
    for rows stored before `claimable_amount` capped itself."""
    if invoice.get("claimable_amount") is not None:
        if invoice.get("amount") is not None:
            return min(invoice["claimable_amount"], invoice["amount"])
        return invoice["claimable_amount"]
    if invoice.get("amount") is not None:
        return invoice["amount"]
    return abs(transaction["amount"])


def _build_form_data(
    pet, transaction, invoice: dict, condition_text: str, continuation: bool | None = None
) -> dict:
    return {
        **_shared_fields(pet, continuation),
        "condition_1": condition_text,
        "treatment_date_1": invoice.get("date") or transaction["date"],
        "first_signs_date_1": invoice.get("date") or transaction["date"],
        "charge_1": _charge(invoice, transaction),
    }


def _group_by_condition(item_conditions: list[dict]) -> dict[str, float]:
    """Sum item amounts per assigned condition; items with no condition
    (skipped / not claimable) drop out."""
    groups: dict[str, float] = {}
    for item in item_conditions:
        cond = item.get("condition")
        if not cond:
            continue
        groups[cond] = groups.get(cond, 0.0) + float(item.get("amount") or 0)
    return groups


def _build_grouped_form_data(
    pet, transaction, item_conditions: list[dict], continuation: bool | None = None
) -> dict:
    data = _shared_fields(pet, continuation)
    treatment_date = transaction["date"]
    for i, (condition, amount) in enumerate(_group_by_condition(item_conditions).items(), start=1):
        data[f"condition_{i}"] = condition
        data[f"treatment_date_{i}"] = treatment_date
        data[f"first_signs_date_{i}"] = treatment_date
        data[f"charge_{i}"] = round(amount, 2)
    return data


def apply_item_conditions(claim_id: int, item_conditions: list[dict]) -> dict:
    """Store per-item condition assignments (from the Telegram split flow) and
    advance the claim. Groups items by condition into one form row each."""
    groups = _group_by_condition(item_conditions)
    if not groups:
        return {"ok": False, "message": "Nothing claimable assigned."}
    if len(groups) > 4:
        return {
            "ok": False,
            "message": f"{len(groups)} conditions — the Petcover form holds 4. Combine some.",
        }
    if (
        sum(groups.values()) == 0
    ):  # items had no per-item amounts — can't split the charge, don't fill $0 rows
        return {
            "ok": False,
            "message": "These invoice items have no amounts extracted, so I can't split the charge. "
            "Use a single condition instead, or re-match the invoice to re-read the line items.",
        }
    now = datetime.now(timezone.utc).isoformat()
    with db.get_connection() as conn:
        if conn.execute("SELECT 1 FROM vet_claims WHERE id = ?", (claim_id,)).fetchone() is None:
            return {"ok": False, "message": f"No claim #{claim_id} found."}
        conn.execute(
            "UPDATE vet_claims SET item_conditions = ?, condition_text = ?, updated_at = ? WHERE id = ?",
            (json.dumps(item_conditions), "; ".join(groups), now, claim_id),
        )
    process_claim(claim_id)
    return {
        "ok": True,
        "message": f"Claim #{claim_id}: {', '.join(f'{k} (${v:.2f})' for k, v in groups.items())}.",
    }


# A page starting a proper per-visit invoice: "INVOICE #411193" (MediPaws) or
# "Tax Invoice ..." (SAH). Account statements carry amounts but no such header
# and no "Patient name:" — verified against MediPaws' real Financial Statement
# vs its Individual Invoices bundle (0 header/patient hits vs 11 each).
_INVOICE_HEADER_RE = re.compile(r"INVOICE\s*#\s*\d{4,}|Tax Invoice", re.IGNORECASE)
# Colon optional — real formats: "Patient name:\nAari" (MediPaws), "Patient : Aari"
# and "Patient Echo" (SAH, confirmed live — the colon-required version missed it).
# Captured words are only ever acted on after matching a KNOWN pet name, so the
# loose pattern can't misfire on e.g. "Patient care".
_PATIENT_RE = re.compile(r"Patient\s*(?:name)?\s*:?\s*\n?\s*([A-Za-z]+)", re.IGNORECASE)


def _patient_candidates(text: str) -> set[str]:
    return {m.group(1).lower() for m in _PATIENT_RE.finditer(text)}


def _amount_variants(amount: float) -> list[str]:
    plain = f"{amount:.2f}"
    grouped = f"{amount:,.2f}"
    return [plain] if plain == grouped else [plain, grouped]


def find_invoice_segment(
    page_texts: list[str], amount: float, pet_name: str | None, other_pets: tuple[str, ...] = ()
) -> tuple[int, int] | None:
    """Locates THIS claim's invoice inside a multi-invoice PDF bundle: pages are
    segmented at invoice headers (each segment = one per-visit invoice, running
    to the next header), and a segment matches when it contains the claim's
    invoice total and doesn't name a DIFFERENT known pet as the patient (loose
    patient-word captures that aren't a known pet name carry no signal either
    way). Returns (start, end) page indexes, or None — which doubles as the
    adequacy validation: an account statement has no invoice headers, so
    nothing can match."""
    headers = [i for i, t in enumerate(page_texts) if _INVOICE_HEADER_RE.search(t or "")]
    if not headers:
        return None
    variants = _amount_variants(float(amount))
    others_lower = {p.lower() for p in other_pets}
    for k, start in enumerate(headers):
        end = (headers[k + 1] if k + 1 < len(headers) else len(page_texts)) - 1
        text = "\n".join(page_texts[start : end + 1])
        if not any(v in text for v in variants):
            continue
        if pet_name:
            candidates = _patient_candidates(text)
            if pet_name.lower() not in candidates and candidates & others_lower:
                continue  # another pet's invoice happens to carry the same total
        return (start, end)
    return None


def email_pdf_attachments(email_id: str) -> list[tuple[str, bytes]]:
    """Every PDF attachment of the email as (filename, raw bytes) — used both
    for segmentation and for attaching the document to a review alert."""
    service = gmail_client.build_service()
    message = service.users().messages().get(userId="me", id=email_id, format="full").execute()
    attachments = []
    for part in gmail_client._iter_attachment_parts(message.get("payload", {})):
        if part.get("mimeType") != "application/pdf":
            continue
        attachment = (
            service.users()
            .messages()
            .attachments()
            .get(userId="me", messageId=email_id, id=part["body"]["attachmentId"])
            .execute()
        )
        attachments.append(
            (
                part.get("filename") or "attachment.pdf",
                base64.urlsafe_b64decode(attachment["data"] + "=="),
            )
        )
    return attachments


def _email_pdf_documents(email_id: str) -> list[tuple[PdfReader, list[str]]]:
    """Every PDF attachment of the email, as (reader, per-page texts). Unreadable
    PDFs (image scans) yield empty texts and simply won't segment."""
    documents = []
    for _filename, data in email_pdf_attachments(email_id):
        try:
            reader = PdfReader(BytesIO(data))
            documents.append((reader, [page.extract_text() or "" for page in reader.pages]))
        except Exception:
            continue  # corrupt attachment — treated like any other non-matching PDF
    return documents


def invoice_segment_pdf(email_id: str, amount: float) -> tuple[str, bytes] | None:
    """The claim-relevant invoice pages of an email's PDF bundle as their own
    small PDF — attached to review/merge alerts so Justin sees the actual
    document on his phone."""
    for reader, page_texts in _email_pdf_documents(email_id):
        segment = find_invoice_segment(page_texts, float(amount), None)
        if segment is None:
            continue
        writer = PdfWriter()
        for i in range(segment[0], segment[1] + 1):
            writer.add_page(reader.pages[i])
        buffer = BytesIO()
        writer.write(buffer)
        return (f"invoice-{amount:.2f}.pdf", buffer.getvalue())
    return None


def _write_invoice_file(claim, writer: PdfWriter, invoice: dict) -> None:
    """Writes the claim's invoice pages to INVOICE_OUTPUT_DIR and records the
    path, clearing the awaiting-invoice flag."""
    date_part = (invoice.get("date") or "undated")[:10]
    output_path = str(Path(config.INVOICE_OUTPUT_DIR) / f"claim-{claim['id']}-{date_part}.pdf")
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "wb") as f:
        writer.write(f)
    now = datetime.now(timezone.utc).isoformat()
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET invoice_file_path = ?, updated_at = ?, "
            "flag = CASE WHEN flag = ? THEN NULL ELSE flag END WHERE id = ?",
            (output_path, now, _AWAITING_INVOICE_FLAG, claim["id"]),
        )


def ensure_invoice_file(claim) -> None:
    """Extracts THIS claim's per-visit invoice pages from its matched email's
    PDF bundle into their own file and sets invoice_file_path — the step that
    used to be manual (nothing wrote invoice_file_path before). When no
    adequate per-visit invoice exists in any attachment (account statement,
    image-only scan), the claim is flagged so Telegram/dashboard surface it.
    `claim` needs txn_merchant joined in; never overwrites an existing path."""
    if claim["invoice_file_path"] or not claim["matched_email_id"]:
        return
    invoice = json.loads(claim["invoice_data"]) if claim["invoice_data"] else {}
    if invoice.get("amount") is None:
        return
    with db.get_connection() as conn:
        all_pets = {p["name"]: p["id"] for p in conn.execute("SELECT id, name FROM pets")}
    pet_name = next((n for n, pid in all_pets.items() if pid == claim["pet_id"]), None)
    other_pets = tuple(n for n in all_pets if n != pet_name)

    # Scanned bundles have no text layer to segment — but the vision extraction
    # recorded exactly which page of which attachment this invoice is.
    if invoice.get("page") is not None:
        for filename, data in email_pdf_attachments(claim["matched_email_id"]):
            if filename != invoice.get("source_pdf"):
                continue
            try:
                reader = PdfReader(BytesIO(data))
                page = reader.pages[invoice["page"]]
            except Exception:
                break  # attachment changed/corrupt — fall through to the flag
            writer = PdfWriter()
            writer.add_page(page)
            _write_invoice_file(claim, writer, invoice)
            if claim["pet_id"] is None:
                pet_id = all_pets.get((invoice.get("patient") or "").strip().title())
                if pet_id:
                    assign_pet(claim["id"], pet_id)
            return

    for reader, page_texts in _email_pdf_documents(claim["matched_email_id"]):
        segment = find_invoice_segment(page_texts, float(invoice["amount"]), pet_name, other_pets)
        if segment is None:
            continue
        start, end = segment
        writer = PdfWriter()
        for i in range(start, end + 1):
            writer.add_page(reader.pages[i])
        _write_invoice_file(claim, writer, invoice)
        # The invoice states its patient — reading a printed fact, not guessing.
        # Only assign when exactly ONE known pet is named in the segment.
        if claim["pet_id"] is None:
            named = {
                n
                for n in all_pets
                if n.lower() in _patient_candidates("\n".join(page_texts[start : end + 1]))
            }
            if len(named) == 1:
                assign_pet(claim["id"], all_pets[named.pop()])
        return

    flag = (
        "vet attachment isn't a per-visit itemised invoice (statement/running-total or unreadable) — "
        f"ask {claim['txn_merchant']} for individual invoices"
    )
    if claim["flag"] != flag:
        _flag(claim["id"], flag)


def process_claim_batch(claim_ids: list[int], continuation: bool | None = True) -> None:
    """Bundles up to 4 matched claims for the SAME pet into one filled claim
    document and one Gmail draft — mirrors real submissions,
    which list up to 4 invoice line items on a single Petcover form."""
    if not claim_ids or len(claim_ids) > 4:
        raise ValueError("claim batch must be 1-4 claims")

    with db.get_connection() as conn:
        claims = [
            conn.execute("SELECT * FROM vet_claims WHERE id = ?", (cid,)).fetchone()
            for cid in claim_ids
        ]
        if any(c is None or c["status"] != "matched" for c in claims):
            return
        pet_ids = {c["pet_id"] for c in claims}
        if len(pet_ids) != 1 or None in pet_ids:
            raise ClaimFillError("batch claims must share exactly one pet")
        pet = conn.execute("SELECT * FROM pets WHERE id = ?", (claims[0]["pet_id"],)).fetchone()
        transactions = {
            c["id"]: conn.execute(
                "SELECT * FROM bank_transactions WHERE id = ?", (c["transaction_id"],)
            ).fetchone()
            for c in claims
        }

    if not pet["claim_process_defined"]:
        for c in claims:
            _flag(c["id"], f"{pet['insurer']} claim process not yet defined")
        return

    missing_condition = [c["id"] for c in claims if not c["condition_text"]]
    if missing_condition:
        for cid in missing_condition:
            _flag(cid, "condition text missing — enter manually on dashboard")
        return

    # Petcover requires every invoice attached — don't draft the batch until all
    # claims have their invoice PDF on file (awaiting the vet's reply).
    missing_invoice = [c["id"] for c in claims if not c["invoice_file_path"]]
    if missing_invoice:
        for cid in missing_invoice:
            _flag(cid, _AWAITING_INVOICE_FLAG)
        return

    data = _shared_fields(pet, continuation)
    for i, c in enumerate(claims, start=1):
        invoice = json.loads(c["invoice_data"]) if c["invoice_data"] else {}
        txn = transactions[c["id"]]
        if _charge(invoice, txn) == 0:
            _flag(c["id"], "routine care only — not claimable")
            return
        data[f"condition_{i}"] = c["condition_text"]
        data[f"treatment_date_{i}"] = invoice.get("date") or txn["date"]
        data[f"first_signs_date_{i}"] = invoice.get("date") or txn["date"]
        data[f"charge_{i}"] = _charge(invoice, txn)

    output_path = str(
        Path(config.CLAIM_OUTPUT_DIR) / f"claim-batch-{'-'.join(map(str, claim_ids))}.pdf"
    )
    try:
        fill_petcover_form(data, output_path)
    except ClaimFillError as exc:
        for c in claims:
            _flag(c["id"], str(exc))
        return

    attachment_paths = [output_path] + [
        c["invoice_file_path"] for c in claims if c["invoice_file_path"]
    ]
    try:
        draft_message_id = create_claim_draft(
            to=pet["claim_email"],
            subject=_draft_subject(pet["name"], claim_ids),
            body="Please find attached the completed claim form and invoices.",
            attachment_paths=attachment_paths,
        )
    except Exception as exc:  # Gmail API failure — not silent (spec)
        for c in claims:
            _flag(c["id"], f"Gmail draft creation failed: {exc}")
        return

    from . import claim_status  # local: claim_status imports this module

    with db.get_connection() as conn:
        for c in claims:
            conn.execute(
                "UPDATE vet_claims SET claim_file_path = ?, draft_id = ?, "
                "flag = NULL, updated_at = ? WHERE id = ?",
                (output_path, draft_message_id, datetime.now(timezone.utc).isoformat(), c["id"]),
            )
    for c in claims:
        claim_status.apply_event(c["id"], "drafted", {"draft_id": draft_message_id})


def _claims_in_draft(claim) -> list[int]:
    """Every claim in the same unsent Petcover email, or [] when not drafted."""
    if claim["status"] != "drafted":
        return []
    with db.get_connection() as conn:
        return [
            r["id"]
            for r in conn.execute(
                "SELECT vc.id FROM vet_claims vc JOIN bank_transactions bt "
                "ON bt.id = vc.transaction_id WHERE vc.status = 'drafted' "
                "AND (vc.draft_id = ? OR vc.id = ?) ORDER BY bt.date, vc.id",
                (claim["draft_id"], claim["id"]),
            )
        ]


def change_unsent_claim(claim_id: int, stale: str, **columns) -> dict:
    """Write `columns` on a claim. If its Petcover email is already drafted, that
    draft now says something wrong (`stale`), so it is deleted first and every
    claim it held goes back to 'matched' for a new one. If it cannot be deleted
    nothing changes: the claim and its draft must keep agreeing."""
    from . import claim_status  # local: claim_status imports this module

    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
    released, note = _claims_in_draft(claim), ""
    if released:
        try:
            discard_claim_draft(claim["draft_id"])
            note = f"\n🗑️ The draft with {stale} is deleted."
        except ClaimFillError:
            note = (
                "\n⚠️ I couldn't find the old draft in Gmail. If it is still there, delete it. "
                "If you already sent it, do not send the new one."
            )
        except Exception as exc:  # noqa: BLE001 — reported, never a half-made change
            logger.exception("claim %s: old draft could not be deleted", claim_id)
            return {
                "ok": False,
                "message": f"Claim #{claim_id} not changed: its Gmail draft with {stale} "
                f"could not be deleted ({exc}).",
            }
    sets = ", ".join(f"{name} = ?" for name in columns)
    with db.get_connection() as conn:
        conn.execute(
            f"UPDATE vet_claims SET {sets}, updated_at = ? WHERE id = ?",
            (*columns.values(), datetime.now(timezone.utc).isoformat(), claim_id),
        )
        conn.executemany(
            "UPDATE vet_claims SET claim_file_path = NULL, draft_id = NULL, reviewed_at = NULL "
            "WHERE id = ?",
            [(i,) for i in released],
        )
    for i in released:
        claim_status.apply_event(i, "matched", {"redraft": f"#{claim_id} changed: not {stale}"})
    return {"ok": True, "note": note}


def set_condition_text(claim_id: int, condition_text: str) -> dict:
    """Shared update path for condition text — used by the dashboard route and
    the Telegram /mark command so both stay identical.

    On a drafted claim the Gmail draft carries the old condition, so it is
    deleted and rebuilt with every claim it held. Until 2026-12-23 only the
    database changed, and the reply still said to check and send the draft."""
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
    if claim is None:
        return {"ok": False, "message": f"No claim #{claim_id} found."}
    redraft = _claims_in_draft(claim)
    if (
        redraft
        and claim["condition_text"] == condition_text
        and not (claim_email(claim_id) or {}).get("problem")
    ):
        return {
            "ok": True,
            "message": f"Claim #{claim_id} is already drafted for: {condition_text}",
        }

    changed = change_unsent_claim(claim_id, "the old condition", condition_text=condition_text)
    if not changed["ok"]:
        return changed
    draft_note = changed["note"]
    if len(redraft) > 1:
        process_claim_batch(redraft)
    else:
        process_claim(claim_id)
    with db.get_connection() as conn:
        after = conn.execute(
            "SELECT status, flag FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
    # Say what happens next: "condition set" alone left Justin guessing whether
    # anything was still needed.
    message = f"✅ Claim #{claim_id} condition set: {condition_text}{draft_note}"
    if after["status"] == "drafted":
        message += "\n📧 The email to Petcover is ready. It goes when you tap Send on its card."
    elif after["status"] == "pending_match":
        message += "\n⏳ Waiting for the invoice."
    elif after["status"] != "matched":
        message += "\nℹ️ Petcover already has this claim, so this only changes my record."
    elif after["flag"]:
        message += f"\n⚠️ Still blocked: {after['flag']}"
    return {"ok": True, "message": message}


def assign_pet(claim_id: int, pet_id: int) -> dict:
    """Shared update path for pet assignment — used by the dashboard route and
    the Telegram /pet command so both stay identical. A drafted claim's email
    names the old pet, so it is redone; the tick drafts the new one."""
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
        if claim is None:
            return {"ok": False, "message": f"No claim #{claim_id} found."}
        pet = conn.execute("SELECT * FROM pets WHERE id = ?", (pet_id,)).fetchone()
        if pet is None:
            return {"ok": False, "message": f"No pet #{pet_id} found."}
    note = ""
    if claim["pet_id"] != pet_id:
        changed = change_unsent_claim(claim_id, "the wrong pet", pet_id=pet_id)
        if not changed["ok"]:
            return changed
        note = changed["note"]
    return {"ok": True, "message": f"✅ Claim #{claim_id} assigned to {pet['name']}.{note}"}


# Pre-submission only. Anything later is already with the insurer, where a
# quiet re-apportioning would contradict what was sent.
_SPLITTABLE_STATUSES = ("matched", "drafted")
CENT = 0.01


def check_split(claim_id: int, shares: list[tuple[int, float | None]]) -> dict:
    """Every guard on a split, with no writes. The chat agent runs this BEFORE
    proposing, so an impossible split is refused in the reply rather than after
    Justin has tapped Confirm; `split_between_pets` runs it again as the real
    gate. On success returns the resolved per-pet `amounts` (the one unstated
    share filled in), the claimable `subtotal` and any `unapportioned` remainder."""
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
        if claim is None:
            return {"ok": False, "message": f"No claim #{claim_id} found."}
        if claim["status"] not in _SPLITTABLE_STATUSES:
            if claim["status"] == "pending_match":
                return {
                    "ok": False,
                    "message": f"Claim #{claim_id} has no invoice matched yet — "
                    "nothing to apportion until it does.",
                }
            return {
                "ok": False,
                "message": f"Claim #{claim_id} is already with the insurer "
                f"(status: {claim['status']}) — that correction has to go to "
                "them, it can't be split here.",
            }
        from . import claim_status  # local: claim_status imports this module

        # A split apportions the CLAIMABLE subtotal between pets (ADR-0019), and
        # the invoice total is a different number — it still carries the
        # non-claimable lines. Splitting the total silently wrote a wrong
        # claimable share into every resulting claim, so an unrecorded subtotal
        # refuses here and says what is missing rather than substituting.
        subtotal, recorded = claim_status.claimable_subtotal(claim["invoice_data"])
        if not recorded:
            if not claim["invoice_data"]:
                return {
                    "ok": False,
                    "message": f"Claim #{claim_id} has no invoice amount on file to split.",
                }
            return {
                "ok": False,
                "message": f"Claim #{claim_id} has an invoice but no claimable subtotal recorded, "
                "and the invoice total isn't a stand-in for one — re-match the invoice so the "
                "claimable lines are worked out before splitting it between pets.",
            }

        if len(shares) < 2:
            return {"ok": False, "message": "A split needs at least two pets."}
        if sum(1 for _pet_id, amount in shares if amount is None) > 1:
            return {
                "ok": False,
                "message": "Only one share can be left unstated — a remainder is only "
                "derivable when everything else is known. Ask for the amounts.",
            }
        pets = {}
        for pet_id, _amount in shares:
            pet = conn.execute("SELECT * FROM pets WHERE id = ?", (int(pet_id),)).fetchone()
            if pet is None:
                return {"ok": False, "message": f"No pet #{pet_id} found."}
            pets[int(pet_id)] = pet
        if len(pets) != len(shares):
            return {"ok": False, "message": "The same pet is listed twice in the split."}

        stated = sum(float(amount) for _pet_id, amount in shares if amount is not None)
        if stated > subtotal + CENT:
            return {
                "ok": False,
                "message": f"Those shares total ${stated:.2f}, more than the invoice's "
                f"claimable ${subtotal:.2f} — the invoice is the ceiling.",
            }
        resolved = [
            (
                int(pet_id),
                round(subtotal - stated, 2) if amount is None else round(float(amount), 2),
            )
            for pet_id, amount in shares
        ]
        if any(amount <= 0 for _pet_id, amount in resolved):
            return {
                "ok": False,
                "message": "Every share has to be more than $0 — a pet with nothing to "
                "claim doesn't belong in the split.",
            }
    return {
        "ok": True,
        "message": "; ".join(
            f"{pets[pet_id]['name']} ${amount:.2f}" for pet_id, amount in resolved
        ),
        "amounts": [amount for _pet_id, amount in resolved],
        "pet_names": [pets[pet_id]["name"] for pet_id, _amount in resolved],
        "subtotal": subtotal,
        "unapportioned": round(subtotal - sum(amount for _pet_id, amount in resolved), 2),
    }


def split_between_pets(claim_id: int, shares: list[tuple[int, float | None]]) -> dict:
    """Apportion one invoice's claimable amount between pets: the claim keeps the
    first share, and one new claim per remaining pet carries its own.

    One invoice can treat two pets (live: The Shire Veterinary Caringbah,
    $407.56, Aari $35 and Echo the rest) while a claim carries exactly one
    `pet_id` — so either pet button over-claims and loses the other's share.

    The share lives in each row's own `invoice_data.claimable_amount`, which is
    already what `_charge` puts on the form, so no column and no live DDL. The
    invoice itself is untouched and shared: same `matched_email_id`,
    `invoice_number`, total and attached pages on every sibling.

    `shares` is [(pet_id, amount)] with at most ONE amount left None — the
    remainder Justin didn't state. Two unknowns aren't arithmetic, they're a
    guess, and a guessed claim amount is the same class of error as a guessed
    condition."""
    from . import claim_status  # local: claim_status imports this module

    checked = check_split(claim_id, shares)
    if not checked["ok"]:
        return checked
    subtotal, unapportioned = checked["subtotal"], checked["unapportioned"]
    now = datetime.now(timezone.utc).isoformat()
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
        invoice = json.loads(claim["invoice_data"]) if claim["invoice_data"] else {}
        pets = {}
        for pet_id, _amount in shares:
            pets[int(pet_id)] = conn.execute(
                "SELECT * FROM pets WHERE id = ?", (int(pet_id),)
            ).fetchone()
        resolved = [
            (int(pet_id), amount) for (pet_id, _stated), amount in zip(shares, checked["amounts"])
        ]

        # The claim keeps the first share; the rest become new claims on the SAME
        # transaction (one charge, one bank row — the ceiling applies to the sum).
        # condition_text is deliberately NOT copied: the other pet's condition is
        # not knowable from this one, and inventing it is forbidden.
        first_pet, first_amount = resolved[0]
        results = [
            {"claim_id": claim_id, "pet_name": pets[first_pet]["name"], "amount": first_amount}
        ]
        for pet_id, amount in resolved[1:]:
            sibling_invoice = {**invoice, "claimable_amount": amount}
            cursor = conn.execute(
                "INSERT INTO vet_claims (transaction_id, pet_id, matched_email_id, invoice_data, "
                "invoice_file_path, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'matched', ?, ?)",
                (
                    claim["transaction_id"],
                    pet_id,
                    claim["matched_email_id"],
                    json.dumps(sibling_invoice),
                    claim["invoice_file_path"],
                    now,
                    now,
                ),
            )
            results.append(
                {"claim_id": cursor.lastrowid, "pet_name": pets[pet_id]["name"], "amount": amount}
            )

        note = "per-pet split of ${:.2f} claimable: {}".format(
            subtotal,
            ", ".join(f"#{r['claim_id']} {r['pet_name']} ${r['amount']:.2f}" for r in results),
        )
        for result, (pet_id, amount) in zip(results, resolved):
            row_invoice = {**invoice, "claimable_amount": amount, "split_note": note}
            conn.execute(
                "UPDATE vet_claims SET pet_id = ?, invoice_data = ?, updated_at = ? WHERE id = ?",
                (pet_id, json.dumps(row_invoice), now, result["claim_id"]),
            )
        # A draft naming the pre-split amount must not stay sendable. Reset the
        # draft columns here; the Gmail-side deletion is below (needs no lock).
        superseded_draft = claim["draft_id"] if claim["status"] == "drafted" else None
        if superseded_draft:
            conn.execute(
                "UPDATE vet_claims SET claim_file_path = NULL, draft_id = NULL, reviewed_at = NULL, "
                "updated_at = ? WHERE id = ?",
                (now, claim_id),
            )

    # Every row in the split lands at `matched`, and each gets its own event. For
    # the original claim that means drafted->matched when the split superseded a
    # draft — the only reason that pair is in the transition table.
    for result in results:
        claim_status.apply_event(result["claim_id"], "matched", {"split_note": note})

    if superseded_draft:
        try:
            discard_claim_draft(superseded_draft)
        except Exception as exc:  # visible, never silent — the stale draft is a wrong claim
            _flag(
                claim_id,
                f"split applied, but the earlier ${subtotal:.2f} Gmail draft could not be "
                f"deleted ({exc}) — delete it yourself before sending",
            )

    for result in results:
        process_claim(result["claim_id"])

    # After process_claim, not before: a successful draft clears `flag`, which
    # would have wiped this. Where process_claim left its own blocker (missing
    # condition, undefined insurer process) both are kept — one flag column, and
    # dropping either one hides something Justin has to act on.
    if unapportioned > CENT:
        shortfall = f"split leaves ${unapportioned:.2f} of this invoice unapportioned — unexplained"
        with db.get_connection() as conn:
            for result in results:
                existing = conn.execute(
                    "SELECT flag FROM vet_claims WHERE id = ?", (result["claim_id"],)
                ).fetchone()["flag"]
                conn.execute(
                    "UPDATE vet_claims SET flag = ?, updated_at = ? WHERE id = ?",
                    (
                        f"{shortfall}; {existing}" if existing else shortfall,
                        now,
                        result["claim_id"],
                    ),
                )

    lines = ", ".join(f"#{r['claim_id']} {r['pet_name']} ${r['amount']:.2f}" for r in results)
    message = f"Claim #{claim_id} split across {len(results)} pets: {lines}."
    if unapportioned > CENT:
        message += (
            f" ${unapportioned:.2f} of the ${subtotal:.2f} claimable is unapportioned — flagged."
        )
    return {
        "ok": True,
        "message": message,
        "claims": results,
        "claimable_subtotal": subtotal,
        "unapportioned": unapportioned,
    }


def mark_reviewed(claim_id: int) -> dict:
    """Telegram-only action: records that Justin has reviewed a drafted claim.
    Never touches status or the draft itself — sending stays manual (spec:
    no autonomous send via Telegram)."""
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
        if claim is None:
            return {"ok": False, "message": f"No claim #{claim_id} found."}
        if claim["status"] != "drafted":
            return {
                "ok": False,
                "message": f"Claim #{claim_id} isn't drafted yet (status: {claim['status']}) — nothing to review.",
            }
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "UPDATE vet_claims SET reviewed_at = ?, updated_at = ? WHERE id = ?",
            (now, now, claim_id),
        )
    return {
        "ok": True,
        "message": f"Claim #{claim_id} marked reviewed. Send the Gmail draft yourself when ready.",
    }


def process_and_report(claim_id: int) -> dict:
    """Telegram /process: runs the matched->drafted advance for one claim on
    demand instead of waiting for the scheduled pipeline tick, and reports the
    resulting state (reuses process_claim's own validation, doesn't duplicate it)."""
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
    if claim is None:
        return {"ok": False, "message": f"No claim #{claim_id} found."}
    if claim["status"] != "matched":
        return {
            "ok": False,
            "message": f"Claim #{claim_id} is at status '{claim['status']}' — nothing to process.",
        }
    process_claim(claim_id)
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
    if claim["status"] == "drafted":
        return {"ok": True, "message": f"Claim #{claim_id} drafted — check Gmail drafts."}
    return {
        "ok": False,
        "message": f"Claim #{claim_id} still matched — {claim['flag'] or 'missing a required field'}.",
    }


# Justin tapped "Not sure, leave it": still unassigned and never drafted, but the
# tick must not turn it back into the question he already answered.
PET_LEFT_FLAG = "pet not known, left for now"


def process_claim(claim_id: int, continuation: bool | None = True) -> None:
    """Advances a claim from 'matched' to 'drafted' if pet/process/condition/invoice
    fields are all present; otherwise flags what's missing and stays at 'matched'
    (spec: never guess a required field, never auto-advance without it). The
    continuation box defaults to ticked (ADR-0012) — Justin unticks it during
    draft review for a genuinely new condition."""
    with db.get_connection() as conn:
        claim = conn.execute("SELECT * FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
        if claim is None or claim["status"] != "matched":
            return
        pet = (
            conn.execute("SELECT * FROM pets WHERE id = ?", (claim["pet_id"],)).fetchone()
            if claim["pet_id"]
            else None
        )
        transaction = conn.execute(
            "SELECT * FROM bank_transactions WHERE id = ?", (claim["transaction_id"],)
        ).fetchone()

    if pet is None and claim["invoice_data"] and claim["flag"] != PET_LEFT_FLAG:
        from . import invoice_matching  # it imports this module too

        printed = invoice_matching.pet_on_every_line(json.loads(claim["invoice_data"]))
        if printed:
            assign_pet(claim_id, printed)
            process_claim(claim_id, continuation)
            return

    if pet is None:
        # awaiting pet attribution — flag it so the claim is visible (Telegram
        # sends the pet keyboard for matched claims with no pet) instead of
        # sitting silent until someone checks the dashboard
        if claim["flag"] != PET_LEFT_FLAG:
            _flag(claim_id, "pet not identified — tap a pet to assign")
        return

    if not pet["claim_process_defined"]:
        _flag(claim_id, f"{pet['insurer']} claim process not yet defined")
        return

    if not claim["condition_text"]:
        _flag(claim_id, "condition text missing — enter manually on dashboard")
        return

    # Petcover requires the itemised invoice attached, not just the form — so
    # don't draft until the invoice PDF is on file (awaiting the vet's reply).
    if not claim["invoice_file_path"]:
        _flag(claim_id, _AWAITING_INVOICE_FLAG)
        return

    invoice = json.loads(claim["invoice_data"]) if claim["invoice_data"] else {}
    if not invoice.get("services"):
        _flag(claim_id, "invoice missing itemized services — enter manually")
        return

    if _charge(invoice, transaction) == 0:
        _flag(claim_id, "routine care only — not claimable")
        return

    output_path = str(Path(config.CLAIM_OUTPUT_DIR) / f"claim-{claim_id}.pdf")
    if claim["item_conditions"]:
        # one invoice spanning several conditions → one form row per condition
        data = _build_grouped_form_data(
            pet, transaction, json.loads(claim["item_conditions"]), continuation
        )
    else:
        data = _build_form_data(pet, transaction, invoice, claim["condition_text"], continuation)
    try:
        fill_petcover_form(data, output_path)
    except ClaimFillError as exc:
        _flag(claim_id, str(exc))
        return

    attachment_paths = [output_path] + (
        [claim["invoice_file_path"]] if claim["invoice_file_path"] else []
    )
    try:
        draft_message_id = create_claim_draft(
            to=pet["claim_email"],
            subject=_draft_subject(pet["name"], [claim_id]),
            body="Please find attached the completed claim form and invoice details.",
            attachment_paths=attachment_paths,
        )
    except Exception as exc:  # Gmail API failure — not silent (spec)
        _flag(claim_id, f"Gmail draft creation failed: {exc}")
        return

    from . import claim_status  # local: claim_status imports this module

    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET claim_file_path = ?, draft_id = ?, "
            "flag = NULL, updated_at = ? WHERE id = ?",
            (output_path, draft_message_id, datetime.now(timezone.utc).isoformat(), claim_id),
        )
    claim_status.apply_event(claim_id, "drafted", {"draft_id": draft_message_id})
