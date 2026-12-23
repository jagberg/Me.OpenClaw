# Architecture Decision Records

## Convention: amend in place, or supersede with a new ADR?

Written down 2026-07-25. It had been practised consistently for weeks but recorded nowhere, so the next person had to infer it — and `template.md` offers only `superseded by ADR-NNNN`, which suggests supersession is the sole mechanism. It isn't.

**Amend in place** — append an `## Amendment (YYYY-MM-DD) — <what>` section — when the **decision still stands** but a premise behind it was wrong or incomplete. The original text stays exactly as written; the amendment says what was wrong, how it was found, and what changed as a result. Precedents: 0011 (the Sr format was more varied than the Context claimed), 0013 (design corrected before build), 0016 (a daily token cap it said didn't exist), 0009 (asserted "no context cap" three times).

**Supersede with a new ADR** — and set the old one's status to `superseded by NNNN` — when the **decision itself changes**. Precedent: 0001 (Gemini-only) → 0009 (provider-agnostic).

The two can combine: 0009 keeps its decision, so it is amended, and its *mitigation* for quota exhaustion is superseded by 0017 — the amendment says so and points there.

Why not always supersede: most corrections are factual, not directional. A new ADR per corrected fact would bury the handful of real reversals in noise, and the original reasoning is the part worth preserving. Never edit the original decision text to match reality — that destroys the trail, which is the whole point.

| ADR | Title | Status | Date |
|-----|-------|--------|------|
| [0001](0001-gemini-only-llm-backend-for-v1.md) | Use Gemini 2.5 Flash (AI Studio free tier) as sole LLM backend for v1 | superseded by 0009 | 2026-07-08 |
| [0002](0002-python-fastapi-apscheduler-sqlite-stack.md) | Python/FastAPI/APScheduler/SQLite core stack, single Docker Compose service | accepted | 2026-07-08 |
| [0003](0003-dashboard-only-reminders-no-push.md) | Reminder delivery via local web dashboard only (no push notifications) for v1 | accepted | 2026-07-08 |
| [0004](0004-gmail-polling-over-push-watch.md) | Gmail ingestion via polling, not push/watch | accepted | 2026-07-08 |
| [0005](0005-windows-strict-x509-ssl-workaround.md) | Windows strict-X.509 SSL workaround for outbound HTTPS | accepted | 2026-07-08 |
| [0006](0006-claims-service-logical-boundary-single-process.md) | Claims service as a logical boundary inside the single app, not a separate deployable | accepted | 2026-07-18 |
| [0007](0007-bank-charge-ceiling-invoice-matching.md) | Bank charge as claim ceiling; claim the claimable subtotal, not the charge | accepted | 2026-07-18 |
| [0008](0008-append-only-claim-status-event-log.md) | Append-only event log for claim status, with explicit confirm-to-resolve | accepted | 2026-07-18 |
| [0009](0009-provider-agnostic-llm-backend.md) | Provider-agnostic LLM backend (Groq default), superseding 0001 | accepted | 2026-07-19 |
| [0010](0010-vision-ocr-fallback-scanned-invoices.md) | Vision-OCR fallback for scanned invoice PDFs, hard-capped attempts | accepted | 2026-07-23 |
| [0011](0011-condition-thread-correlation.md) | Petcover correlation is per Condition Thread, not per Submission | accepted (design) | 2026-07-23 |
| [0012](0012-continuation-defaults-true.md) | The claim form's continuation box defaults to ticked | accepted | 2026-07-23 |
| [0013](0013-excess-accrual-gates-submission.md) | Hold a condition's claim until its accrued claimable exceeds the annual excess | accepted (design; implementation pending) | 2026-07-24 |
| [0014](0014-durable-telegram-message-log.md) | One durable table records every Telegram message, and doubles as the replay queue | accepted | 2026-07-25 |
| [0015](0015-restart-on-dead-updater-and-alerting-levels.md) | A dead Telegram updater restarts the process; ERROR means Justin must act | accepted | 2026-07-25 |
| [0016](0016-telegram-agent-tool-surface.md) | How far the chat agent's tools reach (named mail sweeps, no repo access), and why not MCP — **the "not MCP" half is reversed by 0023/0025**; the sweeps and the no-repo-access rule stand | accepted (partly superseded) | 2026-07-25 |
| [0017](0017-per-model-daily-budget-fallback.md) | Fall through to another model's own daily budget, and disclose the downgrade — amends 0009 | accepted | 2026-07-25 |
| [0018](0018-host-side-db-access-is-read-only.md) | Host-side access to the live SQLite DB is read-only, always | accepted | 2026-07-25 |
| [0019](0019-one-invoice-several-pets.md) | One charge covering several pets → a claim per pet; the matcher apportions two invoices itself, a receipt's payment line beats the service-date window — builds on 0007 | accepted | 2026-07-27 |
| [0020](0020-re-reading-petcover-mail-may-not-write-status.md) | Re-reading already-ingested Petcover mail appends events only, never status; who owes a document comes from To:/Cc:; a vet reply is unobservable so outcome is inferred — narrow exception to 0016's no-force-reprocess, amends 0011 | accepted | 2026-07-27 |
| [0021](0021-status-is-state-label-is-who-holds-it.md) | A claim's stored status is pipeline state; its label is who holds it — one vocabulary, `matched` derived from the action determination | accepted | 2026-07-28 |
| [0022](0022-claim-status-is-a-declared-state-machine.md) | A claim's status is a declared state machine with one writer, and the event log is its source — completes 0008; three event kinds, `apply_event` the only writer, projection cached in the column | accepted (Phase 1 shipped; Phase 2 designed, not built) | 2026-07-31 |
| [0023](0023-the-agent-tool-allowlist-serves-security-and-feasibility.md) | The agent's tool allowlist serves security and feasibility at once — 32 tools to 1 cuts a turn 22,810 -> 5,355, keeping Groq viable; both properties asserted at deploy | accepted | 2026-08-01 |
| [0024](0024-openclaw-gateway-is-the-shell-python-keeps-the-domain.md) | The OpenClaw gateway is the shell, Python keeps the domain — four components, an atomic cutover, and what the fit audit kept versus replaced | accepted | 2026-08-01 |
| [0025](0025-the-proposal-gate-is-split-by-origin.md) | The proposal gate is split by origin and its text is composed by code — card taps commit behind /internal, chat proposals in the MCP surface, neither from the model's own account. **Amended 2026-08-02: the MCP half has no mechanism** — the gateway's MCP client declares no `elicitation` capability, so the server cannot gate its own commit; the split collapses to one commit path. **Gate location superseded by 0027** (Justin, 2026-08-02); everything else here stands | accepted (gate location superseded by 0027) | 2026-08-01 |
| [0026](0026-llm-backend-routes-by-purpose.md) | Provider and model are chosen per call purpose, not per process — amends 0009's "one provider at a time"; chat starved extraction's budget, and vision must leave a quota whose terms say humans may read it | **proposed** — vision provider still open | 2026-08-02 |
| [0027](0027-the-proposal-gate-has-one-commit-path.md) | The proposal gate has one commit path, reached from two entry points — supersedes 0025's gate *location* only; the MCP surface cannot gate its own commit because the gateway's MCP client declares no `elicitation` capability | accepted | 2026-08-02 |
| [0028](0028-groqs-403-was-a-user-agent-ban.md) | Groq's 403 was a Cloudflare User-Agent ban on the *probe*, not a network block — both runtimes reach it with their own clients; supersedes the finding of fact in 0009's 2026-08-04 amendment, not its decision. Probe with the client the code uses. No config changed; the cross-provider fallback 0017/0026 want is now buildable | accepted | 2026-08-08 |
| [0029](0029-gateway-plugin-hooks-dont-fire-commands-do.md) | A plugin's `before_dispatch`/`message_received` hooks never invoke their handler in gateway 2026.7.1 (the dispatcher drops the `ctx` argument the wrapper needs) — commands are the only proven dispatch path. Casts doubt on `claims-pending-flow`'s condition-entry flow too, unverified since the cutover by the same mechanism | accepted | 2026-08-10 **Amended 2026-12-22: the cause was `api.registerHook`; `api.on` works.** |
| [0030](0030-vet-invoice-request-emails-are-sent-not-drafted.md) | Vet invoice-request emails are sent directly, not drafted — one named, narrow exception to CLAUDE.md's "never send email" hard rule, scoped to this call site only. Amended 2026-12-21 (only after a Request tap) and 2026-12-22 (one email per vet) | accepted | 2026-08-11 |
| [0031](0031-settlement-clarification-is-one-card-and-awaiting-petcover-means-only-that.md) | Settlement clarification is one card reused twice, "Acceptable" is a terminal dismiss, and `awaiting_petcover_clarification` names only the period actually waiting on Petcover | accepted | 2026-08-12 |
| [0032](0032-vet-reply-auto-resolve-interprets-not-trusts.md) | A vet clinic's reply is interpreted into one of four outcomes, not treated as blanket confirmation | accepted | 2026-08-13 |
| [0033](0033-csv-import-dedupes-by-count-per-date-and-amount.md) | CSV import dedupes by occurrence count per (date, amount), not merchant text — NetBank's two export formats word the same charge differently; a merchant-keyed check re-imported 389 rows and auto-sent one real email. Known gap: which same-key row is kept depends on file order | accepted | 2026-12-19 |
| [0034](0034-petcover-claim-emails-are-sent-from-a-telegram-card.md) | Petcover claim emails are sent from a Telegram card, on Justin's tap: the second and last permitted `send()` call site. Only the exact draft the card showed goes out | accepted | 2026-12-23 |
| [0035](0035-vet-follow-up-reads-gmail-not-the-claim-row.md) | Following up a vet goes by what Gmail really sent, not the claim row; the agent may read one claim's vet conversation | accepted | 2026-12-23 |
