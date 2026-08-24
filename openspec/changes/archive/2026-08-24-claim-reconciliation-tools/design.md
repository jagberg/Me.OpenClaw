## Context

`vet_claims.transaction_id` already links every claim to its bank charge
(`bank_transactions`), and `multi-pet-invoice-split` already specifies that one
charge can carry several claims (one per pet). No function queries that
relationship back from a claim id, and no tool exposes it. `claim_status.
claimable_subtotal(invoice_data)` already exists and is the ONE accessor for a
claim's claimable amount (`claimable-subtotal-provenance`) — the new tool
composes it across siblings rather than reimplementing it.

`claim_detail`'s renderer (`agent.py:392-418`) formats `detail["items"]` — a
list — but claim #19's `invoice_data` has no `items` key at all, only a
free-text `services` string (an older/simpler extraction shape). The renderer
silently produces nothing for that field, which is how the only explanation of
the $100 gap sat invisible to every existing tool.

## Goals / Non-Goals

**Goals:**
- Let the agent answer "where did this charge amount come from" by calling one
  tool, without Justin (or Claude) hand-querying the DB.
- Surface the free-text invoice note verbatim wherever it's the only record.

**Non-Goals:**
- Not building a general "run arbitrary SQL" or "search all claims" tool — the
  new tool is scoped to one claim's own charge, matching how every other tool
  here takes an explicit id (ADR-0016 §4's reasoning: a scoped question, not a
  database access point).
- Not changing how claims are split or matched (`multi-pet-invoice-split`,
  `invoice-matching`) — this reads what those already produced.
- Not restoring or touching anything from `restore-gateway-agent-sweeps` —
  that shipped and is unrelated except for sharing the same file and the same
  token budget.

## Decisions

**D1 — One new tool, `charge_breakdown(claim_id)`, not three.**
The proposal's three symptoms (no sibling visibility, inconsistent invoice_data
shape, no reconciliation arithmetic) all resolve from the SAME query: every
claim on the same `transaction_id`, each one's claimable amount via the
existing accessor, and the bank charge to compare against. One tool, one
schema entry, one token cost.
*Alternative considered:* three separate tools (`sibling_claims`,
`invoice_note`, `reconciliation_check`). Rejected — three schemas for data that
comes from one query is pure token cost with no capability gained; `claim_
detail` already shows the pattern of one tool returning a composed picture
rather than a menu of narrow ones.

**D2 — Output states the gap in dollars, never just "matches" / "doesn't
match".**
Mirrors `claim_status.claimable_subtotal`'s own `(value, recorded)` shape:
`(gap_dollars, reconciled: bool)` where `reconciled` is `abs(gap) < 0.01`. A
bare boolean would rebuild the "$430.74 from a number never submitted"
failure mode (`claimable-subtotal-provenance`) one level up — the agent must
be able to say the number, not just "looks fine."
*Alternative considered:* only report claims where `claimable_amount` is
`None` (unrecorded), same as the existing settlement-flag logic. Rejected —
claim #19's gap existed even with figures generally present; unrecorded and
un-reconciled are different failures and the tool should catch both.

**D3 — `claim_detail`'s free-text fallback renders the raw note, unedited.**
When `invoice_data` has no `items` key but has any other string field
(`services`, or whatever free-text key an older extraction used), render it
verbatim rather than trying to parse it into fake line items. Matches SOUL.md's
"say 'unverified' out loud" ethos — better an unstructured note than a
confidently wrong structured one.
*Alternative considered:* backfill `items` for old-shape claims via a
migration. Rejected — out of scope (a data migration, not a tool-surface
change) and risks rewriting a historical record based on a guess at its
structure.

**D4 — No proposal gate, reuses the read-tool pattern.**
`charge_breakdown` never writes. It goes in the same read-tool group as
`claim_detail`/`pending_actions`, not near the `propose_*` tools.

## Risks / Trade-offs

- **[Risk]** Adding an 18th tool lands exactly at `restore-gateway-agent-
  sweeps`'s just-raised ceiling (18 tools / 6,900 chars). → **Mitigation:**
  re-measure before assuming it fits; `charge_breakdown`'s schema is small
  (one integer parameter) so it likely does, but task 1 verifies rather than
  assumes.
- **[Risk]** A claim with many siblings (more than the two-pet case
  `multi-pet-invoice-split` documents) could make the response large. →
  **Mitigation:** cap and say so, matching `claim_detail`'s existing `items[:10]`
  pattern — sibling counts beyond a handful are not the documented case and a
  cap protects the token budget without losing the common case.
- **[Trade-off]** This tool answers "why does this claim's number look like
  this," not "audit every claim for reconciliation gaps" — the latter would be
  a dashboard/pipeline feature, not a chat tool, and is out of scope here.

## Migration Plan

No data migration. Code change + redeploy, same as `restore-gateway-agent-
sweeps`. Rollback is a revert of the `mcp_server.py`/`agent.py` diff.

## Open Questions

- Exact tool name: `charge_breakdown` vs `claim_charge_reconciliation` vs
  `siblings_and_reconciliation` — default is `charge_breakdown` (shorter,
  fits the budget better, matches the plain-language style of `claim_detail`/
  `claim_history`). Flag in tasks.md for a naming check, not a blocking
  decision.
