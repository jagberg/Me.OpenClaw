## Context

`mcp_server.py`'s `_impls()` reuses `agent._build_impls(queue, user_text)`
verbatim — the same dict of closures the pre-cutover Telegram bot used. Every
`propose_*` function in that dict (mark_sent, set_condition, assign_pet,
mark_resolved, split_between_pets, and the two task functions) calls the same
`_propose()`/`proposals.append(action_dict)` pattern; the "queue" is a plain
list passed in by the caller. `mcp_server._queue_and_ask()` already drains that
queue generically — for each item it calls `proposals.record(action, label=...,
claim_id=..., task_id=..., arg=..., origin="chat")` and sends a Confirm card.
`task_id` is already a named parameter there, and `proposals.execute()` (the
commit-time action switch) already has `create_task`/`close_task` branches
(`proposals.py:162,168`) wired to `tasks.create_task`/`tasks.close_task`.

None of that was built for this change — it was built for the propose_* tools
that already ship. **The two task tools are not missing plumbing, they are
missing two dict entries in `TOOLS` and two lines in `agent._build_impls`'s
return dict** (already present — `_build_impls` already includes
`propose_create_task`/`propose_close_task` at agent.py:601-602; `mcp_server.py`
just never listed their names in `TOOL_NAMES`). Verified by reading
`_queue_and_ask` and `proposals.execute` directly, not assumed from the module
map.

The three sweeps are simpler still: they act directly (no proposal, no queue),
calling `pipeline.reconcile_sent_invoice_requests()`, a loop over
`pipeline._pending_claims()` + `invoice_matching.match_claim()`, and
`pipeline.poll_petcover_status()` respectively — the identical calls the
unattended 15-minute tick already makes. ADR-0016 already did the safety
analysis (idempotent, Gmail read+draft only, safe under at-least-once replay).

## Goals / Non-Goals

**Goals:**
- Restore the three sweeps to the live tool surface with zero new logic.
- Make an explicit, recorded decision on the two task tools — add them (equally
  mechanical) or declare task management via chat out of scope on purpose.
- Add a mechanical guard so the inventory can't silently drift from what's
  intended again — this exact gap existed with no test able to catch it.
- Re-verify the token budget holds with the larger inventory.

**Non-Goals:**
- No change to any tool's underlying behavior, the proposal-gate mechanism, or
  ADR-0016/0025/0027's guarantees. This change only makes existing, already-safe
  capability reachable.
- Not re-opening whether the agent should get NEW investigative capability
  beyond what was already planned (sibling-claim visibility, reconciliation
  tooling) — that's the separate, not-yet-created proposal Justin asked for
  first, deliberately sequenced after this one.
- Not touching `agent.py`'s own dead tool loop (`telegram_bot.py`'s free-chat
  path) — it stays as-is until `openclaw-telegram-cutover`'s section 6 deletes
  it; this change only adds entries to `mcp_server.TOOLS`.

## Decisions

**D1 — Add the three sweeps as direct-action tools, no proposal gate.**
Matches ADR-0016's decision exactly; re-litigating it is out of scope. Schema
copied from `agent.TOOLS` (agent.py:653-670): `reconcile_sent_invoice_requests`
and `poll_petcover_now` take no arguments, `rematch_claims` takes optional
`merchant`/`claim_id`.
*Alternative considered:* re-derive the schema from scratch. Rejected — the
existing schema is tested and its descriptions carry hard-won prompt-steering
(e.g. `poll_petcover_now`'s "never report 'nothing new' as 'no reply exists'"),
copying it forward preserves that with no re-verification needed.

**D2 — Task tools: add them, using the existing generic queue path.**
`propose_create_task`/`propose_close_task` need only a `TOOLS` entry each and
adding their names to whatever list `mcp_server._impls` selects from — the
queue-drain and commit-time execution already handle them (see Context). This
makes the "is this in scope" question purely a product decision, not an
engineering one, since the engineering cost is now identical to the sweeps'.
*Recorded default if Justin doesn't weigh in before `/opsx:apply`:* add them.
Rationale: `list_tasks` (read) is already in the live inventory, so "Justin's
tasks" is already a topic the agent discusses — leaving him able to see a task
but never create or close one from the same conversation is the more surprising
gap, and `AGENTS.md`'s "claims and nothing else" line was written before
`list_tasks` shipped in the same surface, so it may already be stale rather than
a deliberate current boundary. Flagged as a task to confirm explicitly rather
than silently ship on this default.

**D3 — The guard is a named test, not a docstring.**
Add `test_mcp_tool_inventory_matches_declared_names` (or similar) asserting
`mcp_server.TOOL_NAMES == EXPECTED_TOOL_NAMES` where `EXPECTED_TOOL_NAMES` is a
literal tuple at the top of the test — so a future PR that adds or removes a
tool must touch the test file and explain why, the same mechanism
`test_tools_schema_stays_small` already uses for the budget.
*Alternative considered:* assert against `agent.TOOLS`' names (cross-module
parity check). Rejected — `agent.TOOLS` is the pre-cutover schema and is itself
scheduled for deletion (`openclaw-telegram-cutover` section 6); asserting
against dead code that's leaving is worse than a literal list.

**D4 — Re-measure, don't re-derive, the token budget.**
Reuse the existing measurement mechanism from `test_tools_schema_stays_small`
(`mcp_server.py`'s docstring cites 3,865 tokens / ~8,100 headroom against
Groq's 12k TPM) — run it with the new tools present and record the new number
in this file's changelog once implementation lands, rather than guessing
whether 3-5 more short-schema tools fit. Expectation, not yet verified: they do
— the three sweeps' schemas are 0-2 fields each and short descriptions,
smaller than the existing `propose_split_between_pets` entry already in the
budget.

## Risks / Trade-offs

- **[Risk]** The task-tool default (D2) ships a scope decision Justin didn't
  explicitly make. → **Mitigation:** call it out as its own task in
  `tasks.md`, not buried in the sweep work, so it's a visible one-line
  confirm/reject rather than something that ships by default and needs
  discovering later.
- **[Risk]** Copying `agent.TOOLS`' schemas forward preserves any staleness
  already in them (e.g. D1's schemas were last touched before the gateway
  cutover). → **Mitigation:** the existing tests for these three sweeps
  (`test_agent_poll_petcover_now_reports_scope_not_absence`,
  `test_petcover_and_vet_mail_tools_are_distinguishable`) already exercise the
  underlying functions; only the schema copy is new surface, and it's small
  enough to read once at review time.
- **[Trade-off]** None of substance for the sweeps — this is close to a pure
  restoration with a guard added. The only real trade-off is D2's scope call,
  which is deliberately surfaced rather than hidden.

## Migration Plan

No data migration. Deploy is a code change + redeploy of the `app` container
(the gateway container is unaffected — it already calls `POST /mcp` generically
and will simply see more tools next time it fetches the inventory). Rollback is
a revert of the `mcp_server.py` diff; no state is written by this change that
outlives a single tool call.

## Open Questions

- Does Justin want the task tools (D2), or is chat-based task management
  explicitly out of scope? Recorded default above; needs his answer before
  `/opsx:apply` finishes tasks.md, or the task ships with the default and a
  note that it's reversible in one line if wrong.
