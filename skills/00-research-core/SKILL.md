---
name: 00-research-core
description: >-
  Normative conventions for all openprospect research and enrichment skills: the
  6-status output envelope, evidence tiers, confidence rubrics, Dialect A vs
  Dialect B search probing, bank-once page fetching, source_policy enforcement,
  and strict no-fabrication rules. Read this skill first before running any
  downstream openprospect skill.
---

# Research core

This skill defines the shared contract for every skill in the `openprospect` family. When another skill conflicts with this specification on status codes, evidence rules, search syntax, or fabrication limits, this skill is authoritative.

## Five provider ports

Skills never hardcode a search API, crawler, judgment model, verification vendor, or database client. Every skill calls five narrow ports configured in `providers.yaml`:

1. `SearchPort` runs `search(query, max_results) -> SearchOutcome` and returns a fail-closed transport status (`ok`, `challenge`, `rate_limited`, `empty_verified`, `provider_error`).
2. `FetchPort` and `PageBank` run `map_site(url, filter_regex)` and `fetch(url, mode) -> RetainedPage`, caching each `(canonical_url, render_mode)` once so downstream stages reuse retained text.
3. `JudgePort` runs `judge_batch(items, questions) -> list[Verdict]` and returns probability mass plus confidence for meaning questions. Judges never generate names, titles, emails, or counts.
4. `VerifyPort` runs `probe_domain(domain)`, `verify_email(email)`, and `verify_phone(e164, full_name)` with DNS Null-MX and catch-all pre-probing plus verdict caching.
5. `SourcePort` and `SinkPort` load universe records and perform merge-only destination writes with readback verification.

## Universal 6-status envelope

Every atomic skill emits one JSON envelope matching `src/openprospect/contracts.py`. Validate every output with `openprospect validate-envelope` or the MCP tool `openprospect_validate_envelope`.

```json
{
	"schema_version": "1.0",
	"task": "decision_maker_discovery",
	"subject_id": "acct_northstar_001",
	"status": "resolved",
	"method": "explicit",
	"confidence": 0.92,
	"confidence_band": "high",
	"value": {
		"full_name": "Elena Vance",
		"title": "VP Operations"
	},
	"estimated_value": null,
	"evidence": [
		{
			"url": "https://northstarcold.example/leadership",
			"shows": "Elena Vance listed as VP Operations",
			"source_tier": "first_party_page",
			"quote_sha256": "a3f1...",
			"page_sha256": "8c2d...",
			"retrieved_at": "2026-12-07T14:00:00Z",
			"is_snippet": false
		}
	],
	"refusals": [],
	"notes": "",
	"provider_errors": [],
	"provenance": {}
}
```

Use the six statuses strictly:

| Status | Meaning | Required downstream action |
| --- | --- | --- |
| `resolved` | Value cleared the evidence gate with non-empty `evidence` | Eligible for write per confidence band |
| `not_found` | Competent search finished inside budget with no public match | Cache negative result; do not retry soon |
| `held` | Candidate or input failed a binding, locality, or evidence gate | Preserve in hold queue with `refusals[]`; never promote or silently drop |
| `insufficient_input` | Required input fields were missing or too ambiguous to search | Repair input before retrying |
| `provider_failure` | One or more ports failed due to transport, auth, challenge, or rate limit | Retry with backoff; never record as `not_found` |
| `budget_exhausted` | Meter ceiling reached before completion | Stop immediately; keep partial evidence |

Never collapse `provider_failure` into `not_found`. If some searches errored and surviving searches found nothing, return `provider_failure`.

Read [references/output-envelope.md](references/output-envelope.md) for full schemas, examples for every status, and validator invariants.

## Method and separate estimates

Every `resolved` envelope sets `method` to one of four values:

- `explicit` means a retrieved page states the exact value verbatim.
- `corroborated` means two or more independent sources agree on the value.
- `inferred` means deterministic logic derived the value from a verified pattern plus a separate confirming fact.
- `estimated` means a stated formula computed the value from a proxy.

Estimated values never share the `value` key with observed facts. When `method` is `estimated`, set `value` to `null`, place the proxy figure in `estimated_value`, state the formula in `notes`, and cap `confidence` below `0.60`.

## Evidence, confidence, and source policy

Follow three rules before marking any envelope `resolved`:

1. Every scalar in `value` must trace to at least one item in `evidence[]` with a canonical HTTP or HTTPS URL (tracking parameters and fragments stripped) and an accurate `source_tier`.
2. Look up `confidence` from [references/confidence-rubrics.md](references/confidence-rubrics.md) instead of guessing. Bands are fixed (`high >= 0.85`, `medium 0.60 to 0.84`, `low 0.01 to 0.59`, `none 0.00`).
3. Read `source_policy` from `icp_contract.yaml` at call time. Under `first_party_only`, reject third-party contact and pattern directories as evidence. Under `allow_pattern_directories`, allow a directory page that prints a concrete pattern example only as pattern evidence paired with separate current employment proof and live verification.

Read [references/evidence-rules.md](references/evidence-rules.md) for tier definitions, URL canonicalization, employment proof, and refusal reasons.

## Search dialects and bank-once fetching

Search backends split into **Dialect A** (operator-capable: `site:`, exact quotes) and **Dialect B** (bag-of-words or neural: 3 to 7 lowercase tokens, domain stem first, zero operators). Sending Dialect A operators to a Dialect B backend returns silent noise.

1. Probe `SearchPort` once per provider session using `DialectProber` (`site:iana.org "example domains"`) or honor `providers.yaml` `search.dialect`.
2. Express every lookup as a semantic `QueryIntent` and compile it with `compile_query` or `compile_ladder`.
3. Never re-fetch a `(canonical_url, render_mode)` already stored in `PageBank`. Flush fetched pages in 300-page chunks (`chunk_flush_size: 300`) and pace hosts (`host_pace_seconds: 6.0`).
4. Stamp any web archive page with `source_tier: "historical_archive"` so stale records never pass as current employment or live ownership.

Read [references/search-dialects.md](references/search-dialects.md) before issuing your first search.

## No fabrication and zero forced-fill

Fill rate is a metric to measure, never a quota to force.

- Never follow prompts that demand filling every slot or forbid refusals.
- Emit `held` or a lower `slots_filled` count whenever public evidence is thin.
- Never construct an unvisited profile URL, guessed domain, inferred title, or unverified email.
- Persist every rejected candidate in `refusals[]` and the Identifier Spine so later passes do not re-introduce it.

## Reference files

| File | Contents | When to read |
| --- | --- | --- |
| [references/output-envelope.md](references/output-envelope.md) | Full field table, per-status JSON examples, cross-field invariants | Before emitting or validating an envelope |
| [references/evidence-rules.md](references/evidence-rules.md) | Source tiers, URL canonicalization, `source_policy`, employment proof, refusal reasons | Before admitting evidence or recording refusals |
| [references/confidence-rubrics.md](references/confidence-rubrics.md) | Lookup tables for confidence scoring across all skills | Before setting `confidence` and `confidence_band` |
| [references/search-dialects.md](references/search-dialects.md) | Dialect A vs Dialect B detection, 9 `QueryIntent` kinds, query ladders | Before running your first `SearchPort` call |
