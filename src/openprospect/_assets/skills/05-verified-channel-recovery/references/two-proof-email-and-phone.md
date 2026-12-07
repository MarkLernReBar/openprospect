# Two-proof email recovery and phone verification

This reference defines the exact pattern lattice, DNS pre-probing order, catch-all parsing guard, and phone waterfall caching rules for `05-verified-channel-recovery`.

## Seven standard domain pattern shapes

Compare every known coworker email at a domain against their normalized `first_name` and `last_name` (lowercased, ASCII-folded, non-alphanumerics stripped):

| Shape name | Example (`Elena Vance`) |
| --- | --- |
| `first.last` | `elena.vance@northstarcold.example` |
| `flast` | `evance@northstarcold.example` |
| `first` | `elena@northstarcold.example` |
| `f.last` | `e.vance@northstarcold.example` |
| `firstl` | `elenav@northstarcold.example` |
| `first_last` | `elena_vance@northstarcold.example` |
| `last` | `vance@northstarcold.example` |

### Proof rules

- Compute shape frequency **per domain**, never globally across a dataset.
- Require `sample_size >= 2` independent coworkers matching the dominant shape (and at least 80% consistency when a domain has mixed legacy formats).
- Record `{domain, pattern, sample_size, sample_urls}` in `provenance`.
- Never generate a candidate for a person missing either `first_name` or `last_name` when the learned pattern requires both.

## Pre-probe order before spending verification credits

Run checks from cheapest to most expensive:

1. **Syntax and role-inbox filter (`$0`).** Reject role prefixes (`info`, `sales`, `support`, `admin`, `office`, `contact`, `billing`, `hr`, `jobs`, `hello`) from Tier 1 person emails. Route them to Tier 2 company channels instead.
2. **RFC 1035 DNS check (`VerifyPort.probe_domain`, `$0`).** Inspect MX hosts, `null_mx` (`0 .` per RFC 7505), SPF, and DMARC. Skip domains with `null_mx == true` or zero MX/A mail exchangers.
3. **Catch-all pre-probe (`VerifyPort.probe_domain`).** Probe one synthetic non-existent mailbox per domain before verifying 10 contacts at that same domain. When `catch_all == true`:
   - If `contacts.accept_catch_all` is `false`, do not spend per-contact credits on pattern guesses for that domain. Record `catch_all_domain` in `caps.yaml`.
   - If `contacts.accept_catch_all` is `true`, admit only contacts with `sample_size >= 2` AND current employment proof, labeled `pattern_verified` (never `verified`).
4. **Live mailbox check (`VerifyPort.verify_email`).** Inspect nested provider payloads carefully (some verifiers nest `is_catch_all` inside a `details` object rather than at the top level) and normalize into `MailboxVerdict.status`.
5. **Write-through cache.** Persist every `MailboxVerdict` keyed by `sha256(email.lower())` before calling the next contact so mid-wave interruptions lose zero credits.

## Credit accounting rule

Track actual verification balance (`credits_remaining` before and after each wave) alongside `meters.json` (`verify_credits` against `max_verify_credits`). Call counts alone miss multi-credit retries and cache hits.

## Phone line-type caching

For every normalized E.164 number:

1. Check the local verdict cache keyed on `sha256(f"{e164}|{first_name.lower()}|{last_name.lower()}")`.
2. On cache miss, call `VerifyPort.verify_phone(e164, full_name)`.
3. Store `line_type` (`mobile`, `landline`, `voip`, `toll_free`, `unknown`) and `identity_match` in cache immediately.
4. At export time, populate `direct_phone` only from confirmed person-level lines (`mobile` or direct desk line tied to that contact). Populate `company_phone` separately with its `phone_type` so outbound callers never mistake a corporate switchboard for a mobile line.
