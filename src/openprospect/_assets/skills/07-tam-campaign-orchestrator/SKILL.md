---
name: 07-tam-campaign-orchestrator
description: >-
  Orchestrate multi-stage TAM research campaigns from a frozen icp_contract.yaml
  and providers.yaml across stages 01 through 06 with resumable append-only
  state, hard meters.json ceilings, honest caps.yaml accounting, merge-only
  destination loading, and value-first executive reporting from live readbacks.
---

# TAM campaign orchestrator

Read [00-research-core](../00-research-core/SKILL.md) first. One method serves every ICP campaign; the contract is data and the code never branches on a customer name.

## Step 0. Validate and freeze the run contract

Before issuing a single fetch or judgment call:

1. Load and validate `icp_contract.yaml` and `providers.yaml` at call time (never bake floors, titles, or thresholds into module constants or prompt copies).
2. Confirm every hard gate in `icp_contract.yaml` has clear qualification rules, exclusions, and `never_infer` boundaries. Surface any ambiguous gate before spending budget.
3. Seed `meters.json` (`MeterLedger`) from `icp_contract.yaml` `meters` ceilings (`max_fetches`, `max_judge_usd`, `max_prose_usd`, `max_verify_credits`, `max_work_seconds`). A meter breach raises `MeterBreachError` and terminates cleanly with `budget_exhausted`.
4. Seed `caps.yaml` (`CapsLedger`) empty so every structural cap discovered during the run is counted transparently.

## Adapt along four contract axes only

Do not fork pipelines per campaign. Configure four axes in `icp_contract.yaml` and `providers.yaml`:

1. **Universe source (`universe_axis`):** `registry`, `crm_backbone`, `paid_file`, or `open_web`.
2. **Sizing metric (`hard_gates.sizing_metric`):** `field`, `role` (`filter` vs `correlate`), `min`, `max_plausible`, and `nouns`.
3. **Vertical boundaries:** `source_policy` (`first_party_only` vs `allow_pattern_directories`), `contacts.accept_catch_all`, `generic_tokens`, `rejected_anecdote_phrases`, and whether no-website accounts remain first-class rows keyed by `name|region`.
4. **Destination (`providers.yaml` `sink`):** local SQLite ledger, CSV/XLSX export, Postgres, CRM, or spreadsheet sink via `SinkPort`.

## Execute stages 1 to 6 resumably

Run stages in strict economic order so cheap deterministic checks and batched metadata judgments filter before expensive page fetches and verifications:

| Stage | Skill | Core guard |
| --- | --- | --- |
| 1 | [01-universe-discovery](../01-universe-discovery/SKILL.md) | Registries and rosters first; track distinct registrable domains |
| 2 | [02-identity-and-domain-binding](../02-identity-and-domain-binding/SKILL.md) | Typed net-new exclusion index; Identifier Spine (`>= 1` filing or `>= 2` keys); refusal persistence |
| 3 | [03-account-qualification](../03-account-qualification/SKILL.md) | Metadata screen (`0.10` to `0.20`), 300-page disk-banked fetch, plausibility guards, offline recovery |
| 4 | [04-decision-maker-discovery](../04-decision-maker-discovery/SKILL.md) | Identifier harvest ladder, token-window parser + person guards, dual `same_firm` + `person_at_firm` |
| 5 | [05-verified-channel-recovery](../05-verified-channel-recovery/SKILL.md) | 3-tier contact ladder, `published_exact` or 2-coworker pattern, Null-MX + catch-all pre-probe |
| 6 | [06-contact-briefs-and-anecdotes](../06-contact-briefs-and-anecdotes/SKILL.md) | Zero forced-fill anecdotes + composite Prospect Knowledge Capsule from resolved envelopes |

### Resumability and consolidation rules

- Write every stage output append-only to the working store (`working_store` or stage JSONL), skipping completed subject keys on restart.
- Verify a resumed run by checking an actual state flip in `meters.json` or newly completed rows, never exit code `0` alone.
- Maintain exactly **one authoritative consolidated dataset** per campaign wave and archive superseded shard outputs so headline totals never inflate by unioning stale shards.
- Never let a `held` record become a silent reject for convenience, or an ambiguous record become an accept to hit `target_count`.

Read [references/economics-and-meters.md](references/economics-and-meters.md) for meter accounting, `caps.yaml` structure, and cost-lever priority.

## Step 7. Merge-only destination loading (`SinkPort`)

Before writing accepted accounts and contacts to any destination:

1. Map canonical engine fields to target columns at the sink boundary only.
2. Run a pre-write fill-rate audit: a required column at `0%` fill indicates an unimplemented extractor to fix or declare, not a silent null.
3. Upsert on deterministic IDs, strip `null` keys after union-fill so sparse rows never overwrite populated fields, normalize closed picklists, probe `NOT NULL` constraints first, and bisect failed chunks down to single rows (`WriteReport.bisected_failures`).
4. Reconcile contacts independently of new account inserts so contact enrichment still lands when zero net-new accounts were added.
5. Guard every delete with both a source filter and an explicit ID list, record `(key, old_value, reason)` in a delete ledger first, and verify post-write readback counts.

Read [references/destination-loading.md](references/destination-loading.md) for the exact load protocol.

## Step 8. Value-first reporting from live readbacks

Generate every executive summary, CSV/XLSX workbook, or HTML report directly from `SinkPort.read_rows`, never from stale intermediate files.

- Lead with results delivered and value added, followed by target gap, dated delta, top ranked accounts with evidence, honest 3-tier contact readiness, and one consolidated method-and-caveats section at the end.
- Compute every headline number once, assert zero CRM overlap, zero violations of `sizing_metric.min` (when `role: filter`), zero out-of-geography rows, and zero implausible magnitudes in code before rendering.
- Keep internal stage names, shard IDs, tool names, and file paths out of stakeholder copy.

Read [references/value-first-reporting.md](references/value-first-reporting.md) for the full report structure and pre-render assertions.

## Reference files

| File | Contents |
| --- | --- |
| [references/economics-and-meters.md](references/economics-and-meters.md) | Stage-level `meters.json`, honest `caps.yaml` accounting, and unit-cost levers |
| [references/destination-loading.md](references/destination-loading.md) | Merge-only upserts, null stripping, `NOT NULL` probing, per-row bisect, and ledgered deletes |
| [references/value-first-reporting.md](references/value-first-reporting.md) | Six-section executive report layout, live readback assertions, and copy hygiene |
