# ADR 0030: Vet invoice-request emails are sent directly, not drafted — a narrow, named exception to "never send email"

- Status: accepted
- Date: 2026-08-11
- Note: ADR-0034 (2026-12-23) adds a second permitted call site, for Petcover claims.

## Context

CLAUDE.md's hard rules state, unconditionally until now: "Never send email.
Gmail drafts only — `drafts().create`/`update`, never `send()`. Justin
reviews and sends himself." `gmail-isolation-boundary`'s spec Purpose section
rests its entire rationale on this being true: "'Never send email' is
enforced today only by the absence of `send()` in `app/openclaw/`. That
guarantee is code-shaped, so it holds only while the code with the credential
is the only code that can reach it."

`invoice_matching.draft_invoice_request` asks the vet for a missing invoice
once a `pending_match` transaction ages past the match window. Justin has
reviewed enough of these drafts to trust the body template and the
`vet_contacts`/matched-email address lookup unconditionally — the manual
find-review-send step buys nothing and is pure friction, especially now that
`csv-upload-via-telegram` (2026-08-10) can trigger a claim scan Justin isn't
watching in real time. He asked, directly, in conversation on 2026-08-11, to
override the never-send rule for this one email type, and to be notified on
Telegram once it's sent instead of having to find a draft.

## Decision

`invoice_matching`'s invoice-request-to-vet path is the one and only
permitted call site for Gmail `send()` in this codebase. Every other Gmail
interaction — matching, Petcover reply ingestion, everything else — remains
draft-only or read-only exactly as before. The hard rule is not removed; it
is narrowed to name its one exception, in CLAUDE.md and in
`gmail-isolation-boundary`'s spec text (amended in place, not superseded —
the boundary's actual requirements, credential isolation and no agent tool
reach, are untouched).

See `openspec/changes/vet-invoice-auto-send-notify/` for the full
proposal/design/specs/tasks.

## Alternatives considered

- **Keep drafting, just notify when a draft is created.** Rejected: this was
  the original ask this session started from, before Justin overrode it
  directly — it doesn't remove the friction he identified (he still has to
  find and send the draft himself).
- **A `send: bool` parameter on the existing function, defaulting to
  `False`.** Rejected in design.md: a boolean invites a future caller to
  pass `send=True` somewhere else and silently widen the exception. Renaming
  the function (`send_invoice_request`) makes the call site itself the
  guard — there is no parameter to misuse.
- **Widen the exception to "any transactional email, case by case."**
  Rejected: not asked for, and CLAUDE.md's hard rules exist precisely to
  avoid re-litigating this decision per call site. Scope is exactly one email
  type.

## Consequences

- A bug in `_lookup_vet_email` (unchanged by this decision) now has a
  real-world side effect — a real email sent to a real address — instead of
  producing a silently-wrong draft Justin would have caught before sending.
  Accepted: that lookup logic is exactly what Justin's confidence is in, and
  is not being changed here.
- Claims already sitting at the legacy `invoice_request_drafted` flag when
  this ships are unaffected and keep going through the manual draft-and-send
  path (`reconcile_sent_invoice_requests`, the dashboard's "Invoice-request
  sent" button) — both already scope narrowly enough (`draft_id IS NOT NULL`)
  that they never match a claim created by the new path, so nothing needed
  to change there to keep them working.
- Any future request to auto-send a *different* email type needs its own
  explicit decision from Justin — this ADR's scope is not a precedent for
  "sending is fine now," it is a named, narrow exception.

## Amendment (2026-12-21): sent only after Justin taps Request

**Decision:** an invoice-request email still goes out directly (no Gmail
draft), but only after Justin taps **Request** for that claim. When matching
finds no invoice, `pipeline._maybe_send_invoice_request` sets
`flag = 'invoice_request_needs_ok'` and sends nothing. `notify_claim_states`
then sends one prompt per vet listing the claims, with a `✉️ Request #N`
button each and `✉️ Request all N`. `/request <id>[,<id>…]` (a button command,
in `BUTTON_COMMANDS`) calls `pipeline.request_invoices`, which sends and
replies per claim. The claim also appears in `/actions` as "Request invoice?".

**Reasoning:** Justin's words: "If there are new transactions without an
invoice it should let me confirm which ones should be requested." Two
automatic sends in one week went where they should not: on 2026-12-19 a
duplicate-import bug (ADR-0033) emailed Vets Love Pets about a dog-food
charge, and the five sends on 2026-12-21 happened in one burst. Neither can be
recalled. A tap costs seconds.

**Trade-off accepted:** a missing invoice is no longer chased unattended. A
prompt Justin ignores leaves the claim waiting. It stays visible in
`/actions`, but nothing nudges beyond that.

**Also dropped:** the `INVOICE_MATCH_WINDOW_DAYS` wait before a request. It
existed so an unattended send didn't chase an invoice already on its way. A
tapped request is Justin's own decision, so the prompt appears on the first
tick that finds no invoice.

**Supersedes:** the "sent automatically" half of this ADR. Sending rather than
drafting, and the single permitted `send()` call site, stand.

## Amendment (2026-12-22): one email per vet, not one per claim

**Decision:** a Request tap sends one email to each vet, listing every tapped
visit there. `pipeline.request_invoices` groups claims by the vet's email
address and calls `invoice_matching.send_invoice_request(claims)` once per
group. That function is still the single permitted `send()` call site. When two
or more vets are waiting, one extra card offers `✉️ Request all N` across them.
Only `request_invoices` can reach the send: `_maybe_send_invoice_request`, which
the tick calls, now only sets the "email required" flag.

**Reasoning:** Justin's words: "Let's just say there's 3 for one vet, 2 for
another. It should send off 2 emails." On 2026-12-21 one clinic received five
near-identical emails in one burst. Grouping is by address because the bank
spells one clinic several ways (ADR-0033).

**The tap stays.** The same message describes the sends as part of the flow
without mentioning a confirmation. The 2026-12-21 amendment above records the
opposite request ("let me confirm which ones should be requested"), made after
two unattended sends went wrong. The tap was kept and the conflict was put to
Justin rather than settled here.

**Wording:** one visit still uses Justin's own template, unchanged. Several
visits use `INVOICE_REQUEST_BODY_MANY`, the same letter with a list of dates and
amounts. Justin has not reviewed that wording. A pet is named only when every
visit in the email is known to be that pet; otherwise "Aari or Echo".

**Failure handling:** one vet's failed send flags only that vet's claims, and
`/actions` offers the button again. Taps are serialised by a lock, so a double
tap cannot send twice.

**Trade-off accepted:** a vet that answers only some of the listed visits leaves
the rest marked as requested, with nothing re-asking.
