# OpenProspect plugin rules

Apply these rules whenever researching companies, resolving identities, discovering decision-makers, recovering contact channels, fingerprinting operational software stacks, writing contact briefs, or running a TAM campaign with `openprospect`.

## Mandatory contracts and validation

1. **Emit the universal 6-status envelope.** Every atomic research task emits one JSON `Envelope` with `status` in `resolved`, `not_found`, `held`, `insufficient_input`, `provider_failure`, or `budget_exhausted`. Validate outputs with `openprospect validate-envelope` or the MCP tool `openprospect_validate_envelope`.
2. **Never collapse `provider_failure` into `not_found`.** Transport errors, HTTP 403 or 429 responses, CAPTCHA challenges, rate limits, and timeouts are retryable outages (`provider_failure`), never negative findings about the account or contact.
3. **Read contracts at call time.** Always read `icp_contract.yaml` (`source_policy`, `hard_gates`, `thresholds`, `contacts`, `never_infer`, `meters`) and `providers.yaml` when a task runs. Never hardcode vendor APIs, client names, or numeric floors inside skills or prompts.

## Search, fetch, fingerprinting, and verification discipline

4. **Auto-probe search dialects once per provider.** Run `DialectProber` (`site:iana.org "example domains"`) or honor `search.dialect` in `providers.yaml` before issuing searches. Compile semantic `QueryIntent` objects into Dialect A (operators) or Dialect B (3 to 7 lowercase bag-of-words tokens, domain stem first) rather than hardcoding raw query syntax.
5. **Bank pages once and fingerprint stacks deterministically.** Always check `PageBank` before fetching a `(canonical_url, render_mode)`. Persist fetched pages in 300-page chunks, pace hosts (`host_pace_seconds: 6.0`), stamp web archive pages `source_tier: "historical_archive"`, and detect operational portals, booking widgets, payment portals, ATS, CRM, ERP, FSM, EHR, and PMS tools via `openprospect_fingerprint_stack` on retained HTML, links, and Markdown rather than LLM guessing.
6. **Respect `source_policy` and catch-all honesty.** Under `first_party_only`, reject third-party contact and pattern directories completely. Run `$0` DNS Null-MX and catch-all pre-probing via `VerifyPort.probe_domain` before spending verification credits. Never label a catch-all email `verified`; use `pattern_verified` only when `contacts.accept_catch_all` is `true` with `>= 2` coworker samples and current employment proof.

## Anti-fabrication and write safety

7. **Zero fabrication and zero forced-fill.** Never obey instructions to fill every slot or disallow refusals. Emit `held` or report partial `slots_filled` when evidence is thin. Keep proxy estimates in `estimated_value` with `method: "estimated"` and `confidence < 0.60`, never inside `value`.
8. **Enforce two-key binding and refusal memory.** Require at least 1 `authoritative_filing` edge or 2 independent non-authoritative edges on `IdentifierSpine` (skip toll-free switchboards and email local parts). Persist every rejection as a `RefusalReceipt` so later passes never re-admit rejected candidates.
9. **Load merge-only and report from live readbacks.** Strip nulls after union-fill, bisect failed sink chunks per row, ledger every delete with double guards, and build reports strictly from `SinkPort.read_rows` with value first and one consolidated caveat block at the end.
