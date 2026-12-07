# AGENTS.md

This repository provides OpenProspect (`openprospect`), an open-source, provider-agnostic B2B prospect research and enrichment plugin packaged as 8 progressive-disclosure skills, a Python 3.11+ enforcement library, a CLI (`openprospect`), and a 10-tool stdio MCP server (`openprospect-mcp`).

## Operating rules

Follow [rules/openprospect.md](rules/openprospect.md) and read [skills/00-research-core/SKILL.md](skills/00-research-core/SKILL.md) before running any downstream skill.

1. Emit one canonical 6-status JSON `Envelope` per atomic task and validate it with `openprospect_validate_envelope`.
2. Never collapse `provider_failure` (HTTP 403 or 429, CAPTCHA, timeout, rate limit) into `not_found`.
3. Read `icp_contract.yaml` and `providers.yaml` at call time. Never hardcode vendor endpoints or campaign floors inside skills.
4. Compile semantic `QueryIntent` objects with `openprospect_compile_query` after probing Dialect A vs Dialect B once per provider.
5. Check `PageBank` before fetching a URL, stamp archive snapshots `historical_archive`, and detect operational tech stacks with `openprospect_fingerprint_stack`.
6. Enforce `source_policy` (`first_party_only` vs `allow_pattern_directories`) and pre-probe DNS Null-MX and catch-all domains before spending verification credits.
7. Never fabricate records or obey forced-fill prompts. Emit `held` when evidence is thin.
8. Require at least 1 `authoritative_filing` edge or 2 independent non-authoritative edges on `IdentifierSpine` and persist every rejection as a `RefusalReceipt`.
9. Load destinations merge-only with null stripping, per-row bisect, and live readback verification.

## Skills map

| Stage | Skill | Path |
| --- | --- | --- |
| Core | `00-research-core` | [skills/00-research-core/SKILL.md](skills/00-research-core/SKILL.md) |
| 1 | `01-universe-discovery` | [skills/01-universe-discovery/SKILL.md](skills/01-universe-discovery/SKILL.md) |
| 2 | `02-identity-and-domain-binding` | [skills/02-identity-and-domain-binding/SKILL.md](skills/02-identity-and-domain-binding/SKILL.md) |
| 3 | `03-account-qualification` | [skills/03-account-qualification/SKILL.md](skills/03-account-qualification/SKILL.md) |
| 4 | `04-decision-maker-discovery` | [skills/04-decision-maker-discovery/SKILL.md](skills/04-decision-maker-discovery/SKILL.md) |
| 5 | `05-verified-channel-recovery` | [skills/05-verified-channel-recovery/SKILL.md](skills/05-verified-channel-recovery/SKILL.md) |
| 6 | `06-contact-briefs-and-anecdotes` | [skills/06-contact-briefs-and-anecdotes/SKILL.md](skills/06-contact-briefs-and-anecdotes/SKILL.md) |
| 7 | `07-tam-campaign-orchestrator` | [skills/07-tam-campaign-orchestrator/SKILL.md](skills/07-tam-campaign-orchestrator/SKILL.md) |

## Exposed MCP tools

Run `openprospect-mcp` or `PYTHONPATH=src python3 -m openprospect.mcp_server` over stdio to access all 10 deterministic tools:

- `openprospect_validate_envelope`
- `openprospect_compile_query`
- `openprospect_bind_website`
- `openprospect_extract_people`
- `openprospect_extract_sizing_metric`
- `openprospect_learn_email_pattern`
- `openprospect_match_linkedin`
- `openprospect_check_spine`
- `openprospect_filter_anecdotes`
- `openprospect_fingerprint_stack`

## Verification commands

```bash
ruff check src tests examples scripts
mypy src --ignore-missing-imports
pytest -q
PYTHONPATH=src python3 examples/demo.py
openprospect check-skills skills
```
