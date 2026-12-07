"""Outreach anecdote filter enforcing strict zero forced-fill and judge safety gating."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from openprospect.contracts import (
    Envelope,
    EvidenceItem,
    ICPContract,
    RefusalReceipt,
    SourceTier,
    canonicalize_url,
    sha256_text,
)
from openprospect.ports import JudgePort, QuestionSpec

_WEAK_TIERS: frozenset[str] = frozenset({"search_snippet", "historical_archive"})


@dataclass(frozen=True)
class AnecdoteCandidate:
    """Single candidate personal or professional outreach anecdote with source URL."""

    category: Literal["personal", "professional"]
    claim: str
    source_url: str
    source_tier: SourceTier = "first_party_page"
    excerpt: str = ""


def filter_anecdotes(
    *,
    subject_id: str,
    candidates: list[AnecdoteCandidate],
    contract: ICPContract,
    judge_port: JudgePort | None = None,
) -> Envelope:
    """Filter outreach anecdotes with zero forced-fill; returns held when none survive."""
    rejected_phrases = tuple(p.strip().lower() for p in contract.rejected_anecdote_phrases if p)
    refusals: list[RefusalReceipt] = []
    pre_filtered: list[tuple[AnecdoteCandidate, str]] = []

    for cand in candidates:
        claim = " ".join((cand.claim or "").split())
        raw_url = (cand.source_url or "").strip()
        if not raw_url:
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=claim[:80] or "<empty>",
                    reason="other",
                    detail="Anecdote missing source_url",
                )
            )
            continue

        try:
            canon_url = canonicalize_url(raw_url)
        except ValueError as exc:
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=claim[:80] or raw_url,
                    reason="other",
                    detail=f"Invalid anecdote source_url: {exc}",
                    source_url=raw_url,
                )
            )
            continue

        if len(claim) < 15:
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=claim or "<short>",
                    reason="other",
                    detail="Anecdote claim is too short to be specific",
                    source_url=canon_url,
                )
            )
            continue

        if cand.source_tier == "historical_archive":
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=claim[:80],
                    reason="stale_historical_archive",
                    detail="Historical archive claim rejected for live outreach anecdote",
                    source_url=canon_url,
                )
            )
            continue

        if cand.source_tier in _WEAK_TIERS:
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=claim[:80],
                    reason="other",
                    detail="Search-snippet-only claim rejected; require verified full page source",
                    source_url=canon_url,
                )
            )
            continue

        combined_low = f"{claim} {cand.excerpt}".lower()
        matched_phrase = next((phrase for phrase in rejected_phrases if phrase in combined_low), "")
        if matched_phrase:
            refusals.append(
                RefusalReceipt(
                    subject_id=subject_id,
                    candidate_value=claim[:80],
                    reason="other",
                    detail=f"Rejected generic phrase {matched_phrase!r}",
                    source_url=canon_url,
                )
            )
            continue

        pre_filtered.append((cand, canon_url))

    survivors: list[tuple[AnecdoteCandidate, str, float]] = []
    if pre_filtered and judge_port is not None:
        threshold = contract.thresholds.anecdote_safety
        items = [
            {
                "id": f"anec-{idx}",
                "category": cand.category,
                "claim": " ".join(cand.claim.split()),
                "excerpt": cand.excerpt,
                "source_url": canon_url,
            }
            for idx, (cand, canon_url) in enumerate(pre_filtered)
        ]
        question = QuestionSpec(
            name="anecdote_safety",
            kind="binary",
            prompt=(
                "Is this outreach anecdote concrete, factually grounded in the cited page, "
                "non-intrusive, and safe for professional B2B outreach?"
            ),
            threshold=threshold,
        )
        verdicts = judge_port.judge_batch(items, {"anecdote_safety": question})
        by_id = {v.item_id: v for v in verdicts if v.question == "anecdote_safety"}

        for idx, (cand, canon_url) in enumerate(pre_filtered):
            verdict = by_id.get(f"anec-{idx}")
            score = (
                verdict.probability
                if (verdict is not None and verdict.probability is not None)
                else (verdict.confidence if verdict is not None else 0.0)
            )
            if score >= threshold:
                survivors.append((cand, canon_url, float(score)))
            else:
                refusals.append(
                    RefusalReceipt(
                        subject_id=subject_id,
                        candidate_value=" ".join(cand.claim.split())[:80],
                        reason="other",
                        detail=(
                            f"Rejected by anecdote_safety gate ({score:.2f} < {threshold:.2f})"
                        ),
                        source_url=canon_url,
                    )
                )
    else:
        for cand, canon_url in pre_filtered:
            is_primary = cand.source_tier in ("first_party_page", "authoritative_filing")
            base_conf = 0.88 if is_primary else 0.78
            survivors.append((cand, canon_url, base_conf))

    # Deduplicate by normalized claim text while preserving order.
    deduped: list[tuple[AnecdoteCandidate, str, float]] = []
    seen_claims: set[str] = set()
    for cand, canon_url, score in survivors:
        norm = " ".join(cand.claim.split()).lower()
        if norm not in seen_claims:
            seen_claims.add(norm)
            deduped.append((cand, canon_url, score))

    if not deduped:
        return Envelope.held(
            task="anecdotes",
            subject_id=subject_id,
            notes="No safe, source-grounded anecdotes survived filters; returning held",
            refusals=refusals,
            provenance={"candidate_count": len(candidates), "kept_count": 0},
        )

    evidence_items: list[EvidenceItem] = []
    payload: list[dict[str, str]] = []
    for cand, canon_url, _ in deduped:
        clean_claim = " ".join(cand.claim.split())
        clean_excerpt = " ".join(cand.excerpt.split())
        evidence_items.append(
            EvidenceItem(
                url=canon_url,
                shows=f"[{cand.category}] {clean_claim}",
                source_tier=cand.source_tier,
                quote_sha256=sha256_text(clean_excerpt or clean_claim),
                is_snippet=False,
            )
        )
        payload.append(
            {
                "category": cand.category,
                "claim": clean_claim,
                "source_url": canon_url,
                "source_tier": cand.source_tier,
                "excerpt": clean_excerpt,
            }
        )

    confidence = round(min(max(min(score for _, _, score in deduped), 0.60), 0.95), 4)
    return Envelope.resolved(
        task="anecdotes",
        subject_id=subject_id,
        value=payload,
        method="explicit",
        confidence=confidence,
        evidence=evidence_items,
        refusals=refusals,
        notes=f"Retained {len(payload)} verified outreach anecdote(s)",
        provenance={"candidate_count": len(candidates), "kept_count": len(payload)},
    )
