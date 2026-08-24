## Why

Investigating claim #19 for Justin ("I have an outstanding $177.50 item but can only find a $35 bill — where did that number come from") required bypassing the chat agent's tool surface entirely and querying the live DB with raw SQL. The answer was a known, already-specified domain shape (`multi-pet-invoice-split`'s "one CHARGE paying several invoices, one per pet") — the $177.50 Kings Vet charge covered Aari's $35 Previcox and Echo's $142.50 vaccination as sibling claims on the same `transaction_id` — but nothing in `mcp_server.TOOLS` can show a sibling claim, show the free-text invoice note that held the only explanation, or check whether a claim's claimable amount(s) actually reconcile to the bank ceiling. Justin has since said he wants the agent able to do this kind of investigation itself.

## What Changes

- Add one new read tool, `charge_breakdown`, that given a claim id returns every claim sharing its bank `transaction_id` (pet, claimable amount, status) plus the bank charge itself, and states the dollar gap between the charge and the sum of claimable amounts across all of them — the exact arithmetic ("$35 + $142.50 = $177.50, no gap" or "$42.50 unaccounted for") that had to be done by hand for claim #19.
- Fix `claim_detail` to surface a claim's free-text invoice note verbatim when `invoice_data` has no structured `items` array — today it silently renders nothing for that shape, which is exactly the case that held claim #19's only explanation.
- No proposal gate on either — both are reads. `charge_breakdown` never mutates, and matches the existing pattern of `claim_detail`/`pending_actions`/etc.

## Capabilities

### Modified Capabilities

- `claims-mcp-surface`: gains one new requirement (see specs) — the surface must expose whether a claim's claimable amount(s) reconcile against its bank charge and name any sibling claims sharing it. The existing "declared budget" requirement's *text* doesn't change; its asserted maximum is re-measured with one more tool (implementation step, not a requirement edit).

### New Capabilities

*(none — `multi-pet-invoice-split` already specifies the domain shape this exposes; this change is agent-facing exposure, not new domain behavior.)*

## Impact

- `app/openclaw/mcp_server.py` — one new tool entry (18th, right at the currently-measured budget ceiling from `restore-gateway-agent-sweeps`; needs re-verification, may need a small ceiling bump).
- `app/openclaw/agent.py` — new `charge_breakdown` implementation in `_build_impls`, reusing existing query helpers (`claim_status.claimable_subtotal`, a `transaction_id` lookup) rather than new domain logic; `claim_detail`'s renderer gets the free-text-note fallback.
- `app/tests/test_core.py` — new tests for both, plus updating `restore-gateway-agent-sweeps`'s drift-guard (`EXPECTED_MCP_TOOL_NAMES`) to include the new tool name.
- No change to any write path, proposal gate, or ADR-0016/0023/0024/0025/0027 guarantee — this is read-only exposure of data that's already in the database.
