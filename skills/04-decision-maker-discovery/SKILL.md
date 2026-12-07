---
name: 04-decision-maker-discovery
description: >-
  Discover and bind named decision-makers to target accounts by joining
  identifiers across licensing boards, business registries, site JSON APIs,
  mapped team pages, PDF metadata, and public profiles while enforcing person
  guards, dual same_firm plus person_at_firm judgment, and terminal end dates.
---

# Decision-maker discovery

Read [00-research-core](../00-research-core/SKILL.md) first and load `icp_contract.yaml` at call time (`contacts.decision_maker_titles`, `contacts.require_same_page_name_and_title`, `thresholds.same_entity`, `thresholds.person_at_firm`).

## Never claim a company has no person

Every operating firm has an owner, officer, principal, or licence qualifier. When your sources return nobody, emit `status: "not_found"` or `status: "held"` listing the exact source families exhausted and the ones still untried. Never write a false ceiling claiming no human exists at the firm.

## Step 1. Mine banked pages before searching

Before calling `SearchPort` or fetching new URLs:

1. Read already-banked `PageBank` pages for the account.
2. Extract embedded public profile links (`linkedin.com/in/<slug>`, `linkedin.com/company/<slug>`) and author credits already captured during qualification.
3. Check the `IdentifierSpine` for existing `phone`, `address`, `registry_id`, and `entity_name` edges to join against record systems.

## Step 2. Run the identifier harvest ladder

Work down the source families from highest structured yield to lowest (full detail in [references/identifier-harvest-ladder.md](references/identifier-harvest-ladder.md)):

1. **Trade and contractor licensing boards (`SourcePort`, `authoritative_filing`).** Highest precision whenever the vertical requires a named qualifying individual.
2. **Government business registries (`SourcePort`, `authoritative_filing`).** State, provincial, or national corporate filings naming officers and directors.
3. **Site JSON APIs and mapped team pages (`FetchPort`).** Check `/wp-json/wp/v2/pages` and `FetchPort.map_site(url, filter_regex="team|people|leadership|about|staff|management|founders|contact")` instead of guessing `/team` paths. Skip sites that lack both a sitemap and reachable team links once confirmed.
4. **PDF metadata (`FetchPort`).** Extract `/Author` and `/Title` fields from company-hosted brochures, specs, or compliance PDFs.
5. **Permits, UCC filings, and trademark records (`SourcePort`).** Public filings keyed by address or mark.
6. **Public profile search (`SearchPort`).** Run `QueryIntent(kind="company_people")` and `QueryIntent(kind="person_profile")` compiled via `DialectProber` for your active search dialect.
7. **Web archives (`historical_archive`).** Use only as a lead to verify live elsewhere. Archive pages never establish current employment.

## Step 3. Enforce deterministic person and title guards

Team pages and press releases generate high-confidence false positives without strict structural guards:

- **Token-window extraction on flattened team text.** Walk backwards from a title trigger word (`owner`, `president`, `ceo`, `vp`, `director`, `manager`, `founder`, `partner`, `head`) collecting 2 to 3 capitalized tokens while stopping at role or navigation stopwords; walk forwards up to 4 tokens for the title. Strip parenthetical aliases before validation.
- **Same-line or line-above title binding.** Bind a title only to a name in the same cell, on the same line, or directly above it. Never bind a title to the line below.
- **Given-name prior with structured-cell exemption.** Reject company names, press-wire headers, and UI strings (`PR Newswire`, `Debit Card`, `Managing Director`) using a given-name prior and org/verb stopword blocklist. Allow uncommon or non-Anglo names when they sit inside a clean structured `Name | Title` cell.
- **Praise and testimonial guard.** Reject quotes praising the company (`"Great work," Alex Kim, Owner of Harbor Mechanical`) and `By <name>` guest-post lines. Record `RefusalReceipt(reason="praise_quote_not_employment")`.
- **Demo-template roster guard.** Reject entire team pages when staff addresses use a placeholder template domain or stock persona names.
- **Same-page rule.** When `contacts.require_same_page_name_and_title` is `true`, admit a title only when name and title appear on the same retained page. Never infer or guess a missing title.

## Step 4. Public profile slug matching

When resolving a public profile via `SearchPort`:

- Require **both** the person's last name in the `/in/<slug>` segment AND a firm token (or domain stem) in the result title or snippet -> label `verified`.
- Last name in slug only (no firm match) -> label `fuzzy` and mark `held`; never write as verified.
- Never construct or guess a profile slug from a person's name.
- Public search snippets rarely show full current titles or end dates; fetch or corroborate the role on first-party sources before relying on it.
- Treat any explicit end date on a role as a terminal departure.

## Step 5. Dual `JudgePort` adjudication

Never let `JudgePort` invent a name or title. Batch ambiguous candidate snippets (up to `judge.batch_size`, default 50) with **two mandatory binary questions**:

1. `same_firm`: Do the source record and target account describe the same firm, including matching country and locality? Gate at `>= thresholds.same_entity` (`0.85` to `0.90`).
2. `person_at_firm`: Does the verbatim snippet place this specific named person in a current role at that firm? Gate at `>= thresholds.person_at_firm` (`0.75`).

Never skip `same_firm` even when `person_at_firm` scores `0.97`. A namesake company in another state or country will pass `person_at_firm` cleanly while failing `same_firm`.

## Output requirements

For every bound decision-maker, populate `value` with `full_name`, `title` (or `null` when unpublished), `title_source` (canonical URL stating the title), `profile_url` (or `null`), `profile_match_status` (`verified`, `fuzzy`, or `none`), and attach `evidence[]` plus any `refusals[]` persisted to `IdentifierSpine`.

## Reference files

| File | Contents |
| --- | --- |
| [references/identifier-harvest-ladder.md](references/identifier-harvest-ladder.md) | Source harvest priority, token-window parser mechanics, locality-tightened matching, and failure modes |
