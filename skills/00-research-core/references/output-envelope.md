# Output envelope specification

Every skill and Python pipeline stage emits the `Envelope` structure defined in `src/openprospect/contracts.py`. Downstream writers, CLI validators, and MCP tools expect this exact shape.

## Top-level schema

| Field | Type | Required | Rule |
| --- | --- | --- | --- |
| `schema_version` | string | Yes | Fixed `"1.0"` |
| `task` | string | Yes | Non-empty task or skill identifier |
| `subject_id` | string | Yes | Stable account, contact, or entity ID |
| `status` | enum | Yes | `resolved`, `not_found`, `held`, `insufficient_input`, `provider_failure`, `budget_exhausted` |
| `method` | enum | Yes | `explicit`, `corroborated`, `inferred`, `estimated`, `none` |
| `confidence` | number | Yes | Float in `[0.0, 1.0]` |
| `confidence_band` | enum | Yes | `high`, `medium`, `low`, `none` |
| `value` | any | Yes | Resolved observed payload; `null` when `status != "resolved"` or `method == "estimated"` |
| `estimated_value` | any | Yes | Separate payload for proxy estimates; `null` for observed values |
| `evidence` | array | Yes | List of `EvidenceItem` objects; non-empty when `status == "resolved"` |
| `refusals` | array | Yes | List of `RefusalReceipt` negative-constraint records |
| `notes` | string | Yes | Human-readable context, alternates, ambiguity notes, or estimate formula |
| `provider_errors` | array | Yes | Transport or provider error strings; non-empty when `status == "provider_failure"` |
| `provenance` | object | Yes | Run metadata such as dialect, provider names, or meter counts |

## Nested objects

### `EvidenceItem`

```json
{
	"url": "https://northstarcold.example/about",
	"shows": "Lists 42 cold-storage bays at the Toledo facility",
	"source_tier": "first_party_page",
	"quote_sha256": "e3b0c44298fc1c149afbf4c8996fb924",
	"page_sha256": "9f86d081884c7d659a2feaa0c55ad015",
	"retrieved_at": "2026-12-07T14:00:00Z",
	"is_snippet": false
}
```

### `RefusalReceipt`

```json
{
	"subject_id": "acct_northstar_001",
	"candidate_value": "northstar-logistics.example",
	"reason": "same_name_different_firm",
	"detail": "Candidate operates in Ontario freight brokerage, not Ohio cold storage",
	"source_url": "https://northstar-logistics.example/contact",
	"recorded_at": "2026-12-07T14:02:10Z"
}
```

## Per-status examples

### `resolved` (observed)

```json
{
	"schema_version": "1.0",
	"task": "account_qualification",
	"subject_id": "acct_northstar_001",
	"status": "resolved",
	"method": "explicit",
	"confidence": 0.90,
	"confidence_band": "high",
	"value": {
		"active_units": 42,
		"region": "US"
	},
	"estimated_value": null,
	"evidence": [
		{
			"url": "https://northstarcold.example/facilities",
			"shows": "Operating 42 temperature-controlled storage facilities across Ohio and Michigan",
			"source_tier": "first_party_page",
			"quote_sha256": "4b227777d4dd1fc61c6f884f48641d02",
			"page_sha256": "ef2d127de37b942baad06145e54b0c61",
			"retrieved_at": "2026-12-07T14:03:00Z",
			"is_snippet": false
		}
	],
	"refusals": [],
	"notes": "",
	"provider_errors": [],
	"provenance": {"fetch_provider": "http"}
}
```

### `resolved` (estimated)

Notice `value` is `null` and the proxy figure sits in `estimated_value` with `confidence` capped below `0.60`.

```json
{
	"schema_version": "1.0",
	"task": "account_qualification",
	"subject_id": "acct_harbor_002",
	"status": "resolved",
	"method": "estimated",
	"confidence": 0.48,
	"confidence_band": "low",
	"value": null,
	"estimated_value": {
		"active_units": 15,
		"basis": "Counted 15 individual facility URLs on /locations"
	},
	"evidence": [
		{
			"url": "https://harbormech.example/locations",
			"shows": "15 individual location pages listed under /locations/<city-id>",
			"source_tier": "first_party_page",
			"quote_sha256": "11ab...",
			"page_sha256": "22cd...",
			"retrieved_at": "2026-12-07T14:04:00Z",
			"is_snippet": false
		}
	],
	"refusals": [],
	"notes": "Proxy lower bound from location index; no stated total on site.",
	"provider_errors": [],
	"provenance": {}
}
```

### `held`

```json
{
	"schema_version": "1.0",
	"task": "identity_and_domain_binding",
	"subject_id": "acct_crestline_003",
	"status": "held",
	"method": "none",
	"confidence": 0.45,
	"confidence_band": "low",
	"value": null,
	"estimated_value": null,
	"evidence": [],
	"refusals": [
		{
			"subject_id": "acct_crestline_003",
			"candidate_value": "crestlineservices.example",
			"reason": "insufficient_independent_keys",
			"detail": "Name appeared in body text, but neither phone nor distinctive domain stem matched",
			"source_url": "https://crestlineservices.example",
			"recorded_at": "2026-12-07T14:05:00Z"
		}
	],
	"notes": "Held pending second independent identifier key.",
	"provider_errors": [],
	"provenance": {}
}
```

### `not_found`, `insufficient_input`, `provider_failure`, and `budget_exhausted`

All four carry `value: null`, `estimated_value: null`, `method: "none"`, `confidence: 0.0`, and `confidence_band: "none"`:

- `not_found` sets `notes` to the exact sources and ladders exhausted.
- `insufficient_input` sets `notes` to the missing or ambiguous required input fields before running searches.
- `provider_failure` populates `provider_errors` with concrete transport or API failures (`challenge`, `rate_limited`, HTTP 503, timeout).
- `budget_exhausted` sets `notes` to the exact meter breached from `meters.json` (`max_fetches`, `max_judge_usd`, `max_prose_usd`, `max_verify_credits`, `max_work_seconds`).

## Cross-field invariants

The mechanical validator (`openprospect validate-envelope` or `openprospect_validate_envelope`, exit codes `0` ok, `2` usage, `3` schema error, `4` invariant error) rejects any envelope that violates these rules:

1. `status`, `method`, `confidence_band`, and every `evidence[].source_tier` belong to the allowed enums.
2. `confidence` lies in `[0.0, 1.0]` and matches `confidence_band` (`0.0` is `none`, `0.01 to 0.59` is `low`, `0.60 to 0.84` is `medium`, `0.85 to 1.0` is `high`).
3. If `status == "resolved"`, then `evidence` is non-empty, `method != "none"`, `confidence > 0.0`, and either `value` (for non-estimated) or `estimated_value` (for `method == "estimated"`) is non-null.
4. If `method == "estimated"`, then `value` is `null`, `estimated_value` is non-null, and `confidence <= 0.59` (`confidence_band == "low"`).
5. If `status in {"not_found", "insufficient_input", "provider_failure", "budget_exhausted"}`, then `value` is `null`, `estimated_value` is `null`, `method == "none"`, `confidence == 0.0`, and `confidence_band == "none"`.
6. If `status == "held"`, then `value` is `null` and `method == "none"`.
7. If `status == "provider_failure"`, then `provider_errors` contains at least one non-empty error string.
8. Every `evidence[].url` is a canonical `http://` or `https://` URL with no fragment and no tracking parameters (`utm_*`, `fbclid`, `gclid`, `dclid`, `msclkid`, `mc_cid`, `mc_eid`, `trk`, `trkinfo`, `ref`, `ref_src`, `igshid`, `yclid`).
9. Search-snippet-only evidence (`is_snippet: true` or `source_tier: "search_snippet"`) is capped at `confidence <= 0.65`.
10. Archive-only evidence (`source_tier: "historical_archive"`) is capped at `confidence <= 0.59` and never proves live employment or live domain ownership.
