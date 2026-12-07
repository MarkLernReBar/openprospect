# Value-first executive reporting

Stakeholders judge a campaign report in the first screen. Structure every summary, HTML dashboard, and workbook so a commercial leader sees delivered output first and methodology last.

## Live readback requirement

Build every report table, count, and export directly from `SinkPort.read_rows` against the live destination after loading completes. Never generate a report from intermediate stage files or stale local exports.

## Six-section hierarchy

Present sections in this exact order:

1. **What was added.** Lead immediately with net-new qualified accounts delivered, contactable accounts unlocked, and estimated coverage value. Never open with a hedge or status apology.
2. **The full picture.** Total qualified population against `target_count`, current fill percentage, and exact remaining gap (noting structural caps from `caps.yaml`).
3. **What changed since the last checkpoint.** Dated delta table showing newly qualified accounts, newly bound decision-makers, newly contactable accounts, and resolved holds.
4. **The ranked list.** Accounts sorted by highest value or `sizing_metric` descending, displaying canonical evidence URLs per row so any stakeholder can spot-check a record in one click.
5. **What is ready to work.** Honest contact readiness across all three tiers (`published_exact` / `verified` named decision-makers, policy-approved `pattern_verified`, Tier 2 company channels, and Tier 3 verified facilities) plus honest blank counts.
6. **Method and status.** One consolidated block at the end documenting source families used, verification rules, `source_policy`, and honest caps. Do not scatter footnotes across the first five sections.

## Pre-render arithmetic assertions

Run these assertions in code over the live readback dataset before emitting the report:

- **One number, one place:** Compute every headline metric once and inject that single variable into all summary cards, tables, and workbook tabs so numbers never drift between sections.
- **Zero CRM overlap:** Assert that zero net-new delivered domains appear in the active customer exclusion index.
- **Hard gate compliance:** Assert zero delivered accounts fall below `sizing_metric.min` (when `role: filter`), zero fall outside `hard_gates.geographies`, and zero exceed `sizing_metric.max_plausible`.
- **Contact shape check:** Assert anecdotes serialize as arrays of `{value, source_url}` objects (never raw strings that render as zero talking points) and email status reads the explicit trust class rather than a mismatched boolean column.

## Copy hygiene

Remove all internal execution jargon from stakeholder-facing deliverables:

- No stage numbers, shard IDs, run IDs, local file paths, or script names.
- No internal model names or raw provider API labels.
- Express structural ceilings as plain arithmetic (`185 accounts publish only a front-desk inbox such as info@`) rather than vague excuses.
