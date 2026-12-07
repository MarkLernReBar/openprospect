# Directory bridges and throttle-safe maps batching

This reference defines two specialized discovery lanes used by `01-universe-discovery`: expanding blocked directories from search indexes and running local maps batches without triggering IP blocks.

## Search-index directory expansion

Some high-value business directories block automated page fetches with HTTP 403 or challenge walls while search engines already index their structured titles and FAQ snippets.

### Rules

1. Never retry `FetchPort` against a directory host known to block direct fetching. Spend calls on `SearchPort` only until you recover the business's own first-party website.
2. Parse known listing URL slugs (for example `/business/<slug>-<phone>`) without fetching the page.
3. Run at most three `QueryIntent(kind="directory_listing")` find queries, tightest first:
   - Name plus local phone
   - Name plus city
   - Directory path slug
4. Disambiguate on local phone first, then city and state in the title. If two listings remain plausible, emit `held` and describe both in `notes`.
5. Pin every follow-up expansion query with the accepted business name and phone so snippets cannot drift to unrelated listings.
6. Mark every field parsed solely from a snippet with `source_tier: "search_snippet"`, `is_snippet: true`, and `shows: "search snippet, page not retrieved: <quoted fact>"`. Cap snippet-only confidence at `0.65` (`medium`).
7. Normalize obfuscated emails printed with spaces (`elena @ northstarcold .example` becomes `elena@northstarcold.example`) only when adjacent to the named contact or listing phone.
8. Once a first-party website URL appears, stop querying the directory and fetch the company's own site via `FetchPort` to promote fields to `high` confidence.

## Directory JSON-LD bridge

When a directory host does allow fetching:

- Exclude the directory host itself as a website binding.
- Inspect `RetainedPage.json_ld` for `@type: Organization` or `LocalBusiness` entries carrying `url`, `sameAs`, `telephone`, and `address`.
- Pass the extracted first-party `url` into `02-identity-and-domain-binding` for two-key corroboration on the company's own domain.

## Throttle-safe maps batching

Maps scrapers often throttle silently by reporting zero places with an exit status of success. Enforce four stop rules in `SourcePort` (implemented in `maps_batch.py`):

| Stop rule | Trip condition | Default |
| --- | --- | --- |
| `slowdown` | Median of the last 20 place-page loads reaches 2.0x the persisted baseline median | `2.0x` |
| `failed_jobs` | 3 or more of the last 30 place-page loads failed | `3 / 30` |
| `zero_results` | 2 consecutive searches return 0 places | `2` |
| `failed_queries` | 2 consecutive searches fail or time out | `2` |

### Operating rules for maps batches

- Run only one batch per IP address at a time so concurrency stays deterministic.
- Persist the baseline median load time (first 20 place pages) in `state.json` so resumed runs catch throttling immediately.
- Deduplicate queries before starting and append every attempt to `manifest.jsonl`; on resume, skip only `ok` queries and retry `zero`, `partial`, `failed`, `timeout`, or `stopped`.
- Never enable scraper email-guessing flags (`-email`). Pass discovered websites to `02-identity-and-domain-binding` and `05-verified-channel-recovery` instead.
- Never report a `stopped` or `incomplete` batch as finished. Report completed count, active stop rule, and `remaining` queries explicitly.
