# Identifier harvest ladder and person guards

This reference details the ranked source ladder, token-window extraction algorithm, and anti-false-positive rules for `04-decision-maker-discovery`.

## Source harvest ladder

Work through record systems in order of measured bindings per 100 accounts before falling back to open-web search:

| Rank | Source family | `source_tier` | Notes |
| --- | --- | --- | --- |
| 1 | Trade and contractor licence boards | `authoritative_filing` | Highest precision when a board names a qualifying individual |
| 2 | Corporate business registries | `authoritative_filing` | Free machine-readable officer tables (state SOS, national registries) |
| 3 | Site JSON endpoints and mapped team pages | `first_party_page` | Query `/wp-json/wp/v2/pages` and `FetchPort.map_site`; skip sites with neither sitemap nor reachable team routes |
| 4 | Company-hosted PDFs (`/Author`, `/Title`) | `first_party_page` | Check metadata on brochures, catalogs, and technical sheets on the company domain |
| 5 | Permits, UCC, and trademark filings | `authoritative_filing` | Public records keyed by street address or brand mark |
| 6 | Public profile search (`SearchPort`) | `third_party_directory` / `search_snippet` | Run parallel `QueryIntent(kind="company_people")` and `person_profile` ladders |
| 7 | Phone reverse-listing lookup | `third_party_directory` | Requires exact local phone match plus matching firm name; ignore shared switchboards |
| 8 | Web archives (Wayback CDX) | `historical_archive` | Lead generation only; never admit as current employment without live confirmation |

## Token-window team page parser

Flattened HTML and Markdown team pages often concatenate cards into `Elena Vance VP Operations Marcus Patel Plant Manager` with no punctuation delimiter. Avoid greedy regexes across newlines.

1. Tokenize text into words while preserving case and line boundaries.
2. Locate title-trigger tokens (`owner`, `president`, `ceo`, `chief`, `founder`, `principal`, `managing`, `director`, `vp`, `vice`, `head`, `general`, `operations`, `production`, `sales`, `growth`, `partner`).
3. **Extract name:** Walk backwards from the trigger up to 3 capitalized tokens. Stop immediately at any navigation word, org noun, or prior title trigger (`team`, `leadership`, `about`, `founders`, `group`, `partners`, `solutions`, `services`).
4. **Extract title:** Walk forwards up to 4 tokens starting at the trigger. Stop if the next token begins a new capitalized personal name or a new independent title trigger.
5. **Reject noise candidates:** Drop any candidate where:
   - A name token appears in the org or press-release stopword set (`announces`, `acquires`, `press`, `release`, `newswire`, `holdings`, `capital`, `equity`, `llc`, `inc`, `card`, `backed`, `contact`).
   - Any name token contains digits, is all-uppercase (excluding 2-letter initials like `AJ`), or contains commas.
   - The candidate fails the given-name prior AND is not inside a structured `Name | Title` table or card element.
   - The surrounding 160-character window contains testimonial or quote markers (`"`, `said`, `client`, `customer`, `testimonial`, `review`, `by `).

## Locality-tightened registry matching

When joining an account against a corporate registry or licence board:

- **City plus state/province available:** Address or city filters out coincidental name matches.
- **State/province only:** Tighten name matching to compact-string equality (spaces, punctuation, and legal suffixes stripped) or exact equality on at least two distinctive identity tokens.
- **Multiple active filings match:** Emit `status: "held"` rather than picking one arbitrarily.
- **Never infer state from phone area code alone as an identity proof.** Mobile portability and multi-state offices cause area codes to cross state lines.

## Common failure modes

| Symptom | Cause | Required fix |
| --- | --- | --- |
| Customers imported as company owners | Testimonial quote mentions `"Owner of X"` | Enable praise and quotation-window rejection; record `praise_quote_not_employment` |
| Every person gets the next person's title | Regex pairs name to title on the line below | Restrict pairing to same cell, same line, or title below name strictly inside one card |
| Company names enter as people | Two-token capitalized heuristic without prior | Enforce given-name prior plus org-word blocklist |
| Foreign namesake bound at `0.96` | `person_at_firm` ran without `same_firm` | Require `same_firm >= thresholds.same_entity` with explicit country/locality false criteria |
| Prior rejected candidate reappears | Refusals discarded between passes | Write `RefusalReceipt` to `IdentifierSpine` and check `evaluate_binding` before every accept |
