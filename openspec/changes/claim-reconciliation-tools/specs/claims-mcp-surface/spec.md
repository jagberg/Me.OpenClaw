## ADDED Requirements

### Requirement: The surface can reconcile a claim's charge against its claimable amount(s)
The claims MCP surface SHALL expose a tool that, given a claim id, returns every
claim sharing its bank transaction (each with its pet and claimable amount, if
recorded), the bank charge amount, and the dollar gap between the charge and
the sum of claimable amounts across all of them. The gap SHALL be stated as a
number, not merely flagged true/false — an unreconciled gap SHALL name the
dollar amount unaccounted for, and a claim with an unrecorded claimable amount
SHALL be distinguished from one that reconciles to zero.

Rationale: `multi-pet-invoice-split` already specifies that one bank charge can
carry several claims (one per pet), but nothing exposed that relationship or
checked the arithmetic — an investigation of claim #19 required raw SQL to
find that a $177.50 charge covered a $35 claim and a $142.50 sibling with
nothing left unaccounted for, and that the $35 claim's claimable amount had
never been recorded in the first place.

#### Scenario: A charge with siblings that fully reconcile
- **WHEN** the tool is called for a claim whose bank charge is shared with one
  other claim, and both claims' claimable amounts sum to the charge
- **THEN** it names both claims (pet, claimable amount) and reports a gap of
  zero

#### Scenario: A charge with an unexplained remainder
- **WHEN** the sum of claimable amounts across all claims sharing the charge is
  less than the charge itself
- **THEN** it reports the dollar amount of the gap, not merely that a
  discrepancy exists

#### Scenario: A sibling's claimable amount was never recorded
- **WHEN** one of the claims sharing the charge has no `claimable_amount`
  recorded in its `invoice_data`
- **THEN** that claim is reported as unrecorded, distinct from a claim whose
  claimable amount is recorded as zero

### Requirement: A claim's own free-text invoice note is never silently dropped
The claim-detail tool SHALL surface a claim's free-text invoice note verbatim
when its `invoice_data` holds no structured line-item list, rather than
silently omitting it.

Rationale: claim #19's `invoice_data` used an older, unstructured shape (a
`services` string, not an `items` array); the detail tool's renderer only
formatted the structured shape, so the one place this claim's split
explanation was recorded was invisible to every existing tool.

#### Scenario: A claim's invoice_data has no structured items
- **WHEN** the claim-detail tool is called for a claim whose `invoice_data` has
  no `items` key but does hold other descriptive text
- **THEN** that text is included in the response, not omitted
