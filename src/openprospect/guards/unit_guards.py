"""Observed sizing metric extractor with false-positive guards and under-count floor."""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass

from openprospect.contracts import (
    Envelope,
    EvidenceItem,
    SizingMetricContract,
    canonicalize_url,
    sha256_text,
)
from openprospect.ports import RetainedPage
from openprospect.spine import normalize_domain

_ID_CTX = re.compile(
    r"(?:(?:property|listing|unit|ref(?:erence)?|item|mls|suite|room|apt|apartment|"
    r"prop|sku|order|invoice|permit|license|dot|mc|npi)\s*"
    r"(?:id|no\.?|number|code|#)?|\b(?:id|no\.?|number|code|ref(?:erence)?))\s*[:#]?\s*$",
    re.IGNORECASE,
)

_OCCUPANCY = re.compile(
    r"(?:sleeps?\s*$|sleeps?\s+\d|accommodat\w*\s+up\s+to\s*$|"
    r"up\s+to\s+\d+\s+guests?|guests?\s*$|capacity\s*$)",
    re.IGNORECASE,
)

_REVIEW = re.compile(
    r"(?:^\s*/\s*\d|\bout\s+of\s*$|\d\.\d+\s*(?:average|rating)|"
    r"\bstars?\b|\bstar\s+rating\b|\breviews?\b|\btestimonials?\b)",
    re.IGNORECASE,
)

_MONEY = re.compile(
    r"(?:\$|£|€|\busd\b|\bgbp\b|\beur\b|\bfee\b|\bfees\b|\bdeposit\b|"
    r"per\s*(?:night|month|year|hour)|nightly|per\s*week|\bprice|\bcost\b|"
    r"breakage|discount|\bsalary\b|\brevenue\b|\bmillion\b|\bbillion\b)",
    re.IGNORECASE,
)

_DISTANCE = re.compile(
    r"(?:^\s*(?:to|from)\s+the\s+(?:beach|town|village|slope|lift|marina|"
    r"harbou?r|sea|ocean|lake|centre|center|station|airport)|"
    r"minutes?\s+(?:walk|drive|away)|miles?\s+from|"
    r"(?:walk|drive)\s+to\b|away\s+from)",
    re.IGNORECASE,
)

_UNIT_DESIG = re.compile(
    r"^(?:condo|suite|apartment|apt|unit|villa|chalet|cabin|cottage|lodge|residence|bay)\b",
    re.IGNORECASE,
)

_COMMUNITY = re.compile(
    r"\b(?:cul-?de-?sac|neighbou?rhood|community|complex|"
    r"condominium\s+complex|development|gated|block\s+of)\b",
    re.IGNORECASE,
)

_OPERATOR = re.compile(
    r"\b(?:we\s+(?:manage|operate|have|offer|own|run|service|maintain)|"
    r"our\s+(?:portfolio|collection|fleet|network|facilities|locations|units)|"
    r"managed\s+by\s+us|operated\s+by\s+us)\b",
    re.IGNORECASE,
)

_ASSET = re.compile(r"\.(?:jpg|jpeg|png|webp|gif|avif|svg)|[-_]\d{1,4}[-_.]|\d{1,4}[-_]\d{1,4}")

_PHONE_ADJACENT = re.compile(
    r"(?:\(\d{3}\)\s*|\d{3}[-.\s]\d{3}[-.\s]\d{4}|\b(?:tel|phone|call|fax|ext\.?)\s*[:#]?\s*$)",
    re.IGNORECASE,
)

_ZIP_PREFIX = re.compile(
    r"(?:,\s*[A-Z]{2}\s+$|\b(?:zip|postal|code)\s*[:#]?\s*$|"
    r"\b(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|"
    r"MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|"
    r"TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\s+$|"
    r"\b(?:texas|california|florida|ohio|georgia|washington|illinois|new\s+york)\s+$)",
    re.IGNORECASE,
)

_BLOCKED_MODIFIERS: frozenset[str] = frozenset(
    {
        "dollar",
        "dollars",
        "usd",
        "fee",
        "fees",
        "star",
        "stars",
        "review",
        "reviews",
        "mile",
        "miles",
        "minute",
        "minutes",
        "hour",
        "hours",
        "year",
        "years",
        "percent",
        "id",
        "no",
        "number",
        "code",
        "guest",
        "guests",
    }
)

_CLAUSE_SPLIT_RE = re.compile(r"[\n.!?]")
_PHONE_AFTER_RE = re.compile(r"^\s*[-.]\d{3,4}\b")
_FULL_PHONE_RE = re.compile(r"\d{3}[-.\s)]\s*\d{3}[-.\s]\d{4}")
_ZIP_PLUS4_RE = re.compile(r"^\s*-\d{4}\b")
_ALPHA_WORD_RE = re.compile(r"[A-Za-z]+")
_HASH_SUFFIX_RE = re.compile(r"#\s*$")
_UNIT_NUM_BEFORE_RE = re.compile(r"\b\d{1,4}[-_ ]?\s*$")
_LABEL_ID_BEFORE_RE = re.compile(r"\b(?:id|no\.?|number|code|#)\s*$", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


@functools.lru_cache(maxsize=64)
def _compile_noun_patterns(
    variants: tuple[str, ...],
) -> tuple[re.Pattern[str], re.Pattern[str]]:
    noun_alt = "|".join(re.escape(v) for v in variants)
    count_before_noun = re.compile(
        rf"(?<!\d)(?P<num>\d{{1,3}}(?:,\d{{3}})+|\d+)(?P<plus>\+)?\s+"
        rf"(?P<mods>(?:[A-Za-z-]+\s+){{0,2}})"
        rf"(?P<noun>{noun_alt})\b",
        re.IGNORECASE,
    )
    label_colon_count = re.compile(
        rf"\b(?P<noun>{noun_alt})\s*:\s*(?P<num>\d{{1,3}}(?:,\d{{3}})+|\d+)(?P<plus>\+)?\b",
        re.IGNORECASE,
    )
    return count_before_noun, label_colon_count


@dataclass(frozen=True)
class MetricExtraction:
    """Single validated inventory or sizing metric observed on a web page."""

    value: int
    noun: str
    source_url: str
    excerpt: str
    confidence: float


def _noun_variants(nouns: tuple[str, ...]) -> list[str]:
    variants: list[str] = []
    seen: set[str] = set()
    for raw in nouns:
        noun = raw.strip().lower()
        if not noun:
            continue
        candidates = [noun]
        if noun.endswith("ies") and len(noun) > 4:
            candidates.append(noun[:-3] + "y")
        elif noun.endswith("es") and len(noun) > 3:
            candidates.append(noun[:-2])
            candidates.append(noun[:-1])
        elif noun.endswith("s") and len(noun) > 2:
            candidates.append(noun[:-1])
        else:
            candidates.append(noun + "s")
        for cand in candidates:
            if cand not in seen:
                seen.add(cand)
                variants.append(cand)
    variants.sort(key=len, reverse=True)
    return variants


def _same_clause_before(text: str, pos: int, limit: int = 80) -> str:
    chunk = text[max(0, pos - limit) : pos]
    split = _CLAUSE_SPLIT_RE.split(chunk)
    return split[-1] if split else chunk


def _same_clause_after(text: str, pos: int, limit: int = 80) -> str:
    chunk = text[pos : min(len(text), pos + limit)]
    split = _CLAUSE_SPLIT_RE.split(chunk)
    return split[0] if split else chunk


def _guard_candidate(
    *,
    raw_num: str,
    value: int,
    noun: str,
    modifiers: str,
    before: str,
    after: str,
    full_span: str,
    max_plausible: int,
) -> tuple[bool, str]:
    if value <= 0 or value > max_plausible:
        return False, "out_of_plausible_range"

    # Reject years 1900..2039 unless formatted with a comma (e.g. "2,000 units").
    if 1900 <= value <= 2039 and "," not in raw_num:
        return False, "year_not_inventory"

    # Reject decimals or fractions like "4.5 units" or "5/5".
    if before.endswith((".", "/")):
        return False, "decimal_or_fraction"

    # Reject phone fragments.
    if _PHONE_ADJACENT.search(before[-24:]) or _PHONE_AFTER_RE.match(after):
        return False, "phone_number"
    if _FULL_PHONE_RE.search(before[-16:] + full_span + after[:16]):
        return False, "phone_number"

    # Reject 5-digit ZIP codes.
    digits_only = raw_num.replace(",", "")
    if len(digits_only) == 5 and "," not in raw_num:
        if _ZIP_PREFIX.search(before[-24:]) or _ZIP_PLUS4_RE.match(after):
            return False, "zip_code"

    # Reject intervening modifiers that shift meaning away from count.
    mod_tokens = [tok.lower() for tok in _ALPHA_WORD_RE.findall(modifiers)]
    if any(tok in _BLOCKED_MODIFIERS for tok in mod_tokens):
        return False, "blocked_modifier"

    # Reject hash / identifier prefixes: "#1234", "ID 1234", "Property ID: 496".
    if _HASH_SUFFIX_RE.search(before) or _ID_CTX.search(before[-35:]):
        return False, "identifier_not_inventory"

    # Reject currency / fee / price context.
    if _MONEY.search(before[-28:]) or _MONEY.search(after[:24]):
        return False, "price_or_fee_context"

    # Reject review or star counts.
    if _REVIEW.search(before[-24:]) or _REVIEW.search(after[:28]):
        return False, "review_score_not_inventory"

    # Reject occupancy and distance context.
    if _OCCUPANCY.search(before[-32:]) or _OCCUPANCY.search(after[:30]):
        return False, "occupancy_not_inventory"
    if _DISTANCE.search(after[:40]):
        return False, "distance_not_inventory"

    # Reject unit designations and asset filenames.
    if _UNIT_DESIG.match(noun) and _UNIT_NUM_BEFORE_RE.search(before):
        return False, "unit_designation"
    if _ASSET.search(before[-16:]) or _ASSET.search(after[:16]):
        return False, "asset_filename"

    # Reject third-party building/complex counts unless explicitly operator-owned.
    if _COMMUNITY.search(before[-60:]) or _COMMUNITY.search(after[:60]):
        if not _OPERATOR.search(before[-80:] + " " + after[:60]):
            return False, "third_party_complex_count"

    return True, "ok"


def extract_sizing_metric(page: RetainedPage, sizing: SizingMetricContract) -> Envelope:
    """Extract an observed integer sizing count from a RetainedPage using conservative guards."""
    raw_url = page.final_url or page.requested_url
    try:
        canon_url = canonicalize_url(raw_url)
    except ValueError:
        canon_url = raw_url
    subject_id = normalize_domain(canon_url) or canon_url

    text = page.markdown or ""
    if not text.strip():
        return Envelope.not_found(
            task="sizing_metric",
            subject_id=subject_id,
            notes="Page contains no readable text for sizing extraction",
            provenance={"field": sizing.field},
        )

    variants = _noun_variants(sizing.nouns)
    if not variants:
        return Envelope.insufficient_input(
            task="sizing_metric",
            subject_id=subject_id,
            notes="SizingMetricContract.nouns is empty",
        )

    count_before_noun, label_colon_count = _compile_noun_patterns(tuple(variants))

    tier_conf = {
        "authoritative_filing": 0.92,
        "first_party_page": 0.88,
        "third_party_directory": 0.75,
        "search_snippet": 0.60,
        "historical_archive": 0.55,
    }.get(page.source_tier, 0.80)

    valid: list[MetricExtraction] = []
    rejected_reasons: list[str] = []

    for pattern, is_label in ((count_before_noun, False), (label_colon_count, True)):
        for match in pattern.finditer(text):
            raw_num = match.group("num")
            noun = match.group("noun").lower()
            modifiers = "" if is_label else (match.group("mods") or "")
            value = int(raw_num.replace(",", ""))

            before = _same_clause_before(text, match.start())
            after = _same_clause_after(text, match.end())
            if is_label and _LABEL_ID_BEFORE_RE.search(before):
                rejected_reasons.append("identifier_not_inventory")
                continue

            ok, reason = _guard_candidate(
                raw_num=raw_num,
                value=value,
                noun=noun,
                modifiers=modifiers,
                before=before,
                after=after,
                full_span=match.group(0),
                max_plausible=sizing.max_plausible,
            )
            if not ok:
                rejected_reasons.append(reason)
                continue

            excerpt = _WS_RE.sub(
                " ",
                text[max(0, match.start() - 40) : min(len(text), match.end() + 40)],
            ).strip()
            valid.append(
                MetricExtraction(
                    value=value,
                    noun=noun,
                    source_url=canon_url,
                    excerpt=excerpt,
                    confidence=tier_conf,
                )
            )

    if not valid:
        return Envelope.not_found(
            task="sizing_metric",
            subject_id=subject_id,
            notes=f"No plausible {sizing.field} count found on {canon_url}",
            provenance={"field": sizing.field, "rejected_reasons": sorted(set(rejected_reasons))},
        )

    # Under-count floor: pick the conservative lower plausible count when multiple exist.
    chosen = min(valid, key=lambda item: item.value)
    evidence = EvidenceItem(
        url=canon_url,
        shows=f"{chosen.value} {chosen.noun}: {chosen.excerpt}",
        source_tier=page.source_tier,
        quote_sha256=sha256_text(chosen.excerpt),
        page_sha256=page.sha256 or sha256_text(text),
        is_snippet=(page.source_tier == "search_snippet"),
    )
    return Envelope.resolved(
        task="sizing_metric",
        subject_id=subject_id,
        value=chosen.value,
        method="explicit",
        confidence=chosen.confidence,
        evidence=[evidence],
        notes=f"Observed {chosen.value} {chosen.noun} (conservative lower count)",
        provenance={
            "field": sizing.field,
            "noun": chosen.noun,
            "value": chosen.value,
            "excerpt": chosen.excerpt,
            "meets_min_value": chosen.value >= sizing.min_value,
            "candidate_values": sorted({item.value for item in valid}),
        },
    )
