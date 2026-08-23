## 1. Decision (blocks 3)

- [x] 1.1 **Decided (Justin, 2026-08-22): add them.** Confirmed D2's default —
  `list_tasks` is already live, so leaving task creation/closing unreachable
  from the same conversation was the more surprising gap. Task 3 proceeds.

## 2. Restore the three sweeps (no proposal gate, direct action)

- [x] 2.1 Added — `reconcile_sent_invoice_requests`, `rematch_claims`,
  `poll_petcover_now` now in `mcp_server.TOOLS`, schemas copied from
  `agent.TOOLS`.
- [x] 2.2 Confirmed by reading `_impls()` — no code change needed, the
  selection is name-driven.
- [x] 2.3 Confirmed — tripwire checks `name` only (`test_core.py` scan helper),
  none of the three names trip it.

## 3. Task tools (only if 1.1 says "add them")

- [x] 3.1 Added — `propose_create_task`/`propose_close_task` now in
  `mcp_server.TOOLS`, schemas copied from `agent.TOOLS`.
- [x] 3.2 Verified live (2026-08-23), both directions: "remember to test the
  new task tool wiring" → Confirm → task #252 landed in the live `tasks`
  table. Then "close task #252, outcome: ..." → Confirm → `status='closed'`,
  outcome recorded verbatim. Full queue → `proposals.record()` → tap →
  `proposals.commit()` → `proposals.execute()` round trip confirmed for both
  `create_task` and `close_task`.

## 4. Guard against future silent drift

- [x] 4.1 Added `test_mcp_tool_inventory_matches_declared_names` +
  `EXPECTED_MCP_TOOL_NAMES` in `app/tests/test_core.py`. Also had to update two
  *pre-existing* hardcoded tool lists that would otherwise have gone stale
  silently: `test_mcp_speaks_enough_of_the_protocol_to_be_probed`'s frozen
  `tools/list` literal, and `test_every_mutating_tool_takes_an_explicit_claim_id`
  (which wrongly required `claim_id` on the two task tools — fixed by excluding
  them by name, since they mutate a task, not a claim, and `propose_close_task`
  has its own `task_id` guard asserted separately).
- [x] 4.2 Added `test_mcp_poll_petcover_now_reachable_through_the_live_surface`,
  which calls `mcp_server.dispatch()` end to end — the existing sweep/task-tool
  tests (`test_agent_poll_petcover_now_reports_scope_not_absence`, etc.) were
  left as-is since they exercise the underlying implementation correctly; what
  they never proved was reachability through the live surface, which this new
  test does.

## 5. Budget re-verification

- [x] 5.1 Measured: 17 tools / 6,234 chars (was 12 / ~4,660). Ceilings raised to
  18 / 6,900 in `test_mcp_inventory_is_enumerated_and_within_its_token_budget`,
  with the measurement dated in the comment. ~1,559 tokens, comfortably inside
  the ~8,100 headroom.
- [x] 5.2 Not needed — comfortably under budget, no descriptions shortened.

Both test suites (`test_core.py`, `test_telegram.py`) pass; `ruff format`/`check`
clean.

## 6. Live verification

- [x] 6.1 Deployed to the worktree (commit 9f5bc7f). Asked the live bot "check
  if Petcover replied to anything recently" → "No Petcover emails have arrived
  that weren't already processed. This only checks new mail, it doesn't mean
  Petcover has never replied." `poll_petcover_now` fired, scoped wording
  intact.
- [x] 6.2 Asked "recheck the matching for any claims still waiting on an
  invoice" → tool-call card "Claims Rematch Claims" appeared, confirming
  `rematch_claims` fired with the right tool; the call itself timed out on the
  interactive turn ("The invoice re-matching timed out. I can try again if
  you like.") because it's a real Gmail matching scan across claims — the
  same slow call the unattended 15-minute tick makes. Not a wiring defect;
  worth a note for whoever next touches interactive tool-call timeouts, out of
  scope here.
- [x] 6.3 Asked "did I send the invoice request drafts for the vet yet" →
  "Checked 1 invoice-request draft. None had been sent yet."
  `reconcile_sent_invoice_requests` fired correctly.
- [x] 6.4 Asked the bot to remember something → Confirm card → tapped → task
  #252 confirmed in the live `tasks` table (see 3.2).

## 7. Documentation

- [x] 7.1 Updated `docs/2026-08-13-openclaw-retrospective.md`'s capability map.
- [x] 7.2 Commented on GitHub issue #11 with this change and the live
  verification above — issue stays open, three other items on it remain
  outstanding.
- [ ] 7.3 Update `openspec/specs/claims-mcp-surface/spec.md`'s "Scope note
  (2026-08-02)" prose (Purpose section) to stop describing these tools as
  unreachable — deferred to `/opsx:sync`, which is where delta specs
  reconcile into the baseline; doing it by hand here would fight that step.
