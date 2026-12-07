"""Narrow provider port protocols and configuration loader for providers.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import yaml

from openprospect.contracts import SourceTier, utc_now_iso
from openprospect.dialect import SearchDialect

SearchTransportStatus = Literal[
    "ok",
    "challenge",
    "rate_limited",
    "empty_verified",
    "provider_error",
]
FetchTransportStatus = Literal[
    "ok",
    "captcha_200",
    "js_shell",
    "ssrf_blocked",
    "http_error",
    "timeout",
    "provider_error",
]
RenderMode = Literal["http", "tls", "browser"]


@dataclass(frozen=True)
class SearchHit:
    """Single search engine result normalized across providers."""

    url: str
    title: str
    snippet: str
    rank: int = 0
    host: str = ""


@dataclass(frozen=True)
class SearchOutcome:
    """Fail-closed search result separating transport errors from empty verified results."""

    query: str
    status: SearchTransportStatus
    hits: list[SearchHit] = field(default_factory=list)
    provider: str = ""
    dialect: SearchDialect | None = None
    error: str = ""
    latency_ms: int = 0


@dataclass(frozen=True)
class RetainedPage:
    """Banked fetched page retained once so downstream stages never re-fetch."""

    requested_url: str
    final_url: str
    status_code: int
    transport_status: FetchTransportStatus
    sha256: str
    markdown: str
    html_excerpt: str = ""
    json_ld: list[dict[str, Any]] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    render_complete: bool = True
    render_mode: RenderMode = "http"
    source_tier: SourceTier = "first_party_page"
    redirect_chain: list[str] = field(default_factory=list)
    fetched_at: str = field(default_factory=utc_now_iso)
    from_cache: bool = False
    error: str = ""


@dataclass(frozen=True)
class QuestionSpec:
    """Typed judgment question evaluated by any JudgePort backend."""

    name: str
    kind: Literal["binary", "choice", "ordinal"]
    prompt: str
    options: tuple[str, ...] = ()
    threshold: float = 0.5


@dataclass(frozen=True)
class Verdict:
    """Probability-mass judgment verdict (never a bare boolean)."""

    item_id: str
    question: str
    kind: Literal["binary", "choice", "ordinal"]
    probability: float | None = None
    probabilities: dict[str, float] = field(default_factory=dict)
    label: str = ""
    confidence: float = 0.0
    provider: str = ""
    model: str = ""


@dataclass(frozen=True)
class MailTopology:
    """DNS and catch-all mail topology for a candidate domain."""

    domain: str
    mx_hosts: list[str] = field(default_factory=list)
    null_mx: bool = False
    spf: str = ""
    dmarc: str = ""
    catch_all: bool | None = None
    provider: str = ""


@dataclass(frozen=True)
class MailboxVerdict:
    """Live or cached verification verdict for one email address."""

    email: str
    status: Literal["valid", "invalid", "catch_all", "risky", "unknown", "provider_error"]
    provider: str = ""
    cached: bool = False
    checked_at: str = field(default_factory=utc_now_iso)
    detail: str = ""


@dataclass(frozen=True)
class PhoneVerdict:
    """Line-type and optional owner match verdict for one E.164 phone number."""

    phone_e164: str
    line_type: Literal["mobile", "landline", "voip", "toll_free", "unknown", "provider_error"]
    identity_match: bool | None = None
    provider: str = ""
    cached: bool = False
    checked_at: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True)
class WriteReport:
    """Structured outcome of a merge-only destination write plus readback verification."""

    destination: str
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    deleted: int = 0
    bisected_failures: list[dict[str, Any]] = field(default_factory=list)
    readback_count: int | None = None


@runtime_checkable
class SearchPort(Protocol):
    """Pluggable web search provider."""

    provider_name: str
    dialect_hint: SearchDialect | Literal["auto"]

    def search(self, query: str, max_results: int = 10) -> SearchOutcome: ...


@runtime_checkable
class FetchPort(Protocol):
    """Pluggable site mapper and page fetcher."""

    provider_name: str

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]: ...

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage: ...


@runtime_checkable
class PageBank(Protocol):
    """Persistent cache guaranteeing each (canonical_url, render_mode) is fetched once."""

    def get(self, canonical_url: str, render_mode: RenderMode = "http") -> RetainedPage | None: ...

    def put(self, page: RetainedPage) -> None: ...

    def count(self) -> int: ...

    def flush(self) -> None: ...


@runtime_checkable
class JudgePort(Protocol):
    """Pluggable meaning-judgment backend returning probability mass."""

    provider_name: str
    model_name: str

    def judge_batch(
        self,
        items: list[dict[str, Any]],
        questions: dict[str, QuestionSpec],
    ) -> list[Verdict]: ...


@runtime_checkable
class VerifyPort(Protocol):
    """Pluggable DNS, mailbox, and phone line-type verification port."""

    def probe_domain(self, domain: str) -> MailTopology: ...

    def verify_email(self, email: str) -> MailboxVerdict: ...

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict: ...


@runtime_checkable
class SourcePort(Protocol):
    """Pluggable universe source (CSV, registry parser, Maps batch, directory)."""

    def load_records(self) -> list[dict[str, Any]]: ...


@runtime_checkable
class SinkPort(Protocol):
    """Pluggable merge-only destination sink with readback verification."""

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport: ...

    def read_rows(self, table: str) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class ProviderConfig:
    """Declarative provider selection loaded from providers.yaml."""

    search_provider: str = "cassette"
    search_dialect: SearchDialect | Literal["auto"] = "auto"
    search_max_qps: float = 2.0
    search_options: dict[str, Any] = field(default_factory=dict)

    fetch_provider: str = "cassette"
    page_bank: str = ":memory:"
    chunk_flush_size: int = 300
    host_pace_seconds: float = 6.0
    fetch_options: dict[str, Any] = field(default_factory=dict)

    judge_provider: str = "deterministic"
    judge_model: str = "pinned/v1"
    judge_batch_size: int = 50
    judge_options: dict[str, Any] = field(default_factory=dict)

    verify_dns: str = "mail-oracle"
    verify_email: str = "mock"
    verify_phone: str = "mock"
    probe_catch_all_first: bool = True
    verify_options: dict[str, Any] = field(default_factory=dict)

    working_store: str = ":memory:"
    destination: str = "sqlite"
    sink_options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ProviderConfig:
        search = raw.get("search") or {}
        fetch = raw.get("fetch") or {}
        judge = raw.get("judge") or {}
        verify = raw.get("verify") or {}
        sink = raw.get("sink") or {}

        dialect = str(search.get("dialect", "auto"))
        if dialect not in ("auto", "dialect_a", "dialect_b"):
            raise ValueError(f"Invalid search.dialect: {dialect!r}")

        return cls(
            search_provider=str(search.get("provider", "cassette")),
            search_dialect=dialect,  # type: ignore[arg-type]
            search_max_qps=float(search.get("max_qps", 2.0)),
            search_options={
                k: v for k, v in search.items() if k not in {"provider", "dialect", "max_qps"}
            },
            fetch_provider=str(fetch.get("provider", "cassette")),
            page_bank=str(fetch.get("page_bank", ":memory:")),
            chunk_flush_size=int(fetch.get("chunk_flush_size", 300)),
            host_pace_seconds=float(fetch.get("host_pace_seconds", 6.0)),
            fetch_options={
                k: v
                for k, v in fetch.items()
                if k not in {"provider", "page_bank", "chunk_flush_size", "host_pace_seconds"}
            },
            judge_provider=str(judge.get("provider", "deterministic")),
            judge_model=str(judge.get("model", "pinned/v1")),
            judge_batch_size=int(judge.get("batch_size", 50)),
            judge_options={
                k: v for k, v in judge.items() if k not in {"provider", "model", "batch_size"}
            },
            verify_dns=str(verify.get("dns", "mail-oracle")),
            verify_email=str(verify.get("email", "mock")),
            verify_phone=str(verify.get("phone", "mock")),
            probe_catch_all_first=bool(verify.get("probe_catch_all_first", True)),
            verify_options={
                k: v
                for k, v in verify.items()
                if k not in {"dns", "email", "phone", "probe_catch_all_first"}
            },
            working_store=str(sink.get("working_store", ":memory:")),
            destination=str(sink.get("destination", "sqlite")),
            sink_options={
                k: v for k, v in sink.items() if k not in {"working_store", "destination"}
            },
        )

    @classmethod
    def from_yaml(cls, path: str | Path) -> ProviderConfig:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected YAML mapping in {path}")
        return cls.from_dict(data)
