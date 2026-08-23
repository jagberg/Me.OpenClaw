## ADDED Requirements

### Requirement: The tool inventory is checked against a named, intended list
The set of tools reachable through MCP SHALL be asserted, by a named test,
against an explicit list of the tools intended to be there — not merely
checked for internal consistency (enumerable, no wildcard). A tool present in
the underlying implementation dict but absent from the MCP-reachable set SHALL
either appear on the intended list (and therefore be caught as missing) or be
explicitly excluded with a reason, so an omission cannot pass silently.

Rationale: three tools planned in ADR-0016 and restated as a requirement in
`openclaw-gateway-core`'s design doc were implemented, tested, and never added
to `mcp_server.TOOLS` when the gateway's tool surface was built. No test failed
because the existing requirements ("enumerable," "no wildcard," "bounded
budget") are all satisfied by an inventory that simply omits a tool — none of
them can distinguish "twelve tools, complete" from "twelve tools, missing
three by accident." This requirement closes that gap.

#### Scenario: A planned tool is missing from the inventory
- **WHEN** the test suite runs against `mcp_server.TOOL_NAMES`
- **THEN** it fails, naming the specific tool that is on the intended list but
  not present in the live inventory

#### Scenario: An unplanned tool is present in the inventory
- **WHEN** a tool exists in `mcp_server.TOOL_NAMES` that is not on the intended
  list
- **THEN** the test fails, naming the tool — an addition must update the
  intended list deliberately, not arrive as a side effect of another change
