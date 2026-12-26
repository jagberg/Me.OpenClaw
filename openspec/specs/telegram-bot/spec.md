# telegram-bot Specification

## Purpose
The phone-side interface: a single-user bot that pushes what needs Justin's attention and takes taps back. Commands, callbacks, notification dedup, and authorization. `telegram_bot.py` + `claim_card.py`.

ADR-0003 originally deferred any push channel to keep v1 narrow; this capability is that deferral being lifted. Related: ADR-0014 (durable message log + replay), ADR-0015 (dead-updater restart), ADR-0016 (the free-chat agent's tool surface — a separate capability, `conversational-agent`).
## Requirements
### Requirement: Single authorized user, identified by Telegram username
The system SHALL authorize inbound commands by comparing the sender's Telegram username against the configured `TELEGRAM_USERNAME`, and SHALL ignore any command from a different or missing username, logging the rejection.

The compare MUST be case-insensitive: Telegram usernames are case-insensitive but the API reports display casing (e.g. "Jagberg"), so an exact compare wrongly rejects the real user.

#### Scenario: Command from an unauthorized username
- **WHEN** an update arrives from a user whose username is not the configured one (or who has no username)
- **THEN** the command is not executed, no claim state changes, and the rejection is logged

#### Scenario: Display casing differs
- **WHEN** the API reports the authorized username with different capitalisation
- **THEN** it is still authorized

### Requirement: Self-service chat registration via /start
The system SHALL let the authorized user register the chat ID for outbound pushes by sending `/start`, persisting that chat ID. Outbound notifications SHALL be skipped and the gap logged visibly — never silently dropped — if no chat ID is registered.

#### Scenario: First-time registration
- **WHEN** the authorized user sends `/start` and no chat ID is registered
- **THEN** the chat ID from that update is persisted and a confirmation is sent back

#### Scenario: Notification attempted before registration
- **WHEN** a claim needs a notification but no chat ID is registered
- **THEN** no send is attempted and the gap is logged visibly, consistent with the project's failure-visibility rule

### Requirement: Outbound notification on claim state change, deduped
The system SHALL notify when a claim enters a state needing attention, and SHALL NOT re-notify a claim still sitting in the state it was last notified for.

**This dedup is a change-feed, not a state list** — it keys on `(telegram_notified_status, telegram_notified_flag)`, so a claim that *stays* outstanding is announced once and never again. That is how two drafted claims sat unsent for three days in silence. The state-based counterpart is `claim_status.pending_actions()` plus the daily `nudge_stale_actions` job; neither replaces the other.

#### Scenario: Claim newly stuck at matched, missing condition
- **WHEN** a claim advances to `matched` and lacks condition text
- **THEN** a message identifying the claim and the missing field is sent once, and the last-notified state is recorded

#### Scenario: Pipeline tick with no state change
- **WHEN** a tick finds a claim still at `matched` with the same missing field as last notified
- **THEN** no duplicate notification is sent

#### Scenario: An outstanding action goes stale
- **WHEN** an actionable claim has been waiting longer than the configured nudge threshold
- **THEN** the daily nudge job sends one summary covering everything stale, rather than re-notifying per claim

### Requirement: Every notification carries the claim id
Every outbound message mentioning a claim SHALL include its id as `#N`.

Justin acts by id (`/mark 6 …`, `/pet 1 …`), so a message without one is unusable. A regression test enforces it. The chat agent was originally told the opposite and produced answers he could act on none of.

#### Scenario: Any claim notification
- **WHEN** a message refers to a claim
- **THEN** the claim's `#id` appears in it

### Requirement: Batched claims notify once, self-contained
Claims sharing one Gmail draft (a batch submission) SHALL be summarized in a single message, not one per claim. Because a specific Gmail draft cannot be deep-linked on mobile, the message SHALL carry the claim details (pet, per-item date/service/amount, total) so it can be reviewed without opening the draft, plus a best-effort Drafts subject-search link.

#### Scenario: Three claims in one draft
- **WHEN** three drafted claims share one `draft_id`
- **THEN** a single message lists all three with amounts and a combined total, sent once

### Requirement: Notification on Petcover lifecycle status changes
The system SHALL notify on claims entering Petcover lifecycle states, with urgent tone for those requiring action (`info_requested`, `suspended`) and informational tone otherwise, using the same once-per-state dedup.

Notified states have grown since this capability shipped and now include `approved` and `below_excess`. `approved` matters specifically because it is the **only** letter carrying Petcover's dollar breakdown — the later `settled` mail carries none (see `settlement-validation`). A settlement mismatch is surfaced with a warning marker rather than reported as a clean settlement.

#### Scenario: Info request pushed urgently
- **WHEN** a claim's status becomes `info_requested`
- **THEN** a message stating a reply is needed is sent once

#### Scenario: Approval carries the figures
- **WHEN** a claim is approved and the event carries claimed/paid amounts
- **THEN** the message carries the payment lines (see "A payment is shown with the reasons it differs from what we expected"), and flags any mismatch against our own expectation

#### Scenario: One email, separate payments
- **WHEN** two claims sent in one draft are approved under their own serials
- **THEN** each gets its own message with its own figures

#### Scenario: Under the excess
- **WHEN** a claim comes back below the fixed excess
- **THEN** the message says it is not yet payable and the invoice is kept on file — it is not reported as a settlement or a decline

### Requirement: Inbound command dispatch reuses existing update paths
Commands SHALL be a thin adapter over the existing claim-update logic rather than duplicating it, so dashboard and Telegram cannot drift. The pure command logic SHALL be independent of the Telegram library so it is testable without constructing an Update.

#### Scenario: Telegram-supplied condition text matches dashboard behaviour
- **WHEN** Justin sends `/mark <claim_id> <condition text>`
- **THEN** the same update is applied as the dashboard's condition route, and the claim proceeds through the normal fill/draft flow if now complete

### Requirement: Mark a drafted claim reviewed
The system SHALL let Justin mark a `drafted` claim reviewed, recording a `reviewed_at` timestamp only. It SHALL NOT send the Gmail draft; status and draft remain unchanged.

#### Scenario: Marking a drafted claim reviewed
- **WHEN** `/mark <claim_id> reviewed` is sent for a claim at `drafted`
- **THEN** `reviewed_at` is set, Telegram confirms, and there is no status change and no Gmail send call

#### Scenario: Reviewed command on a claim not yet drafted
- **WHEN** the same command is sent for a claim not at `drafted`
- **THEN** it is rejected with a message explaining the claim isn't ready for review

### Requirement: Mark sent and confirm resolved
The system SHALL provide mark-sent (advances drafted→sent, batch-aware across claims sharing a draft, which starts Petcover reply tracking) and confirm-resolved (records a `confirmed_resolved` event clearing needs-action), reusing the dashboard's logic.

#### Scenario: Sent advances the whole submission
- **WHEN** mark-sent is used for one claim of a multi-claim batch draft
- **THEN** every claim sharing that draft advances to `sent`

#### Scenario: Resolved clears needs-action
- **WHEN** confirm-resolved is used after answering an info request
- **THEN** a `confirmed_resolved` event is recorded for the claim

### Requirement: Supply a vet's contact email
The system SHALL let the authorized user set or update a vet merchant's contact email, writing to the `vet_contacts` override table that invoice-request drafting reads first. This closes the otherwise un-actionable "no vet email on file" flag.

#### Scenario: First-time vet email
- **WHEN** an email is set for a merchant with no `vet_contacts` row
- **THEN** the row is created and subsequent invoice-request drafts for that merchant address it

#### Scenario: Updating an existing vet email
- **WHEN** an email is set for a merchant that already has a row
- **THEN** it is replaced, not duplicated

### Requirement: Interactive condition entry
When a claim is blocked needing a condition, the notification SHALL show the invoice line items and offer the conditions claimed for that pet in the last 12 months as one-tap buttons, a "New condition" button prompting free-text, and — when the invoice has more than one line item — a per-item split option. The message SHALL NOT tell Justin to use the dashboard.

`callback_data` carries an index into the re-queried condition list rather than the text itself, because condition text can exceed Telegram's 64-byte callback limit.

#### Scenario: Repeat condition in one tap
- **WHEN** Justin taps a past condition on a blocked claim
- **THEN** that condition is applied and the claim proceeds through the fill/draft flow

#### Scenario: New condition typed
- **WHEN** Justin taps "New condition" and then types a message
- **THEN** the text is shown back word for word with a Save button, and becomes the claim's condition only when he taps Save

#### Scenario: The next message was meant for the chat
- **WHEN** Justin taps "New condition", then types something that is not a condition and does not tap Save
- **THEN** no condition is stored and no draft is made, and sending the message again reaches the chat agent

#### Scenario: A drafted claim has the wrong condition
- **WHEN** Justin gives a different condition for a claim that is already drafted
- **THEN** its Gmail draft is deleted and a new one is made for every claim it held; if the old draft cannot be deleted, nothing changes and the reply says so

### Requirement: "Not sure" is an accepted answer to the pet question
When a matched claim has no pet, the question SHALL offer a "Not sure, leave it" button beside the pets. Choosing it SHALL leave the claim unassigned and undrafted, SHALL stop the notification and the daily nudge from asking again, and SHALL keep the claim in `/actions` where a pet can still be assigned. The daily nudge SHALL include it again within 60 days of the one-year claim limit.

#### Scenario: Justin is not sure which pet
- **WHEN** Justin taps "Not sure, leave it" on a matched claim
- **THEN** no pet is recorded, no Petcover draft is made, later ticks do not ask again, and the claim is still listed in `/actions`

### Requirement: Per-item condition split
For an invoice covering more than one condition, the system SHALL let Justin assign a condition per line item (tap a past one, type a new one, or mark it not-claimable), then group items by condition into one claim-form row each with amounts summed per condition. If the line items carry no extracted amounts, the system SHALL refuse rather than fill $0 rows.

#### Scenario: Two conditions on one invoice
- **WHEN** some items are assigned to one condition and others to a second
- **THEN** the claim form gets one row per condition, each charged the sum of its items' amounts

#### Scenario: Items have no amounts
- **WHEN** line items were extracted without per-item amounts
- **THEN** the split is refused with an explanation, and no $0 rows are filled

### Requirement: Assign a pet by tap
An unattributed claim SHALL offer a one-tap button per known pet, alongside (not replacing) the dashboard picker and invoice-based auto-assignment.

One invoice can cover more than one pet, which the tap surface cannot express — a share per pet is needed. The card SHALL say that a shared invoice can be described in a reply, and such a reply SHALL lead to a split proposal rather than being treated as an unknown message.

#### Scenario: Tap to assign
- **WHEN** Justin taps a pet on an unassigned claim
- **THEN** the claim's pet is set, identically to the dashboard picker

#### Scenario: One invoice covers two pets
- **WHEN** neither single-pet button is correct because the invoice is shared
- **THEN** replying to the card with the pets and one share leads to a split proposal with a Confirm button, and nothing is assigned until it is tapped

### Requirement: Reject a wrong invoice match
A matched claim whose bank charge greatly exceeds the matched invoice SHALL be flagged with a plain-language summary and a "Wrong invoice" button. Tapping it SHALL record the rejected invoice email so the matcher never re-selects it, and reset the claim to `pending_match`.

#### Scenario: Unmatch a bad match
- **WHEN** Justin taps "Wrong invoice"
- **THEN** the claim returns to `pending_match`, the rejected email is remembered, and the next match attempt skips it

### Requirement: Claim history and outstanding actions on demand
The system SHALL provide a paged view of the past year's claims and a view of everything currently waiting on Justin, both rendered as card images, with one tap-to-resolve card per outstanding actionable item.

Added after the original change. The actions view derives from the shared `claim_status.pending_actions()` so it cannot disagree with the chat agent's answer, separates blocked items (no tap can clear them), and states what it held back rather than truncating silently.

#### Scenario: Actions requested
- **WHEN** the actions view is requested
- **THEN** a summary card is sent plus one tap-to-resolve card per actionable item, with blocked items reported separately

#### Scenario: More actions than the card cap
- **WHEN** actionable items exceed the display cap
- **THEN** the count held back is stated explicitly

### Requirement: Every incoming message is acknowledged immediately
The system SHALL react to every message from the authorized user before the real handler runs, so a slow handler does not feel dead. An acknowledgement failure MUST NOT break the handler.

#### Scenario: A slow handler
- **WHEN** a message triggers a long-running handler (an LLM turn)
- **THEN** the message is acknowledged first, and the eventual reply follows

### Requirement: Tapped-message results are appended without crashing on documents
Appending a result to a tapped message SHALL edit the caption when the message carries a document and the text otherwise.

Messages carrying a PDF have no `text`, so editing text crashes on exactly the review alerts that most need feedback.

#### Scenario: Tap on a PDF review alert
- **WHEN** a button is tapped on a message that carries a document
- **THEN** the result is appended to the caption, not the text

### Requirement: No autonomous send
The system SHALL send a Petcover claim email only when Justin taps Send on that email's card. No tick, chat turn or agent tool SHALL send one. The card SHALL show the recipient, subject, attachments, what the filled claim form says and each invoice, and its button SHALL name the exact draft shown (ADR-0034).

The OAuth token can send (`gmail.compose`), so this is enforced by code and a golden test. See `email-ingestion`.

#### Scenario: A claim is drafted
- **WHEN** a claim email is drafted
- **THEN** Justin gets one card for that email, and nothing is sent

#### Scenario: Asked to send in chat
- **WHEN** Justin types a request to send the emails
- **THEN** the agent sends nothing and points him to `/actions`

### Requirement: The command menu lists only what works from the menu
Telegram's menu sends a command with no arguments, so it SHALL list only commands that are useful bare or that Justin has to type, ordered by group: claims (`/actions`, `/history`, `/fix`), vets (`/chase`, `/vetemail`), bank (`/upload_tx`). Every other command SHALL stay registered, because card buttons use them.

#### Scenario: Follow-up tapped in the menu
- **WHEN** Justin sends `/chase` with no claim id
- **THEN** he gets one button per claim still missing its invoice, and nothing is sent to a vet

### Requirement: Correcting a claim that is not sent yet
`/fix` SHALL list the claims that have not gone to Petcover, and `/fix <claim id>` SHALL offer to reject the invoice, change the pet or change the condition, whatever the claim's flag says. When the claim's Petcover email is already drafted, that draft SHALL be deleted before anything changes, and every claim it held SHALL be drafted again.

#### Scenario: The invoice belongs to another visit
- **WHEN** Justin taps Wrong invoice
- **THEN** the claim loses that invoice, that email is not matched to it again, and the search restarts

#### Scenario: The old draft cannot be deleted
- **WHEN** Gmail refuses to delete the draft
- **THEN** the claim is left as it was and he is told

#### Scenario: The claim is already with Petcover
- **WHEN** Justin opens `/fix` for a claim that has been sent
- **THEN** the card says so and has no buttons

### Requirement: An open merge question stays answerable
`/actions` SHALL show an open merge proposal once, with its Merge and Not the same invoice buttons, not once per charge.

#### Scenario: The original merge message is gone
- **WHEN** a merge proposal is open and Justin runs `/actions`
- **THEN** one card asks the question with both buttons

### Requirement: Following up a missing invoice
The system SHALL let Justin follow up a vet from Telegram. What the vet was asked SHALL be read from sent mail, never from the claim row. A follow-up SHALL be sent only on Justin's tap, after the card shows the exact email. A vet email that arrives while a requested invoice is still missing SHALL be shown to him once (ADR-0035).

#### Scenario: The request was never sent
- **WHEN** Justin marks a request sent, or opens the follow-up card, and Gmail has it only as a draft
- **THEN** he is told the vet was not asked

#### Scenario: The vet replies without the invoice
- **WHEN** a vet replies and no invoice in the reply matches
- **THEN** Justin gets one message with what they said and the claims still waiting

### Requirement: An edited message is handled, not dropped
Telegram delivers an edit as an `edited_message` update, where `update.message` is `None`. The text handler SHALL read the effective message so an edit is processed as the message it is, and the message log SHALL record it with a truthful kind and summary rather than an empty `other` row.

Rationale: on 2026-07-27 Justin edited his message to add the pet's share. The handler raised `'NoneType' object has no attribute 'text'`, the update was logged as kind `other` with an empty summary, and the correction he had just made was invisible in the log as well as unprocessed.

#### Scenario: Authorized user edits a text message
- **WHEN** an `edited_message` arrives from the authorized user
- **THEN** it is handled on the same path as a new text message and the log row names it as an edit with its text

#### Scenario: Edit acknowledged
- **WHEN** an edited message is received
- **THEN** the 👍 acknowledgement path runs without raising, as it does for a new message

### Requirement: A reply to a card identifies that card's claim
The claim id SHALL be recoverable from a replied-to bot message — from its text (`Claim #N`) or its buttons' callback data — and passed to whichever handler owns the reply, so a plain-language reply to a card acts on that card's claim.

#### Scenario: Reply to an ASSIGN PET card
- **WHEN** the user replies with free text to the ASSIGN PET card for claim #N
- **THEN** the chat turn is given claim #N as its target

#### Scenario: Reply to a PDF alert
- **WHEN** the replied-to message is a document whose caption names claim #N
- **THEN** the claim id is taken from the caption, matching the existing caption-vs-text handling

### Requirement: Rendered cards and notifications use the shared status vocabulary
The claim-history renderer, the actions-summary renderer and the lifecycle notification text SHALL take their status wording from the shared display vocabulary (`claim-status-vocabulary`) rather than a copy maintained alongside the dashboard's. Card colour choices MAY remain renderer-local, but SHALL be keyed by status rather than by label text so a rewording cannot drop a colour.

An `info_requested` notification SHALL say who was asked when the event records it, and SHALL NOT assert either party when it does not.

#### Scenario: History card shows a blocked claim
- **WHEN** the history card renders a `matched` claim blocked on an undefined insurer process
- **THEN** the row reads as blocked, matching the dashboard word for word

#### Scenario: No second label map
- **WHEN** the card renderer needs a status's wording
- **THEN** it reads the shared vocabulary, and no "mirrors the dashboard" duplicate map remains in the renderer

#### Scenario: A new state costs one edit
- **WHEN** a new claim state is introduced
- **THEN** its wording is added to the shared vocabulary alone, and the cards and notifications pick it up with no renderer change

#### Scenario: The vet was the one asked
- **WHEN** an `info_requested` event records that Petcover asked the vet
- **THEN** the message says the vet was asked rather than implying Justin must supply the document

### Requirement: An action card states the claim amount and the expected payment, each from a named source

Every per-claim action card SHALL carry, in addition to the bank charge it already shows, two further
figures with a stated source:

- **Claim amount** — the claim's recorded claimable subtotal, obtained from the single accessor in
  `claimable-subtotal-provenance` (`invoice_data.claimable_amount`). This is what was actually
  submitted on the Petcover form (ADR-0007), and it is NOT the bank charge and NOT the invoice total.
- **Expected payment** — the visit-ledger row's `expected.value`, which
  `claim_status._apply_excess_and_cap` already computes and which `pending_actions()` already walks
  (it iterates `visit_ledger()`). No second calculation is introduced, so the card cannot disagree
  with the dashboard.

When either source is unavailable the card SHALL print `Not recorded` for that figure. It SHALL NOT
print `$0.00`, SHALL NOT omit the line silently, and SHALL NOT substitute the bank charge or the
invoice total. A recorded `claimable_amount` of `0.00` is a real value and prints as `$0.00` (live:
claim #20) — the distinction between a recorded zero and an absent key must survive to the card.

`expected` already carries `{available, value, note}` with notes such as `no invoice yet` and `no
policy excess/cap on file`; where a note exists the card SHALL show it beside `Not recorded` rather
than leaving the reason off the card. Echo has no `annual_excess`, `annual_cap` or
`policy_anniversary` on record as of 2026-08-04, so every Echo card takes this path.

Live case this exists for: claim #2 has no `claimable_amount` key, so its card must read
`Claim amount: Not recorded`, never the $580.74 invoice total that produced the wrong $430.74
expectation in the dismissed flag.

The summary card (`claim_card.render_actions_summary`) is a per-kind aggregate and carries no
per-claim figures; this requirement governs `commands._action_card_text` and any other per-claim card
builder.

#### Scenario: Both figures available
- **WHEN** an action card is built for a claim with `claimable_amount` $446.50 and a ledger `expected.value` of $296.50
- **THEN** the card shows the charge, `Claim amount: $446.50` and `Expected payment: $296.50`, all three distinct and labelled

#### Scenario: Claimable subtotal not recorded
- **WHEN** an action card is built for claim #2, whose `invoice_data` holds `amount` 580.74 and no `claimable_amount` key
- **THEN** the card shows `Claim amount: Not recorded` and the text `580.74` does not appear as the claim amount

#### Scenario: Expected payment unavailable
- **WHEN** the ledger row's `expected` has `available: false` with note `no policy excess/cap on file` (live: every Echo claim)
- **THEN** the card shows `Expected payment: Not recorded (no policy excess/cap on file)` and no numeric figure

#### Scenario: A recorded zero claimable subtotal
- **WHEN** an action card is built for claim #20, whose `claimable_amount` is 0.0
- **THEN** the card shows `Claim amount: $0.00`, distinct from `Not recorded`

### Requirement: A payment is shown with the reasons it differs from what we expected

Every Telegram message about a Petcover payment (the approved and settled messages, and the review
card with **Acceptable** / **More Info**) SHALL state the vet, the treatment date, the vet bill, the
claim amount, the expected payment and the amount paid, from `claim_status.payment_lines`. On these
cards this replaces the generic claim-amount and expected-payment lines.

- The treatment date comes from the invoice; when the invoice states none, the bank charge date is shown and labelled as such.
- The expected payment is the ledger's own estimate (`_apply_excess_and_cap`), never the paid amount that later replaces it on the dashboard.
- When paid and expected differ by 5 cents or more, each input that differs (amount assessed, excess, amount not covered, percentage excess, rate, yearly cap) SHALL be listed with its dollar effect. Any remainder SHALL be stated as not explained by Petcover's letter, never given a guessed reason.
- When the claim amount was never recorded, the expected payment is "not known" and the letter's own deductions are listed instead. The vet bill SHALL NOT stand in for the claim amount.

#### Scenario: The excess came off a different claim
- **WHEN** Petcover pays $14.16 on a $171.79 claim after taking the $150.00 excess, and the ledger expected an earlier claim to absorb it
- **THEN** the card shows expected $111.66, paid $14.16, and "$150.00 excess taken here; we expected it to come off an earlier claim: −$97.50"

#### Scenario: The letter's amount is another claim's
- **WHEN** the amount Petcover assessed is not this claim's, and equals another claim's
- **THEN** the card names that claim, so the letter's place can be questioned before tapping Acceptable

### Requirement: Every action card names who is waiting on what

Each action kind's card text SHALL state the waiting party explicitly and correctly. The current
wording map (`claim_status._ACTION_META`) pairs a label with a blocks-phrase, and one pairing is
misleading in live use: `"confirm_resolved": ("Confirm resolved", "Petcover is waiting on you")` is
applied to `dismiss_mismatch`-adjacent review work where Petcover is not blocked on Justin at all.
A card asking Justin to check numbers SHALL NOT read as though Petcover is blocked on him.

Every kind SHALL declare its waiting party as one of: **Petcover waiting on you**, **you waiting on
Petcover**, **you waiting on the vet**, or **nobody waiting — for your review**. The declaration
SHALL be data on the kind, not a phrase assembled at the card site, so the Telegram card, the
dashboard and the chat agent cannot disagree — the same single-map reasoning as `status_labels.py`
(ADR-0021). A kind added without a waiting party SHALL fail a test rather than default to one:
naming the wrong waiting party is how a chase never happens, which
`app/openclaw/CLAUDE.md` already records for `info_requested`'s `owed_by`.

Specifically, `dismiss_mismatch` SHALL declare **nobody waiting — for your review** where the
difference is arithmetic, and **you waiting on Petcover** where it is an assessment difference (see
`settlement-validation`). Justin's report on this card was that it "said Petcover is waiting on me
but that doesn't seem to be the case if I have to just check the payment discrepancy".

#### Scenario: A settlement review card
- **WHEN** an action card is built for a claim carrying an arithmetic settlement difference
- **THEN** the card states that nobody is blocked and this is for Justin's review, and the phrase `Petcover is waiting on you` does not appear

#### Scenario: An assessment difference card
- **WHEN** an action card is built for a claim carrying an assessment difference
- **THEN** the card states that Justin is waiting on Petcover, names the submitted and assessed amounts, and asks him to check with Petcover

#### Scenario: A genuine Petcover-blocked card
- **WHEN** an action card is built for a claim where Petcover has requested information owed by Justin
- **THEN** the card states that Petcover is waiting on Justin

#### Scenario: A new action kind with no waiting party
- **WHEN** an action kind is added to `ACTION_PRIORITY` without declaring a waiting party
- **THEN** a test fails naming the kind, and no card is rendered with a defaulted waiting party

### Requirement: A weekly Monday nudge lists unanswered vet-directed information requests
The daily stale-action nudge is a summary keyed on charge age; an information request needs its own beat, because a vet practice is chased on a weekday and the claim's real clock is the treatment-anchored one-year deadline, not the charge date. The system SHALL send one message every Monday morning listing every claim whose outstanding information request is owed by the vet and unresolved.

Each line SHALL carry the claim id, the pet, the clinic's name and email, the document requested, how long the request has been outstanding, and the days remaining to the deadline. When nothing is outstanding the system SHALL send nothing — a weekly "nothing to do" trains the channel to be ignored. This nudge SHALL NOT replace the daily stale-action nudge.

#### Scenario: Two clinics owe documents on Monday morning
- **WHEN** the weekly job runs and two claims have unresolved vet-owed information requests
- **THEN** one message lists both, each with its clinic name and email, requested document, age, and days remaining

#### Scenario: Nothing outstanding
- **WHEN** the weekly job runs and no vet-owed information request is unresolved
- **THEN** no message is sent

#### Scenario: A request past the deadline
- **WHEN** an unresolved vet-owed request's claim is past the one-year treatment deadline
- **THEN** it does not appear in the weekly message

#### Scenario: The day is configurable and a missed firing is not skipped
- **WHEN** the machine is asleep at the scheduled time
- **THEN** the missed run is coalesced and still fires rather than being dropped for the week

#### Scenario: The document is unknown
- **WHEN** an unresolved vet-owed request has no recorded document
- **THEN** the line still names the claim, pet, clinic and dates, and says the document is unstated rather than omitting the claim

### Requirement: Notification when the invoice-request email is sent
When `invoice-matching`'s send-invoice-request path sends an email to the vet, the reply to Justin's Request tap SHALL state the address and the claims covered, one line per email, and SHALL count as that state's notification so the next tick does not repeat it. The message SHALL NOT carry a warning marker and SHALL NOT attach an action button — there is nothing for Justin to do, this is informational.

This is a deliberate narrowing of the existing "flagged `pending_match` claims notify" behavior: a claim whose invoice-request is merely *drafted* (the legacy manual-send path) remains excluded as noise, since nothing is actionable until Justin sends it himself; a claim whose invoice-request has actually been *sent* is a distinct, notify-worthy event.

#### Scenario: Requests sent after a CSV upload
- **WHEN** Justin taps Request for claims a CSV upload created
- **THEN** the reply states which vet was emailed and for which claims, and the next tick does not say it again

#### Scenario: A legacy drafted request stays silent
- **WHEN** a `pending_match` claim is flagged `invoice_request_drafted` (created before this requirement existed)
- **THEN** no notification is pushed for that flag — Justin still has to find and send the draft himself, as before

