# Economics, meters, and honest caps

This reference defines resource accounting and cost discipline for `07-tam-campaign-orchestrator`.

## Cost levers in order of impact

1. **Fetch avoidance and banking.** Page fetches dominate campaign cost and wall-clock time. Metadata screening (`thresholds.fetch_screen` at `0.10` to `0.20`) and `PageBank` cache reuse eliminate the majority of redundant page loads.
2. **Offline recovery before new search.** Re-judging already-banked rejects and fetching missing same-host inventory index pages yields more qualified accounts per dollar than running fresh open-web search once distinct-domain yield falls.
3. **DNS and catch-all pre-probing.** Running `$0` RFC 1035 Null-MX and single-probe catch-all detection before per-contact mailbox verification avoids wasting verification credits on undeliverable or catch-all domains.
4. **Judgment batching.** Batching up to 50 items per `JudgePort.judge_batch` call keeps meaning judgment inexpensive relative to fetching.
5. **Coverage ceiling honesty.** Many cohorts hit structural caps (no website, role inboxes only, catch-all mail servers). Spending extra budget cannot buy facts that do not exist publicly.

## Stage-level `meters.json`

`MeterLedger` (`src/openprospect/contracts.py`) enforces five hard ceilings before charging spend:

- `max_fetches`
- `max_judge_usd`
- `max_prose_usd`
- `max_verify_credits`
- `max_work_seconds`

### Instrumentation rules

- Record usage **per stage** rather than stamping a process-wide running total onto individual account rows (per-row running totals inflate totals when summed across shards).
- Log `cache_hits`, `skipped_rows`, and HTTP `403` or challenge counts alongside real `fetches` so caching savings and WAF pressure stay visible.
- Write `meters.json` atomically (`tmp` file plus rename) on every charge so crashes never corrupt accounting.
- Treat `MeterBreachError` as a hard terminal stop (`status: "budget_exhausted"`), never a warning to ignore.

## Honest-caps ledger (`caps.yaml`)

Record every structural cap in `CapsLedger` (`caps.yaml`) at the end of each stage using `CapEntry`:

```yaml
caps:
  - stage: verified_channel_recovery
    attempted: 500
    resolved: 142
    held: 185
    not_found: 168
    provider_failure: 5
    budget_exhausted: 0
    reason: "121 domains returned catch_all with accept_catch_all=false; 64 published front_desk_only role inboxes"
    remaining_recoverable: 5
    recorded_at: "2026-12-07T14:30:00Z"
```

Keep `remaining_recoverable` accurate (typically `provider_failure` and `budget_exhausted` rows) so operators know immediately whether re-running buys more coverage or whether the remaining gap is structural.
