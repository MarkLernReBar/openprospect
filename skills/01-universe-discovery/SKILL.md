---
name: 01-universe-discovery
description: >-
  Build a candidate account universe before enrichment by preferring
  authoritative registries and bulk files over open-web search, mining rosters
  and directory profile bridges, running throttle-safe local maps batches, and
  tracking distinct registrable domains to exhaustion.
---

# Universe discovery

Read [00-research-core](../00-research-core/SKILL.md) first. Emit the universal 6-status envelope and read `icp_contract.yaml` at call time before issuing any search or source load.

## Choose the lane from `universe_axis`

Check `universe_axis` in `icp_contract.yaml` before writing queries:

| `universe_axis` | Primary source (`SourcePort`) | Role of `SearchPort` |
| --- | --- | --- |
| `registry` | Government registries, licensing boards, regulator bulk files | Fill missing websites or fields the registry omits |
| `crm_backbone` | Existing CRM export or working spine | Supplement gaps; CRM access is the main constraint |
| `paid_file` | Licensed industry file loaded via `SourcePort` | Corroborate websites and active status only |
| `open_web` | Search-first templates, rosters, directory bridges, maps batches | Primary discovery lane |

Always test a new bulk registry or directory family with a small probe before running a full harvest. Record empty bulk probes in `caps.yaml` so later passes do not repeat them.

## Discover broadly, gate at adoption

Never gate discovery on prior corroboration. Running discovery on every candidate uncovers first-party websites for accounts that start with no domain. Put the strict same-entity and qualification gates at adoption (`02-identity-and-domain-binding` and `03-account-qualification`), not at discovery.

## High-yield discovery order

Run sources from highest domain yield per fetch to lowest:

1. **Public registries and bulk files (`SourcePort`).** Parse CSV, Parquet, JSON, or government filing exports deterministically. Never spend model calls parsing structured tables.
2. **Rosters and association directories (`FetchPort`).** One curated list or member directory page yields 10x to 30x more distinct domains per fetch than individual web searches.
3. **Directory profile pages and JSON-LD bridges (`SearchPort` + `FetchPort`).** Enumerate country or state index pages, read one company per profile, and extract `url` or `website` fields from JSON-LD when the origin allows fetching.
4. **Search-index-only directory expansion (`SearchPort` only).** When a directory host blocks direct HTTP scraping with 403 or challenge pages, do not retry fetches against that origin. Compile `QueryIntent(kind="directory_listing")` pinned on business name and local phone, read titles and FAQ snippets only, cap snippet-only claims at `medium` confidence, and fetch only the company's own first-party site once discovered.
5. **Throttle-safe maps batches (`SourcePort`).** Run local category-by-city queries one at a time with automatic stop rules when throttling appears.
6. **Template-by-place web search (`SearchPort`).** Cross 20 to 25 operator-intent phrasings with every target city, county, or region using `DialectProber` and `compile_query`.

Read [references/directory-and-maps.md](references/directory-and-maps.md) for search-index directory parsing, JSON-LD bridges, and maps throttle stop rules.

## Track distinct domains and exhaustion

Raw search hits inflate candidate counts by roughly 25x to 30x through repeated listings.

- Append every raw hit (`query`, `url`, `title`, `snippet`, `source`) to an append-only JSONL log.
- Deduplicate on normalized registrable domain (`normalize_domain`) at the handoff to stage 02.
- Compute new distinct domains per query continuously. When marginal yield collapses near zero, stop adding queries in that lane and switch source family (for example, move from web search to state licensing boards or maps batches).
- Label every no-website business honestly by normalized `name|region` or registry ID instead of discarding it as unresolved.

## Ceiling estimate

Compute reachable supply early in the run and record it in `caps.yaml`:

```text
reachable_accounts = sum_over_sources(distinct_domains * screen_pass_rate * page_pass_rate)
```

If reachable supply falls below `target_count`, report the arithmetic immediately instead of inflating raw hits or relaxing gates.

## Output and handoff

Emit one `Envelope` summarizing the discovery wave (`status: "resolved"` with distinct domain counts and artifact path in `value`, or `provider_failure` / `budget_exhausted` when stopped early). Hand off distinct domains and no-domain records to [02-identity-and-domain-binding](../02-identity-and-domain-binding/SKILL.md).

## Reference files

| File | Contents |
| --- | --- |
| [references/directory-and-maps.md](references/directory-and-maps.md) | Search-index directory expansion, JSON-LD bridge rules, and throttle-safe maps batch stop conditions |
