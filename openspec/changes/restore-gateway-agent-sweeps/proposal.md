## Why

The gateway's chat agent tool surface (`mcp_server.TOOLS`, 12 entries) is missing
five tools that were explicitly planned for it. ADR-0016 (2026-07-25) carved out
three Gmail sweeps — `reconcile_sent_invoice_requests`, `rematch_claims`,
`poll_petcover_now` — as the one safe exception to "the agent cannot touch mail."
`openclaw-gateway-core`'s own design doc restated this as a requirement (D4:
"Mail is reachable only through the three existing named sweeps"). All three are
implemented and tested (`agent._build_impls`), but were never wired into
`mcp_server.py` when the gateway's tool surface was built, and no task in any
change — including `openclaw-telegram-cutover`, the change whose own design doc
assumed a sweep tool would exist by now — ever itemized adding them. The gap
fell between two changes that each assumed the other covered it. Two further
tools, `propose_create_task`/`propose_close_task`, are implemented and tested the
same way and are also absent, though unlike the sweeps no design doc ever
asserted they belonged in the MCP surface.

Practical effect: Justin can no longer ask the live gateway agent "check if
Petcover replied" or "recheck this claim, I just sent the invoice" — a
capability that existed before the cutover and silently regressed. Found
2026-08-19 while investigating why the agent felt thinner than documented;
written up in `docs/2026-08-13-openclaw-retrospective.md`'s capability map and
GitHub issue #11.

## What Changes

- Add `reconcile_sent_invoice_requests`, `rematch_claims`, `poll_petcover_now` to
  `mcp_server.TOOLS`, wired to the existing `_impls()` implementations — no new
  logic, the same functions `agent.py`'s now-dead tool loop already calls.
- Decide `propose_create_task`/`propose_close_task`'s fate explicitly rather than
  by omission: either add them alongside the sweeps, or record in `design.md`
  that task management via chat is out of scope (`AGENTS.md` currently says
  "claims and nothing else") and close that question instead of leaving it open
  by accident again.
- Add a mechanical guard — a test asserting the live `mcp_server.TOOL_NAMES`
  matches an explicit, named list of what's intended — so a future tool-surface
  rewrite cannot silently drop a tool again with zero test failure. (This is the
  same "one writer, one declared table, one mechanical guard" move catalogued in
  `app/openclaw/CLAUDE.md`; this gap is exactly the shape of bug that move exists
  to prevent, just never applied to the tool inventory itself.)
- Re-verify the token budget in `claims-mcp-surface`'s declared-maximum
  requirement (ADR-0023) with the larger inventory — a real budget exists
  (~8,100 chars measured headroom) and this change must fit inside it or the
  requirement's own test should fail loudly.

## Capabilities

### Modified Capabilities

*(none — the existing "enumerated, bounded, no wildcard" requirements already
cover adding tools within that structure; which specific tools are listed is an
implementation detail, not a spec-level behavior change.)*

- `claims-mcp-surface`: gains one new requirement (see below) — the inventory
  must be checked against a named, intended list rather than merely being
  enumerable, so a future rewrite can't silently drop a tool the way this one
  did with zero test failure. The existing "declared budget" requirement's
  *text* doesn't change; its asserted maximum is re-measured against the larger
  inventory as an implementation step (tasks.md), not a requirement edit. The
  "Scope note (2026-08-02)" in the existing spec's Purpose section — which says
  a `propose_*` tool in `agent.py` is not reachable through MCP "until" the
  cutover — is prose context, not a requirement; it's now stale for
  `propose_mark_sent` etc. (already true) and will be reconciled when this
  change syncs into the baseline.

### New Capabilities

*(none — this modifies `claims-mcp-surface` only.)*

## Impact

- `app/openclaw/mcp_server.py` — `TOOLS` list, `_impls()` selection, the new
  guard test's fixture.
- `app/tests/test_core.py` — the existing sweep/task-tool tests
  (`test_agent_poll_petcover_now_reports_scope_not_absence`,
  `test_petcover_and_vet_mail_tools_are_distinguishable`, the `propose_create_task`
  /`propose_close_task` tests) currently assert against `agent.TOOLS`, the
  pre-cutover schema that belongs to the disabled Telegram updater. They need a
  live-surface equivalent (or to be retargeted at `mcp_server.TOOLS`) or they
  keep testing dead code.
- No change to `agent.py`'s implementations, `pipeline.py`, or any Gmail/DB write
  path — the three sweeps are already idempotent and read-only-plus-drafts by
  ADR-0016's own analysis, which this change relies on rather than re-derives.
- Closes the "🟡 Regressed" bucket in `docs/2026-08-13-openclaw-retrospective.md`'s
  capability map and is the concrete fix behind GitHub issue #11.
