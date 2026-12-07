"""LinkedIn personal profile matcher with same-name-different-firm refusal tracking."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal, Sequence
from urllib.parse import urlsplit

from openprospect.contracts import (
    Envelope,
    EvidenceItem,
    Method,
    RefusalReceipt,
    sha256_text,
)
from openprospect.dialect import extract_domain_stem
from openprospect.ports import SearchHit
from openprospect.spine import normalize_domain, normalize_entity_name

_STOP_FIRM_TOKENS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "inc",
        "llc",
        "ltd",
        "corp",
        "company",
        "corporation",
        "limited",
        "group",
        "services",
        "service",
        "solutions",
        "systems",
        "management",
        "partners",
        "associates",
        "consulting",
        "enterprise",
        "enterprises",
        "commercial",
        "industrial",
        "national",
        "american",
        "regional",
        "local",
        "metro",
        "global",
        "premier",
        "quality",
        "express",
    }
)


@dataclass(frozen=True)
class LinkedInMatch:
    """Normalized LinkedIn personal profile match tied to a firm."""

    url: str
    tier: Literal["verified", "fuzzy"]
    matched_firm_tokens: list[str]
    slug: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "tier": self.tier,
            "matched_firm_tokens": list(self.matched_firm_tokens),
            "slug": self.slug,
        }


def _strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(ch)
    )


def _extract_linkedin_slug(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or parts[0].lower() != "in":
        return None
    slug = parts[1].strip().lower()
    if not slug or slug in ("dir", "pub", "search"):
        return None
    canonical = f"https://www.linkedin.com/in/{slug}"
    return canonical, slug


def _name_match_strength(
    full_name: str,
    title: str,
    slug: str,
) -> Literal["exact", "partial", "none"]:
    cleaned = re.sub(r"[^a-z\s'-]", " ", _strip_accents(full_name).lower())
    parts = [part.strip("-'") for part in cleaned.split() if part.strip("-'")]
    if len(parts) < 2:
        return "none"
    first = parts[0]
    last = parts[-1]

    title_norm = _strip_accents(title).lower()
    slug_norm = _strip_accents(slug).lower()
    slug_tokens = [tok for tok in re.split(r"[^a-z0-9]+", slug_norm) if tok]

    last_in_title = bool(re.search(rf"\b{re.escape(last)}\b", title_norm))
    last_in_slug = last in slug_tokens or (len(last) >= 4 and last in slug_norm)
    if not (last_in_title or last_in_slug):
        return "none"

    first_in_title = bool(re.search(rf"\b{re.escape(first)}\b", title_norm))
    first_in_slug = first in slug_tokens or (len(first) >= 4 and first in slug_norm)
    if first_in_title or first_in_slug:
        return "exact"

    prefix = first[:3] if len(first) >= 3 else first
    prefix_in_title = bool(re.search(rf"\b{re.escape(prefix)}[a-z]*\b", title_norm))
    prefix_in_slug = any(tok.startswith(prefix) for tok in slug_tokens)
    if prefix_in_title or prefix_in_slug:
        return "partial"

    return "none"


def match_linkedin_hits(
    *,
    subject_id: str,
    full_name: str,
    company: str,
    domain: str,
    hits: list[SearchHit],
    generic_tokens: Sequence[str] = (),
) -> Envelope:
    """Match LinkedIn /in/ search hits against a person and company, refusing firm mismatches."""
    if not full_name.strip() or not (company.strip() or domain.strip()):
        return Envelope.insufficient_input(
            task="linkedin_match",
            subject_id=subject_id,
            notes="full_name and at least one of company or domain are required",
        )

    stop = _STOP_FIRM_TOKENS | {tok.strip().lower() for tok in generic_tokens if tok.strip()}
    norm_company = normalize_entity_name(company)
    firm_tokens = [tok for tok in norm_company.split() if len(tok) >= 3 and tok not in stop]
    domain_clean = normalize_domain(domain) or ""
    domain_stem = extract_domain_stem(domain_clean) if domain_clean else ""
    if domain_stem and len(domain_stem) >= 3 and domain_stem not in stop:
        if domain_stem not in firm_tokens:
            firm_tokens.append(domain_stem)

    if not firm_tokens and not domain_clean and not norm_company:
        return Envelope.insufficient_input(
            task="linkedin_match",
            subject_id=subject_id,
            notes="No distinctive company or domain tokens available for LinkedIn matching",
        )

    candidates: list[tuple[tuple[int, int, int, int], LinkedInMatch, EvidenceItem]] = []
    refusals: list[RefusalReceipt] = []
    seen_slugs: set[str] = set()

    for hit in hits:
        extracted = _extract_linkedin_slug(hit.url)
        if extracted is None:
            continue
        canon_url, slug = extracted
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)

        name_strength = _name_match_strength(full_name, hit.title, slug)
        if name_strength == "none":
            continue

        blob = _strip_accents(f"{hit.title} {hit.snippet}").lower()
        matched_tokens: list[str] = []
        for tok in firm_tokens:
            if re.search(rf"\b{re.escape(tok)}\b", blob) or (len(tok) >= 5 and tok in blob):
                if tok not in matched_tokens:
                    matched_tokens.append(tok)

        domain_hit = bool(domain_clean and domain_clean in blob)
        if domain_hit and domain_clean not in matched_tokens:
            matched_tokens.append(domain_clean)

        full_company_hit = bool(norm_company and norm_company in normalize_entity_name(blob))

        if not matched_tokens and not full_company_hit:
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=canon_url,
                    reason="same_name_different_firm",
                    detail=(
                        f"LinkedIn profile {slug} matches {full_name} "
                        f"but lacks corroboration for {company or domain_clean}"
                    ),
                    source_url=canon_url,
                )
            )
            continue

        strong_firm = (
            domain_hit
            or full_company_hit
            or (bool(domain_stem) and domain_stem in matched_tokens)
            or len(matched_tokens) >= 2
            or (
                len(firm_tokens) == 1
                and len(matched_tokens) == 1
                and len(matched_tokens[0]) >= 5
            )
        )
        tier: Literal["verified", "fuzzy"] = (
            "verified" if (name_strength == "exact" and strong_firm) else "fuzzy"
        )

        match = LinkedInMatch(
            url=canon_url,
            tier=tier,
            matched_firm_tokens=matched_tokens,
            slug=slug,
        )
        snippet_text = f"{hit.title} | {hit.snippet}".strip(" |")
        evidence = EvidenceItem(
            url=canon_url,
            shows=snippet_text[:280] or f"LinkedIn profile {slug} for {full_name}",
            source_tier="search_snippet",
            quote_sha256=sha256_text(snippet_text),
            is_snippet=True,
        )
        score = (
            1 if tier == "verified" else 0,
            1 if domain_hit or full_company_hit else 0,
            len(matched_tokens),
            -hit.rank,
        )
        candidates.append((score, match, evidence))

    if not candidates:
        return Envelope.not_found(
            task="linkedin_match",
            subject_id=subject_id,
            notes=(
                f"No corroborated LinkedIn /in/ profile matched "
                f"{full_name} at {company or domain}"
            ),
            refusals=refusals,
            provenance={"company": company, "domain": domain_clean},
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    top_score, top_match, top_evidence = candidates[0]

    # Hold if two distinct profiles tie at the top score (ambiguous identity at same firm).
    if len(candidates) > 1 and candidates[1][0][:3] == top_score[:3]:
        tied_matches = [candidates[0][1].to_dict(), candidates[1][1].to_dict()]
        return Envelope.held(
            task="linkedin_match",
            subject_id=subject_id,
            notes=(
                f"Ambiguous LinkedIn match: multiple profiles for {full_name} "
                f"corroborated {company or domain_clean}"
            ),
            evidence=[candidates[0][2], candidates[1][2]],
            refusals=refusals,
            provenance={"candidates": tied_matches},
        )

    # Search-snippet-only evidence is strictly capped at confidence <= 0.65.
    confidence = 0.65 if top_match.tier == "verified" else 0.55
    method: Method = "corroborated" if top_match.tier == "verified" else "inferred"
    return Envelope.resolved(
        task="linkedin_match",
        subject_id=subject_id,
        value=top_match.to_dict(),
        method=method,
        confidence=confidence,
        evidence=[top_evidence],
        refusals=refusals,
        notes=f"Matched LinkedIn profile {top_match.slug} ({top_match.tier})",
        provenance={
            "url": top_match.url,
            "tier": top_match.tier,
            "slug": top_match.slug,
            "matched_firm_tokens": list(top_match.matched_firm_tokens),
        },
    )
