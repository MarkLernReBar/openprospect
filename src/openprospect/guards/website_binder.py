"""Account-to-website binding guard with local-phone-first and multi-key corroboration."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from openprospect.contracts import (
    Envelope,
    EvidenceItem,
    ICPContract,
    Method,
    RefusalReceipt,
    SourceTier,
    canonicalize_url,
    sha256_text,
)
from openprospect.dialect import extract_domain_stem
from openprospect.spine import (
    IdentifierSpine,
    is_toll_free_phone,
    normalize_address,
    normalize_domain,
    normalize_entity_name,
    normalize_phone_e164,
    normalize_registry_id,
)

DIRECTORY_HOSTS: frozenset[str] = frozenset(
    {
        "facebook.com",
        "linkedin.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "youtube.com",
        "tiktok.com",
        "pinterest.com",
        "yelp.com",
        "yellowpages.com",
        "superpages.com",
        "mapquest.com",
        "bbb.org",
        "manta.com",
        "chamberofcommerce.com",
        "alignable.com",
        "birdeye.com",
        "trustpilot.com",
        "foursquare.com",
        "angi.com",
        "angieslist.com",
        "homeadvisor.com",
        "thumbtack.com",
        "houzz.com",
        "kompass.com",
        "thomasnet.com",
        "allbiz.com",
        "golocal247.com",
        "hotfrog.com",
        "merchantcircle.com",
        "brownbook.net",
        "nextdoor.com",
        "opencorporates.com",
        "bizapedia.com",
        "dnb.com",
        "dandb.com",
        "privco.com",
        "crunchbase.com",
        "pitchbook.com",
        "propublica.org",
        "causeiq.com",
        "guidestar.org",
        "charitynavigator.org",
        "wikipedia.org",
        "justia.com",
        "zoominfo.com",
        "rocketreach.co",
        "apollo.io",
        "hunter.io",
        "leadiq.com",
        "lusha.com",
        "signalhire.com",
        "contactout.com",
        "snov.io",
        "seamless.ai",
        "clearbit.com",
        "cience.com",
        "indeed.com",
        "glassdoor.com",
        "ziprecruiter.com",
        "monster.com",
        "whitepages.com",
        "spokeo.com",
        "beenverified.com",
        "truthfinder.com",
        "thisnumber.com",
        "callersmart.com",
        "800notes.com",
        "whocallsme.com",
        "usphonebook.com",
        "truepeoplesearch.com",
        "npidb.org",
        "npino.com",
        "npiprofile.com",
        "healthgrades.com",
        "zocdoc.com",
        "vitals.com",
        "webmd.com",
        "doximity.com",
        "ratemds.com",
        "sharecare.com",
        "medifind.com",
        "doctor.com",
        "caredash.com",
        "solvhealth.com",
        "practo.com",
        "prnewswire.com",
        "businesswire.com",
        "globenewswire.com",
        "issuu.com",
        "scribd.com",
        "patch.com",
        "newsbreak.com",
    }
)

_STOP_TOKENS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "inc",
        "llc",
        "ltd",
        "corp",
        "company",
        "corporation",
        "limited",
        "partnership",
        "dba",
        "county",
        "parish",
        "city",
        "town",
        "township",
        "village",
        "district",
        "area",
        "central",
        "north",
        "south",
        "east",
        "west",
        "upper",
        "lower",
        "greater",
        "valley",
        "lake",
        "river",
        "creek",
        "park",
        "hill",
        "ridge",
        "spring",
        "springs",
        "grove",
        "beach",
        "coast",
        "bay",
        "point",
        "harbor",
        "heights",
    }
)


@dataclass(frozen=True)
class AccountSeed:
    """Known account identifiers used to bind a candidate website."""

    subject_id: str
    name: str
    phone: str = ""
    city: str = ""
    region: str = ""
    address: str = ""
    registry_id: str = ""


@dataclass(frozen=True)
class CandidateSite:
    """Fetched candidate page evaluated for account website binding."""

    url: str
    page_text: str
    json_ld: list[dict[str, Any]] = field(default_factory=list)
    source_tier: SourceTier = "first_party_page"


@dataclass(frozen=True)
class _ScoredCandidate:
    domain: str
    canonical_url: str
    source_tier: SourceTier
    page_text: str
    matched_keys: tuple[str, ...]
    authoritative: bool
    phone_matched: bool
    bridge_matched: bool
    confidence: float
    method: Method
    priority: tuple[int, int, int, int, float]


def is_directory_host(url_or_domain: str) -> bool:
    """Return True when the URL or host belongs to a known directory or aggregator."""
    domain = normalize_domain(url_or_domain)
    if not domain:
        return False
    return domain in DIRECTORY_HOSTS


def _walk_json_ld_urls(node: Any, *, primary: list[str], secondary: list[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _walk_json_ld_urls(item, primary=primary, secondary=secondary)
        return
    if not isinstance(node, dict):
        return

    for key in ("website", "url"):
        val = node.get(key)
        if isinstance(val, str) and val.strip().lower().startswith(("http://", "https://")):
            primary.append(val.strip())
        elif isinstance(val, list):
            for entry in val:
                if isinstance(entry, str) and entry.strip().lower().startswith(
                    ("http://", "https://")
                ):
                    primary.append(entry.strip())

    same_as = node.get("sameAs")
    if isinstance(same_as, str) and same_as.strip().lower().startswith(("http://", "https://")):
        secondary.append(same_as.strip())
    elif isinstance(same_as, list):
        for entry in same_as:
            if isinstance(entry, str) and entry.strip().lower().startswith(("http://", "https://")):
                secondary.append(entry.strip())

    for key, val in node.items():
        if key in ("website", "url", "sameAs"):
            continue
        if isinstance(val, (dict, list)):
            _walk_json_ld_urls(val, primary=primary, secondary=secondary)


def extract_json_ld_website(json_ld: list[dict[str, Any]]) -> str | None:
    """Extract the first non-directory HTTP(S) website URL from JSON-LD objects."""
    primary: list[str] = []
    secondary: list[str] = []
    _walk_json_ld_urls(json_ld, primary=primary, secondary=secondary)

    for raw in primary + secondary:
        if is_directory_host(raw):
            continue
        try:
            return canonicalize_url(raw)
        except ValueError:
            continue
    return None


def _phone_appears_in_text(e164: str, text: str) -> bool:
    digits = re.sub(r"\D", "", e164)
    if len(digits) < 8:
        return False
    page_digits = re.sub(r"\D", "", text)
    if digits in page_digits:
        return True
    if len(digits) == 11 and digits.startswith("1") and digits[1:] in page_digits:
        return True
    return False


def _token_in_text(token: str, text_lower: str) -> bool:
    return bool(re.search(rf"\b{re.escape(token)}\b", text_lower))


def _record_refusal(
    refusals: list[RefusalReceipt],
    receipt: RefusalReceipt,
    spine: IdentifierSpine | None,
    *,
    persist: bool = True,
) -> None:
    refusals.append(receipt)
    if persist and spine is not None:
        spine.record_refusal(receipt)


def _score_candidate(
    *,
    seed: AccountSeed,
    cand: CandidateSite,
    canon_url: str,
    cand_domain: str,
    usable_phone: str | None,
    seed_registry: str,
    seed_address: str,
    seed_city: str,
    seed_region: str,
    norm_name: str,
    distinctive_tokens: list[str],
    bridge_domains: set[str],
) -> tuple[_ScoredCandidate | None, RefusalReceipt | None]:
    text_lower = cand.page_text.lower()
    if not text_lower.strip():
        return None, RefusalReceipt(
            subject_id=seed.subject_id,
            candidate_value=canon_url,
            reason="insufficient_independent_keys",
            detail="Candidate page contained no readable text",
            source_url=canon_url,
        )

    matched_keys: list[str] = []
    phone_matched = bool(usable_phone and _phone_appears_in_text(usable_phone, cand.page_text))
    if phone_matched:
        matched_keys.append("phone")

    registry_matched = False
    if seed_registry and len(seed_registry) >= 5:
        norm_text_alnum = re.sub(r"[^A-Z0-9]", "", cand.page_text.upper())
        if seed_registry in norm_text_alnum:
            registry_matched = True
            matched_keys.append("registry_id")

    dist_name_hits = [tok for tok in distinctive_tokens if _token_in_text(tok, text_lower)]
    if dist_name_hits:
        matched_keys.append("entity_name")

    stem = extract_domain_stem(cand_domain)
    domain_token_hits = [tok for tok in distinctive_tokens if len(tok) >= 4 and tok in stem]
    if domain_token_hits:
        matched_keys.append("domain")

    address_matched = False
    if seed_address and len(seed_address) >= 6:
        norm_page = normalize_address(cand.page_text)
        if seed_address in norm_page:
            address_matched = True
            matched_keys.append("address")

    city_hit = bool(seed_city and len(seed_city) >= 3 and _token_in_text(seed_city, text_lower))
    region_hit = bool(
        seed_region and len(seed_region) >= 2 and _token_in_text(seed_region, text_lower)
    )
    bridge_matched = cand_domain in bridge_domains

    # Generic brand guard: if the seed name has zero distinctive tokens, never bind on name alone.
    generic_only_name = bool(norm_name) and not distinctive_tokens
    full_generic_name_present = bool(
        generic_only_name and norm_name in normalize_entity_name(cand.page_text)
    )

    authoritative = cand.source_tier == "authoritative_filing" and (
        registry_matched or bool(dist_name_hits) or phone_matched or full_generic_name_present
    )

    if generic_only_name and not authoritative:
        has_hard_pair = (
            (phone_matched and address_matched)
            or (phone_matched and registry_matched)
            or (phone_matched and full_generic_name_present and (city_hit or region_hit))
            or (registry_matched and address_matched)
        )
        if not has_hard_pair:
            return None, RefusalReceipt(
                subject_id=seed.subject_id,
                candidate_value=cand_domain,
                reason="generic_brand_collision",
                detail=(
                    "Account name contains only generic tokens; refusing binding without "
                    "independent hard keys (local phone, address, or registry ID)"
                ),
                source_url=canon_url,
            )

    independent_keys = set(matched_keys)
    if bridge_matched and (dist_name_hits or full_generic_name_present):
        independent_keys.add("json_ld_bridge")

    # Enforce >=1 authoritative filing edge OR >=2 independent non-locality keys.
    # Phone alone never proves identity; city+region alone never proves identity.
    accepted = authoritative or (
        len(independent_keys) >= 2
        and (
            bool(dist_name_hits)
            or (phone_matched and (address_matched or registry_matched))
            or (generic_only_name and phone_matched and full_generic_name_present)
            or (registry_matched and address_matched)
        )
    )

    if not accepted:
        return None, RefusalReceipt(
            subject_id=seed.subject_id,
            candidate_value=canon_url,
            reason="insufficient_independent_keys",
            detail=(
                f"Matched keys {sorted(independent_keys)} do not meet >=2 independent keys "
                "or >=1 authoritative filing edge"
            ),
            source_url=canon_url,
        )

    method: Method = "explicit" if authoritative else "corroborated"
    if authoritative:
        confidence = 0.94
    elif phone_matched and (dist_name_hits or full_generic_name_present) and (
        domain_token_hits or address_matched or registry_matched
    ):
        confidence = 0.94
    elif phone_matched or registry_matched:
        confidence = 0.90
    elif dist_name_hits and domain_token_hits and (address_matched or (city_hit and region_hit)):
        confidence = 0.86
    else:
        confidence = 0.80

    if cand.source_tier == "search_snippet":
        confidence = min(confidence, 0.65)

    priority = (
        1 if phone_matched else 0,
        1 if authoritative else 0,
        len(independent_keys),
        1 if bridge_matched else 0,
        confidence,
    )
    return (
        _ScoredCandidate(
            domain=cand_domain,
            canonical_url=canon_url,
            source_tier=cand.source_tier,
            page_text=cand.page_text,
            matched_keys=tuple(sorted(independent_keys)),
            authoritative=authoritative,
            phone_matched=phone_matched,
            bridge_matched=bridge_matched,
            confidence=confidence,
            method=method,
            priority=priority,
        ),
        None,
    )


def bind_website(
    seed: AccountSeed,
    candidates: list[CandidateSite],
    contract: ICPContract,
    spine: IdentifierSpine | None = None,
) -> Envelope:
    """Bind an AccountSeed to its official website domain with multi-key corroboration."""
    if not (seed.name.strip() or seed.phone.strip() or seed.registry_id.strip()):
        return Envelope.insufficient_input(
            task="website_binding",
            subject_id=seed.subject_id,
            notes="AccountSeed must include at least name, phone, or registry_id",
        )

    refusals: list[RefusalReceipt] = []
    seed_phone = normalize_phone_e164(seed.phone) if seed.phone.strip() else None
    usable_phone: str | None = None
    if seed_phone is not None:
        if is_toll_free_phone(seed_phone):
            _record_refusal(
                refusals,
                RefusalReceipt(
                    subject_id=seed.subject_id,
                    candidate_value=seed_phone,
                    reason="toll_free_switchboard",
                    detail="Toll-free number skipped as website binding key",
                ),
                spine,
                persist=True,
            )
        else:
            usable_phone = seed_phone

    norm_name = normalize_entity_name(seed.name)
    generic_set = _STOP_TOKENS | {tok.lower() for tok in contract.generic_tokens}
    place_tokens = set(re.findall(r"[a-z0-9]+", f"{seed.city} {seed.region}".lower()))
    distinctive_tokens = [
        tok
        for tok in norm_name.split()
        if len(tok) > 2 and tok not in generic_set and tok not in place_tokens
    ]
    seed_registry = normalize_registry_id(seed.registry_id) if seed.registry_id.strip() else ""
    seed_address = normalize_address(seed.address) if seed.address.strip() else ""
    seed_city = seed.city.strip().lower()
    seed_region = seed.region.strip().lower()

    if not candidates:
        return Envelope.not_found(
            task="website_binding",
            subject_id=seed.subject_id,
            notes="No candidate websites provided",
            refusals=refusals,
            provenance={"json_ld_bridges": []},
        )

    # Pass 1: collect directory JSON-LD bridges and filter directory hosts.
    bridge_urls: list[str] = []
    bridge_domains: set[str] = set()
    non_dir_candidates: list[tuple[CandidateSite, str, str]] = []

    for cand in candidates:
        try:
            canon_url = canonicalize_url(cand.url)
        except ValueError:
            continue
        cand_domain = normalize_domain(canon_url)
        if not cand_domain:
            continue

        if is_directory_host(cand_domain):
            bridge = extract_json_ld_website(cand.json_ld)
            if bridge:
                if bridge not in bridge_urls:
                    bridge_urls.append(bridge)
                bridge_dom = normalize_domain(bridge)
                if bridge_dom:
                    bridge_domains.add(bridge_dom)
            _record_refusal(
                refusals,
                RefusalReceipt(
                    subject_id=seed.subject_id,
                    candidate_value=cand_domain,
                    reason="directory_domain_only",
                    detail=(
                        f"Excluded directory host {cand_domain}"
                        + (f"; discovered JSON-LD bridge {bridge}" if bridge else "")
                    ),
                    source_url=canon_url,
                ),
                spine,
                persist=True,
            )
            continue

        if cand.source_tier == "historical_archive":
            _record_refusal(
                refusals,
                RefusalReceipt(
                    subject_id=seed.subject_id,
                    candidate_value=cand_domain,
                    reason="stale_historical_archive",
                    detail="Historical archive page cannot prove live domain ownership",
                    source_url=canon_url,
                ),
                spine,
                persist=True,
            )
            continue

        if spine is not None:
            prior_refusal = spine.get_refusal(seed.subject_id, cand_domain)
            if prior_refusal is not None:
                refusals.append(prior_refusal)
                continue

        non_dir_candidates.append((cand, canon_url, cand_domain))

    # Pass 2: score non-directory candidates (local-phone-first priority).
    accepted_candidates: list[_ScoredCandidate] = []
    for cand, canon_url, cand_domain in non_dir_candidates:
        scored, refusal = _score_candidate(
            seed=seed,
            cand=cand,
            canon_url=canon_url,
            cand_domain=cand_domain,
            usable_phone=usable_phone,
            seed_registry=seed_registry,
            seed_address=seed_address,
            seed_city=seed_city,
            seed_region=seed_region,
            norm_name=norm_name,
            distinctive_tokens=distinctive_tokens,
            bridge_domains=bridge_domains,
        )
        if refusal is not None:
            _record_refusal(refusals, refusal, spine, persist=True)
            continue
        if scored is not None:
            accepted_candidates.append(scored)

    if not accepted_candidates:
        return Envelope.held(
            task="website_binding",
            subject_id=seed.subject_id,
            notes="No candidate site passed multi-key corroboration",
            refusals=refusals,
            provenance={"json_ld_bridges": bridge_urls},
        )

    best = max(accepted_candidates, key=lambda item: item.priority)
    if spine is not None:
        spine.add_observation(
            entity_id=seed.subject_id,
            key_type="domain",
            raw_value=best.domain,
            source_url=best.canonical_url,
            snippet=f"Bound website via keys: {', '.join(best.matched_keys)}",
            source_tier=best.source_tier,
        )
        if best.phone_matched and usable_phone is not None:
            spine.add_observation(
                entity_id=seed.subject_id,
                key_type="phone",
                raw_value=usable_phone,
                source_url=best.canonical_url,
                source_tier=best.source_tier,
            )
        if "entity_name" in best.matched_keys and seed.name.strip():
            spine.add_observation(
                entity_id=seed.subject_id,
                key_type="entity_name",
                raw_value=seed.name,
                source_url=best.canonical_url,
                source_tier=best.source_tier,
            )
        if "registry_id" in best.matched_keys and seed_registry:
            spine.add_observation(
                entity_id=seed.subject_id,
                key_type="registry_id",
                raw_value=seed_registry,
                source_url=best.canonical_url,
                source_tier=best.source_tier,
            )

    evidence = EvidenceItem(
        url=best.canonical_url,
        shows=f"Bound {best.domain} via keys: {', '.join(best.matched_keys)}",
        source_tier=best.source_tier,
        page_sha256=sha256_text(best.page_text),
        is_snippet=(best.source_tier == "search_snippet"),
    )
    return Envelope.resolved(
        task="website_binding",
        subject_id=seed.subject_id,
        value=best.domain,
        method=best.method,
        confidence=best.confidence,
        evidence=[evidence],
        refusals=refusals,
        notes=f"Bound website {best.domain} via {', '.join(best.matched_keys)}",
        provenance={
            "domain": best.domain,
            "url": best.canonical_url,
            "matched_keys": list(best.matched_keys),
            "phone_matched": best.phone_matched,
            "bridge_matched": best.bridge_matched,
            "json_ld_bridges": bridge_urls,
        },
    )
