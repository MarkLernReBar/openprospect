# Search dialects and semantic query compilation

Search engines do not share one query grammar. Sending operator syntax to a bag-of-words or neural search index does not raise an error; the operators become literal tokens and return plausible noise.

`openprospect` separates **what you want to find** (`QueryIntent`) from **how a provider expects queries** (`dialect_a` vs `dialect_b`).

## Runtime detection (`DialectProber`)

Before running content searches against a `SearchPort`:

1. Check `providers.yaml` (`search.dialect: auto | dialect_a | dialect_b`) and `search_port.dialect_hint`.
2. When `auto`, `DialectProber.detect(search_port)` runs one probe per provider session:
   ```text
   site:iana.org "example domains"
   ```
3. If `outcome.status == "ok"` and at least half of returned hits have host `iana.org` or `*.iana.org`, cache `dialect_a`.
4. Otherwise cache `dialect_b` as the safe fallback.
5. Record the resolved dialect in `envelope.provenance["dialect"]`.

## Dialect rules

### Dialect A (operator-capable)

- Supports `site:`, exact quoted phrases, and clean boolean groups when needed.
- Never nest complex parenthesized `OR` groups with `site:` on providers that drop empty results on complex boolean trees; issue separate simple queries in parallel instead.

### Dialect B (bag-of-words or neural)

- Lowercase alphanumeric tokens only (`sanitize_bow_tokens`).
- 3 to 7 tokens maximum; zero quotes, zero `site:`, zero boolean keywords (`AND`, `OR`, `NOT`).
- Place the most distinctive token first. A registrable domain stem (`northstarcold` via `extract_domain_stem`) outranks generic industry words.

## Nine `QueryIntent` kinds

Every skill declares one of the nine `QueryIntentKind` values in `src/openprospect/dialect.py`. The table shows how `compile_query` renders each intent for a synthetic subject (`Elena Vance`, `VP Operations`, `Northstar Cold Storage`, `northstarcold.example`, `Toledo`, `OH`, `419-555-0142`):

| `QueryIntentKind` | Dialect A output | Dialect B output |
| --- | --- | --- |
| `person_profile` | `site:linkedin.com/in "Elena Vance" "Northstar Cold Storage" "VP Operations"` | `northstarcold elena vance northstar cold storage linkedin` |
| `company_people` | `site:linkedin.com/in "Northstar Cold Storage" "VP Operations" "Toledo"` | `northstarcold northstar cold storage vp operations linkedin` |
| `website_phone` | `"419-555-0142" "Northstar Cold Storage" "Toledo"` | `4195550142 northstar cold storage toledo oh` |
| `website_name_locality` | `"Northstar Cold Storage" "Toledo" "OH"` | `northstar cold storage toledo oh` |
| `website_official` | `"Northstar Cold Storage" official website "Toledo" "OH"` | `northstar cold storage toledo oh official website` |
| `email_pattern` | `"@northstarcold.example" "Northstar Cold Storage" email` | `northstarcold northstarcold example email contact northstar` |
| `published_email` | `site:northstarcold.example "Elena Vance" "@northstarcold.example"` | `northstarcold elena vance email contact` |
| `anecdote_angle` | `"Elena Vance" "Northstar Cold Storage" (podcast OR interview OR award OR board)` | `elena vance northstar cold storage interview award podcast` |
| `directory_listing` | `site:allbiz.com "Northstar Cold Storage" "Toledo" "OH"` | `northstar cold storage toledo oh allbiz` |

## Query ladder and parallel discipline

`compile_ladder(intent, dialect)` produces an ordered list from highest precision to safe fallback:

1. Start at rung 1 and stop immediately once the skill's early-stop gate clears.
2. When a skill specifies two independent strategies (for example `website_phone` and `website_name_locality`, or `person_profile` with company vs domain stem), run them in parallel so you can detect same-name collisions side by side.
3. If rungs 1 to 3 return zero recognizable hits, inspect input quality (misspelled surname, wrong legal name, missing locality) before spending extra searches.
4. Distinguish `SearchOutcome.status == "empty_verified"` (real zero results) from `challenge`, `rate_limited`, or `provider_error` (retryable transport failure -> `provider_failure`).
