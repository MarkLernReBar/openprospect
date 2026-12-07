"""Canonical contracts: 6-status envelope, ICP contract, meters, and honest caps."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml

EnvelopeStatus = Literal[
    "resolved",
    "not_found",
    "held",
    "insufficient_input",
    "provider_failure",
    "budget_exhausted",
]
Method = Literal["explicit", "corroborated", "inferred", "estimated", "none"]
ConfidenceBand = Literal["high", "medium", "low", "none"]
SourceTier = Literal[
    "authoritative_filing",
    "first_party_page",
    "third_party_directory",
    "search_snippet",
    "historical_archive",
]
SourcePolicy = Literal["first_party_only", "allow_pattern_directories"]
UniverseAxis = Literal["registry", "crm_backbone", "paid_file", "open_web"]
SizingRole = Literal["filter", "correlate"]
RefusalReason = Literal[
    "same_name_different_firm",
    "toll_free_switchboard",
    "catch_all_domain",
    "front_desk_only",
    "praise_quote_not_employment",
    "directory_domain_only",
    "insufficient_independent_keys",
    "stale_historical_archive",
    "unverified_email_pattern",
    "generic_brand_collision",
    "other",
]

VALID_STATUSES: frozenset[str] = frozenset(
    {
        "resolved",
        "not_found",
        "held",
        "insufficient_input",
        "provider_failure",
        "budget_exhausted",
    }
)
VALID_METHODS: frozenset[str] = frozenset(
    {"explicit", "corroborated", "inferred", "estimated", "none"}
)
VALID_CONFIDENCE_BANDS: frozenset[str] = frozenset({"high", "medium", "low", "none"})
VALID_SOURCE_TIERS: frozenset[str] = frozenset(
    {
        "authoritative_filing",
        "first_party_page",
        "third_party_directory",
        "search_snippet",
        "historical_archive",
    }
)
VALID_SOURCE_POLICIES: frozenset[str] = frozenset(
    {"first_party_only", "allow_pattern_directories"}
)
VALID_UNIVERSE_AXES: frozenset[str] = frozenset(
    {"registry", "crm_backbone", "paid_file", "open_web"}
)

_TRACKING_PARAMS: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "trk",
        "trkinfo",
        "ref",
        "ref_src",
        "igshid",
        "yclid",
    }
)


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_text(text: str) -> str:
    """Return lowercase hex SHA-256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def band_for_confidence(confidence: float) -> ConfidenceBand:
    """Map numeric confidence in [0.0, 1.0] to fixed confidence band."""
    if confidence <= 0.0:
        return "none"
    if confidence >= 0.85:
        return "high"
    if confidence >= 0.60:
        return "medium"
    return "low"


def canonicalize_url(url: str) -> str:
    """Canonicalize an HTTP(S) URL by removing tracking params, fragments, and default ports."""
    raw = url.strip()
    if not raw:
        raise ValueError("URL cannot be empty")
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValueError(f"URL missing host: {url!r}")

    host = parsed.hostname.lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = f"{host}:{port}" if port is not None else host

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    kept_params.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(kept_params, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


@dataclass(frozen=True)
class EvidenceItem:
    """Single source-grounded evidence citation backing an envelope claim."""

    url: str
    shows: str
    source_tier: SourceTier = "first_party_page"
    quote_sha256: str = ""
    page_sha256: str = ""
    retrieved_at: str = field(default_factory=utc_now_iso)
    is_snippet: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "shows": self.shows,
            "source_tier": self.source_tier,
            "quote_sha256": self.quote_sha256,
            "page_sha256": self.page_sha256,
            "retrieved_at": self.retrieved_at,
            "is_snippet": self.is_snippet,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> EvidenceItem:
        tier = str(raw.get("source_tier", "first_party_page"))
        if tier not in VALID_SOURCE_TIERS:
            raise ValueError(f"Invalid source_tier: {tier!r}")
        return cls(
            url=str(raw.get("url", "")),
            shows=str(raw.get("shows", "")),
            source_tier=tier,  # type: ignore[arg-type]
            quote_sha256=str(raw.get("quote_sha256", "")),
            page_sha256=str(raw.get("page_sha256", "")),
            retrieved_at=str(raw.get("retrieved_at", utc_now_iso())),
            is_snippet=bool(raw.get("is_snippet", tier == "search_snippet")),
        )


@dataclass(frozen=True)
class RefusalReceipt:
    """Persistent negative constraint preventing rejected bindings from re-entering."""

    subject_id: str
    candidate_value: str
    reason: RefusalReason
    detail: str = ""
    source_url: str = ""
    recorded_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject_id": self.subject_id,
            "candidate_value": self.candidate_value,
            "reason": self.reason,
            "detail": self.detail,
            "source_url": self.source_url,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RefusalReceipt:
        return cls(
            subject_id=str(raw.get("subject_id", "")),
            candidate_value=str(raw.get("candidate_value", "")),
            reason=str(raw.get("reason", "other")),  # type: ignore[arg-type]
            detail=str(raw.get("detail", "")),
            source_url=str(raw.get("source_url", "")),
            recorded_at=str(raw.get("recorded_at", utc_now_iso())),
        )


@dataclass
class Envelope:
    """Canonical 6-status output envelope shared across every skill and Python module."""

    task: str
    subject_id: str
    status: EnvelopeStatus
    method: Method = "none"
    confidence: float = 0.0
    confidence_band: ConfidenceBand = "none"
    value: Any = None
    estimated_value: Any = None
    evidence: list[EvidenceItem] = field(default_factory=list)
    refusals: list[RefusalReceipt] = field(default_factory=list)
    notes: str = ""
    provider_errors: list[str] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    schema_version: str = "1.0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "task": self.task,
            "subject_id": self.subject_id,
            "status": self.status,
            "method": self.method,
            "confidence": round(float(self.confidence), 4),
            "confidence_band": self.confidence_band,
            "value": self.value,
            "estimated_value": self.estimated_value,
            "evidence": [item.to_dict() for item in self.evidence],
            "refusals": [item.to_dict() for item in self.refusals],
            "notes": self.notes,
            "provider_errors": list(self.provider_errors),
            "provenance": dict(self.provenance),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Envelope:
        return cls(
            schema_version=str(raw.get("schema_version", "1.0")),
            task=str(raw.get("task", "")),
            subject_id=str(raw.get("subject_id", "")),
            status=str(raw.get("status", "not_found")),  # type: ignore[arg-type]
            method=str(raw.get("method", "none")),  # type: ignore[arg-type]
            confidence=float(raw.get("confidence", 0.0)),
            confidence_band=str(raw.get("confidence_band", "none")),  # type: ignore[arg-type]
            value=raw.get("value"),
            estimated_value=raw.get("estimated_value"),
            evidence=[EvidenceItem.from_dict(e) for e in raw.get("evidence", [])],
            refusals=[RefusalReceipt.from_dict(r) for r in raw.get("refusals", [])],
            notes=str(raw.get("notes", "")),
            provider_errors=[str(e) for e in raw.get("provider_errors", [])],
            provenance=dict(raw.get("provenance", {})),
        )

    @classmethod
    def resolved(
        cls,
        *,
        task: str,
        subject_id: str,
        value: Any,
        method: Method,
        confidence: float,
        evidence: list[EvidenceItem],
        refusals: list[RefusalReceipt] | None = None,
        estimated_value: Any = None,
        notes: str = "",
        provenance: dict[str, Any] | None = None,
    ) -> Envelope:
        if method == "estimated":
            resolved_val = None
            est_val = value if estimated_value is None else estimated_value
        else:
            resolved_val = value
            est_val = estimated_value
        return cls(
            task=task,
            subject_id=subject_id,
            status="resolved",
            method=method,
            confidence=confidence,
            confidence_band=band_for_confidence(confidence),
            value=resolved_val,
            estimated_value=est_val,
            evidence=list(evidence),
            refusals=list(refusals or []),
            notes=notes,
            provenance=dict(provenance or {}),
        )

    @classmethod
    def not_found(
        cls,
        *,
        task: str,
        subject_id: str,
        notes: str = "",
        refusals: list[RefusalReceipt] | None = None,
        provenance: dict[str, Any] | None = None,
    ) -> Envelope:
        return cls(
            task=task,
            subject_id=subject_id,
            status="not_found",
            method="none",
            confidence=0.0,
            confidence_band="none",
            value=None,
            refusals=list(refusals or []),
            notes=notes,
            provenance=dict(provenance or {}),
        )

    @classmethod
    def held(
        cls,
        *,
        task: str,
        subject_id: str,
        notes: str,
        evidence: list[EvidenceItem] | None = None,
        refusals: list[RefusalReceipt] | None = None,
        confidence: float = 0.0,
        provenance: dict[str, Any] | None = None,
    ) -> Envelope:
        return cls(
            task=task,
            subject_id=subject_id,
            status="held",
            method="none",
            confidence=confidence,
            confidence_band=band_for_confidence(confidence),
            value=None,
            evidence=list(evidence or []),
            refusals=list(refusals or []),
            notes=notes,
            provenance=dict(provenance or {}),
        )

    @classmethod
    def insufficient_input(
        cls,
        *,
        task: str,
        subject_id: str,
        notes: str,
        provenance: dict[str, Any] | None = None,
    ) -> Envelope:
        return cls(
            task=task,
            subject_id=subject_id,
            status="insufficient_input",
            method="none",
            confidence=0.0,
            confidence_band="none",
            notes=notes,
            provenance=dict(provenance or {}),
        )

    @classmethod
    def provider_failure(
        cls,
        *,
        task: str,
        subject_id: str,
        errors: list[str],
        notes: str = "",
        provenance: dict[str, Any] | None = None,
    ) -> Envelope:
        return cls(
            task=task,
            subject_id=subject_id,
            status="provider_failure",
            method="none",
            confidence=0.0,
            confidence_band="none",
            provider_errors=list(errors),
            notes=notes,
            provenance=dict(provenance or {}),
        )

    @classmethod
    def budget_exhausted(
        cls,
        *,
        task: str,
        subject_id: str,
        notes: str,
        provenance: dict[str, Any] | None = None,
    ) -> Envelope:
        return cls(
            task=task,
            subject_id=subject_id,
            status="budget_exhausted",
            method="none",
            confidence=0.0,
            confidence_band="none",
            notes=notes,
            provenance=dict(provenance or {}),
        )


@dataclass(frozen=True)
class SizingMetricContract:
    """Contract for observed inventory or capacity metrics."""

    field: str = "active_units"
    role: SizingRole = "filter"
    min_value: int = 1
    max_plausible: int = 10000
    nouns: tuple[str, ...] = ("units", "locations", "facilities")


@dataclass(frozen=True)
class ThresholdsContract:
    """Per-decision probability thresholds tailored to asymmetric error costs."""

    fetch_screen: float = 0.15
    adopt_domain: float = 0.85
    same_entity: float = 0.85
    person_at_firm: float = 0.75
    anecdote_safety: float = 0.85


@dataclass(frozen=True)
class ContactsContract:
    """Decision-maker targeting and verification constraints."""

    decision_maker_titles: tuple[str, ...] = (
        "Owner",
        "President",
        "CEO",
        "Chief Executive Officer",
        "Founder",
        "Managing Director",
        "General Manager",
        "VP Operations",
    )
    accept_catch_all: bool = False
    require_same_page_name_and_title: bool = True


@dataclass(frozen=True)
class MetersContract:
    """Hard resource ceilings enforced during a campaign run."""

    max_fetches: int = 5000
    max_judge_usd: float = 15.0
    max_prose_usd: float = 25.0
    max_verify_credits: int = 2000
    max_work_seconds: int = 14400


@dataclass(frozen=True)
class ICPContract:
    """Frozen per-campaign ICP and policy contract read at call time."""

    campaign: str
    entity_noun: str = "company"
    universe_axis: UniverseAxis = "open_web"
    source_policy: SourcePolicy = "first_party_only"
    target_count: int = 500
    business_model_qualify: str = ""
    business_model_exclude: tuple[str, ...] = ()
    sizing_metric: SizingMetricContract = field(default_factory=SizingMetricContract)
    geographies: tuple[str, ...] = ("US",)
    not_in_crm: bool = True
    thresholds: ThresholdsContract = field(default_factory=ThresholdsContract)
    contacts: ContactsContract = field(default_factory=ContactsContract)
    never_infer: tuple[str, ...] = ()
    meters: MetersContract = field(default_factory=MetersContract)
    generic_tokens: tuple[str, ...] = (
        "american",
        "national",
        "premier",
        "elite",
        "pro",
        "quality",
        "express",
        "service",
        "services",
        "solutions",
        "systems",
        "management",
        "partners",
        "group",
        "associates",
        "consulting",
        "enterprise",
        "enterprises",
        "global",
        "first",
        "best",
        "apex",
        "summit",
        "metro",
        "regional",
        "local",
        "commercial",
        "industrial",
    )
    rejected_anecdote_phrases: tuple[str, ...] = (
        "passionate about",
        "dedicated to excellence",
        "customer-first",
        "results-driven",
        "years of experience",
        "trusted partner",
    )

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ICPContract:
        universe_axis = str(raw.get("universe_axis", "open_web"))
        if universe_axis not in VALID_UNIVERSE_AXES:
            raise ValueError(f"Invalid universe_axis: {universe_axis!r}")

        source_policy = str(raw.get("source_policy", "first_party_only"))
        if source_policy not in VALID_SOURCE_POLICIES:
            raise ValueError(f"Invalid source_policy: {source_policy!r}")

        hard_gates = raw.get("hard_gates") or {}
        bm = hard_gates.get("business_model") or {}
        sm_raw = hard_gates.get("sizing_metric") or {}
        role = str(sm_raw.get("role", "filter"))
        if role not in ("filter", "correlate"):
            raise ValueError(f"Invalid sizing_metric.role: {role!r}")

        min_val = int(sm_raw.get("min", sm_raw.get("min_value", 1)))
        max_plausible = int(sm_raw.get("max_plausible", 10000))
        if max_plausible < min_val:
            raise ValueError("sizing_metric.max_plausible must be >= min")

        sizing = SizingMetricContract(
            field=str(sm_raw.get("field", "active_units")),
            role=role,  # type: ignore[arg-type]
            min_value=min_val,
            max_plausible=max_plausible,
            nouns=tuple(str(n).lower() for n in sm_raw.get("nouns", ("units", "locations"))),
        )

        th_raw = raw.get("thresholds") or {}
        thresholds = ThresholdsContract(
            fetch_screen=float(th_raw.get("fetch_screen", 0.15)),
            adopt_domain=float(th_raw.get("adopt_domain", 0.85)),
            same_entity=float(th_raw.get("same_entity", 0.85)),
            person_at_firm=float(th_raw.get("person_at_firm", 0.75)),
            anecdote_safety=float(th_raw.get("anecdote_safety", 0.85)),
        )
        for field_name, val in (
            ("fetch_screen", thresholds.fetch_screen),
            ("adopt_domain", thresholds.adopt_domain),
            ("same_entity", thresholds.same_entity),
            ("person_at_firm", thresholds.person_at_firm),
            ("anecdote_safety", thresholds.anecdote_safety),
        ):
            if not (0.0 <= val <= 1.0):
                raise ValueError(f"threshold {field_name} out of [0, 1]: {val}")

        c_raw = raw.get("contacts") or {}
        contacts = ContactsContract(
            decision_maker_titles=tuple(
                str(t)
                for t in c_raw.get(
                    "decision_maker_titles",
                    ContactsContract().decision_maker_titles,
                )
            ),
            accept_catch_all=bool(c_raw.get("accept_catch_all", False)),
            require_same_page_name_and_title=bool(
                c_raw.get("require_same_page_name_and_title", True)
            ),
        )

        m_raw = raw.get("meters") or {}
        meters = MetersContract(
            max_fetches=int(m_raw.get("max_fetches", 5000)),
            max_judge_usd=float(m_raw.get("max_judge_usd", 15.0)),
            max_prose_usd=float(m_raw.get("max_prose_usd", 25.0)),
            max_verify_credits=int(m_raw.get("max_verify_credits", 2000)),
            max_work_seconds=int(m_raw.get("max_work_seconds", 14400)),
        )

        default_generic = cls(campaign="default").generic_tokens
        default_rejected = cls(campaign="default").rejected_anecdote_phrases

        return cls(
            campaign=str(raw.get("campaign", "unnamed-campaign")),
            entity_noun=str(raw.get("entity_noun", "company")),
            universe_axis=universe_axis,  # type: ignore[arg-type]
            source_policy=source_policy,  # type: ignore[arg-type]
            target_count=int(raw.get("target_count", 500)),
            business_model_qualify=str(bm.get("qualify", "")),
            business_model_exclude=tuple(str(x) for x in bm.get("exclude", ())),
            sizing_metric=sizing,
            geographies=tuple(str(g) for g in hard_gates.get("geographies", ("US",))),
            not_in_crm=bool(hard_gates.get("not_in_crm", True)),
            thresholds=thresholds,
            contacts=contacts,
            never_infer=tuple(str(x) for x in raw.get("never_infer", ())),
            meters=meters,
            generic_tokens=tuple(
                str(t).lower() for t in raw.get("generic_tokens", default_generic)
            ),
            rejected_anecdote_phrases=tuple(
                str(p).lower() for p in raw.get("rejected_anecdote_phrases", default_rejected)
            ),
        )

    @classmethod
    def from_yaml(cls, path: str | Path) -> ICPContract:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected YAML mapping in {path}")
        return cls.from_dict(data)


class MeterBreachError(RuntimeError):
    """Raised when an operation would exceed a configured hard meter ceiling."""

    def __init__(self, meter: str, current: float, requested: float, limit: float) -> None:
        self.meter = meter
        self.current = current
        self.requested = requested
        self.limit = limit
        super().__init__(
            f"Budget exhausted on {meter}: current={current}, requested={requested}, limit={limit}"
        )


@dataclass
class MeterLedger:
    """Persistent meter accounting with hard ceilings enforced before spend."""

    limits: MetersContract = field(default_factory=MetersContract)
    fetches: int = 0
    judge_usd: float = 0.0
    prose_usd: float = 0.0
    verify_credits: int = 0
    work_seconds: float = 0.0
    path: Path | None = None

    def charge(
        self,
        *,
        fetches: int = 0,
        judge_usd: float = 0.0,
        prose_usd: float = 0.0,
        verify_credits: int = 0,
        work_seconds: float = 0.0,
    ) -> None:
        if fetches and (self.fetches + fetches) > self.limits.max_fetches:
            raise MeterBreachError("fetches", self.fetches, fetches, self.limits.max_fetches)
        if judge_usd and (self.judge_usd + judge_usd) > self.limits.max_judge_usd:
            raise MeterBreachError(
                "judge_usd", self.judge_usd, judge_usd, self.limits.max_judge_usd
            )
        if prose_usd and (self.prose_usd + prose_usd) > self.limits.max_prose_usd:
            raise MeterBreachError(
                "prose_usd", self.prose_usd, prose_usd, self.limits.max_prose_usd
            )
        if (
            verify_credits
            and (self.verify_credits + verify_credits) > self.limits.max_verify_credits
        ):
            raise MeterBreachError(
                "verify_credits",
                self.verify_credits,
                verify_credits,
                self.limits.max_verify_credits,
            )
        if work_seconds and (self.work_seconds + work_seconds) > self.limits.max_work_seconds:
            raise MeterBreachError(
                "work_seconds",
                self.work_seconds,
                work_seconds,
                self.limits.max_work_seconds,
            )

        self.fetches += fetches
        self.judge_usd = round(self.judge_usd + judge_usd, 6)
        self.prose_usd = round(self.prose_usd + prose_usd, 6)
        self.verify_credits += verify_credits
        self.work_seconds = round(self.work_seconds + work_seconds, 3)
        self.save()

    def to_dict(self) -> dict[str, Any]:
        return {
            "updated_at": utc_now_iso(),
            "usage": {
                "fetches": self.fetches,
                "judge_usd": self.judge_usd,
                "prose_usd": self.prose_usd,
                "verify_credits": self.verify_credits,
                "work_seconds": self.work_seconds,
            },
            "limits": {
                "max_fetches": self.limits.max_fetches,
                "max_judge_usd": self.limits.max_judge_usd,
                "max_prose_usd": self.limits.max_prose_usd,
                "max_verify_credits": self.limits.max_verify_credits,
                "max_work_seconds": self.limits.max_work_seconds,
            },
        }

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    @classmethod
    def load(cls, path: str | Path, limits: MetersContract) -> MeterLedger:
        ledger_path = Path(path)
        if not ledger_path.exists():
            return cls(limits=limits, path=ledger_path)
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
        usage = raw.get("usage") or {}
        return cls(
            limits=limits,
            fetches=int(usage.get("fetches", 0)),
            judge_usd=float(usage.get("judge_usd", 0.0)),
            prose_usd=float(usage.get("prose_usd", 0.0)),
            verify_credits=int(usage.get("verify_credits", 0)),
            work_seconds=float(usage.get("work_seconds", 0.0)),
            path=ledger_path,
        )


@dataclass
class CapEntry:
    """Honest accounting entry explaining why a stage stopped or held records."""

    stage: str
    attempted: int
    resolved: int
    held: int = 0
    not_found: int = 0
    provider_failure: int = 0
    budget_exhausted: int = 0
    reason: str = ""
    remaining_recoverable: int = 0
    recorded_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "attempted": self.attempted,
            "resolved": self.resolved,
            "held": self.held,
            "not_found": self.not_found,
            "provider_failure": self.provider_failure,
            "budget_exhausted": self.budget_exhausted,
            "reason": self.reason,
            "remaining_recoverable": self.remaining_recoverable,
            "recorded_at": self.recorded_at,
        }


@dataclass
class CapsLedger:
    """Honest-caps ledger persisted as caps.yaml so gaps stay visible."""

    entries: list[CapEntry] = field(default_factory=list)
    path: Path | None = None

    def record(self, entry: CapEntry) -> None:
        self.entries.append(entry)
        self.save()

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"caps": [entry.to_dict() for entry in self.entries]}
        self.path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
