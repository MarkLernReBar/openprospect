# Anecdote source ladder and capsule assembly

This reference defines the facet taxonomy, safety criteria, reject patterns, and composite assembly rules for `06-contact-briefs-and-anecdotes`.

## Personal and professional facet taxonomy

Avoid repeating the same facet across personal and professional arrays for one contact.

### Personal facets

- `education_and_alumni`: degrees, university alumni spotlights, thesis records, teaching or adjunct roles
- `community_and_service`: nonprofit boards, civic committees, local food banks, youth coaching, volunteer initiatives
- `athletics_and_hobbies`: published race results, clubs, outdoor expeditions, public hobby groups
- `interviews_and_speaking`: podcast appearances, conference panels, local press profiles, op-eds
- `awards_and_recognition`: industry awards, regional business honors, community service recognition

### Professional facets

- `operational_metrics`: dated expansions, fleet or facility additions, throughput milestones (always include `as of <date>`)
- `hiring_and_team_growth`: specific role openings showing new initiatives or first-time hires
- `tools_and_systems`: software, ERP, compliance, or automation stack named in job posts or vendor case studies
- `associations_and_committees`: trade-body chapters, standards boards, safety councils
- `founder_and_tenure_context`: generational ownership, acquisition notes, career transitions

## Source ladder and `QueryIntent` angles

Run `QueryIntent(kind="anecdote_angle")` compiled via `DialectProber` across targeted topic angles rather than repeating one broad query:

1. `topic: "podcast interview"`
2. `topic: "award board committee"`
3. `topic: "conference speaker panel"`
4. `topic: "hiring expansion facility"`

Switch angle immediately when a rung returns no hits. Cap total searches plus fetches per contact inside the run's meter budget.

## Anti-blurb and safety reject criteria

Drop any candidate anecdote that fails either check:

- **Template blurb check (deterministic):** Reject statements built around phrases in `icp_contract.yaml` `rejected_anecdote_phrases` (`passionate about`, `dedicated to excellence`, `customer-first`, `results-driven`, `years of experience`, `trusted partner`), generic job-description restatements, or LinkedIn connection counts.
- **Safety judgment (`JudgePort`, `anecdote_safety >= 0.85`):**
  - `true` criterion: Fact is publicly intended for professional or community visibility (conference bio, trade press, nonprofit board, race result, company announcement) and safe for a sales rep to mention respectfully.
  - `false` criterion: Fact comes from private personal life, obituaries, medical or family hardship, legal disputes, home real-estate listings, political or religious controversy, or unverified gossip.

## Composite capsule consistency rule

A Prospect Knowledge Capsule never invents a second opinion on facts already resolved by atomic skills:

1. Copy observed sizing metrics, qualification flags, and verified channels verbatim from upstream envelopes.
2. Keep `estimated_value` clearly labeled as an estimate if an upstream envelope used `method: "estimated"`.
3. If an upstream envelope is `held` or `not_found`, list that item under Open gaps instead of guessing a replacement.
4. Deduplicate `evidence[]` by canonical URL while preserving every cited `quote_sha256` and `page_sha256`.
