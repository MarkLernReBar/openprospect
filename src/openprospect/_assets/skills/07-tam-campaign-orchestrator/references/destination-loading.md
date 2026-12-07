# Merge-only destination loading

This reference defines the exact write-safety rules enforced across `SinkPort` implementations (SQLite, CSV/XLSX, Postgres, CRM, and spreadsheets).

## Pre-load checks

1. **Rename at the boundary.** Keep all internal pipeline records in canonical engine field names (`domain`, `active_units`, `full_name`, `email`, `email_trust_class`) and apply target column renaming inside the sink adapter only.
2. **Per-field fill-rate audit.** Print non-null coverage for every target column before writing. A required column sitting at `0%` signals a broken mapping or unimplemented stage.
3. **Probe `NOT NULL` constraints.** Before bulk-inserting into a new database table, probe required columns one at a time on a sandbox or dry-run transaction so hidden `NOT NULL` booleans or text fields do not fail a 1,000-row wave.
4. **Normalize closed picklists.** Case-fold picklist values against the destination's allowed options and drop unmatched values with a warning. One invalid option can reject an entire multi-object CRM batch.
5. **Back up spreadsheets before mutating.** For spreadsheet sinks, batch-read all target tabs to a timestamped JSON backup before writing, append additive columns only, verify row counts against the local export, pilot 10 rows with readback, then write in 50 to 100 row chunks.

## Safe upsert semantics

1. **Deterministic key.** Upsert on a stable canonical key (`registrable_domain`, `entity_id`, or `name|region` for no-site accounts).
2. **Strip nulls after union-fill.** When combining partial fields from multiple rows in one batch, remove keys whose values are `null` before issuing the merge upsert so a sparse row never blanks out an existing verified field.
3. **Never overwrite foreign-owned fields.** Protect existing client CRM emails, owners, and lifecycle stages unless the contract explicitly grants write ownership.
4. **Per-row bisect fallback.** When a database or API rejects a batch chunk, split the chunk recursively down to single rows so 199 valid rows still commit while the failing row is recorded in `WriteReport.bisected_failures`.
5. **Decouple contact loads from account inserts.** Reconcile contacts against existing destination account IDs even when a wave produced zero net-new accounts.

## Double-guarded ledgered deletes

Never run an unguarded delete or overwrite purge on a destination table:

1. Write a pre-delete ledger (`delete_ledger.jsonl`) recording `{record_id, domain, previous_values, reason, timestamp}` for every targeted row.
2. Gate every delete query on **both** an explicit source-ownership filter AND an explicit list of verified IDs.
3. Re-read destination counts independently after deletion and assert that `before_count - after_count == len(deleted_ids)`.
4. Never automatically merge or delete duplicate CRM account families without owner sign-off; flag them as `DUPLICATE_RECORD` with `duplicate_of` instead.
