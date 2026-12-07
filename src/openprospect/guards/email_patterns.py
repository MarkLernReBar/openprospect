"""Email pattern learning, 2-proof gating, catch-all handling, and mailbox verification."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from openprospect.contracts import (
    Envelope,
    EvidenceItem,
    ICPContract,
    RefusalReceipt,
    SourcePolicy,
    SourceTier,
    canonicalize_url,
)
from openprospect.ports import VerifyPort
from openprospect.spine import normalize_domain

PATTERN_NAMES: tuple[str, ...] = (
    "first.last",
    "flast",
    "first_last",
    "first",
    "firstl",
    "last.first",
    "f.last",
)

PATTERN_DIRECTORY_HOSTS: frozenset[str] = frozenset(
    {
        "rocketreach.co",
        "apollo.io",
        "hunter.io",
        "snov.io",
        "lusha.com",
        "zoominfo.com",
        "contactout.com",
        "signalhire.com",
        "seamless.ai",
    }
)

_ROLE_LOCALS: frozenset[str] = frozenset(
    {
        "info",
        "sales",
        "support",
        "contact",
        "admin",
        "hello",
        "office",
        "billing",
        "hr",
        "careers",
        "jobs",
        "team",
        "marketing",
        "help",
        "service",
        "dispatch",
        "noreply",
        "no-reply",
        "press",
        "media",
    }
)

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


@dataclass(frozen=True)
class CoworkerEmail:
    """Observed coworker email sample used to learn a company's domain pattern."""

    first_name: str
    last_name: str
    email: str
    source_url: str
    source_tier: SourceTier = "first_party_page"


def _clean_name_part(name: str) -> str:
    ascii_text = "".join(
        ch for ch in unicodedata.normalize("NFKD", name or "") if not unicodedata.combining(ch)
    )
    return re.sub(r"[^a-z]", "", ascii_text.lower())


def _is_pattern_directory_url(url: str) -> bool:
    domain = normalize_domain(url)
    return bool(domain and domain in PATTERN_DIRECTORY_HOSTS)


def _canonical_evidence(items: list[EvidenceItem]) -> list[EvidenceItem]:
    out: list[EvidenceItem] = []
    for item in items:
        try:
            canon = canonicalize_url(item.url)
        except ValueError:
            continue
        out.append(
            EvidenceItem(
                url=canon,
                shows=item.shows,
                source_tier=item.source_tier,
                quote_sha256=item.quote_sha256,
                page_sha256=item.page_sha256,
                retrieved_at=item.retrieved_at,
                is_snippet=item.is_snippet or item.source_tier == "search_snippet",
            )
        )
    return out


def _cap_confidence_for_evidence(base: float, evidence: list[EvidenceItem]) -> float:
    if not evidence:
        return base
    if all(item.source_tier == "historical_archive" for item in evidence):
        return min(base, 0.59)
    if all(item.is_snippet or item.source_tier == "search_snippet" for item in evidence):
        return min(base, 0.65)
    return base


def infer_pattern(first_name: str, last_name: str, email: str) -> str | None:
    """Infer which canonical pattern in PATTERN_NAMES matches a person's email address."""
    raw_email = (email or "").strip().lower()
    if "@" not in raw_email:
        return None
    local = raw_email.split("@", 1)[0].strip()
    if not local or local in _ROLE_LOCALS:
        return None

    first = _clean_name_part(first_name)
    last = _clean_name_part(last_name)
    if not first or not last:
        return None

    candidates = {
        "first.last": f"{first}.{last}",
        "flast": f"{first[0]}{last}",
        "first_last": f"{first}_{last}",
        "first": first,
        "firstl": f"{first}{last[0]}",
        "last.first": f"{last}.{first}",
        "f.last": f"{first[0]}.{last}",
    }
    for name in PATTERN_NAMES:
        if local == candidates[name]:
            return name
    return None


def render_pattern(first_name: str, last_name: str, domain: str, pattern: str) -> str:
    """Render an email address for a person and domain using a canonical pattern."""
    if pattern not in PATTERN_NAMES:
        raise ValueError(f"Unsupported email pattern: {pattern!r}")
    first = _clean_name_part(first_name)
    last = _clean_name_part(last_name)
    dom = normalize_domain(domain) or domain.strip().lower()
    if not first or not last or not dom or "." not in dom:
        raise ValueError("Valid first_name, last_name, and domain are required")

    mapping = {
        "first.last": f"{first}.{last}",
        "flast": f"{first[0]}{last}",
        "first_last": f"{first}_{last}",
        "first": first,
        "firstl": f"{first}{last[0]}",
        "last.first": f"{last}.{first}",
        "f.last": f"{first[0]}.{last}",
    }
    return f"{mapping[pattern]}@{dom}"


def learn_domain_pattern(
    domain: str,
    samples: list[CoworkerEmail],
    source_policy: SourcePolicy,
) -> tuple[str | None, list[CoworkerEmail], list[RefusalReceipt]]:
    """Learn a domain email pattern needing >=2 agreeing coworker samples under source_policy."""
    target_domain = normalize_domain(domain) or domain.strip().lower()
    refusals: list[RefusalReceipt] = []
    if not target_domain:
        return None, [], refusals

    unique_samples: dict[str, tuple[str, CoworkerEmail]] = {}
    for sample in samples:
        addr = sample.email.strip().lower()
        if "@" not in addr:
            continue
        local, addr_domain = addr.split("@", 1)
        norm_addr_domain = normalize_domain(addr_domain) or addr_domain.strip().lower()
        if norm_addr_domain != target_domain:
            continue
        if local in _ROLE_LOCALS:
            continue

        if sample.source_tier == "historical_archive":
            refusals.append(
                RefusalReceipt(
                    subject_id=target_domain,
                    candidate_value=addr,
                    reason="stale_historical_archive",
                    detail="Historical archive coworker email cannot prove live domain pattern",
                    source_url=sample.source_url,
                )
            )
            continue

        is_dir = (
            sample.source_tier == "third_party_directory"
            or _is_pattern_directory_url(sample.source_url)
        )
        if source_policy == "first_party_only" and is_dir:
            refusals.append(
                RefusalReceipt(
                    subject_id=target_domain,
                    candidate_value=addr,
                    reason="directory_domain_only",
                    detail="Pattern directory sample excluded under first_party_only source_policy",
                    source_url=sample.source_url,
                )
            )
            continue

        pattern = infer_pattern(sample.first_name, sample.last_name, addr)
        if pattern is None:
            continue
        if addr not in unique_samples:
            unique_samples[addr] = (pattern, sample)

    counts = Counter(pat for pat, _ in unique_samples.values())
    if not counts:
        refusals.append(
            RefusalReceipt(
                subject_id=target_domain,
                candidate_value=target_domain,
                reason="unverified_email_pattern",
                detail="No eligible coworker email samples matched a known pattern",
            )
        )
        return None, [], refusals

    ranked = counts.most_common()
    top_pattern, top_count = ranked[0]
    if top_count < 2:
        refusals.append(
            RefusalReceipt(
                subject_id=target_domain,
                candidate_value=target_domain,
                reason="unverified_email_pattern",
                detail=f"Need >=2 agreeing coworker samples for {target_domain}, got {top_count}",
            )
        )
        return None, [], refusals

    if len(ranked) > 1 and ranked[1][1] == top_count:
        refusals.append(
            RefusalReceipt(
                subject_id=target_domain,
                candidate_value=target_domain,
                reason="unverified_email_pattern",
                detail=(
                    f"Conflicting email patterns tied for {target_domain}: "
                    f"{top_pattern} vs {ranked[1][0]} ({top_count} each)"
                ),
            )
        )
        return None, [], refusals

    supporting = [sample for pat, sample in unique_samples.values() if pat == top_pattern]
    return top_pattern, supporting, refusals


def _extract_published_exact(
    *,
    first_name: str,
    last_name: str,
    target_domain: str,
    published_emails: list[EvidenceItem],
    source_policy: SourcePolicy,
) -> tuple[str | None, list[EvidenceItem]]:
    first = _clean_name_part(first_name)
    last = _clean_name_part(last_name)
    matched_email: str | None = None
    matched_evidence: list[EvidenceItem] = []

    for item in _canonical_evidence(published_emails):
        if item.source_tier == "historical_archive":
            continue
        if source_policy == "first_party_only" and (
            item.source_tier == "third_party_directory" or _is_pattern_directory_url(item.url)
        ):
            continue

        for found in _EMAIL_RE.findall(item.shows):
            addr = found.lower()
            local, addr_domain = addr.split("@", 1)
            if local in _ROLE_LOCALS:
                continue
            norm_addr_dom = normalize_domain(addr_domain) or addr_domain
            if norm_addr_dom != target_domain:
                continue
            if matched_email is None:
                # Prefer an address whose local part references the contact's first or last name.
                if (first and first in local) or (last and last in local) or (
                    infer_pattern(first_name, last_name, addr) is not None
                ):
                    matched_email = addr
                    matched_evidence.append(item)
            elif addr == matched_email:
                matched_evidence.append(item)

    return matched_email, matched_evidence


def recover_email(
    *,
    subject_id: str,
    first_name: str,
    last_name: str,
    domain: str,
    published_emails: list[EvidenceItem],
    coworker_samples: list[CoworkerEmail],
    employment_evidence: list[EvidenceItem],
    verify_port: VerifyPort,
    contract: ICPContract,
) -> Envelope:
    """Recover a contact's work email via published_exact first, then 2-proof pattern recovery."""
    if not first_name.strip() or not last_name.strip() or not domain.strip():
        return Envelope.insufficient_input(
            task="email_recovery",
            subject_id=subject_id,
            notes="first_name, last_name, and domain are required for email recovery",
        )

    target_domain = normalize_domain(domain) or domain.strip().lower()
    if "." not in target_domain:
        return Envelope.insufficient_input(
            task="email_recovery",
            subject_id=subject_id,
            notes=f"Invalid domain for email recovery: {domain!r}",
        )

    # Priority 1: published_exact address directly observed on a live source.
    pub_email, pub_evidence = _extract_published_exact(
        first_name=first_name,
        last_name=last_name,
        target_domain=target_domain,
        published_emails=published_emails,
        source_policy=contract.source_policy,
    )
    if pub_email and pub_evidence:
        conf = _cap_confidence_for_evidence(0.95, pub_evidence)
        return Envelope.resolved(
            task="email_recovery",
            subject_id=subject_id,
            value={"email": pub_email, "label": "published_exact"},
            method="explicit",
            confidence=conf,
            evidence=pub_evidence,
            notes=f"Matched published exact work email {pub_email}",
            provenance={
                "email": pub_email,
                "label": "published_exact",
                "domain": target_domain,
            },
        )

    # Priority 2: 2-proof gate (live employment evidence + >=2 agreeing coworker samples).
    live_emp = [
        item
        for item in _canonical_evidence(employment_evidence)
        if item.source_tier != "historical_archive"
    ]
    if not live_emp:
        return Envelope.held(
            task="email_recovery",
            subject_id=subject_id,
            notes="Missing live employment evidence required for 2-proof email recovery",
            refusals=[
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=target_domain,
                    reason="unverified_email_pattern",
                    detail="Cannot apply domain email pattern without live employment proof",
                )
            ],
            provenance={"domain": target_domain},
        )

    pattern, supporting, learn_refusals = learn_domain_pattern(
        target_domain,
        coworker_samples,
        contract.source_policy,
    )
    if pattern is None:
        return Envelope.held(
            task="email_recovery",
            subject_id=subject_id,
            notes=f"No proven >=2-sample email pattern learned for {target_domain}",
            evidence=live_emp,
            refusals=learn_refusals,
            provenance={"domain": target_domain},
        )

    candidate_email = render_pattern(first_name, last_name, target_domain, pattern)
    coworker_evidence: list[EvidenceItem] = []
    for sample in supporting:
        try:
            canon_src = canonicalize_url(sample.source_url)
        except ValueError:
            continue
        coworker_evidence.append(
            EvidenceItem(
                url=canon_src,
                shows=(
                    f"Coworker pattern sample ({pattern}): "
                    f"{sample.first_name} {sample.last_name} <{sample.email}>"
                ),
                source_tier=sample.source_tier,
                is_snippet=(sample.source_tier == "search_snippet"),
            )
        )
    proof_evidence = live_emp + coworker_evidence

    # Priority 3: Probe DNS / catch-all topology BEFORE spending a mailbox verification call.
    topology = verify_port.probe_domain(target_domain)
    if topology.null_mx:
        return Envelope.not_found(
            task="email_recovery",
            subject_id=subject_id,
            notes=f"Domain {target_domain} publishes null MX (no inbound mail accepted)",
            refusals=learn_refusals,
            provenance={
                "domain": target_domain,
                "null_mx": True,
                "pattern": pattern,
                "sample_count": len(supporting),
            },
        )

    def _handle_catch_all() -> Envelope:
        receipt = RefusalReceipt(
            subject_id=subject_id,
            candidate_value=candidate_email,
            reason="catch_all_domain",
            detail=f"Domain {target_domain} accepts all mail (catch-all); cannot SMTP-verify",
        )
        all_refusals = learn_refusals + [receipt]
        if not contract.contacts.accept_catch_all:
            return Envelope.held(
                task="email_recovery",
                subject_id=subject_id,
                notes=(
                    f"Held {candidate_email}: {target_domain} is catch-all and "
                    "contract.contacts.accept_catch_all is False"
                ),
                evidence=proof_evidence,
                refusals=all_refusals,
                provenance={
                    "domain": target_domain,
                    "candidate_email": candidate_email,
                    "catch_all": True,
                    "pattern": pattern,
                    "sample_count": len(supporting),
                },
            )
        conf = _cap_confidence_for_evidence(0.72, proof_evidence)
        return Envelope.resolved(
            task="email_recovery",
            subject_id=subject_id,
            value={
                "email": candidate_email,
                "label": "pattern_verified",
                "pattern": pattern,
                "sample_count": len(supporting),
                "catch_all": True,
            },
            method="corroborated",
            confidence=conf,
            evidence=proof_evidence,
            refusals=all_refusals,
            notes=f"Accepted catch-all address {candidate_email} as pattern_verified",
            provenance={
                "email": candidate_email,
                "label": "pattern_verified",
                "domain": target_domain,
                "pattern": pattern,
                "sample_count": len(supporting),
                "catch_all": True,
            },
        )

    if topology.catch_all is True:
        return _handle_catch_all()

    # Priority 4: Verify candidate mailbox on non-catch-all domain.
    verdict = verify_port.verify_email(candidate_email)
    if verdict.status == "valid":
        conf = _cap_confidence_for_evidence(0.93, proof_evidence)
        return Envelope.resolved(
            task="email_recovery",
            subject_id=subject_id,
            value={
                "email": candidate_email,
                "label": "verified",
                "pattern": pattern,
                "sample_count": len(supporting),
                "catch_all": False,
            },
            method="corroborated",
            confidence=conf,
            evidence=proof_evidence,
            refusals=learn_refusals,
            notes=f"Verified {candidate_email} via {verdict.provider or 'verify_port'}",
            provenance={
                "email": candidate_email,
                "label": "verified",
                "domain": target_domain,
                "pattern": pattern,
                "sample_count": len(supporting),
                "verifier_status": verdict.status,
                "provider": verdict.provider,
            },
        )
    if verdict.status == "catch_all":
        return _handle_catch_all()
    if verdict.status == "invalid":
        return Envelope.not_found(
            task="email_recovery",
            subject_id=subject_id,
            notes=f"Candidate mailbox {candidate_email} failed verification (invalid)",
            refusals=learn_refusals,
            provenance={
                "email": candidate_email,
                "domain": target_domain,
                "pattern": pattern,
                "verifier_status": "invalid",
            },
        )
    if verdict.status == "provider_error":
        return Envelope.provider_failure(
            task="email_recovery",
            subject_id=subject_id,
            errors=[verdict.detail or f"Email verifier failed for {candidate_email}"],
            notes="Email verification provider returned an error",
            provenance={
                "email": candidate_email,
                "domain": target_domain,
                "provider": verdict.provider,
            },
        )

    return Envelope.held(
        task="email_recovery",
        subject_id=subject_id,
        notes=f"Candidate mailbox {candidate_email} returned {verdict.status}; held",
        evidence=proof_evidence,
        refusals=learn_refusals,
        provenance={
            "email": candidate_email,
            "domain": target_domain,
            "pattern": pattern,
            "verifier_status": verdict.status,
        },
    )
