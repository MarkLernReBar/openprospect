---
name: 02-identity-and-domain-binding
description: >-
  Bind an account to its own website, deduplicate net-new candidates against an
  exclusion index, and resolve whether two records describe the same legal
  entity using the Identifier Spine, local-phone-first binding, deterministic
  checks, probability-mass alignment judgment, and refusal receipts.
---

# Identity and domain binding

Read [00-research-core](../00-research-core/SKILL.md) first. A confident wrong entity match is the most expensive defect in lead research because every downstream field inherits it.

## Build the Identifier Spine first

Append every observed identifier to `IdentifierSpine` (`src/openprospect/spine.py`) before adjudicating bindings:

- `phone` (normalized E.164 via `normalize_phone_e164`)
- `domain` (normalized registrable host via `normalize_domain`)
- `entity_name` (lowercased with legal suffixes stripped via `normalize_entity_name`)
- `address` (normalized street, city, region, postcode via `normalize_address`)
- `registry_id` (EIN, DOT, NPI, company number, or licence via `normalize_registry_id`)
- `email_local` (lowercase local part as a hint only, never a binding edge)

### Non-negotiable spine rules

1. **Authoritative or two-key rule.** `IdentifierSpine.evaluate_binding` accepts a candidate only when it matches at least **1 `authoritative_filing` edge** OR at least **2 independent non-authoritative edges**.
2. **Toll-free numbers are not keys.** Skip `800`, `833`, `844`, `855`, `866`, `877`, `888` and international toll-free switchboards (`is_toll_free_phone`).
3. **Email local parts are hints only.** Generic local parts (`mike`, `info`, `admin`) collide across hundreds of firms and never count as edges.
4. **Archive edges never prove live identity.** Pages stamped `source_tier: "historical_archive"` never satisfy a live binding.
5. **Refusals persist.** Write every rejected binding as a `RefusalReceipt` on the spine so later passes cannot re-admit it.

## Net-new exclusion before spend

Before spending `JudgePort` or `FetchPort` calls on a TAM wave, build a typed exclusion index from existing CRM and baseline accounts:

- Primary key: exact registrable domain.
- Secondary key: normalized entity name (require locality agreement before excluding on name alone).
- Third bucket: known-but-unconverted prospects kept eligible but flagged separately so reporting distinguishes net-new to the campaign from net-new to the CRM.
- Duplicate domain families: score the most complete record and mark siblings as `DUPLICATE_RECORD` with `duplicate_of` rather than deleting CRM records automatically.

## Cheap deterministic checks before `JudgePort`

Run these code checks in order before calling `JudgePort`:

1. **Exact host equality** after folding `www.` and mobile subdomains.
2. **Redirect chain** (`RetainedPage.redirect_chain`). A live 301 or 302 redirect from an old brand domain to a new domain is stronger evidence than name similarity.
3. **Registry or filing ID equality** (company number, licence, VAT, DOT, NPI).
4. **Country and TLD check.** Never equate `.com.au` and `.com` (or two different countries) on shared brand words.
5. **Ban substring brand matching.** Comparing a brand prefix as a substring of a domain falsely binds unrelated firms (`coral` to `coralah`, `prestige` to `prestigehg`). Stop at exact registrable host or redirect proof.

## Binding a missing website to an account

When an account record has no domain, run strategies in this exact order using `DialectProber` and `compile_ladder`, stopping at the first candidate that passes the gate:

1. `QueryIntent(kind="website_phone")` using a **local** phone number only.
2. `QueryIntent(kind="website_name_locality")` using business name, city, and region.
3. `QueryIntent(kind="website_official")` for small single-page operators.
4. Directory JSON-LD `url` bridge (drop directory and reverse-lookup hosts as final bindings; fetch the first-party URL they point to).

**Never guess domains from names** (such as `firstwordlastword.com`). Domain guessing produces high-volume false bindings.

### Two-key website corroboration gate

Check the top two non-directory candidate domains via `FetchPort` and require **both**:

1. A **distinctive** name token from the account appears where the page names itself (title or headings, not buried in footer or body links), filtered against `icp_contract.yaml` `generic_tokens` plus vertical specialty and place words.
2. At least one independent hard corroborator: matching local phone digits, matching `registry_id`, or the distinctive name token inside the candidate domain stem.

Locality (`city` plus `region`) alone never admits a domain. When only state or province is known (no city), tighten name matching to compact-string equality or equal identity-token sets of at least two tokens, and mark ties `held`.

## Escalating ambiguous pairs to `JudgePort`

Escalate only genuinely ambiguous pairs that change what you write. Follow [references/alignment-and-generic-tokens.md](references/alignment-and-generic-tokens.md):

- Supply full distinguishing evidence per pair (`name`, `domain`, `title`, `region`, `industry`, `phone`).
- Issue one ordinal `same_entity` question plus companion binary checks (`region_agrees`, `industry_agrees`, `host_is_own_property`) per pair, naming the pair index inside each question.
- Gate acceptance on probability mass `>= thresholds.same_entity` (`0.85` to `0.90`) AND confidence `>= 0.55`.
- On a `JudgePort` outage, never fail closed as "different entity"; fall back to deterministic checks and emit `held` or `provider_failure`.

## Reference files

| File | Contents |
| --- | --- |
| [references/alignment-and-generic-tokens.md](references/alignment-and-generic-tokens.md) | Alignment `QuestionSpec` batch shape, generic/specialty token filter lists, blocked reverse-lookup hosts, and document dedupe boundary |
