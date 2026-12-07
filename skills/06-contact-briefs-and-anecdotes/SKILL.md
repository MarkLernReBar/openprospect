---
name: 06-contact-briefs-and-anecdotes
description: >-
  Gather evidence-gated personal and professional anecdotes for a named contact
  with zero forced-fill and assemble composite prospect knowledge capsules from
  existing resolved envelopes without re-researching settled facts.
---

# Contact briefs and anecdotes

Read [00-research-core](../00-research-core/SKILL.md) first and load `icp_contract.yaml` at call time (`thresholds.same_entity`, `thresholds.anecdote_safety`, `rejected_anecdote_phrases`).

## Zero forced-fill rule

Never invent filler to hit a slot target. Instructions that forbid declining thin contacts or demand padding every anecdote slot cause fabricated personalization that destroys caller credibility on live calls.

- Emit **up to 3 personal** and **up to 3 professional** anecdotes (`0` to `6` total).
- Always report `slots_filled` honestly alongside `personal` and `professional` arrays.
- When public evidence for a contact is thin or ambiguous, emit `status: "held"` with `provenance.held_back = true` and `notes` stating the exact source rungs exhausted. Do not fabricate an opener.

## Cheapest-first anecdote source ladder

Climb the ladder from zero-fetch local data to targeted searches and stop once verified anecdotes cover the person well or the rung budget ends (full ladder in [references/anecdote-source-ladder.md](references/anecdote-source-ladder.md)):

1. **Banked `PageBank` provenance pages (0 fetches).** Reuse leadership bios, about pages, and press rooms already fetched in earlier stages.
2. **Company bios and press rooms (`FetchPort`).** Fetch the contact's bio page or company newsroom if not yet banked.
3. **Long-form interviews, podcasts, and webinars (`SearchPort`).** Compile `QueryIntent(kind="anecdote_angle")` via `DialectProber` for interviews, conference panels, and oral histories.
4. **Local and trade press, awards, and chamber profiles (`SearchPort`).** Regional business journals, trade publications, safety or quality awards, and board rosters.
5. **Education, credentials, and community leadership (`SearchPort`).** Alumni notes, association committees, volunteer boards, and published op-eds or job postings authored by the contact's team.
6. **Verified search snippets (`is_snippet: true`).** Accept a snippet without fetching only when the snippet states a concrete, unambiguous fact about this person at this company and carries the canonical source URL. Cap snippet-only anecdotes at `0.65` (`medium` confidence).

## Mandatory quality, identity, and safety gates

Every candidate anecdote must pass four checks before entering `value`:

1. **Same-entity check (`JudgePort`, `>= thresholds.same_entity`).** Confirm the article, podcast, or bio describes this specific contact at this specific company, not a namesake.
2. **Specificity and anti-blurb filter (code + `JudgePort >= 0.70`).**
   - Reject generic marketing copy matching `icp_contract.yaml` `rejected_anecdote_phrases` (`passionate about`, `dedicated to excellence`, `customer-first`, `results-driven`, `years of experience`, `trusted partner`).
   - Reject vanity stats such as LinkedIn follower or connection counts.
   - Prefer dated, concrete facts (`Expanded Toledo cold storage from 22 to 42 bays in 2025`) over vague labels (`Oversees operations`).
3. **Outbound safety check (`JudgePort`, `>= thresholds.anecdote_safety`, default `0.85`).** Exclude medical details, litigation, family tragedies, personal home addresses, or sensitive political/religious commentary unsuitable for professional outreach.
4. **Scope labeling.** If an anecdote describes a company milestone rather than a personal activity, set `scope: "company"`, tie it clearly to the person's role, and cap its confidence at `0.62`.

## Anecdote item schema

Store anecdotes as structured objects (never a single undifferentiated text blob) so downstream reporters and CRM loaders can count and audit every URL:

```json
{
	"value": "Finished the Glass City half marathon in April 2026 and serves on the Toledo Food Bank logistics committee.",
	"kind": "personal",
	"facet": "community_and_athletics",
	"scope": "person",
	"source_url": "https://toledofoodbank.example/board",
	"source_tier": "third_party_directory",
	"last_verified": "2026-12-07",
	"confidence": 0.86
}
```

## Composite Prospect Knowledge Capsule

When asked for a full prospect brief (knowledge capsule), **compose from existing resolved envelopes first**:

1. Read existing envelopes for domain binding (`02`), account qualification (`03`), decision-maker identity (`04`), verified channels (`05`), and anecdotes (`06`).
2. Run an atomic skill **only** to fill a missing gap. Never re-research settled fields from scratch; re-researching burns 4x to 5x the budget and produces briefs whose numbers contradict the account table.
3. Render six clean sections grounded strictly in cited envelopes:
   - Quick facts (name, current title, company, locality, tenure if evidenced, verified channels)
   - Account context (observed sizing metric, geography, qualification fit from `03`)
   - Role focus (evidenced responsibilities only)
   - Personal and professional anecdotes (with canonical URLs; omit empty categories honestly)
   - Conversation starters (derived strictly from cited anecdotes and account facts)
   - Open gaps (fields still `held` or `not_found`, never guessed)
4. Preserve child envelope citations in `evidence[]` so every claim remains auditable back to its source URL.

## Reference files

| File | Contents |
| --- | --- |
| [references/anecdote-source-ladder.md](references/anecdote-source-ladder.md) | Facet taxonomy, source ladder queries, anti-blurb reject list, safety gate criteria, and capsule assembly rules |
