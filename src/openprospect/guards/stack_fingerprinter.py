"""Zero-LLM operational software, portal, and tech-stack fingerprinter."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal, Sequence
from urllib.parse import urlsplit

from openprospect.contracts import (
    Envelope,
    EvidenceItem,
    canonicalize_url,
    sha256_text,
)
from openprospect.ports import RetainedPage
from openprospect.spine import normalize_domain

StackCategory = Literal[
    "pms",
    "fsm",
    "ehr",
    "ats",
    "crm",
    "erp",
    "payments",
    "booking",
    "commerce",
    "support",
    "cms",
    "portal",
]
SignalKind = Literal["script_or_iframe", "portal_link", "html_marker"]

_SIGNAL_RANK: dict[SignalKind, int] = {
    "script_or_iframe": 3,
    "portal_link": 2,
    "html_marker": 1,
}
_SIGNAL_CONFIDENCE: dict[SignalKind, float] = {
    "script_or_iframe": 0.94,
    "portal_link": 0.90,
    "html_marker": 0.85,
}

# Precompiled artifact extractors (never match bare brand words in prose).
_SCRIPT_IFRAME_SRC_RE = re.compile(
    r"""<(?:script|iframe|embed)\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_HTML_HREF_ACTION_RE = re.compile(
    r"""<(?:a|form|link)\b[^>]*?\b(?:href|action)\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_MD_LINK_URL_RE = re.compile(r"\[[^\]]*\]\((https?://[^)\s]+)\)", re.IGNORECASE)
_BARE_HTTP_URL_RE = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")


@dataclass(frozen=True)
class StackSignature:
    """Deterministic technical breadcrumb definition for one operational software vendor."""

    vendor: str
    slug: str
    category: StackCategory
    url_patterns: tuple[re.Pattern[str], ...]
    html_patterns: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True)
class StackDetection:
    """Grounded software detection anchored to a concrete technical artifact and page URL."""

    vendor: str
    slug: str
    category: StackCategory
    signal_kind: SignalKind
    matched_artifact: str
    source_url: str
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize detection to a JSON-compatible dictionary."""
        return asdict(self)


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


DEFAULT_SIGNATURES: tuple[StackSignature, ...] = (
    # Property Management Systems (PMS)
    StackSignature(
        vendor="AppFolio",
        slug="appfolio",
        category="pms",
        url_patterns=(_rx(r"(?:^|\.)appfolio(?:pm)?\.com(?:/|$)"),),
        html_patterns=(_rx(r"appfolio[-_]widget|cdn\.appfolio\.com"),),
    ),
    StackSignature(
        vendor="Buildium",
        slug="buildium",
        category="pms",
        url_patterns=(_rx(r"(?:^|\.)(?:managebuilding|buildium)\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="Yardi",
        slug="yardi",
        category="pms",
        url_patterns=(_rx(r"(?:^|\.)(?:rentcafe|securecafe|yardi)\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="RealPage",
        slug="realpage",
        category="pms",
        url_patterns=(_rx(r"(?:^|\.)(?:realpage|activebuilding)\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="Entrata",
        slug="entrata",
        category="pms",
        url_patterns=(_rx(r"(?:^|\.)(?:entrata|residentportal)\.com(?:/|$)"),),
    ),
    # Field Service Management (FSM)
    StackSignature(
        vendor="ServiceTitan",
        slug="servicetitan",
        category="fsm",
        url_patterns=(_rx(r"(?:^|\.)servicetitan\.com(?:/|$)"),),
        html_patterns=(_rx(r"st-booking-widget|servicetitan\.com/webscheduler"),),
    ),
    StackSignature(
        vendor="Jobber",
        slug="jobber",
        category="fsm",
        url_patterns=(_rx(r"(?:^|\.)getjobber\.com(?:/|$)"),),
        html_patterns=(_rx(r"jobber[-_]work[-_]request|d3ey4dbjkt2f6s\.cloudfront\.net"),),
    ),
    StackSignature(
        vendor="Housecall Pro",
        slug="housecallpro",
        category="fsm",
        url_patterns=(_rx(r"(?:^|\.)housecallpro\.com(?:/|$)"),),
        html_patterns=(_rx(r"hcp-booking|online-booking\.housecallpro\.com"),),
    ),
    # EHR / Clinic Practice Management
    StackSignature(
        vendor="JaneApp",
        slug="janeapp",
        category="ehr",
        url_patterns=(_rx(r"(?:^|\.)janeapp\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="Cliniko",
        slug="cliniko",
        category="ehr",
        url_patterns=(_rx(r"(?:^|\.)cliniko\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="SimplePractice",
        slug="simplepractice",
        category="ehr",
        url_patterns=(_rx(r"(?:^|\.)(?:clientportal|simplepractice)\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="Epic MyChart",
        slug="epic_mychart",
        category="ehr",
        url_patterns=(_rx(r"(?:^|\.)mychart\.|/mychart(?:/|$)"),),
    ),
    StackSignature(
        vendor="Athenahealth",
        slug="athenahealth",
        category="ehr",
        url_patterns=(_rx(r"(?:^|\.)athenahealth\.com(?:/|$)"),),
    ),
    # Applicant Tracking Systems (ATS)
    StackSignature(
        vendor="Greenhouse",
        slug="greenhouse",
        category="ats",
        url_patterns=(_rx(r"(?:^|\.)(?:boards|job-boards)\.greenhouse\.io(?:/|$)"),),
        html_patterns=(_rx(r"grnhse_app|boards\.greenhouse\.io/embed"),),
    ),
    StackSignature(
        vendor="Lever",
        slug="lever",
        category="ats",
        url_patterns=(_rx(r"(?:^|\.)jobs\.lever\.co(?:/|$)"),),
    ),
    StackSignature(
        vendor="Ashby",
        slug="ashby",
        category="ats",
        url_patterns=(_rx(r"(?:^|\.)jobs\.ashbyhq\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="Workday",
        slug="workday",
        category="ats",
        url_patterns=(_rx(r"(?:^|\.)myworkdayjobs\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="BambooHR",
        slug="bamboohr",
        category="ats",
        url_patterns=(_rx(r"(?:^|\.)bamboohr\.com/(?:careers|jobs)(?:/|$)"),),
    ),
    # Booking & Hospitality
    StackSignature(
        vendor="Calendly",
        slug="calendly",
        category="booking",
        url_patterns=(_rx(r"(?:^|\.)calendly\.com(?:/|$)"),),
        html_patterns=(_rx(r"calendly-inline-widget|assets\.calendly\.com"),),
    ),
    StackSignature(
        vendor="Acuity Scheduling",
        slug="acuity",
        category="booking",
        url_patterns=(_rx(r"(?:^|\.)(?:acuityscheduling|squarespacescheduling)\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="Mindbody",
        slug="mindbody",
        category="booking",
        url_patterns=(_rx(r"(?:^|\.)(?:mindbodyonline|healcode)\.com(?:/|$)"),),
        html_patterns=(_rx(r"healcode-widget|widgets\.mindbodyonline\.com"),),
    ),
    StackSignature(
        vendor="Toast",
        slug="toast",
        category="booking",
        url_patterns=(_rx(r"(?:^|\.)toasttab\.com(?:/|$)"),),
    ),
    # Payments & Commerce
    StackSignature(
        vendor="Stripe",
        slug="stripe",
        category="payments",
        url_patterns=(
            _rx(r"(?:^|\.)(?:js|checkout|billing|buy|invoice)\.stripe\.com(?:/|$)"),
        ),
        html_patterns=(_rx(r"js\.stripe\.com/v3|stripe-pricing-table"),),
    ),
    StackSignature(
        vendor="Square",
        slug="square",
        category="payments",
        url_patterns=(_rx(r"(?:^|\.)(?:squareup\.com|square\.site|squarecdn\.com)(?:/|$)"),),
    ),
    StackSignature(
        vendor="Shopify",
        slug="shopify",
        category="commerce",
        url_patterns=(_rx(r"(?:^|\.)(?:myshopify\.com|cdn\.shopify\.com)(?:/|$)"),),
        html_patterns=(_rx(r"Shopify\.theme|cdn\.shopify\.com/s/files"),),
    ),
    # CRM, Support, ERP & Document Portals
    StackSignature(
        vendor="HubSpot",
        slug="hubspot",
        category="crm",
        url_patterns=(
            _rx(
                r"(?:^|\.)(?:js\.hs-scripts\.com|js\.hsforms\.net|"
                r"(?:forms|meetings|share)\.hubspot\.com)(?:/|$)"
            ),
        ),
        html_patterns=(_rx(r"hs-script-loader|hbspt\.forms\.create"),),
    ),
    StackSignature(
        vendor="Salesforce",
        slug="salesforce",
        category="crm",
        url_patterns=(
            _rx(
                r"(?:^|\.)(?:force\.com|salesforceliveagent\.com|pardot\.com|"
                r"salesforce\.com/servlet)(?:/|$)"
            ),
        ),
    ),
    StackSignature(
        vendor="Zendesk",
        slug="zendesk",
        category="support",
        url_patterns=(_rx(r"(?:^|\.)(?:static\.zdassets\.com|zendesk\.com)(?:/|$)"),),
        html_patterns=(_rx(r"ze-snippet|static\.zdassets\.com/ekr/snippet\.js"),),
    ),
    StackSignature(
        vendor="Intercom",
        slug="intercom",
        category="support",
        url_patterns=(_rx(r"(?:^|\.)(?:widget\.intercom\.io|js\.intercomcdn\.com)(?:/|$)"),),
        html_patterns=(_rx(r"widget\.intercom\.io/widget/"),),
    ),
    StackSignature(
        vendor="Procore",
        slug="procore",
        category="erp",
        url_patterns=(_rx(r"(?:^|\.)procore\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="NetSuite",
        slug="netsuite",
        category="erp",
        url_patterns=(_rx(r"(?:^|\.)netsuite\.com(?:/|$)"),),
    ),
    StackSignature(
        vendor="DocuSign",
        slug="docusign",
        category="portal",
        url_patterns=(_rx(r"(?:^|\.)docusign\.(?:net|com)(?:/|$)"),),
    ),
)


def _normalize_artifact_url(raw: str) -> str:
    cleaned = raw.strip().rstrip(".,;)>\"'")
    if cleaned.startswith("//"):
        return f"https:{cleaned}"
    return cleaned


def _url_match_target(url: str) -> str:
    """Extract lowercase host + path for clean signature matching."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url.lower()
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    if host:
        return f"{host}{path}"
    return url.lower()


def _extract_page_artifacts(page: RetainedPage) -> tuple[list[str], list[str], str]:
    """Return (script_or_iframe_urls, portal_link_urls, html_text) from a RetainedPage."""
    html_text = page.html_excerpt or ""
    markdown = page.markdown or ""

    embed_urls: list[str] = []
    seen_embeds: set[str] = set()
    for match in _SCRIPT_IFRAME_SRC_RE.finditer(html_text):
        url = _normalize_artifact_url(match.group(1))
        if url and url not in seen_embeds:
            seen_embeds.add(url)
            embed_urls.append(url)

    link_urls: list[str] = []
    seen_links: set[str] = set()

    def _add_link(raw_url: str) -> None:
        url = _normalize_artifact_url(raw_url)
        if not url or not url.startswith(("http://", "https://")):
            return
        if url not in seen_links and url not in seen_embeds:
            seen_links.add(url)
            link_urls.append(url)

    for link in page.links:
        _add_link(link)
    for match in _HTML_HREF_ACTION_RE.finditer(html_text):
        _add_link(match.group(1))
    for match in _MD_LINK_URL_RE.finditer(markdown):
        _add_link(match.group(1))
    for match in _BARE_HTTP_URL_RE.finditer(markdown):
        _add_link(match.group(0))

    # Also inspect JSON-LD URLs (sameAs / url / potentialAction targets).
    for block in page.json_ld:
        for val in block.values():
            if isinstance(val, str) and val.startswith(("http://", "https://")):
                _add_link(val)
            elif isinstance(val, list):
                for elem in val:
                    if isinstance(elem, str) and elem.startswith(("http://", "https://")):
                        _add_link(elem)

    return embed_urls, link_urls, html_text


def _cap_confidence_for_tier(confidence: float, source_tier: str) -> float:
    if source_tier == "search_snippet":
        return min(confidence, 0.65)
    if source_tier == "historical_archive":
        return min(confidence, 0.59)
    return confidence


def fingerprint_stack(
    pages: RetainedPage | Sequence[RetainedPage],
    *,
    subject_id: str | None = None,
    categories: Sequence[StackCategory] | None = None,
    extra_signatures: Sequence[StackSignature] = (),
) -> Envelope:
    """Deterministically fingerprint operational software from retained page artifacts.

    Inspects script/iframe embeds, outbound portal links, JSON-LD URLs, and HTML markers.
    Never matches bare vendor names in editorial prose.
    """
    page_list: list[RetainedPage] = [pages] if isinstance(pages, RetainedPage) else list(pages)
    if not page_list:
        return Envelope.insufficient_input(
            task="stack_fingerprint",
            subject_id=subject_id or "unknown",
            notes="At least one RetainedPage is required for stack fingerprinting",
        )

    first_raw = page_list[0].final_url or page_list[0].requested_url
    try:
        first_canon = canonicalize_url(first_raw)
    except ValueError:
        first_canon = first_raw
    resolved_subject = subject_id or normalize_domain(first_canon) or first_canon or "unknown"

    allowed_categories = set(categories) if categories else None
    all_sigs = [
        sig
        for sig in (*DEFAULT_SIGNATURES, *extra_signatures)
        if allowed_categories is None or sig.category in allowed_categories
    ]

    best_by_key: dict[tuple[str, str], tuple[StackDetection, EvidenceItem]] = {}
    pages_with_content = 0

    for page in page_list:
        raw_url = page.final_url or page.requested_url
        try:
            canon_url = canonicalize_url(raw_url)
        except ValueError:
            continue

        embed_urls, link_urls, html_text = _extract_page_artifacts(page)
        if embed_urls or link_urls or html_text.strip() or (page.markdown or "").strip():
            pages_with_content += 1
        else:
            continue

        embed_targets = [(u, _url_match_target(u)) for u in embed_urls]
        link_targets = [(u, _url_match_target(u)) for u in link_urls]
        page_sha = page.sha256 or sha256_text(html_text or page.markdown or canon_url)

        for sig in all_sigs:
            matched_signal: SignalKind | None = None
            matched_artifact = ""

            # Priority 1: <script src> / <iframe src> / <embed src>
            for orig_url, target in embed_targets:
                if any(pat.search(target) for pat in sig.url_patterns):
                    matched_signal = "script_or_iframe"
                    matched_artifact = orig_url
                    break

            # Priority 2: outbound portal, booking, payment, or ATS links
            if matched_signal is None:
                for orig_url, target in link_targets:
                    if any(pat.search(target) for pat in sig.url_patterns):
                        matched_signal = "portal_link"
                        matched_artifact = orig_url
                        break

            # Priority 3: explicit HTML widget or asset markers (only in HTML, never prose)
            if matched_signal is None and html_text and sig.html_patterns:
                for html_pat in sig.html_patterns:
                    m = html_pat.search(html_text)
                    if m:
                        matched_signal = "html_marker"
                        matched_artifact = m.group(0)
                        break

            if matched_signal is None:
                continue

            conf = _cap_confidence_for_tier(_SIGNAL_CONFIDENCE[matched_signal], page.source_tier)
            detection = StackDetection(
                vendor=sig.vendor,
                slug=sig.slug,
                category=sig.category,
                signal_kind=matched_signal,
                matched_artifact=matched_artifact,
                source_url=canon_url,
                confidence=conf,
            )
            evidence = EvidenceItem(
                url=canon_url,
                shows=(
                    f"{sig.vendor} ({sig.category}) via {matched_signal}: "
                    f"{matched_artifact[:160]}"
                ),
                source_tier=page.source_tier,
                quote_sha256=sha256_text(matched_artifact),
                page_sha256=page_sha,
                is_snippet=(page.source_tier == "search_snippet"),
            )
            key = (sig.slug, canon_url)
            existing = best_by_key.get(key)
            if (
                existing is None
                or _SIGNAL_RANK[matched_signal] > _SIGNAL_RANK[existing[0].signal_kind]
            ):
                best_by_key[key] = (detection, evidence)

    if pages_with_content == 0:
        return Envelope.insufficient_input(
            task="stack_fingerprint",
            subject_id=resolved_subject,
            notes="Supplied pages contained no HTML, Markdown, or outbound links to inspect",
        )

    if not best_by_key:
        return Envelope.not_found(
            task="stack_fingerprint",
            subject_id=resolved_subject,
            notes=(
                f"No operational software signatures matched across {pages_with_content} page(s) "
                f"({len(all_sigs)} signatures checked)"
            ),
            provenance={
                "pages_scanned": pages_with_content,
                "signatures_checked": len(all_sigs),
            },
        )

    ordered = sorted(
        best_by_key.values(),
        key=lambda pair: (-pair[0].confidence, pair[0].slug, pair[0].source_url),
    )
    detections = [pair[0] for pair in ordered]
    evidences = [pair[1] for pair in ordered]

    vendors_by_slug: dict[str, str] = {}
    categories_seen: list[str] = []
    for det in detections:
        vendors_by_slug.setdefault(det.slug, det.vendor)
        if det.category not in categories_seen:
            categories_seen.append(det.category)

    distinct_pages = {det.source_url for det in detections}
    method: Literal["explicit", "corroborated"] = (
        "corroborated" if len(distinct_pages) >= 2 else "explicit"
    )
    top_conf = max(det.confidence for det in detections)

    return Envelope.resolved(
        task="stack_fingerprint",
        subject_id=resolved_subject,
        value={
            "vendors": list(vendors_by_slug.values()),
            "slugs": list(vendors_by_slug.keys()),
            "categories": categories_seen,
            "detections": [det.to_dict() for det in detections],
        },
        method=method,
        confidence=top_conf,
        evidence=evidences,
        notes=(
            f"Detected {len(vendors_by_slug)} operational software tool(s) "
            f"across {pages_with_content} page(s)"
        ),
        provenance={
            "pages_scanned": pages_with_content,
            "signatures_checked": len(all_sigs),
        },
    )


__all__ = [
    "DEFAULT_SIGNATURES",
    "SignalKind",
    "StackCategory",
    "StackDetection",
    "StackSignature",
    "fingerprint_stack",
]
