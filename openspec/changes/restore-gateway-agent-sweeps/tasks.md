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
- [ ] 3.2 Manually verify (not just unit test) one create-task and one
  close-task round trip through the real queue → `proposals.record()` →
  Confirm tap → `proposals.commit()` → `proposals.execute()` path live, since
  this is the first time these two actions travel that path — `create_task`/
  `close_task` branches exist in `proposals.execute()` (proposals.py:162,168)
  but have never been exercised from the MCP surface before.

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

- [ ] 6.1 Deploy to the worktree, ask the live bot "check if Petcover replied"
  and confirm `poll_petcover_now` fires (not a "not my job" decline).
- [ ] 6.2 Ask "recheck claim #N's matching" or "go through the emails from
  <vet>" and confirm `rematch_claims` fires with the right scope.
- [ ] 6.3 Ask "did I send the invoice request for #N yet" and confirm
  `reconcile_sent_invoice_requests` fires.
- [ ] 6.4 If task tools were added (task 3): ask the bot to remember something,
  confirm the Confirm card appears and tapping it actually creates the task
  (check the `tasks` table, not just the chat reply).

## 7. Documentation

- [ ] 7.1 Update `docs/2026-08-13-openclaw-retrospective.md`'s capability map —
  move the sweeps (and task tools, if added) from the 🟡 Regressed bucket to
  ✅ Live.
- [ ] 7.2 Close or update GitHub issue #11's relevant item.
- [ ] 7.3 Update `openspec/specs/claims-mcp-surface/spec.md`'s "Scope note
  (2026-08-02)" prose (Purpose section) to stop describing these tools as
  unreachable, when this change is synced into the baseline.
