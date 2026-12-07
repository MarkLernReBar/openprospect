---
name: 03-account-qualification
description: >-
  Screen candidate accounts cheaply on metadata before fetching, bank pages once
  in 300-page chunks, extract observed sizing and qualification fields with
  plausibility guards, use JudgePort for meaning only, recover un-fetched
  inventory pages before new discovery, and apply frozen ICP gates and bands.
---

# Account qualification

Read [00-research-core](../00-research-core/SKILL.md) first and load `icp_contract.yaml` at call time. Never hardcode gate floors, sizing nouns, or geographies into scripts or prompts.

## Core economic order

Judging supplied text costs roughly 100x less than fetching a web page. Preserve this stage order on every run:

1. **Metadata screen (`JudgePort`).** Screen net-new search hits or directory summaries before fetching any website.
2. **Bank-once page fetch (`FetchPort` + `PageBank`).** Fetch only domains that pass the metadata screen.
3. **Deterministic extraction (code).** Parse sizing counts, geographies, business model signals, and operational software indicators (via `openprospect_fingerprint_stack` on retained scripts, iframes, and portal links) from retained `PageBank` artifacts without LLM guessing.
4. **Meaning judgment (`JudgePort`).** Judge whether an extracted number measures the company's own inventory rather than an address, census, ID, or fee.
5. **Hard gates and frozen banding (code).** Apply contract gates as a conjunction; hold any account with an undecided gate.

## Stage 1. Metadata screen with asymmetric thresholds

Batch up to `judge.batch_size` (default 50) net-new candidates to `JudgePort.judge_batch` using three separate `binary` questions (one decision per question):

- `is_target_operator`: Does the metadata match `hard_gates.business_model.qualify`?
- `is_excluded_model`: Does it match any class in `hard_gates.business_model.exclude`?
- `evidence_of_operations`: Does the snippet indicate an active operating business rather than parked or placeholder content?

Write the `false` criteria with the same specificity as the `true` criteria. Keep the fetch threshold low (`thresholds.fetch_screen`, typically `0.10` to `0.20`): a false skip loses a qualified account permanently, while a false keep costs one page fetch.

Never use `JudgePort` to admit a hard gate directly. `JudgePort` screens; deterministic code over retained pages admits.

## Stage 2. Bank-once page fetching

For every domain passing the metadata screen:

1. Check `PageBank.get(canonical_url, render_mode)` before fetching. Never re-fetch a page already banked.
2. Fetch the homepage (`mode="http"` or `mode="tls"`), then use `FetchPort.map_site` or homepage links to fetch relevant listing, services, or locations pages.
3. Escalate to `mode="browser"` only when `RetainedPage.render_complete` is `false` or `transport_status == "js_shell"`.
4. Flush pages to disk in `chunk_flush_size` batches (default `300`) so long runs survive stalls without losing fetched pages.
5. Respect `host_pace_seconds` (default `6.0`) to keep HTTP 403 and challenge rates near zero.

## Stage 3. Deterministic sizing extraction and meaning judgment

Read `hard_gates.sizing_metric` from `icp_contract.yaml`:

- Check `role`:
  - `filter`: Accounts below `min` fail the hard gate.
  - `correlate`: Metric shapes priority tier only and **never** disqualifies an account. Inverting `correlate` into `filter` silently destroys market coverage.
- Apply deterministic plausibility guards before accepting any stated number (details in [references/plausibility-and-recovery.md](references/plausibility-and-recovery.md)):
  - Reject bare 4- or 5-digit numbers (years or postal codes).
  - Require the number and a declared `sizing_metric.nouns` word to sit within two words.
  - Reject numbers glued to letters (`624home`), currency/revenue figures, prices, review counts, phone numbers, and street addresses.
  - Reject values outside `[min, max_plausible]` or log outliers as `held` for review.
  - When uncertain between two candidate figures, undercount.
- Pass every extracted candidate sentence with surrounding page context to `JudgePort` with one narrow `binary` question: "Does this number count this company's own active managed inventory?" Never ask `JudgePort` to generate or sum a number.
- If no stated number exists, compute a counted floor from individual same-host listing URLs and store it in `estimated_value` with `method: "estimated"` and `confidence <= 0.59`.

## Stage 4. Offline recovery before new discovery

When confirmed operators fail only because their sizing metric is unknown, do not immediately launch new web searches:

1. **Re-judge banked rejects.** Sample pages previously dropped by strict regex rules and re-evaluate them with `JudgePort` at zero fetch cost.
2. **Mine un-fetched inventory links offline.** Scan already-banked homepage links for inventory, locations, fleet, or facilities index paths that were never fetched, then fetch only those missing pages.
3. **Never re-verify multi-page counts from a homepage alone.** Always re-derive counts from all banked pages for the domain before live confirmation.

## Stage 5. Hard gates, geography, and frozen bands

Apply every hard gate in `icp_contract.yaml` as a strict conjunction:

- Any gate that cannot be verified from retained evidence produces `status: "held"`, never a silent pass and never a silent rejection.
- Never default a generic `.com` domain to a domestic geography without a decisive country signal (ccTLD, explicit state/province plus postal code, or local phone area code corroborated by address). Ambiguous city names (`York`, `Kent`, `Bath`, `Washington`) occur in multiple countries.
- Never rely on pre-existing client CRM formula flags when they conflict with `icp_contract.yaml`; compute qualification directly from the contract.
- Spec-named priority accounts that fail a hard filter enter `held` (`exception_candidate`) with a written reason rather than silent exclusion.
- Compute tier band cutoffs (A, B, C) once against a frozen baseline cohort. Band new accounts against those frozen cutoffs; never re-band previously graded accounts when new waves arrive.

## Reference files

| File | Contents |
| --- | --- |
| [references/plausibility-and-recovery.md](references/plausibility-and-recovery.md) | Detailed sizing plausibility rules, counted-floor URL patterns, meaning-judgment prompts, and offline recovery workflow |
