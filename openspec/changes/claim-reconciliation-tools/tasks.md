## 1. Domain function

- [x] 1.1 Added `claim_status.charge_breakdown(claim_id)`: looks up
  `transaction_id`, finds every `vet_claims` row sharing it, computes each
  one's claimable amount via `claimable_subtotal` (reused, not reimplemented),
  sums the recorded ones, returns the bank charge amount, sibling claims (id,
  pet, claimable amount or `None`/"not recorded"), and the gap.
- [x] 1.2 Capped at `_MAX_SIBLINGS = 10`, `truncated` flag in the response,
  matching `claim_detail`'s `items[:10]` pattern.
- [x] 1.3 Unit tests added: claim #19's real shape (two siblings, $35 +
  $142.50, charge $177.50, gap $0.00, both recorded), an unrecorded-sibling
  case, and a genuine $150 gap case. Also a `claim_detail` free-text-note test
  (with and without a structured `items` array).

## 2. Tool surface

- [x] 2.1 Added `charge_breakdown` to `mcp_server.TOOLS` and
  `agent._build_impls` — one required integer `claim_id`. Read tool, no
  proposal gate.
- [x] 2.2 Updated `EXPECTED_MCP_TOOL_NAMES` and the frozen `tools/list`
  literal in `app/tests/test_core.py` to include `charge_breakdown`.
- [x] 2.3 Fixed `claim_detail`'s domain function (`claim_status.py`) to add
  `invoice_note`: any string-valued key on `invoice_data` outside
  `_STRUCTURED_INVOICE_KEYS`, surfaced only when `items` is absent. Renderer
  (`agent.py`) prints it as `invoice note: ...`.
- [x] 2.4 Re-measured: 18 tools / 6,633 chars, under the existing 18/6,900
  ceiling — no raise needed. Comment dated 2026-08-24.

## 3. Guard test

- [x] 3.1 Added `test_mcp_charge_breakdown_reachable_through_the_live_surface`
  calling `mcp_server.dispatch()` for `charge_breakdown` end to end.

## 4. Live verification

- [ ] 4.1 Deploy. Ask the live bot "where did the $177.50 on claim #19 come
  from" (or an equivalent live claim with a real gap or real siblings at time
  of testing) and confirm the answer names the sibling(s) and the dollar
  figures without needing a follow-up question.
- [ ] 4.2 Ask about a claim whose `invoice_data` has no structured items and
  confirm the free-text note now appears in the response.

## 5. Documentation

- [ ] 5.1 Update `docs/2026-08-13-openclaw-retrospective.md`'s capability map
  if still relevant, or note this as a follow-on capability beyond the
  original map.
- [ ] 5.2 Run both test suites + `ruff format`/`check` clean before calling
  this done — same bar as `restore-gateway-agent-sweeps`.
