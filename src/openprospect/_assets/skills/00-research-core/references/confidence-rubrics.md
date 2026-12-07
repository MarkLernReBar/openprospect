# Confidence rubrics

Look up `confidence` from the table that matches the evidence you hold. When two rows apply, select the lower score. Never invent a number from intuition.

Bands are fixed across all skills (`band_for_confidence` in `src/openprospect/contracts.py`):

| Band | Range | Downstream rule |
| --- | --- | --- |
| `high` | `0.85` to `1.00` | Safe to write automatically when contract gates pass |
| `medium` | `0.60` to `0.84` | Safe to write with spot-check flag or secondary tier label |
| `low` | `0.01` to `0.59` | Hold from primary client-visible fields; review or keep internal |
| `none` | `0.00` | Mandatory for `not_found`, `insufficient_input`, `provider_failure`, `budget_exhausted` |

## Domain binding (`02-identity-and-domain-binding`)

| Evidence held | Method | Confidence |
| --- | --- | --- |
| Authoritative filing links exact domain to legal entity | `explicit` | `0.95` |
| Distinctive name token in page title/heading plus local phone AND matching domain stem | `corroborated` | `0.92` |
| Distinctive name token in page title/heading plus local phone or registry ID | `corroborated` | `0.86` |
| Redirect chain (301/302) from verified legacy domain to new domain | `corroborated` | `0.90` |
| Directory JSON-LD `url` field confirmed by one key on fetched first-party page | `corroborated` | `0.80` |
| Name token in body only, or locality-only match with no phone/ID | Do not bind | Emit `held` |

## Sizing metrics and qualification (`03-account-qualification`)

| Evidence held | Method | Confidence |
| --- | --- | --- |
| Two independent sources agree within 10% | `corroborated` | `0.92` |
| First-party page states exact figure adjacent to sizing noun and clears meaning judge | `explicit` | `0.88` |
| Third-party directory states figure with clear date | `explicit` | `0.80` |
| Two sources disagree by more than 25% | `explicit` | `0.60` (keep lower value, log conflict in `notes`) |
| Deterministic count of individual listing URLs on first-party index (proxy floor) | `estimated` | `0.55` (in `estimated_value`) |
| Counted bios or proxy multiplied by a stated factor | `estimated` | `0.45` (in `estimated_value`) |

Hard cap: `method == "estimated"` never exceeds `0.59`.

## Decision-maker identity (`04-decision-maker-discovery`)

| Evidence held | Method | Confidence |
| --- | --- | --- |
| Authoritative licence or business registry filing names person and officer role | `explicit` | `0.95` |
| Company team or leadership page fetched; name and title appear together | `explicit` | `0.93` |
| Public profile fetched; name, current company (no end date), and title match | `explicit` | `0.92` |
| Company press release names person with current title | `explicit` | `0.88` |
| Search snippet only; name, company, and title appear together | `explicit` | `0.65` |
| Search snippet only; name and company match, no title | `explicit` | `0.62` |
| PDF `/Author` metadata on company domain with matching firm context | `corroborated` | `0.70` |
| Name match only, or Wayback archive only | Do not emit live | Emit `held` or `not_found` |

Subtract `0.05` for an undated source, a loose company-name match, or a common name with three or more collisions in the same industry.

## Verified channels (`05-verified-channel-recovery`)

| Evidence held | Method | Confidence |
| --- | --- | --- |
| Full email printed verbatim on `first_party_page` and `VerifyPort` returns `valid` | `explicit` | `0.98` |
| Full email printed verbatim on `first_party_page` (`published_exact`), verifier unavailable or catch-all | `explicit` | `0.88` |
| Learned domain pattern (`>= 2` coworkers) + employment proof + non-catch-all `valid` | `inferred` | `0.92` |
| Learned domain pattern (`>= 2` coworkers) + employment proof + catch-all domain (`accept_catch_all: true`) | `inferred` | `0.68` (label `pattern_verified`, never `verified`) |
| Pattern from single coworker sample, or `invalid`/`unknown`/`risky` without policy approval | Do not resolve | Emit `held` or `not_found` |

## Contact anecdotes (`06-contact-briefs-and-anecdotes`)

Score each anecdote individually; set envelope `confidence` to the mean of emitted anecdotes:

| Evidence held | Confidence |
| --- | --- |
| Retrieved first-party or interview page authored by or about the person | `0.90` |
| Retrieved local or trade article clearly identifying the person at the company | `0.86` |
| Unfetched search snippet clearly identifying the person at the company | `0.65` |
| Verified company-level fact clearly owned by the person's role (labeled company-level) | `0.62` |
| Same-name person with no company corroborator, or generic marketing copy | Drop anecdote |
