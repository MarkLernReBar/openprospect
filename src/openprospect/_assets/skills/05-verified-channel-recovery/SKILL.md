---
name: 05-verified-channel-recovery
description: >-
  Recover and verify email and phone channels across a 3-tier contact ladder
  using published-exact OSINT, 2-coworker domain pattern learning, RFC 1035
  Null-MX and catch-all pre-probing, honest verified vs pattern_verified
  labeling, source_policy enforcement, and cached phone line-type checks.
---

# Verified channel recovery

Read [00-research-core](../00-research-core/SKILL.md) first and load `icp_contract.yaml` at call time (`source_policy`, `contacts.accept_catch_all`, `never_infer`, `meters.max_verify_credits`).

## Three-tier channel ladder

A contactable account is not limited to named verified emails. Track three explicit tiers and keep blanks honest:

1. **Tier 1. Named decision-maker channel.** Bound person (`04-decision-maker-discovery`) with a `published_exact`, `verified`, or policy-permitted `pattern_verified` work email, plus `direct_phone` only when a personal direct line is evidenced. Never put a company switchboard into `direct_phone`.
2. **Tier 2. Company-level channel.** Account main phone or published role inbox (`info@`, `sales@`, `dispatch@`) labeled explicitly as company-level. Never overwrite an existing Tier 1 channel with a Tier 2 fallback.
3. **Tier 3. Verified facility address.** HQ street, city, and region backed by an authoritative filing or first-party page.

## Two-proof email recovery workflow

Work strictly in this order for each named contact who lacks a work email. Never invent a person's name or guess patterns blindly across unmeasured domains.

### Branch 1. Published exact OSINT (`published_exact`)

A work email printed verbatim alongside the person's name and company on a trusted page is the highest-strength email proof.

1. Search already-banked `PageBank` pages first (0 fetches).
2. Inspect the company's own site starting from homepage and `FetchPort.map_site` discovered pages (team, leadership, contact, press, compliance). Avoid guessing fixed paths that 404.
3. Run `QueryIntent(kind="published_email")` compiled via `DialectProber` for press releases, regulator filings, association rosters, conference speaker pages, and company-hosted PDF `/Author` metadata.
4. Admit as `published_exact` only when the page names **this person at this company** and prints the verbatim email. Record the verbatim sentence and canonical URL in `evidence[]`.

### Branch 2. Learned domain pattern plus live verification

Run Branch 2 only when Branch 1 finds no printed email and the company domain has observable coworker addresses:

1. **Learn the domain pattern locally.** Inspect known coworker emails at that exact domain against standard shapes (`first.last`, `flast`, `first`, `f.last`, `firstl`, `first_last`, `last`). Require **at least 2 independent coworkers** agreeing on one shape. Never infer from a single sample.
2. **Enforce `source_policy`.**
   - Under `first_party_only`: Reject third-party contact databases and email-pattern directories completely. Learn patterns only from first-party pages, filings, or existing internal CRM records.
   - Under `allow_pattern_directories`: An un-gated pattern directory page displaying a concrete example may serve as Proof-1 pattern evidence only. You still require separate current employment proof and live verification.
3. **Confirm employment and local-part match.** Verify current employment (no terminal end date) and confirm the generated local part encodes this person's real name.
4. **Pre-probe DNS and catch-all (`VerifyPort.probe_domain`).** Before spending any paid verification credit:
   - Check RFC 1035 MX records and `null_mx` (`$0` DNS check). If `null_mx` is `true` or no MX exists, stop immediately and record the cap in `caps.yaml`.
   - Probe catch-all behavior (`probe_catch_all_first: true`) using a synthetic non-existent address on that domain.
5. **Verify candidate (`VerifyPort.verify_email`).** Cache verdicts by SHA-256 of the normalized email so repeat lookups cost `$0`. Write each verdict to the working store immediately so timeouts never lose paid checks.

## Strict email trust labels

Classify every `MailboxVerdict` honestly:

| Outcome | Trust label | Envelope status | Rule |
| --- | --- | --- | --- |
| Exact address printed on `first_party_page` (and `valid` if verified) | `published_exact` | `resolved` (`high`) | Valid even when the domain is catch-all |
| Learned pattern (`>= 2` samples) + employment proof + non-catch-all `valid` | `verified` | `resolved` (`high`) | Attach pattern, sample size, and verifier receipt |
| Learned pattern (`>= 2` samples) + employment proof + `catch_all` (`accept_catch_all: true`) | `pattern_verified` | `resolved` (`medium`) | **Never** label `verified`; attach full proof block and catch-all flag |
| Catch-all domain with `accept_catch_all: false` | `held_catch_all` | `held` | Record `RefusalReceipt(reason="catch_all_domain")` and count in `caps.yaml` |
| `invalid`, `unknown`, or `risky` (non-catch-all) | `none` | `not_found` or `held` | Leave email empty |
| `provider_error` | `none` | `provider_failure` | Retry later; never record as `not_found` |

Guard every destination write so an existing non-null email is never overwritten. Keep client-supplied CRM emails labeled with their original source and exclude them from newly verified counts.

## Cached phone line-type classification

1. Normalize every phone to E.164 (`normalize_phone_e164`).
2. Classify each distinct number once via `VerifyPort.verify_phone(e164, full_name)` with SHA-256 caching keyed on `(phone_e164, first_name, last_name)`.
3. Preserve `line_type` (`mobile`, `landline`, `voip`, `toll_free`, `unknown`). Flag toll-free numbers with `RefusalReceipt(reason="toll_free_switchboard")` when considered for direct contact or identity binding.

## Reporting metric

Track `accounts_newly_contactable` (distinct accounts gaining their first admissible Tier 1 or Tier 2 channel), credit balances before and after each wave, and honest caps (`null_mx`, `catch_all_domain`, `front_desk_only`).

Read [references/two-proof-email-and-phone.md](references/two-proof-email-and-phone.md) for pattern shapes, nested catch-all response parsing, and phone caching details.

## Reference files

| File | Contents |
| --- | --- |
| [references/two-proof-email-and-phone.md](references/two-proof-email-and-phone.md) | Seven email shapes, DNS Null-MX and catch-all gating, credit tracking, and phone waterfall caching |
