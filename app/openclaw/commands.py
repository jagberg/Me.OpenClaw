"""The app's command surface, with no transport in it.

`telegram_bot` used to hold both the parsing and the claims logic behind every
slash command. It is deleted at the gateway cutover, and the logic is not. So
the pure handlers moved here unchanged and `telegram_bot` imports them; the
gateway reaches the same functions through `dispatch`, called by the plugin via
`/internal/command/<name>`.

**Both transports run the same code.** That is the property worth having during
the week the updater flag stays on (task 4.1) — a behaviour that differs by
transport is a behaviour that will differ after the flag is removed, and nobody
would find out until then.

## The command a button may emit is a closed set

`button_commands.BUTTON_COMMANDS` is that set, and the reason it is closed is
that an unregistered command is **not** an error: the tap reaches the agent as a
chat turn and spends tokens (measured live 2026-08-01, three `/ping` taps, three
model replies). So a card may only build a button whose verb is in that tuple,
`gateway_client.build_buttons` refuses anything else, and the preflight checks
the plugin registered them all.

## `/mark <id> sent` versus `/mark <id> <condition>`

Slice 1's design writes the mark-sent tap as `/mark 7 sent`, while this app's
`/mark` sets the condition text and `/sent` marks sent. Both are true, and
`handle_mark` already reserved one word (`reviewed`) for this reason. `sent` is
now reserved too. The alternative — a `sent` command of its own — spends one of
Telegram's per-chat menu slots on something no human types.

The hazard this creates is small and named: a condition genuinely called "sent"
or "reviewed" cannot be set by button. It can still be set by replying, and
`RESERVED_MARK_WORDS` is one place to look when a condition mysteriously does
not stick.
"""

import html
import logging
from collections import Counter

from . import claim_card, claim_forms, claim_status, config, db, invoice_matching, proposals
from .button_commands import BUTTON_COMMANDS

logger = logging.getLogger(__name__)

# Words `/mark <id> <word>` treats as an instruction rather than a condition.
RESERVED_MARK_WORDS = {"sent", "reviewed"}
# `/pet <id> unsure` is the "Not sure, leave it" button, not a pet's name.
PET_UNSURE = "unsure"

# At most this many action cards per /actions run. Unchanged from the PTB path;
# what is never allowed to change is that the remainder is *announced*.
ACTION_CARD_CAP = 10


def is_authorized(username: str | None) -> bool:
    # Telegram usernames are case-insensitive; the API reports display casing
    # (e.g. "Jagberg"), so an exact compare wrongly rejects the real user. This
    # check stays app-side after the cutover (task 4.8) — the gateway having
    # decided to deliver an event is not the same as this app accepting it.
    authorized = bool(username) and username.lower() == config.TELEGRAM_USERNAME.lower()
    if not authorized:
        logger.warning("command rejected — unauthorized username %r", username)
    return authorized


def register_chat(username: str, chat_id: int) -> None:
    with db.get_connection() as conn:
        conn.execute(
            "INSERT INTO telegram_registrations (username, chat_id, registered_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(username) DO UPDATE SET chat_id = excluded.chat_id",
            (username, chat_id),
        )


def handle_start(username: str | None, chat_id: int) -> str:
    if not is_authorized(username):
        return ""
    register_chat(username, chat_id)
    return "Registered — you'll get claim notifications here."


def handle_mark(username: str | None, claim_id: int, rest: str) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    word = rest.strip().lower()
    if word == "reviewed":
        return claim_forms.mark_reviewed(claim_id)
    if word == "sent":
        # The mark-sent button's payload. One tap marks the whole submission
        # sent — claims sharing a draft_id move together.
        return claim_status.mark_sent(claim_id)
    return claim_forms.set_condition_text(claim_id, rest)


def handle_pet(username: str | None, claim_id: int, pet_name: str) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    with db.get_connection() as conn:
        pet = conn.execute(
            "SELECT * FROM pets WHERE name = ? COLLATE NOCASE", (pet_name,)
        ).fetchone()
    if pet is None:
        return {"ok": False, "message": f"No pet named '{pet_name}'."}
    return claim_forms.assign_pet(claim_id, pet["id"])


def handle_process(username: str | None, claim_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return claim_forms.process_and_report(claim_id)


def handle_sent(username: str | None, claim_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return claim_status.mark_sent(claim_id)


def handle_resolved(username: str | None, claim_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    with db.get_connection() as conn:
        claim = conn.execute("SELECT 1 FROM vet_claims WHERE id = ?", (claim_id,)).fetchone()
    if claim is None:
        return {"ok": False, "message": f"No claim #{claim_id} found."}
    return claim_status.confirm_resolved(claim_id)


def handle_vetemail(username: str | None, merchant: str, email: str) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    if "@" not in email:
        return {"ok": False, "message": f"'{email}' doesn't look like an email address."}
    with db.get_connection() as conn:
        conn.execute(
            "INSERT INTO vet_contacts (merchant, email) VALUES (?, ?) "
            "ON CONFLICT(merchant) DO UPDATE SET email = excluded.email",
            (merchant, email),
        )
        # Claims that gave up for want of this address retry on the next tick:
        # _maybe_send_invoice_request only re-runs for an unsent claim, and the
        # flag is the only thing saying why it stopped.
        retried = conn.execute(
            "UPDATE vet_claims SET flag = NULL WHERE flag LIKE 'no vet email%' AND transaction_id IN "
            "(SELECT id FROM bank_transactions WHERE merchant = ?)",
            (merchant,),
        ).rowcount
    note = (
        f" The next run asks you to confirm the invoice request for {retried} claim(s)."
        if retried
        else ""
    )
    return {"ok": True, "message": f"Vet contact saved: {merchant} → {email}.{note}"}


def handle_notvet(username: str | None, pattern: str) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    if not pattern.strip():
        return {"ok": False, "message": "Usage: /notvet <merchant text>"}
    added = db.add_non_vet_pattern(pattern)
    normalised = pattern.strip().lower()
    if added:
        return {
            "ok": True,
            "message": f"Added to non-vet list: '{normalised}'. Matching charges won't become claims.",
        }
    return {"ok": True, "message": f"'{normalised}' is already on the non-vet list."}


def handle_unmatch(username: str | None, claim_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return invoice_matching.unmatch(claim_id)


def handle_invoice_request_sent(username: str | None, claim_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    from . import vet_chase

    return vet_chase.mark_requested(claim_id)


def handle_dismiss(username: str | None, claim_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return claim_status.dismiss_mismatch(claim_id)


def handle_more_info(username: str | None, claim_id: int) -> dict:
    """Settlement-clarification-email's "More Info" button, on Telegram.
    `queue_clarification` itself branches on whether the claim is already
    `awaiting_petcover_clarification` (queue into the draft, vs. just note
    still-unresolved) -- same function the dashboard route calls."""
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return claim_status.queue_clarification(claim_id)


def _command_button(label: str, command: str) -> dict:
    verb = command[1:].split(" ", 1)[0]
    # Belt and braces with build_buttons, which refuses the same thing. Here it
    # is a programming error caught at build time; there it is the last line
    # before a tap reaches a model.
    assert verb in BUTTON_COMMANDS, f"{command!r} is not a registered command"
    return {"label": label, "command": command}


def handle_merge(username: str | None, proposal_id: int) -> dict:
    """One invoice paid over several charges. The argument is a SPLIT PROPOSAL
    id, not a claim id — the one command here that is not claim-keyed, which is
    why it gets its own verb rather than another reserved word on /mark."""
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return invoice_matching.merge_split_proposal(proposal_id)


def handle_reject_merge(username: str | None, proposal_id: int) -> dict:
    if not is_authorized(username):
        return {"ok": False, "message": "Not authorized."}
    return invoice_matching.reject_split_proposal(proposal_id)


def merge_buttons(proposal_id: int) -> list[dict]:
    """Confirm/reject for a one-invoice-several-charges merge. No per-claim
    pick: which claim carries the invoice is bookkeeping — Petcover sees the
    invoice, never the bank charges — and the larger charge carries it."""
    return [
        _command_button("✅ Merge — one invoice, one claim", f"/merge {proposal_id}"),
        _command_button("❌ Not the same invoice", f"/reject {proposal_id}"),
    ]


def merge_card(proposal_id: int) -> dict | None:
    """One invoice, several charges: the question, and the taps that answer it.
    None when the proposal is no longer open."""
    import json

    with db.get_connection() as conn:
        proposal = conn.execute(
            "SELECT * FROM split_proposals WHERE id = ? AND status = 'open'", (proposal_id,)
        ).fetchone()
    if proposal is None:
        return None
    claim_ids = json.loads(proposal["claim_ids"])
    invoice = json.loads(proposal["invoice_json"])
    with db.get_connection() as conn:
        claims = [
            dict(r)
            for r in conn.execute(
                f"SELECT vet_claims.id, bank_transactions.amount, bank_transactions.date, "
                f"bank_transactions.merchant FROM vet_claims "
                f"JOIN bank_transactions ON bank_transactions.id = vet_claims.transaction_id "
                f"WHERE vet_claims.id IN ({','.join('?' * len(claim_ids))}) ORDER BY vet_claims.id",
                claim_ids,
            )
        ]
    if len(claims) != len(claim_ids):
        return None
    total = float(invoice["amount"])
    combined = sum(abs(c["amount"]) for c in claims)
    primary = max(claims, key=lambda c: (abs(c["amount"]), -c["id"]))
    others = [c for c in claims if c["id"] != primary["id"]]
    lines = [
        f"🔀 One invoice paid over {len(claims)} charges — {claims[0]['merchant']}",
        f"Invoice {invoice.get('date') or '(no date)'} for ${total:.2f}:",
        *[f" • #{c['id']} — ${abs(c['amount']):.2f} ({c['date']})" for c in claims],
        f"Charges together: ${combined:.2f}.",
    ]
    if invoice.get("payments_confirmed"):
        lines.append("The invoice's own payment records list both charge amounts.")
    lines.append(
        f"Merge? #{primary['id']} will carry the invoice; "
        f"#{', #'.join(str(c['id']) for c in others)} closes as its other payment. "
        "(Petcover sees the invoice, not the bank charges — no split needed.)"
    )
    return {"text": "\n".join(lines), "buttons": merge_buttons(proposal_id)}


# --- text builders, moved verbatim from `telegram_bot` 2026-08-02 -------------
# No transport in any of them, and the module holding them is deleted at the
# cutover. `telegram_bot` imports them back so both paths render identically.


def _esc(s: str) -> str:
    """Kept as the identity now that cards are plain text — see
    `_action_card_text`. Retained rather than deleted because every call site
    marks a spot that must be re-escaped if markup ever comes back."""
    return s


def _esc_html(s: str) -> str:
    """HTML-escape for message bodies. quote=False because none of this goes
    into an attribute — escaping apostrophes would render "hasn&#x27;t"."""
    return html.escape(s or "", quote=False)


# A specific Gmail draft can't be deep-linked on mobile (the #drafts/<id> anchor
# is desktop-web only, and Gmail's app URL scheme has no open-draft-by-id path).
# So the card carries the email's contents, and this only filters Drafts.
DRAFT_SEARCH_LINK = "https://mail.google.com/mail/u/0/#search/in%3Adrafts+subject%3A%22Vet+claim%22"

_ACTION_EMOJI = {
    "split_proposal": "🔀",
    "unmatch": "❌",
    "confirm_resolved": "✅",
    "mark_sent": "📤",
    "invoice_request_sent": "📧",
    "request_invoice": "📭",
    "chase_vet": "🔎",
    "assign_pet": "🐾",
    "set_condition": "⚠️",
    "dismiss_mismatch": "🔍",
    "unlinked_letter": "🔗",
    "awaiting_petcover_clarification": "⏳",
}


def _money_or_not_recorded(value, recorded: bool) -> str:
    """A recorded $0.00 is an answer; an absent key is not. Never print one as
    the other, and never substitute the invoice total or the bank charge —
    substituting the total is what produced claim #2's wrong $430.74."""
    if not recorded or value is None:
        return "Not recorded"
    return f"${value:,.2f}"


def _expected_text(expected: dict | None) -> str:
    if not expected or not expected.get("available"):
        note = (expected or {}).get("note")
        return f"Not recorded ({note})" if note else "Not recorded"
    return f"${expected['value']:,.2f}"


def _invoice_lines(claim_id: int) -> list[str]:
    """Invoice, invoice-request email and condition, one line each, for a claim
    card (Justin, 2026-12-21: "show if the invoice is available ... and if it's
    sent the emails and what the condition was for").

    "What was done" is the invoice's three largest line items, not an LLM
    summary: the items are already extracted, and the biggest charges are the
    treatment."""
    import json

    with db.get_connection() as conn:
        c = conn.execute(
            "SELECT vc.invoice_data, vc.invoice_request_sent_at, vc.flag, vc.draft_id, "
            "vc.condition_text, bt.merchant FROM vet_claims vc "
            "JOIN bank_transactions bt ON bt.id = vc.transaction_id WHERE vc.id = ?",
            (claim_id,),
        ).fetchone()
    if c is None:
        return []
    data = json.loads(c["invoice_data"]) if c["invoice_data"] else None
    lines = []
    if data:
        done = _what_was_done(data)
        lines.append(f"📄 Invoice received{': ' + done if done else ''}")
    else:
        lines.append("❌ No invoice yet")
        if c["invoice_request_sent_at"]:
            to = invoice_matching._lookup_vet_email(c["merchant"])
            lines.append(
                f"✉️ Invoice request emailed{' to ' + to if to else ''} on {c['invoice_request_sent_at'][:10]}"
            )
        elif c["flag"] and c["flag"].startswith("no vet email"):
            lines.append(
                f"✉️ Not emailed: no vet email on file. Send /vetemail {claim_id} <address>"
            )
        elif c["draft_id"]:
            lines.append("✉️ Invoice request drafted in Gmail, not sent yet")
        elif (c["flag"] or "").startswith("invoice_request_needs_ok"):
            lines.append("✉️ Email required: the vet has not been asked yet")
        else:
            lines.append("✉️ Invoice request not sent yet")
    lines.append(f"🩺 For: {c['condition_text'] or 'condition not set'}")
    return lines


def _what_was_done(invoice: dict) -> str:
    items = sorted(
        (i for i in invoice.get("items") or [] if (i.get("amount") or 0) > 0),
        key=lambda i: -i["amount"],
    )
    done = ", ".join(i["description"] for i in items[:3]) or invoice.get("services") or ""
    if isinstance(done, list):
        done = ", ".join(map(str, done))
    more = f" (+{len(items) - 3} more)" if len(items) > 3 else ""
    return _clip(done + more, 160)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def email_card(claim_id: int) -> dict | None:
    """The Petcover email as Justin approves it (2026-12-23: "an email card that
    shows a invoice summary and what is being sent to petcover which I can
    confirm and once done then send the email on my behalf"). One card per
    email, however many claims it holds. None when the claim is not drafted.

    Send carries the id of the exact draft shown, so an old card can never send
    a newer email (ADR-0034). It is left off when the email no longer matches
    the claim."""
    email = claim_forms.claim_email(claim_id)
    if email is None:
        return None
    ids = [c["id"] for c in email["claims"]]
    invoices = len(email["files"]) - 1
    lines = [
        f"📧 EMAIL TO PETCOVER · {claim_status.submission_group_id(ids)}",
        f"To: {email['to']}",
        f"Subject: {email['subject']}",
        f"Attached: claim form + {invoices} invoice{'' if invoices == 1 else 's'}",
        "",
        "The claim form says:",
        *(f"  🩺 {r['condition']} · {r['date']} · ${r['charge']:,.2f}" for r in email["form"]),
    ]
    if len(email["form"]) > 1:
        lines.append(f"  Total claimed: ${sum(r['charge'] for r in email['form']):,.2f}")
    lines += ["", "Invoices:" if invoices > 1 else "Invoice:"]
    for c in email["claims"]:
        invoice = c["invoice"]
        amount = invoice.get("amount")
        lines.append(
            f"  📄 #{c['id']} · {invoice.get('date') or c['txn_date']} · "
            f"{claim_card._vet_name(c['merchant'])}"
            + (f" · ${amount:,.2f}" if amount is not None else "")
        )
        done = _what_was_done(invoice)
        if done:
            lines.append(f"     {done}")
    lines.append("")
    buttons = _action_buttons({"kind": "mark_sent", "claim_id": claim_id, "claim_ids": ids})
    if email["problem"]:
        lines.append(f"⚠️ Not ready to send: {email['problem']}. Tap Change condition to redo it.")
    else:
        lines.append("Nothing goes to Petcover until you tap Send. A sent email can't be undone.")
        send = _command_button("📧 Send to Petcover", f"/submit {claim_id} {email['message_id']}")
        buttons.insert(0, send)
    lines.append(f"Files: Gmail Drafts {DRAFT_SEARCH_LINK}")
    return {"text": "\n".join(lines), "buttons": buttons}


def _with_email_card(text: str, claim_id: int) -> dict:
    """A reply, with the email card on it when that answer left an email ready.
    Marked as notified, so the next tick does not send the same card again."""
    card = email_card(claim_id)
    if card is None:
        return {"text": text, "cards": []}
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE vet_claims SET telegram_notified_status = status, "
            "telegram_notified_flag = flag WHERE status = 'drafted' "
            "AND draft_id = (SELECT draft_id FROM vet_claims WHERE id = ?)",
            (claim_id,),
        )
    return {"text": "", "cards": [{**card, "text": f"{text}\n\n{card['text']}"}]}


def condition_card(claim_id: int) -> dict | None:
    """Asked straight after a pet is assigned (Justin, 2026-12-21: "after
    assigning the pet it should ask what condition and offer to add a new one
    if none match"). Past conditions for that pet, plus New condition. None
    when the claim already has one, or the pet's insurer has no claim process
    yet (nothing could be done with the answer)."""
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT vc.pet_id, vc.condition_text, p.claim_process_defined FROM vet_claims vc "
            "JOIN pets p ON p.id = vc.pet_id WHERE vc.id = ?",
            (claim_id,),
        ).fetchone()
    if row is None or row["condition_text"] or not row["claim_process_defined"]:
        return None
    lines = [f"What condition is claim #{claim_id} for?"]
    lines += [line for line in _invoice_lines(claim_id) if not line.startswith("🩺")]
    buttons = _action_buttons(
        {"kind": "set_condition", "claim_id": claim_id, "pet_id": row["pet_id"]}
    )
    return {"text": "\n".join(lines), "buttons": buttons}


def _ask_new_condition(claim_id: int) -> dict:
    """The prompt after New condition or Change condition. A claim that already
    has one is shown it, with the pet's other conditions to pick from."""
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT pet_id, condition_text FROM vet_claims WHERE id = ?", (claim_id,)
        ).fetchone()
    if row is None or not row["condition_text"]:
        return {"text": f"Type the condition for claim #{claim_id}:", "cards": []}
    choices = _action_buttons(
        {"kind": "set_condition", "claim_id": claim_id, "pet_id": row["pet_id"]}
    )[:-1]
    # Picking the same condition again rebuilds an email that no longer matches
    # its claim, so it is only hidden while the email is good.
    redo = (claim_forms.claim_email(claim_id) or {}).get("problem")
    return {
        "text": "",
        "cards": [
            {
                "text": f"What condition is claim #{claim_id} for? It now says "
                f"“{row['condition_text']}”.\nTap one, or type it as your next message.",
                "buttons": [
                    b
                    for b in choices
                    if redo or b["command"] != f"/mark {claim_id} {row['condition_text']}"
                ],
            }
        ],
    }


def _stop_waiting_for_condition(chat_id, claim_id: int) -> None:
    from . import pending_flows

    flow = pending_flows.get(chat_id, pending_flows.CONDITION)
    if flow and flow["claim_id"] == claim_id:
        pending_flows.clear(chat_id, pending_flows.CONDITION)


def same_vet_pet_cards(claims: list[tuple[int, str]]) -> list[dict]:
    """One card per vet with two or more claims waiting for a pet, so five
    visits for the same dog are one tap, not five. `claims` is (id, merchant).
    The per-claim cards still go out, for the visit that was the other pet."""
    by_vet: dict[str, list[int]] = {}
    for claim_id, merchant in claims:
        by_vet.setdefault(merchant, []).append(claim_id)
    cards = []
    for merchant, ids in by_vet.items():
        vet = claim_card._vet_name(merchant)
        joined = ",".join(map(str, ids))
        buttons = [
            _command_button(f"🐾 {name} for all {len(ids)}", f"/pet {joined} {name}")
            for name in db.list_pet_names()
        ]
        buttons.append(_command_button("🤷 Not sure, leave them", f"/pet {joined} {PET_UNSURE}"))
        buttons = [b for b in buttons if len(b["command"].encode()) <= 58]
        if len(ids) > 1 and buttons:
            listed = ", ".join(f"#{i}" for i in ids)
            cards.append(
                {
                    "text": f"🐾 {len(ids)} {vet} claims need a pet: {listed}\n"
                    "All the same pet? One tap. Otherwise use the separate cards.",
                    "buttons": buttons,
                }
            )
    return cards


def _leave_pets(claim_ids: list[int]) -> str:
    """ "🤷 Not sure, leave it": record that Justin was asked and does not know.
    The claim stays unassigned, in /actions, and out of every draft."""
    left, other = [], []
    for claim_id in claim_ids:
        with db.get_connection() as conn:
            changed = conn.execute(
                "UPDATE vet_claims SET flag = ?, telegram_notified_status = status, "
                "telegram_notified_flag = ? WHERE id = ? AND status = 'matched' "
                "AND pet_id IS NULL AND flag LIKE 'pet not %'",
                (claim_forms.PET_LEFT_FLAG, claim_forms.PET_LEFT_FLAG, claim_id),
            ).rowcount
        (left if changed else other).append(f"#{claim_id}")
    lines = []
    if left:
        lines.append(
            f"🤷 Left without a pet: {', '.join(left)}. Nothing goes to Petcover for it until you "
            "pick one. It stays in /actions."
        )
    if other:
        lines.append(f"{', '.join(other)}: not waiting for a pet, nothing changed.")
    return "\n".join(lines)


def _assign_pets(username: str | None, claim_ids: list[int], pet_name: str) -> dict:
    """Assign, then ask for each claim's condition straight away. Marks the
    condition question as already notified, so the next tick does not ask it a
    second time."""
    lines, cards = [], []
    for claim_id in claim_ids:
        result = handle_pet(username, claim_id, pet_name)
        lines.append(result["message"])
        if not result.get("ok"):
            continue
        proposals.supersede("assign_pet", claim_id)
        with db.get_connection() as conn:
            ready = conn.execute(
                "SELECT condition_text FROM vet_claims WHERE id = ?", (claim_id,)
            ).fetchone()["condition_text"]
        if ready:
            continue  # the tick drafts it, batched with its siblings
        claim_forms.process_claim(claim_id)  # refreshes the flag; cannot draft without a condition
        card = condition_card(claim_id)
        if card:
            cards.append(card)
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT status, flag FROM vet_claims WHERE id = ?", (claim_id,)
            ).fetchone()
            if row["status"] == "matched":
                conn.execute(
                    "UPDATE vet_claims SET telegram_notified_status = status, "
                    "telegram_notified_flag = flag WHERE id = ?",
                    (claim_id,),
                )
                if not card and row["flag"]:
                    lines.append(f"⚠️ Blocked: {row['flag']}")
    # Cards arrive before a command's own reply text, so the confirmation rides
    # on the cards: "assigned" must not land after the question that follows it.
    if not cards:
        return {"text": "\n".join(lines), "cards": []}
    if len(claim_ids) == 1:
        cards[0]["text"] = "\n".join([*lines, "", cards[0]["text"]])
    else:
        cards.insert(0, {"text": "\n".join(lines), "buttons": []})
    return {"text": "", "cards": cards}


def request_buttons(claim_ids: list[int]) -> list[dict]:
    """One Request button per claim, plus Request all when there are several.
    Ids only, comma-joined, so the 58-byte budget holds for ~10 claims; past
    that, Request all is dropped rather than overflowing (an overflowed button
    vanishes silently)."""
    buttons = [_command_button(f"✉️ Request #{i}", f"/request {i}") for i in claim_ids]
    if len(claim_ids) > 1:
        every = f"/request {','.join(map(str, claim_ids))}"
        if len(every.encode()) <= 58:
            buttons.append(_command_button(f"✉️ Request all {len(claim_ids)}", every))
    return buttons


def every_vet_request_cards(claims: list[tuple[int, str]]) -> list[dict]:
    """The bulk request across vets: one tap, one email to each vet. `claims` is
    (id, merchant). Empty when there is nothing to combine, or the ids overflow
    a button; each vet's own prompt still stands."""
    buttons = request_buttons([claim_id for claim_id, _ in claims])
    if len(claims) < 2 or "all" not in buttons[-1]["label"]:
        return []
    counts = Counter(claim_card._vet_name(merchant) for _, merchant in claims)
    listed = ", ".join(f"{vet} ({n})" for vet, n in counts.items())
    return [
        {
            "text": f"📭 {len(claims)} invoices to request: {listed}.\n"
            "One tap sends one email to each vet.",
            "buttons": buttons[-1:],
        }
    ]


def _action_card_text(action: dict) -> str:
    """One action as a short HTML card. Always carries the claim #id — Justin
    acts by id (/mark, /pet), and an alert without one is unusable.

    A submission-level action covers several claims (one Gmail draft, one email,
    one tap), so it names the group and itemises the members: they differ in date,
    amount and condition, and a single summary line would hide what's in the
    email Justin is confirming he sent."""
    members = action.get("members")
    head = f"{_ACTION_EMOJI.get(action['kind'], '•')} {_esc(action['title'].upper())}"
    if action["kind"] == "unlinked_letter":
        # The one card with no claim id, because there is no claim — that is the
        # whole finding. It carries the EVENT id instead, which is what the
        # dashboard's link form takes, so the card still names something Justin
        # can act on. Amounts are the letter's own; a letter with none (an
        # acknowledgement) simply omits the line rather than printing $0.00.
        lines = [head, f"{_esc(action['merchant'])} · event #{action['event_id']}"]
        if action.get("claimed_amount") is not None:
            paid = action.get("paid_amount")
            money = f"${action['claimed_amount']:,.2f} claimed"
            if paid is not None:
                money += f" · ${paid:,.2f} PAID"
            lines.append(money)
        lines.append(f"seen {action['date']} ({action['age_days']}d ago) · link on the dashboard")
        return "\n".join(lines)
    payment = (
        claim_status.payment_lines([action["claim_id"]])
        if action["kind"] in ("dismiss_mismatch", "awaiting_petcover_clarification")
        else []
    )
    if payment:
        who = " · ".join(filter(None, [action["pet_name"], action["condition_text"]]))
        lines = [head, f"Claim #{action['claim_id']}{' · ' + _esc(who) if who else ''}"]
        lines += [_esc(line) for line in payment]
    elif members:
        lines = [
            head,
            f"{action['group_id']} · {len(members)} claims · ${abs(action['amount']):,.2f}",
        ]
        lines += [
            f"  • #{m['claim_id']} {m['date']} · {_esc(claim_card._vet_name(m['merchant']))}"
            f" · ${abs(m['amount']):,.2f}{' · ' + _esc(m['condition_text']) if m['condition_text'] else ''}"
            for m in members
        ]
        lines.append(
            f"{_esc(action['pet_name'] or '')} · oldest {action['date']} ({action['age_days']}d ago)"
        )
    else:
        lines = [
            head,
            f"Claim #{action['claim_id']} · {_esc(claim_card._vet_name(action['merchant']))}"
            f" · ${abs(action['amount']):,.2f}",
        ]
        who = " · ".join(filter(None, [action["pet_name"], action["condition_text"]]))
        lines.append(
            f"{_esc(who) + ' · ' if who else ''}{action['date']} ({action['age_days']}d ago)"
        )
        # The bank charge above is a ceiling, not the claim (ADR-0007), and the
        # card that started this said neither of these numbers. "Not recorded"
        # is a real answer and prints as one — $0.00 would be a different claim.
        claim_amount = _money_or_not_recorded(action["claimable"], action["claimable_recorded"])
        lines.append(f"Claim amount: {claim_amount}")
        lines.append(f"Expected payment: {_expected_text(action['expected'])}")
        lines += [_esc(line) for line in _invoice_lines(action["claim_id"])]
    lines.append(f"{_esc(action['waiting'])} · {_esc(action['blocks'])}")
    if action["kind"] == "assign_pet":
        # The buttons can only say ONE pet. An invoice covering two needs a share
        # each, which is a reply, not a tap — and he has to know that's allowed.
        lines.append("Shared invoice? Reply with the pets and one amount.")
    return "\n".join(lines)


def prior_conditions(pet_id: int) -> list[str]:
    """Conditions Justin has claimed for this pet in the last 12 months — offered
    as tap options so a repeat condition (arthritis, ear infection…) is one tap,
    not retyping. This is the reusable condition history the original spec deferred.

    Twelve months back from today, not the policy year (Justin, 2026-12-22:
    "that I've claimed for during the year"): just after an anniversary the
    policy year holds no claims, so the list would be empty when it is needed."""
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT vc.condition_text FROM vet_claims vc "
            "JOIN bank_transactions bt ON bt.id = vc.transaction_id "
            "WHERE vc.pet_id = ? AND vc.condition_text IS NOT NULL AND vc.condition_text != '' "
            "AND bt.date >= date('now', '-12 months') ORDER BY vc.condition_text",
            (pet_id,),
        ).fetchall()
    return [r["condition_text"] for r in rows]


# --- cards -------------------------------------------------------------------
#
# A card is `{"png": bytes, "caption": str, "buttons": [...]}` or
# `{"text": str, "buttons": [...]}`. The caller renders and sends; building and
# sending are split so the shape can be asserted without a transport.


def history_card(page: int = 1) -> dict | None:
    """(png, caption, buttons) for one page of claim history, or None when there
    is nothing to show. Re-reads the DB per page so a claim that changed since
    the message was sent renders current."""
    rows = claim_status.history_rows()
    if not rows:
        return None
    per_page = claim_card.ROWS_PER_PAGE
    total_pages = max(1, -(-len(rows) // per_page))
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    png = claim_card.render(
        rows[start : start + per_page], page=page, total_rows=len(rows), agg=claim_card.totals(rows)
    )
    buttons = []
    if page > 1:
        buttons.append(_command_button("◀ Prev", f"/history {page - 1}"))
    if page < total_pages:
        buttons.append(_command_button("Next ▶", f"/history {page + 1}"))
    return {"png": png, "caption": f"Claim history — page {page}/{total_pages}", "buttons": buttons}


def _clarification_buttons(claim_id: int) -> list[dict]:
    """The settlement-review card's two actions, shared by both places it can
    appear on Telegram: a not-yet-queued dismiss_mismatch flag, and an
    already-queued awaiting_petcover_clarification claim (ADR-0031 -- one
    card, two actions, reused at both points, not two different UIs)."""
    return [
        _command_button("✅ Acceptable", f"/dismiss {claim_id}"),
        _command_button("❓ More Info", f"/moreinfo {claim_id}"),
    ]


def _action_buttons(action: dict) -> list[dict]:
    """Command buttons for one action card. Empty means nothing to tap.

    Every verb here is in BUTTON_COMMANDS and registered by the plugin. That is
    not a style rule: an unregistered one reaches the agent as a chat turn, with
    the tap's own token in the prompt — the commit-token-through-a-model path
    D12 exists to prevent.
    """
    kind, claim_id = action["kind"], action["claim_id"]
    if kind == "mark_sent":
        ids = action.get("claim_ids") or [claim_id]
        return [
            _command_button(
                "✏️ Change condition" if len(ids) == 1 else f"✏️ Change #{i} condition", f"/mark {i}"
            )
            for i in ids
        ] + [_command_button("✅ I sent it myself", f"/mark {claim_id} sent")]
    if kind == "assign_pet":
        buttons = [
            _command_button(f"🐾 {name}", f"/pet {claim_id} {name}") for name in db.list_pet_names()
        ]
        # Only once the invoice is in: before that there is nothing to leave.
        if action.get("status", "matched") == "matched" and action.get("flag") != (
            claim_forms.PET_LEFT_FLAG
        ):
            buttons.append(
                _command_button("🤷 Not sure, leave it", f"/pet {claim_id} {PET_UNSURE}")
            )
        return buttons
    if kind == "confirm_resolved":
        return [_command_button("✅ Resolved", f"/resolve {claim_id}")]
    if kind == "unmatch":
        return [_command_button("❌ Wrong invoice", f"/unmatch {claim_id}")]
    if kind == "invoice_request_sent":
        return [_command_button("📧 I've sent it", f"/invreq {claim_id}")]
    if kind == "chase_vet":
        return [_command_button("🔎 Follow up", f"/chase {claim_id}")]
    if kind == "request_invoice":
        return request_buttons([claim_id])
    if kind == "dismiss_mismatch":
        # settlement-clarification-email: a Check B / unrecorded-subtotal flag
        # is eligible for the Acceptable/More Info pair; a Check A (arithmetic)
        # flag keeps the old single "reviewed, dismiss" button -- it's a
        # dispute with Petcover's own math, not something to ask them about.
        if claim_status._clarification_eligible(action.get("flag")):
            return _clarification_buttons(claim_id)
        return [_command_button("👍 Reviewed", f"/dismiss {claim_id}")]
    if kind == "awaiting_petcover_clarification":
        return _clarification_buttons(claim_id)
    if kind == "set_condition":
        # Past conditions, then a way to give one he has never used. `/mark N`
        # with no text arms pending_flows: his next message is the condition.
        return [
            _command_button(text[:24], f"/mark {claim_id} {text}")
            for text in prior_conditions(action.get("pet_id"))
            if text.strip().lower() not in RESERVED_MARK_WORDS
            and len(f"/mark {claim_id} {text}".encode("utf-8")) <= 58
        ][:8] + [_command_button("✏️ New condition", f"/mark {claim_id}")]
    return []


FIX_PICK_LIMIT = 15
_UNSENT = "('pending_match', 'matched', 'drafted')"


def fix_card(claim_id: int | None) -> dict:
    """`/fix`: correct what is already on a claim that has not gone to Petcover.
    /actions asks for what is missing; nothing there offers to change an answer,
    or to drop an invoice that looks complete but belongs to another visit."""
    import json

    query = (
        "SELECT vc.*, bt.date AS txn_date, bt.amount AS txn_amount, bt.merchant, p.name AS pet_name "
        "FROM vet_claims vc JOIN bank_transactions bt ON bt.id = vc.transaction_id "
        "LEFT JOIN pets p ON p.id = vc.pet_id "
    )
    if claim_id is None:
        with db.get_connection() as conn:
            rows = conn.execute(
                f"{query} WHERE vc.status IN {_UNSENT} ORDER BY bt.date DESC, vc.id DESC"
            ).fetchall()
        if not rows:
            return {"text": "🛠 Every claim is already with Petcover or closed.", "buttons": []}
        text = "🛠 Which claim is wrong?"
        if len(rows) > FIX_PICK_LIMIT:
            text += f"\nNewest {FIX_PICK_LIMIT} of {len(rows)}. For another: /fix <claim id>"
        return {
            "text": text,
            "buttons": [
                _command_button(
                    f"#{r['id']} {r['pet_name'] or 'No pet'} · {claim_card._vet_name(r['merchant'])}"
                    f" ${abs(r['txn_amount']):,.2f}",
                    f"/fix {r['id']}",
                )
                for r in rows[:FIX_PICK_LIMIT]
            ],
        }

    with db.get_connection() as conn:
        row = conn.execute(f"{query} WHERE vc.id = ?", (claim_id,)).fetchone()
    if row is None:
        return {"text": f"No claim #{claim_id} found.", "buttons": []}
    head = (
        f"🛠 FIX CLAIM #{claim_id}\n{claim_card._vet_name(row['merchant'])} · "
        f"${abs(row['txn_amount']):,.2f} charged {row['txn_date']}"
    )
    if row["status"] not in ("pending_match", "matched", "drafted"):
        return {
            "text": f"{head}\nIt is past the point of changing here (status: {row['status']}).",
            "buttons": [],
        }
    lines = [head, f"🐾 {row['pet_name'] or 'no pet yet'}", *_invoice_lines(claim_id)]
    invoice = json.loads(row["invoice_data"]) if row["invoice_data"] else {}
    if invoice.get("amount") is not None:
        lines.append(f"Invoice total ${invoice['amount']:,.2f}, dated {invoice.get('date') or '?'}")
    if row["status"] == "drafted":
        lines.append("📧 Its Petcover email isn't sent. A change here deletes that draft.")
    lines.append("What's wrong?")
    buttons = []
    if row["matched_email_id"]:
        buttons.append(_command_button("❌ Wrong invoice", f"/unmatch {claim_id}"))
    buttons += [
        _command_button(f"🐾 It's {name}", f"/pet {claim_id} {name}")
        for name in db.list_pet_names()
        if name != row["pet_name"]
    ]
    buttons.append(
        _command_button(
            f"✏️ {'Change' if row['condition_text'] else 'Set'} condition", f"/mark {claim_id}"
        )
    )
    return {"text": "\n".join(lines), "buttons": buttons}


def actions_cards() -> list[dict]:
    """The /actions run, as cards that all go out in one burst.

    Same derivation as the chat agent's `pending_actions`, deliberately: chat
    and cards answering differently is the failure this shares a source to
    avoid.

    **The rendered summary card is the first card in the burst, not a first
    round** (Justin's call 2026-08-03, after a version that dropped it). The
    original shape sent the summary, waited, then sent the tap cards — two
    ordered rounds, ~6s each. Latency is not what ordering buys here: every send
    costs 9–13s of which ~6.6s is local CLI initialisation and under a second is
    the gateway (see `trace` for the measurements), so a second round doubles the
    wait. Dispatching all of them together costs one send's wall time.

    The consequence to expect rather than fix: **the summary may not arrive
    first.** Nothing downstream is order-dependent, and Telegram decides the
    final order of a concurrent burst.

    The counts, the held-back count and the blocked total ride on the summary
    card's caption. A cap nobody is told about is a silent truncation, and that
    rule outranks the message budget — so when everything is blocked and there
    is no summary to caption, the notes become the card.
    """
    from . import trace

    with trace.step("actions.pending"):
        actions = claim_status.pending_actions()
    if not actions:
        return [
            {
                "text": "Nothing waiting on you — every claim is with Petcover or closed.",
                "buttons": [],
            }
        ]

    tappable = [a for a in actions if a["actionable"]]
    shown = tappable[:ACTION_CARD_CAP]
    blocked = [a for a in actions if not a["actionable"]]

    notes = [f"{len(tappable)} to action, {len(blocked)} blocked"]
    if len(tappable) > len(shown):
        notes.append(
            f"+{len(tappable) - len(shown)} more — run /actions again once these are cleared."
        )
    if blocked:
        total = sum(abs(a["amount"]) for a in blocked)
        notes.append(
            f"🚫 {len(blocked)} claims blocked · ${total:,.2f} — {blocked[0]['flag'] or 'blocked'}. "
            "No button can fix this; it needs the insurer's claim process on file."
        )

    tap_cards, merges = [], set()
    for a in shown:
        card = None
        if a["kind"] == "mark_sent":
            card = email_card(a["claim_id"])
        elif a["kind"] == "split_proposal":
            if a["proposal_id"] in merges:
                continue  # one question, though each of its charges is an action
            merges.add(a["proposal_id"])
            card = merge_card(a["proposal_id"])
        tap_cards.append(card or {"text": _action_card_text(a), "buttons": _action_buttons(a)})
    if not tap_cards:
        # Everything is blocked. The notes ARE the answer, and there is nothing
        # to tap — but it still has to be said.
        return [{"text": chr(10).join(notes), "buttons": []}]

    with trace.step("actions.render_summary", actions=len(actions)):
        png = claim_card.render_actions_summary(actions, shown=len(shown))
    # Telegram caps a caption at 1024; the notes are three short lines, so this
    # truncates nothing today and refuses to lie if that ever changes.
    needs_pet = [
        (a["claim_id"], a["merchant"])
        for a in shown
        if a["kind"] == "assign_pet" and a["flag"] and a["flag"].startswith("pet not identified")
    ]
    return (
        [{"png": png, "caption": chr(10).join(notes)[:1024], "buttons": []}]
        + same_vet_pet_cards(needs_pet)
        + every_vet_request_cards(
            [(a["claim_id"], a["merchant"]) for a in shown if a["kind"] == "request_invoice"]
        )
        + tap_cards
    )


# --- dispatch ----------------------------------------------------------------


def username_chat(username: str | None):
    """The chat a command's flow state belongs to.

    One user, one chat, so the registered chat id is the key — and it is the
    same key the tap path and the notify path already use. Taking it from the
    command's own context instead would give the gateway path a different key
    from the PTB path for the same conversation.
    """
    return db.registered_chat_id()


def claim_id_only(text: str) -> bool:
    return text.strip().isdigit()


def _claim_id_and_rest(args: str) -> tuple[int | None, str]:
    head, _, rest = args.strip().partition(" ")
    try:
        return int(head), rest.strip()
    except ValueError:
        return None, args.strip()


def dispatch(name: str, args: str, username: str | None) -> dict:
    """One command in, `{"text": str, "cards": [...]}` out. Sends nothing.

    Split from the route the same way `internal_api.record_event` is: the suite
    drives this directly, and a command's behaviour is then asserted without a
    gateway, a bot token or a network.
    """
    from . import internal_api

    name = (name or "").lstrip("/").lower()
    args = (args or "").strip()
    if not is_authorized(username):
        # Visible refusal, not silence. A tap that did nothing and said nothing
        # is indistinguishable from one that never arrived.
        return {"text": "Not authorized.", "cards": []}

    if name == "confirm":
        outcome = internal_api.confirm_proposal(args)
        saved = proposals.get(int(args)) if outcome["ok"] else None
        if saved and saved["action"] == "set_condition":
            return _with_email_card(outcome["message"], saved["claim_id"])
        return {"text": outcome["message"], "cards": []}

    if name == "history":
        try:
            page = int(args) if args else 1
        except ValueError:
            page = 1
        card = history_card(page)
        return (
            {"text": "No vet claims in the last 12 months.", "cards": []}
            if card is None
            else {"text": "", "cards": [card]}
        )

    if name == "actions":
        return {"text": "", "cards": actions_cards()}

    claim_id, rest = _claim_id_and_rest(args)
    if name == "request":
        from . import pipeline

        ids = [int(t) for t in args.replace(",", " ").split() if t.isdigit()]
        if not ids:
            return {"text": "Usage: /request <claim id>[,<claim id>...]", "cards": []}
        return {"text": "\n".join(pipeline.request_invoices(ids)), "cards": []}
    if name == "fix":
        return {"text": "", "cards": [fix_card(claim_id)]}
    if name == "chase":
        from . import vet_chase

        if claim_id is None:  # tapped in the menu, which sends the bare name
            return {"text": "", "cards": [vet_chase.pick_card()]}
        if rest.lower() == "send":
            return {"text": vet_chase.chase(claim_id), "cards": []}
        return {"text": "", "cards": [vet_chase.card(claim_id)]}
    if name == "submit":
        # `/submit <claim id> <message id of the draft the card showed>`: only
        # ever a button. Typed without the second half it sends nothing.
        if claim_id is None or not rest:
            return {
                "text": "Send an email with the button on its card. /actions shows the cards.",
                "cards": [],
            }
        result = claim_forms.send_claim_email(claim_id, rest)
        if result.get("stale"):
            return _with_email_card(result["message"], claim_id)
        return {"text": result["message"], "cards": []}
    if name == "vetemail":
        # `/vetemail <claim id> <email>` takes the merchant from the claim, so the
        # key is the bank's exact spelling -- which is what the lookup matches on,
        # and what NetBank's two export formats spell differently (ADR-0033).
        # `/vetemail <merchant text> <email>` still works for a vet with no claim.
        target, _, email = args.rpartition(" ")
        if not target or "@" not in email:
            return {
                "text": "Usage: /vetemail <claim id> <email>  (or <merchant name> <email>)",
                "cards": [],
            }
        if claim_id is not None and claim_id_only(target):
            with db.get_connection() as conn:
                row = conn.execute(
                    "SELECT bt.merchant FROM vet_claims vc JOIN bank_transactions bt "
                    "ON bt.id = vc.transaction_id WHERE vc.id = ?",
                    (claim_id,),
                ).fetchone()
            if row is None:
                return {"text": f"No claim #{claim_id} found.", "cards": []}
            target = row["merchant"]
        return {"text": handle_vetemail(username, target, email)["message"], "cards": []}
    if name == "item":
        from . import pending_flows

        word = args.strip().lower()
        if word == "type":
            return {"text": "", "cards": [pending_flows.await_typed_item(username_chat(username))]}
        if word == "skip":
            return {"text": "", "cards": [pending_flows.record_item(username_chat(username), None)]}
        flow = pending_flows.get(username_chat(username), pending_flows.SPLIT)
        if flow is None:
            return {"text": "No item flow is in progress. Tap the split button again.", "cards": []}
        try:
            index = int(word)
        except ValueError:
            return {"text": "Usage: /item <n> | /item type | /item skip", "cards": []}
        conditions = prior_conditions(flow["state"]["pet_id"])
        if not 0 <= index < len(conditions):
            return {"text": f"No prior condition #{index}.", "cards": []}
        return {
            "text": "",
            "cards": [pending_flows.record_item(username_chat(username), conditions[index])],
        }

    if name in ("merge", "reject"):
        if claim_id is None:
            return {"text": f"/{name} needs a proposal id.", "cards": []}
        handler = handle_merge if name == "merge" else handle_reject_merge
        return {"text": handler(username, claim_id)["message"], "cards": []}

    if name == "pet":
        # `/pet 27,28,29 Aari` is the "for all" button; `/pet 27 Aari` one claim.
        head, _, pet_name = args.partition(" ")
        ids = [int(t) for t in head.split(",") if t.isdigit()]
        if not ids:
            return {"text": "/pet needs a claim id. Example: /pet 7 Aari", "cards": []}
        if not pet_name.strip():
            return {
                "text": f"/pet needs a pet name. Known pets: {', '.join(db.list_pet_names())}",
                "cards": [],
            }
        if pet_name.strip().lower() == PET_UNSURE:
            return {"text": _leave_pets(ids), "cards": []}
        return _assign_pets(username, ids, pet_name.strip())

    if name in ("mark", "resolve", "unmatch", "invreq", "dismiss", "moreinfo"):
        if claim_id is None:
            return {"text": f"/{name} needs a claim id. Example: /{name} 7", "cards": []}
        if name == "mark":
            if not rest:
                # "✏️ New condition": the next typed message comes back on a
                # Save card, word for word -- no model in between.
                from . import pending_flows

                pending_flows.start_condition(username_chat(username), claim_id)
                return _ask_new_condition(claim_id)
            result = handle_mark(username, claim_id, rest)
            if result.get("ok") and rest.lower() not in RESERVED_MARK_WORDS:
                proposals.supersede("set_condition", claim_id)
                _stop_waiting_for_condition(username_chat(username), claim_id)
                return _with_email_card(result["message"], claim_id)
            return {"text": result["message"], "cards": []}
        if name == "resolve":
            return {"text": handle_resolved(username, claim_id)["message"], "cards": []}
        if name == "unmatch":
            return {"text": handle_unmatch(username, claim_id)["message"], "cards": []}
        if name == "invreq":
            return {"text": handle_invoice_request_sent(username, claim_id)["message"], "cards": []}
        if name == "dismiss":
            return {"text": handle_dismiss(username, claim_id)["message"], "cards": []}
        if name == "moreinfo":
            return {"text": handle_more_info(username, claim_id)["message"], "cards": []}

    # Never a silent no-op: an unknown command here means the plugin registered
    # something this app cannot serve, which is a deploy-time mistake worth
    # seeing rather than a shrug.
    logger.error("plugin dispatched an unknown command: %r", name)
    return {"text": f"/{name} is not a command this app serves.", "cards": []}
