# ADR 0034: Petcover claim emails are sent from a Telegram card, on Justin's tap

- Status: accepted
- Date: 2026-12-23

## Context

Until now the app only drafted claim emails. Justin had to open Gmail, find the
draft, check it, send it, then return to Telegram and tap "Mark sent".
ADR-0030 permitted one other `send()` call site, for vet invoice requests, and
said any further email type needs its own decision from Justin.

He made that decision on 2026-12-23: "Id like an email card that shows a invoice
summary and what is being sent to petcover which I can confirm and once done
then send the email on my behalf". The same day, claim #31 was found drafted
with the condition "Send the emails", so what the card shows matters as much as
the button on it.

## Decision

Each drafted Petcover email gets one Telegram card (`commands.email_card`):
recipient, subject, attachments, what the filled claim form says, and each
invoice. **Send to Petcover** on that card sends it. The tap is the
confirmation; there is no second one.

`claim_forms.send_claim_email` is the second and last permitted `send()` call
site. Its only caller is the `/submit <claim id> <message id>` button. The tick,
the dashboard and the chat agent cannot reach it.

It sends only what the card showed:

- The button carries the draft's message id. An older card is refused, and the
  current card is shown instead.
- The form's values are read back from the attached PDF, not from the database.
  If the claim's pet, condition or amount changed after the form was filled,
  the card has no Send button and the send refuses.
- Before sending, the draft is read from Gmail. Its recipient, claim ids,
  attachment names and absence of Cc/Bcc must match the card.
- It sends the existing draft (`drafts().send`), never a rebuilt one. Gmail
  removes a draft once sent, so the same email cannot go twice.
- The claim becomes `sent` only when Gmail confirms. If it does not, the reply
  says to check the Sent folder. The `sent` event records Gmail's
  `sent_message_id`; an event without one means Justin sent it himself.

## Alternatives considered

- **Build a new message and send it with `messages().send`.** Rejected: what
  goes out could differ from the draft Justin can open and check.
- **A second "are you sure?" tap.** Rejected: the card is the confirmation.
- **Send the form PDF to Telegram as well.** Rejected: it carries his address
  and bank account number. The card links to Gmail Drafts instead.
- **Let the chat agent send.** Rejected: a model must not be able to send mail.

## Consequences

- One wrong tap sends a real claim, and it cannot be recalled.
- A draft edited in Gmail gets a new message id, so the card can no longer send
  it. Justin sends it from Gmail and taps "I sent it myself".
- Settlement clarification emails and all other mail remain draft-only.

Supersedes ADR-0030's statement that there is only one permitted call site.
Everything else in ADR-0030 stands.
