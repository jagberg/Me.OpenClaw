# ADR-0033: CSV import dedupes by occurrence count per (date, amount), not by merchant text

**Date**: 2026-12-19
**Status**: accepted
**Deciders**: Justin (via Claude Code session, commit `f2bab3c`)

## Context

`bank_transactions` was deduped on `(date, amount, merchant)` (a `UNIQUE` constraint
plus `INSERT OR IGNORE`). That held while NetBank produced one export format. On
2026-12-19 an upload used NetBank's newer, headed export (`Date, Description, Amount,
Balance`), which spells the same charge differently from the old headerless export
(`THE SHIRE VETERINARY CARINGBAH NSW` vs `The Shire Vet`). Overlapping uploads are the
normal case (the csv-upload spec says so), so the merchant-keyed check re-imported
**389 already-held rows** (01/06–06/08/2026) and created duplicate claims #33–#42.
The pipeline then **auto-sent a real invoice-request email** (ADR-0030) to Vets Love
Pets for one of those duplicates. That email cannot be recalled. The rows, claims,
events and a split proposal were deleted by hand from a backup-first transaction
(backup: `/data/openclaw.db.bak-pre-csv-overlap-revert-20261219`).

## Decision

`netbank_csv.import_rows` treats a file row as new only when the file holds **more**
rows for that `(date, amount)` than the database already does. Merchant text is
ignored for dedupe. The old `UNIQUE(date, amount, merchant)` constraint stays as a
second guard. Columns are mapped by header name when a header row exists.

## Alternatives Considered

### Alternative 1: Normalise merchant text across formats
- **Pros**: keeps a per-transaction identity
- **Cons**: the two formats differ in wording, not only case/suffix ("VETERINARY CARINGBAH NSW" vs "Vet")
- **Why not**: no reliable normaliser exists for free-text bank descriptions; a near-miss re-creates the incident

### Alternative 2: Dedupe on (date, amount) as a set (presence, not count)
- **Pros**: simplest
- **Cons**: two genuine same-day, same-amount charges collapse into one
- **Why not**: loses a real transaction, which could be a vet charge and therefore a claim

### Alternative 3: Dedupe on running balance
- **Pros**: the balance column pins a row's position in the account history
- **Cons**: the old headerless rows were imported without their balance (not stored)
- **Why not**: nothing in the DB to compare it with

## Consequences

### Positive
- Re-uploading any overlapping export, in either format, inserts only the genuinely new rows.
- Two real same-day, same-amount charges in one file are both kept.

### Negative
- **Which merchant text is kept for an overlapping key depends on row order.** For a
  key where the DB holds fewer rows than the file, the *later* file rows are the ones
  inserted. Worked case: DB holds `Coffee -5.50` on a day; the file has `Bakery -5.50`
  then `Coffee -5.50`. `Bakery` is skipped (count 1 ≤ held 1) and `Coffee` hits the
  `UNIQUE` constraint, so **`Bakery` is lost**. Requires two different same-day,
  same-cents transactions across an overlap boundary, so it is rare, but if one of them
  is a vet charge, its claim is silently missing. Open in `openspec/BACKLOG.md`.
- The first-imported spelling of a merchant wins forever. Rows from a later export never
  replace it.

### Risks
- A NetBank pending transaction whose date or amount changes when it posts would import
  twice (once pending, once posted). Not observed; unrecorded whether NetBank exports
  pending rows at all.
