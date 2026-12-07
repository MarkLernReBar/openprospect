"""Factory registry turning ProviderConfig into live port adapter instances."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openprospect.adapters.fetch import (
    CassetteFetchAdapter,
    ChunkedDiskPageBank,
    EvidenceWebFetchAdapter,
    FirecrawlFetchAdapter,
    HttpFetchAdapter,
    PlaywrightFetchAdapter,
    QuotebankFetchAdapter,
    SQLitePageBank,
)
from openprospect.adapters.judge import (
    DecisionSpecJudgeAdapter,
    DeterministicJudgeAdapter,
    OpenAICompatibleJudgeAdapter,
    TypeSafeJevJudgeAdapter,
)
from openprospect.adapters.search import (
    BraveSearchAdapter,
    CassetteSearchAdapter,
    ExaSearchAdapter,
    FirecrawlSearchAdapter,
    McpPassthroughSearchAdapter,
    QuotebankSearchAdapter,
    SearxngSearchAdapter,
    SerperSearchAdapter,
    TavilySearchAdapter,
)
from openprospect.adapters.sinks import (
    CsvSink,
    GoogleSheetsSafeSink,
    JsonlSink,
    PostgresMergeSink,
    SQLiteSink,
)
from openprospect.adapters.verify import (
    CachedTwilioLookupAdapter,
    CompositeVerifyAdapter,
    GenericHttpEmailVerifierAdapter,
    MailOracleDnsAdapter,
    MockVerifyAdapter,
    SQLiteVerdictCache,
    VeriflyVerifyAdapter,
)
from openprospect.ports import (
    FetchPort,
    JudgePort,
    PageBank,
    ProviderConfig,
    SearchPort,
    SinkPort,
    VerifyPort,
)

SUPPORTED_SEARCH_PROVIDERS = (
    "cassette",
    "quotebank",
    "firecrawl",
    "brave",
    "serper",
    "tavily",
    "exa",
    "searxng",
    "mcp",
)
SUPPORTED_FETCH_PROVIDERS = (
    "cassette",
    "evidence-web",
    "quotebank",
    "firecrawl",
    "playwright",
    "httpx",
    "http",
)
SUPPORTED_JUDGE_PROVIDERS = (
    "deterministic",
    "jev",
    "decision-spec",
    "openai-compatible",
)
SUPPORTED_SINK_PROVIDERS = (
    "sqlite",
    "csv",
    "jsonl",
    "postgres",
    "google-sheets",
)


def build_page_bank(cfg: ProviderConfig) -> PageBank:
    """Instantiate SQLitePageBank or ChunkedDiskPageBank from ProviderConfig."""
    target = cfg.page_bank.strip()
    if target == ":memory:" or target.endswith((".sqlite", ".sqlite3", ".db")):
        return SQLitePageBank(target)
    return ChunkedDiskPageBank(Path(target), chunk_flush_size=cfg.chunk_flush_size)


def build_search_port(cfg: ProviderConfig, **overrides: Any) -> SearchPort:
    """Instantiate a SearchPort implementation from ProviderConfig."""
    provider = cfg.search_provider.strip().lower()
    opts = {**cfg.search_options, **overrides}

    if provider == "cassette":
        if "cassette_path" in opts:
            return CassetteSearchAdapter.from_json(opts["cassette_path"])
        return CassetteSearchAdapter(
            responses=opts.get("responses"),
            dialect_hint=cfg.search_dialect,
            provider_name=str(opts.get("provider_name", "cassette")),
        )
    if provider == "quotebank":
        return QuotebankSearchAdapter(
            base_url=opts.get("base_url"),
            api_key=opts.get("api_key"),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "firecrawl":
        return FirecrawlSearchAdapter(
            api_key=opts.get("api_key"),
            base_url=str(opts.get("base_url", "https://api.firecrawl.dev/v1/search")),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "brave":
        return BraveSearchAdapter(
            api_key=opts.get("api_key"),
            base_url=str(opts.get("base_url", "https://api.search.brave.com/res/v1/web/search")),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "serper":
        return SerperSearchAdapter(
            api_key=opts.get("api_key"),
            base_url=str(opts.get("base_url", "https://google.serper.dev/search")),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "tavily":
        return TavilySearchAdapter(
            api_key=opts.get("api_key"),
            base_url=str(opts.get("base_url", "https://api.tavily.com/search")),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "exa":
        return ExaSearchAdapter(
            api_key=opts.get("api_key"),
            base_url=str(opts.get("base_url", "https://api.exa.ai/search")),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "searxng":
        return SearxngSearchAdapter(
            base_url=opts.get("base_url"),
            max_qps=cfg.search_max_qps,
            transport=opts.get("transport"),
            dialect_hint=cfg.search_dialect,
        )
    if provider == "mcp":
        return McpPassthroughSearchAdapter(
            search_fn=opts.get("search_fn"),
            dialect_hint=cfg.search_dialect,
        )
    raise ValueError(
        f"Unsupported search provider {provider!r}; expected one of {SUPPORTED_SEARCH_PROVIDERS}"
    )


def build_fetch_port(
    cfg: ProviderConfig,
    *,
    page_bank: PageBank | None = None,
    **overrides: Any,
) -> FetchPort:
    """Instantiate a FetchPort implementation wired to a PageBank."""
    provider = cfg.fetch_provider.strip().lower()
    opts = {**cfg.fetch_options, **overrides}
    bank = page_bank if page_bank is not None else build_page_bank(cfg)

    if provider == "cassette":
        return CassetteFetchAdapter(
            pages=opts.get("pages") or {},
            site_maps=opts.get("site_maps"),
            page_bank=bank,
        )
    if provider in ("httpx", "http"):
        return HttpFetchAdapter(
            page_bank=bank,
            host_pace_seconds=cfg.host_pace_seconds,
            transport=opts.get("transport"),
            provider_name=provider,
        )
    if provider == "evidence-web":
        return EvidenceWebFetchAdapter(
            base_url=opts.get("base_url"),
            api_key=opts.get("api_key"),
            page_bank=bank,
            host_pace_seconds=cfg.host_pace_seconds,
            fetch_fn=opts.get("fetch_fn"),
        )
    if provider == "quotebank":
        return QuotebankFetchAdapter(
            base_url=opts.get("base_url"),
            api_key=opts.get("api_key"),
            page_bank=bank,
            fetch_fn=opts.get("fetch_fn"),
        )
    if provider == "firecrawl":
        return FirecrawlFetchAdapter(
            api_key=opts.get("api_key"),
            base_url=str(opts.get("base_url", "https://api.firecrawl.dev/v1")),
            page_bank=bank,
            fetch_fn=opts.get("fetch_fn"),
        )
    if provider == "playwright":
        return PlaywrightFetchAdapter(
            render_fn=opts.get("render_fn"),
            page_bank=bank,
        )
    raise ValueError(
        f"Unsupported fetch provider {provider!r}; expected one of {SUPPORTED_FETCH_PROVIDERS}"
    )


def build_judge_port(cfg: ProviderConfig, **overrides: Any) -> JudgePort:
    """Instantiate a JudgePort implementation from ProviderConfig."""
    provider = cfg.judge_provider.strip().lower()
    opts = {**cfg.judge_options, **overrides}

    if provider == "deterministic":
        return DeterministicJudgeAdapter(model_name=cfg.judge_model)
    if provider == "jev":
        return TypeSafeJevJudgeAdapter(
            base_url=opts.get("base_url"),
            api_key=opts.get("api_key"),
            model_name=cfg.judge_model,
            batch_size=cfg.judge_batch_size,
            transport=opts.get("transport"),
        )
    if provider == "openai-compatible":
        return OpenAICompatibleJudgeAdapter(
            base_url=opts.get("base_url"),
            api_key=opts.get("api_key"),
            model_name=cfg.judge_model,
            transport=opts.get("transport"),
        )
    if provider == "decision-spec":
        return DecisionSpecJudgeAdapter(
            model_name=cfg.judge_model,
            fallback_backend=opts.get("fallback_backend"),
        )
    raise ValueError(
        f"Unsupported judge provider {provider!r}; expected one of {SUPPORTED_JUDGE_PROVIDERS}"
    )


def build_verify_port(cfg: ProviderConfig, **overrides: Any) -> VerifyPort:
    """Instantiate a CompositeVerifyAdapter from ProviderConfig."""
    opts = {**cfg.verify_options, **overrides}
    dns_kind = cfg.verify_dns.strip().lower()
    email_kind = cfg.verify_email.strip().lower()
    phone_kind = cfg.verify_phone.strip().lower()

    cache_path = opts.get("cache_path", ":memory:")
    cache = opts.get("cache") or SQLiteVerdictCache(cache_path)

    if dns_kind == "mail-oracle":
        dns_backend: Any = MailOracleDnsAdapter(
            nameserver=opts.get("nameserver"),
            resolver_hook=opts.get("resolver_hook"),
            udp_transport=opts.get("udp_transport"),
        )
    elif dns_kind == "mock":
        dns_backend = opts.get("mock_adapter") or MockVerifyAdapter(
            domains=opts.get("domains"),
            emails=opts.get("emails"),
            phones=opts.get("phones"),
            catch_all_domains=opts.get("catch_all_domains"),
            null_mx_domains=opts.get("null_mx_domains"),
        )
    else:
        raise ValueError(f"Unsupported verify.dns provider {dns_kind!r}")

    email_backend: Any | None
    if email_kind == "mock":
        email_backend = (
            dns_backend
            if isinstance(dns_backend, MockVerifyAdapter)
            else opts.get("mock_adapter")
            or MockVerifyAdapter(
                emails=opts.get("emails"),
                catch_all_domains=opts.get("catch_all_domains"),
                null_mx_domains=opts.get("null_mx_domains"),
            )
        )
    elif email_kind == "verifly":
        email_backend = VeriflyVerifyAdapter(
            api_key=opts.get("verifly_api_key"),
            base_url=str(opts.get("verifly_base_url", "https://api.verifly.example/v1/verify")),
            transport=opts.get("email_transport"),
        )
    elif email_kind == "http-generic":
        email_backend = GenericHttpEmailVerifierAdapter(
            base_url=opts.get("email_base_url"),
            api_key=opts.get("email_api_key"),
            transport=opts.get("email_transport"),
        )
    elif email_kind == "off":
        email_backend = None
    else:
        raise ValueError(f"Unsupported verify.email provider {email_kind!r}")

    phone_backend: Any | None
    if phone_kind == "mock":
        phone_backend = (
            email_backend
            if isinstance(email_backend, MockVerifyAdapter)
            else opts.get("mock_adapter") or MockVerifyAdapter(phones=opts.get("phones"))
        )
    elif phone_kind == "twilio-lookup":
        phone_backend = CachedTwilioLookupAdapter(
            account_sid=opts.get("twilio_account_sid"),
            auth_token=opts.get("twilio_auth_token"),
            cache=cache,
            transport=opts.get("phone_transport"),
        )
    elif phone_kind == "off":
        phone_backend = None
    else:
        raise ValueError(f"Unsupported verify.phone provider {phone_kind!r}")

    return CompositeVerifyAdapter(
        dns_backend=dns_backend,
        email_backend=email_backend,
        phone_backend=phone_backend,
        cache=cache,
        probe_catch_all_first=cfg.probe_catch_all_first,
    )


def build_sink_port(cfg: ProviderConfig, **overrides: Any) -> SinkPort:
    """Instantiate a merge-only SinkPort implementation from ProviderConfig."""
    dest = cfg.destination.strip().lower()
    opts = {**cfg.sink_options, **overrides}

    if dest == "sqlite":
        return SQLiteSink(
            db_path=opts.get("db_path", cfg.working_store),
            row_validator=opts.get("row_validator"),
        )
    if dest == "csv":
        return CsvSink(directory=opts.get("directory", "./run/csv"))
    if dest == "jsonl":
        return JsonlSink(directory=opts.get("directory", "./run/jsonl"))
    if dest == "postgres":
        return PostgresMergeSink(
            connection=opts.get("connection"),
            dsn=str(opts.get("dsn", "")),
        )
    if dest == "google-sheets":
        return GoogleSheetsSafeSink(
            transport=opts.get("transport"),
            spreadsheet_id=str(opts.get("spreadsheet_id", "")),
            backup_dir=opts.get("backup_dir"),
        )
    raise ValueError(
        f"Unsupported sink destination {dest!r}; expected one of {SUPPORTED_SINK_PROVIDERS}"
    )


__all__ = [
    "SUPPORTED_FETCH_PROVIDERS",
    "SUPPORTED_JUDGE_PROVIDERS",
    "SUPPORTED_SEARCH_PROVIDERS",
    "SUPPORTED_SINK_PROVIDERS",
    "build_fetch_port",
    "build_judge_port",
    "build_page_bank",
    "build_search_port",
    "build_sink_port",
    "build_verify_port",
]
