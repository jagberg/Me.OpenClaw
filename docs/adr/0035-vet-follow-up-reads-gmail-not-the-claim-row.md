# ADR 0035: Following up a vet goes by what Gmail really sent

- Status: accepted
- Date: 2026-12-23

## Context

Justin, about claim #26: "I want to be able to follow up on this and chase. It
should check my emails for responses and let me know if there's a response. I
should be able to use AI to interrogate this".

#26 was recorded as requested on 2026-08-10. Its request was still an unsent
Gmail draft: "I've sent it" had been tapped and nothing checked it. The claim
then waited four months for a reply that could not come. A vet's reply that
brought no matching invoice was also never shown to Justin.

## Decision

- **Gmail is the record.** `vet_chase.conversation` reads one claim's mail with
  its vet. The vet was asked only if sent mail to them states the charge's
  amount. "I've sent it" is refused while the request is still a draft.
- **`/chase <id>`** shows what was asked, the last reply, and the exact email a
  tap would send. The send uses `invoice_matching.send_invoice_request`, the
  existing permitted call site (ADR-0030), at most once a day per claim.
- **Reply alerts.** Each tick, after matching, a new email from a vet who still
  owes a requested invoice is shown once. It has its own table, because
  `processed_emails` is marked by the task poller first.
- **The agent may read, not send.** `vet_conversation(claim_id)` returns that
  one conversation. The query is built in Python from the claim, so it is not a
  mailbox search.

## Alternatives considered

- **Chase automatically after N days.** Rejected: unattended vet emails went
  wrong twice (ADR-0030, amendment of 2026-12-21).
- **Let the agent search the mailbox.** Rejected: it would break the Gmail
  isolation boundary.

## Consequences

- The agent now reads text written by outsiders. It is labelled as quoted mail,
  and every change the agent proposes still needs Justin's tap.
- A request that doesn't state the amount counts as never asked.
- A vet replying from an address not on file is not seen.
- Cards read Gmail live, so they take a few seconds.
