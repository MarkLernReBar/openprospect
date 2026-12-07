# Alignment judgment packets and generic token filters

This reference defines the exact `JudgePort` alignment packet, generic-token filtering rules, and reverse-lookup exclusion lists for `02-identity-and-domain-binding`.

## Alignment `QuestionSpec` batch shape

When deterministic checks leave a candidate ambiguous, evaluate a batch of pairs (up to `judge.batch_size`, default 50) using `JudgePort.judge_batch`.

Each item in `items` must supply enough context to separate same-name collisions:

```json
{
	"id": "pair_0",
	"target": {
		"name": "Northstar Cold Storage",
		"domain": "northstarcold.example",
		"region": "Ohio, US",
		"industry": "cold storage warehousing",
		"phone": "+14195550142"
	},
	"candidate": {
		"name": "Northstar Logistics Group",
		"domain": "northstarlogistics.example",
		"title": "Northstar Logistics Group - Freight Brokerage Ontario",
		"region": "Ontario, CA",
		"industry": "freight brokerage",
		"phone": "+14165550199"
	}
}
```

Ask one ordinal question and three companion binary questions per pair, naming the pair index in each question key so batch responses stay isolated:

| Question key | `kind` | Purpose |
| --- | --- | --- |
| `same_entity_0` | `ordinal` | Five-level scale from "Different entities entirely" to "Certainly the same entity" |
| `region_agrees_0` | `binary` | True only when both records operate in the same country and region |
| `industry_agrees_0` | `binary` | True only when both records describe the same line of business |
| `host_is_own_property_0` | `binary` | True for the target's own website; false for directories, review sites, marketplaces, social pages, or unrelated namesakes |

### Decision rule in code

```text
mass = sum(probabilities[level] for level in ("probably_same", "certainly_same"))
if mass >= thresholds.same_entity and verdict.confidence >= 0.55 and host_is_own_property >= 0.70:
    accept binding
elif mass <= 0.20:
    reject and record RefusalReceipt(reason="same_name_different_firm")
else:
    emit status="held" and report which companion field disagreed
```

Read probability mass, never a rounded mean score. Always attach companion disagreements in `notes` (for example, `name matches, region and industry disagree`).

### Adversarial page text caveat

Page `<title>` and meta descriptions are third-party attacker-controlled text. Never accept a title-only brand claim without corroborating host, redirect, phone, or filing evidence.

## Generic token filters for distinctive name matching

A website binding fails whenever a shared generic, vertical, or geographic word passes as a "distinctive" company name token. Always combine `icp_contract.yaml` `generic_tokens` with four classes:

1. **Legal forms:** `inc`, `llc`, `llp`, `lp`, `ltd`, `limited`, `corp`, `corporation`, `pc`, `pllc`, `pa`, `plc`, `co`, `company`, `dba`, `gmbh`, `pty`.
2. **Corporate and sector nouns:** `group`, `partners`, `associates`, `solutions`, `services`, `service`, `systems`, `management`, `holdings`, `enterprises`, `consulting`, `industries`, `logistics`, `supply`, `center`, `clinic`, `institute`, `medical`, `health`, `care`, `practice`, `family`, `community`, `hospital`, `commercial`, `industrial`.
3. **Vertical specialty nouns:** Extend per campaign in `icp_contract.yaml` `generic_tokens` with every common trade or specialty word in that industry (for example, `mechanical`, `refrigeration`, `cold`, `storage`, `imaging`, `dental`, `freight`, `trucking`, `roofing`, `plumbing`, `hospitality`, `rentals`).
4. **Institution and geography words:** `national`, `american`, `regional`, `metro`, `county`, `parish`, `city`, `town`, `state`, `central`, `north`, `south`, `east`, `west`, `valley`, `lake`, `river`, `creek`, `park`, `hill`, `bay`, `harbor`, `heights`, `saint`, `st`, `mercy`, `first`, `best`, `premier`, `elite`, `apex`, `summit`.

If stripping these classes leaves zero distinctive tokens, do not bind on name tokens alone. Require an authoritative filing edge or exact local phone plus full legal-name match in the page heading.

## Non-binding hosts to drop

Filter these host classes out of website-binding candidates (use them only as JSON-LD bridges where permitted):

- Reverse phone lookup and people-scraper sites (`thisnumber`, `callersmart`, `truthfinder`, `whitepages`, `spokeo`, `golocal247`, `yellowpages`, `superpages`).
- Social and review platforms (`linkedin.com`, `facebook.com`, `instagram.com`, `x.com`, `twitter.com`, `youtube.com`, `yelp.com`, `bbb.org`, `mapquest.com`, `glassdoor.com`, `indeed.com`, `wikipedia.org`).
- Business and contact directories (`opencorporates`, `bizapedia`, `dnb.com`, `zoominfo`, `rocketreach`, `apollo.io`, `hunter.io`, `signalhire`, `contactout`, `lusha`, `crunchbase`).

## Entity resolution is not document deduplication

Never collapse distinct search hits about the same company on different domains during retrieval ranking; source diversity helps corroboration. Handle document deduplication deterministically via `canonicalize_url` and page `sha256` hashes before considering any pairwise check.
