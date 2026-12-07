# Evidence rules

Evidence is a retrieved page or authoritative record that displays the claim. Reasoning, guesses, and search-results index pages are not evidence.

## Five source tiers

Every `EvidenceItem` declares one `source_tier` from `src/openprospect/contracts.py`:

| Tier | Definition | Trust rules |
| --- | --- | --- |
| `authoritative_filing` | Government business registry, state or national licensing board, regulator filing, tax or carrier registry | One authoritative edge suffices to bind identity on the Identifier Spine |
| `first_party_page` | Retrieved page on the subject company's own website, official press room, or the person's own public profile | Supports `explicit` claims up to `high` confidence |
| `third_party_directory` | Independent trade publication, association roster, chamber listing, podcast page, or vetted business directory | Requires concrete quoted facts; two independent sources raise confidence |
| `search_snippet` | Unfetched search engine title and snippet (`is_snippet: true`) | Must say `search snippet, page not retrieved` in `shows`; capped at `confidence <= 0.65` |
| `historical_archive` | Web archive snapshot such as Wayback CDX | Capped at `confidence <= 0.59`; never proves current employment or live ownership |

## URL canonicalization

Pass every URL through `canonicalize_url` before storing it in `evidence[]` or `PageBank`:

1. Keep only `http` or `https` URLs with a valid hostname (prefer `https` when equivalent).
2. Lowercase scheme and hostname, strip default ports (`:80`, `:443`), and drop URL fragments (`#...`).
3. Remove tracking query parameters: `utm_*`, `fbclid`, `gclid`, `dclid`, `msclkid`, `mc_cid`, `mc_eid`, `trk`, `trkinfo`, `ref`, `ref_src`, `igshid`, `yclid`.
4. Sort remaining load-bearing query parameters (such as `?id=123`) deterministically.
5. Normalize LinkedIn personal URLs to `https://www.linkedin.com/in/<slug>` with no locale subdomain and no trailing slash.

## Enforcing `source_policy`

Read `source_policy` from `icp_contract.yaml` before citing third-party contact or email-pattern directories:

- `first_party_only`: Never cite third-party contact databases or email-pattern directories as evidence, even when they rank first in search results. Only `authoritative_filing`, `first_party_page`, and independent editorial or association pages qualify.
- `allow_pattern_directories`: Third-party pattern directories may serve only as Proof-1 pattern evidence when the page prints a concrete formatted example. Gated pages that hide the example behind a login are never evidence. A pattern-directory entry still requires separate current employment proof and live `VerifyPort` confirmation before writing a verified mailbox.

## Employment proof and terminal end dates

When a skill must prove a person currently works at a company, accept only:

- The company's own team, leadership, about, or press page retrieved via `FetchPort`.
- An authoritative officer or licence filing naming the person at the legal entity.
- A public profile listing the company as current with no end date.
- A recent conference bio or association roster naming the person at the company.

**End dates are terminal.** If a profile or snippet shows a bounded date range such as `VP Operations, Northstar Cold Storage, Mar 2022 to Aug 2025`, treat that person as departed. Never read the top-listed role as current when it carries an end date.

## Freshness and same-name disambiguation

- Volatile facts (titles, headcount, tools, inventory counts) older than 18 months require recent corroboration or a confidence-band drop.
- Stable facts (education, founding year, past awards) rarely decay.
- Name alone never binds a person. Require at least one independent corroborator: company, domain, locality, title cluster, or shared filing ID. Two unresolved same-name candidates produce `held` or `not_found` with both candidates recorded in `notes`.

## Refusal reasons

Persist every rejected binding as a `RefusalReceipt` using `RefusalReason` from `src/openprospect/contracts.py`:

- `same_name_different_firm`
- `toll_free_switchboard`
- `catch_all_domain`
- `front_desk_only`
- `praise_quote_not_employment`
- `directory_domain_only`
- `insufficient_independent_keys`
- `stale_historical_archive`
- `unverified_email_pattern`
- `generic_brand_collision`
- `other`

Never silently drop a refusal. Recording refusals on the Identifier Spine stops later stages from re-admitting a previously rejected candidate.
