"""Tests for pluggable adapters, registry factories, CLI commands, MCP server, and demo."""

from __future__ import annotations

import importlib.util
import json
import os
import struct
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from openprospect.adapters import (
    BraveSearchAdapter,
    CachedTwilioLookupAdapter,
    CassetteFetchAdapter,
    CassetteSearchAdapter,
    ChunkedDiskPageBank,
    CompositeVerifyAdapter,
    CsvSink,
    DecisionSpecJudgeAdapter,
    DeterministicJudgeAdapter,
    EvidenceWebFetchAdapter,
    ExaSearchAdapter,
    FirecrawlFetchAdapter,
    FirecrawlSearchAdapter,
    GenericHttpEmailVerifierAdapter,
    GoogleSheetsSafeSink,
    HttpFetchAdapter,
    JsonlSink,
    MailOracleDnsAdapter,
    McpPassthroughSearchAdapter,
    MockVerifyAdapter,
    OpenAICompatibleJudgeAdapter,
    PlaywrightFetchAdapter,
    PostgresMergeSink,
    QuotebankFetchAdapter,
    QuotebankSearchAdapter,
    SearxngSearchAdapter,
    SerperSearchAdapter,
    SQLitePageBank,
    SQLiteSink,
    SQLiteVerdictCache,
    TavilySearchAdapter,
    TypeSafeJevJudgeAdapter,
    VeriflyVerifyAdapter,
    build_dns_query,
    build_fetch_port,
    build_judge_port,
    build_merge_upsert_sql,
    build_page_bank,
    build_search_port,
    build_sink_port,
    build_verify_port,
    detect_fetch_anomaly,
    extract_html_artifacts,
    is_archive_url,
    is_safe_public_url,
    parse_dns_response,
    strip_nulls_for_merge,
)
from openprospect.cli import check_skills_directory
from openprospect.cli import main as cli_main
from openprospect.contracts import Envelope, EvidenceItem, sha256_text
from openprospect.mcp_server import TOOL_DEFINITIONS, handle_request
from openprospect.ports import ProviderConfig, QuestionSpec, RetainedPage, SearchHit

REPO_ROOT = Path(__file__).resolve().parents[1]


def _encode_dns_name(domain: str) -> bytes:
    if not domain or domain == ".":
        return b"\x00"
    out = bytearray()
    for label in domain.strip(".").split("."):
        raw = label.encode("ascii")
        out.append(len(raw))
        out.extend(raw)
    out.append(0)
    return bytes(out)


def _build_dns_response_packet(
    query_packet: bytes,
    *,
    mx_answers: list[tuple[int, str]] | None = None,
    txt_answers: list[str] | None = None,
) -> bytes:
    qid = struct.unpack("!H", query_packet[:2])[0]
    question = query_packet[12:]
    answers: list[bytes] = []
    # Use RFC 1035 compression pointer 0xC00C pointing back to QNAME at offset 12.
    for pref, exchange in mx_answers or []:
        rdata = struct.pack("!H", pref) + _encode_dns_name(exchange)
        answers.append(b"\xc0\x0c" + struct.pack("!HHIH", 15, 1, 300, len(rdata)) + rdata)
    for txt in txt_answers or []:
        raw = txt.encode("utf-8")
        rdata = bytes([len(raw)]) + raw
        answers.append(b"\xc0\x0c" + struct.pack("!HHIH", 16, 1, 300, len(rdata)) + rdata)

    header = struct.pack("!HHHHHH", qid, 0x8180, 1, len(answers), 0, 0)
    return header + question + b"".join(answers)


# ---------------------------------------------------------------------------
# Registry factories
# ---------------------------------------------------------------------------


def test_registry_builds_all_supported_ports(tmp_path: Path) -> None:
    cfg_yaml = ProviderConfig.from_yaml(REPO_ROOT / "examples" / "providers.yaml")
    assert isinstance(build_search_port(cfg_yaml), CassetteSearchAdapter)
    assert isinstance(build_fetch_port(cfg_yaml, page_bank=SQLitePageBank()), CassetteFetchAdapter)
    assert isinstance(build_judge_port(cfg_yaml), DeterministicJudgeAdapter)
    assert isinstance(build_verify_port(cfg_yaml), CompositeVerifyAdapter)
    assert isinstance(build_sink_port(cfg_yaml, db_path=":memory:"), SQLiteSink)

    search_types = {
        "cassette": CassetteSearchAdapter,
        "quotebank": QuotebankSearchAdapter,
        "firecrawl": FirecrawlSearchAdapter,
        "brave": BraveSearchAdapter,
        "serper": SerperSearchAdapter,
        "tavily": TavilySearchAdapter,
        "exa": ExaSearchAdapter,
        "searxng": SearxngSearchAdapter,
        "mcp": McpPassthroughSearchAdapter,
    }
    for name, expected_cls in search_types.items():
        port = build_search_port(ProviderConfig(search_provider=name))
        assert isinstance(port, expected_cls)

    fetch_types = {
        "cassette": CassetteFetchAdapter,
        "httpx": HttpFetchAdapter,
        "evidence-web": EvidenceWebFetchAdapter,
        "quotebank": QuotebankFetchAdapter,
        "firecrawl": FirecrawlFetchAdapter,
        "playwright": PlaywrightFetchAdapter,
    }
    for name, expected_cls in fetch_types.items():
        port = build_fetch_port(ProviderConfig(fetch_provider=name, page_bank=":memory:"))
        assert isinstance(port, expected_cls)

    judge_types = {
        "deterministic": DeterministicJudgeAdapter,
        "jev": TypeSafeJevJudgeAdapter,
        "decision-spec": DecisionSpecJudgeAdapter,
        "openai-compatible": OpenAICompatibleJudgeAdapter,
    }
    for name, expected_cls in judge_types.items():
        port = build_judge_port(ProviderConfig(judge_provider=name))
        assert isinstance(port, expected_cls)

    assert isinstance(build_page_bank(ProviderConfig(page_bank=":memory:")), SQLitePageBank)
    assert isinstance(
        build_page_bank(ProviderConfig(page_bank=str(tmp_path / "chunks"))),
        ChunkedDiskPageBank,
    )

    assert isinstance(
        build_sink_port(ProviderConfig(destination="csv"), directory=tmp_path / "csv"),
        CsvSink,
    )
    assert isinstance(
        build_sink_port(ProviderConfig(destination="jsonl"), directory=tmp_path / "jsonl"),
        JsonlSink,
    )
    assert isinstance(
        build_sink_port(ProviderConfig(destination="postgres")),
        PostgresMergeSink,
    )
    assert isinstance(
        build_sink_port(ProviderConfig(destination="google-sheets")),
        GoogleSheetsSafeSink,
    )

    with pytest.raises(ValueError):
        build_search_port(ProviderConfig(search_provider="unknown-engine"))
    with pytest.raises(ValueError):
        build_fetch_port(ProviderConfig(fetch_provider="unknown-crawler"))
    with pytest.raises(ValueError):
        build_judge_port(ProviderConfig(judge_provider="unknown-judge"))
    with pytest.raises(ValueError):
        build_sink_port(ProviderConfig(destination="unknown-sink"))


# ---------------------------------------------------------------------------
# Search adapters
# ---------------------------------------------------------------------------


def test_cassette_search_exact_substring_and_json(tmp_path: Path) -> None:
    cassette_path = tmp_path / "search.json"
    cassette_path.write_text(
        json.dumps(
            {
                "provider_name": "cassette-test",
                "dialect_hint": "dialect_a",
                "responses": {
                    "northstar hvac": [
                        {
                            "url": "https://northstarhvac.example/about",
                            "title": "Northstar Industrial HVAC",
                            "snippet": "Columbus OH commercial HVAC operator",
                        }
                    ],
                    "rate_limited_query": {
                        "status": "rate_limited",
                        "hits": [],
                        "error": "429",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    adapter = CassetteSearchAdapter.from_json(cassette_path)
    exact = adapter.search("northstar hvac")
    assert exact.status == "ok"
    assert exact.hits[0].host == "northstarhvac.example"

    substr = adapter.search("Northstar HVAC Columbus OH")
    assert substr.status == "ok"
    assert len(substr.hits) == 1

    limited = adapter.search("rate_limited_query")
    assert limited.status == "rate_limited"

    miss = adapter.search("completely unmatched query")
    assert miss.status == "empty_verified"
    assert miss.hits == []


def test_http_search_adapters_fail_closed_and_map_statuses(monkeypatch: pytest.MonkeyPatch) -> None:
    for env_var in (
        "QUOTEBANK_URL",
        "FIRECRAWL_API_KEY",
        "BRAVE_API_KEY",
        "SERPER_API_KEY",
        "TAVILY_API_KEY",
        "EXA_API_KEY",
        "SEARXNG_URL",
    ):
        monkeypatch.delenv(env_var, raising=False)

    for adapter in (
        QuotebankSearchAdapter(),
        FirecrawlSearchAdapter(),
        BraveSearchAdapter(),
        SerperSearchAdapter(),
        TavilySearchAdapter(),
        ExaSearchAdapter(),
        SearxngSearchAdapter(),
    ):
        out = adapter.search("northstar")
        assert out.status == "provider_error"
        assert out.error

    # Verify HTTP status mappings via injected transport.
    def _t_429(_req: urllib.request.Request, _timeout: float) -> tuple[int, str, dict[str, str]]:
        return 429, "Too Many Requests", {}

    def _t_403(_req: urllib.request.Request, _timeout: float) -> tuple[int, str, dict[str, str]]:
        return 403, "cf-browser-verification", {}

    def _t_ok(_req: urllib.request.Request, _timeout: float) -> tuple[int, str, dict[str, str]]:
        return (
            200,
            json.dumps(
                {
                    "organic": [
                        {
                            "link": "https://harborviewcold.example/",
                            "title": "Harborview Cold Storage",
                            "snippet": "Cold chain warehousing",
                        }
                    ]
                }
            ),
            {},
        )

    def _t_empty(_req: urllib.request.Request, _timeout: float) -> tuple[int, str, dict[str, str]]:
        return 200, json.dumps({"organic": []}), {}

    assert SerperSearchAdapter(api_key="k", transport=_t_429).search("q").status == "rate_limited"
    assert SerperSearchAdapter(api_key="k", transport=_t_403).search("q").status == "challenge"
    ok_res = SerperSearchAdapter(api_key="k", transport=_t_ok).search("q")
    assert ok_res.status == "ok" and ok_res.hits[0].host == "harborviewcold.example"
    empty_res = SerperSearchAdapter(api_key="k", transport=_t_empty).search("q")
    assert empty_res.status == "empty_verified"

    # MCP passthrough adapter
    assert McpPassthroughSearchAdapter().search("q").status == "provider_error"
    mcp = McpPassthroughSearchAdapter(
        search_fn=lambda q, n: [
            SearchHit(url="https://crestlinefleet.example/", title="Crestline", snippet=q, rank=1)
        ]
    )
    assert mcp.search("crestline").status == "ok"


# ---------------------------------------------------------------------------
# Fetch adapters, SSRF, archive tagging, anomaly detection, PageBanks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1/admin",
        "http://[::1]:8080/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://172.16.4.5/status",
        "http://192.168.1.10/",
        "http://localhost:3000/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "ftp://northstarhvac.example/file.txt",
        "http://2130706433/",
    ],
)
def test_ssrf_guard_blocks_non_public_targets(blocked_url: str) -> None:
    assert is_safe_public_url(blocked_url) is False
    fetcher = HttpFetchAdapter()
    page = fetcher.fetch(blocked_url)
    assert page.transport_status == "ssrf_blocked"
    assert page.render_complete is False


def test_ssrf_guard_allows_public_http_urls() -> None:
    assert is_safe_public_url("https://northstarhvac.example/team") is True
    assert is_safe_public_url("http://harborviewcold.example/about") is True


def test_archive_detection_and_fetch_anomaly_detectors() -> None:
    archive_url = "https://web.archive.org/web/20200601/https://northstarhvac.example/"
    assert is_archive_url(archive_url) is True
    assert is_archive_url("https://northstarhvac.example/") is False

    html_ok = (
        "<html><head>"
        '<script type="application/ld+json">'
        '{"@type": "Organization", "name": "Northstar", "url": "https://northstarhvac.example"}'
        "</script></head><body><h1>Northstar HVAC</h1>"
        "<p>Commercial mechanical operator serving Columbus, OH.</p>"
        '<a href="/team">Team</a></body></html>'
    )
    assert detect_fetch_anomaly(200, html_ok) == "ok"

    captcha_html = "<html><title>Just a moment...</title><div>Verify you are human</div></html>"
    assert detect_fetch_anomaly(200, captcha_html) == "captcha_200"

    js_shell_html = (
        '<html><body><div id="root"></div>'
        "<noscript>You need to enable JavaScript to run this app.</noscript>"
        '<script src="/bundle.js"></script></body></html>'
    )
    assert detect_fetch_anomaly(200, js_shell_html) == "js_shell"

    md, json_ld, links = extract_html_artifacts(html_ok, base_url="https://northstarhvac.example/")
    assert "# Northstar HVAC" in md
    assert json_ld[0]["name"] == "Northstar"
    assert links == ["https://northstarhvac.example/team"]

    def _archive_transport(
        req: urllib.request.Request, _timeout: float
    ) -> tuple[int, str, str, list[str]]:
        return 200, req.full_url, html_ok, [req.full_url]

    http_adapter = HttpFetchAdapter(transport=_archive_transport)
    archived_page = http_adapter.fetch(archive_url)
    assert archived_page.transport_status == "ok"
    assert archived_page.source_tier == "historical_archive"


def test_http_fetch_map_site_parses_sitemap_and_wp_json() -> None:
    def _transport(
        req: urllib.request.Request, _timeout: float
    ) -> tuple[int, str, str, list[str]]:
        if req.full_url.endswith("/sitemap.xml"):
            xml_body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<urlset><url><loc>https://northstarhvac.example/about</loc></url>"
                "<url><loc>https://northstarhvac.example/team</loc></url></urlset>"
            )
            return 200, req.full_url, xml_body, [req.full_url]
        if "wp-json/wp/v2/pages" in req.full_url:
            wp_body = json.dumps([{"link": "https://northstarhvac.example/leadership"}])
            return 200, req.full_url, wp_body, [req.full_url]
        return 404, req.full_url, "", [req.full_url]

    adapter = HttpFetchAdapter(transport=_transport)
    urls = adapter.map_site("https://northstarhvac.example", filter_regex=r"team|leadership")
    assert urls == [
        "https://northstarhvac.example/team",
        "https://northstarhvac.example/leadership",
    ]


def test_sqlite_and_chunked_disk_page_banks_persist_and_reload(tmp_path: Path) -> None:
    page1 = RetainedPage(
        requested_url="https://northstarhvac.example/team?utm_source=demo",
        final_url="https://northstarhvac.example/team",
        status_code=200,
        transport_status="ok",
        sha256=sha256_text("Elena Vance"),
        markdown="Elena Vance | VP Operations",
    )
    page2 = RetainedPage(
        requested_url="https://northstarhvac.example/about",
        final_url="https://northstarhvac.example/about",
        status_code=200,
        transport_status="ok",
        sha256=sha256_text("About Northstar"),
        markdown="About Northstar HVAC",
    )

    db_path = tmp_path / "pages.sqlite"
    sqlite_bank = SQLitePageBank(db_path)
    sqlite_bank.put(page1)
    assert sqlite_bank.count() == 1
    sqlite_bank.close()

    reopened_sqlite = SQLitePageBank(db_path)
    loaded = reopened_sqlite.get("https://northstarhvac.example/team")
    assert loaded is not None
    assert loaded.from_cache is True
    assert loaded.markdown == "Elena Vance | VP Operations"
    reopened_sqlite.close()

    chunk_dir = tmp_path / "chunks"
    chunk_bank = ChunkedDiskPageBank(chunk_dir, chunk_flush_size=2)
    chunk_bank.put(page1)
    assert not list(chunk_dir.glob("pages_chunk_*.jsonl"))
    chunk_bank.put(page2)
    chunk_files = sorted(chunk_dir.glob("pages_chunk_*.jsonl"))
    assert len(chunk_files) == 1
    assert chunk_files[0].name == "pages_chunk_0000.jsonl"

    reloaded_chunk = ChunkedDiskPageBank(chunk_dir, chunk_flush_size=2)
    assert reloaded_chunk.count() == 2
    hit = reloaded_chunk.get("https://northstarhvac.example/about")
    assert hit is not None and hit.from_cache is True


# ---------------------------------------------------------------------------
# Judge adapters
# ---------------------------------------------------------------------------


def test_deterministic_and_http_judge_adapters_return_probability_mass() -> None:
    judge = DeterministicJudgeAdapter()
    questions = {
        "person_at_firm": QuestionSpec(
            name="person_at_firm",
            kind="binary",
            prompt="Is this person employed at the company?",
            threshold=0.75,
        ),
        "anecdote_safety": QuestionSpec(
            name="anecdote_safety",
            kind="binary",
            prompt="Is this anecdote safe and grounded?",
            threshold=0.85,
        ),
    }
    items = [
        {
            "id": "good-dm",
            "person_name": "Elena Vance",
            "company": "Northstar Industrial HVAC",
            "domain": "northstarhvac.example",
            "text": (
                "Elena Vance is VP Operations on the leadership team "
                "at Northstar Industrial HVAC."
            ),
            "claim": "Elena Vance spoke on the Midwest Facilities podcast in 2025.",
            "source_url": "https://northstarhvac.example/news",
        },
        {
            "id": "praise-fluff",
            "person_name": "David Mercer",
            "company": "Northstar Industrial HVAC",
            "text": "Client testimonial: David Mercer says highly recommend Northstar!",
            "claim": "Passionate about customer-first excellence.",
            "source_url": "",
        },
    ]
    verdicts = judge.judge_batch(items, questions)
    by_pair = {(v.item_id, v.question): v for v in verdicts}

    good_person = by_pair[("good-dm", "person_at_firm")]
    bad_person = by_pair[("praise-fluff", "person_at_firm")]
    assert good_person.probability is not None and bad_person.probability is not None
    assert abs(sum(good_person.probabilities.values()) - 1.0) < 1e-3
    assert good_person.probability > 0.75
    assert bad_person.probability < 0.40

    good_anec = by_pair[("good-dm", "anecdote_safety")]
    bad_anec = by_pair[("praise-fluff", "anecdote_safety")]
    assert good_anec.probability is not None and bad_anec.probability is not None
    assert good_anec.probability > 0.85
    assert bad_anec.probability < 0.30

    # Jev batching at size 50 + fail-closed without credentials.
    calls: list[int] = []

    def _jev_transport(req: urllib.request.Request, _timeout: float) -> tuple[int, str]:
        body = json.loads((req.data or b"{}").decode("utf-8"))
        calls.append(len(body["items"]))
        verdict_rows = [
            {
                "item_id": it["id"],
                "question": "same_entity",
                "probabilities": {"yes": 0.91, "no": 0.09},
            }
            for it in body["items"]
        ]
        return 200, json.dumps({"verdicts": verdict_rows})

    jev = TypeSafeJevJudgeAdapter(
        base_url="https://jev.example",
        api_key="test-key",
        batch_size=50,
        transport=_jev_transport,
    )
    many_items = [{"id": f"i-{i}"} for i in range(60)]
    q_same = {"same_entity": QuestionSpec(name="same_entity", kind="binary", prompt="Same?")}
    jev_verdicts = jev.judge_batch(many_items, q_same)
    assert calls == [50, 10]
    assert len(jev_verdicts) == 60
    assert jev_verdicts[0].probability == pytest.approx(0.91)

    jev_unconfigured = TypeSafeJevJudgeAdapter(base_url="", api_key="")
    assert jev_unconfigured.judge_batch([{"id": "x"}], q_same)[0].label == "provider_error"

    openai_unconfigured = OpenAICompatibleJudgeAdapter(api_key="")
    assert openai_unconfigured.judge_batch([{"id": "x"}], q_same)[0].label == "provider_error"

    ds_judge = DecisionSpecJudgeAdapter()
    ds_res = ds_judge.judge_batch(items[:1], {"person_at_firm": questions["person_at_firm"]})
    assert len(ds_res) == 1


# ---------------------------------------------------------------------------
# Verify adapters: RFC 1035 Null-MX, SHA-256 cache, catch-all pre-probe
# ---------------------------------------------------------------------------


def test_mail_oracle_dns_parses_rfc1035_mx_null_mx_spf_dmarc() -> None:
    def _udp_stub(packet: bytes, _server: tuple[str, int], _timeout: float) -> bytes:
        # Decode question domain + qtype directly from the wire query.
        pos = 12
        labels: list[str] = []
        while packet[pos] != 0:
            ln = packet[pos]
            pos += 1
            labels.append(packet[pos : pos + ln].decode("ascii"))
            pos += ln
        qname = ".".join(labels).lower()
        qtype = struct.unpack("!H", packet[pos + 1 : pos + 3])[0]

        if qname == "nullmx.example" and qtype == 15:
            return _build_dns_response_packet(packet, mx_answers=[(0, ".")])
        if qname == "northstarhvac.example" and qtype == 15:
            return _build_dns_response_packet(
                packet,
                mx_answers=[(10, "mx1.northstarhvac.example"), (20, "mx2.northstarhvac.example")],
            )
        if qname == "northstarhvac.example" and qtype == 16:
            return _build_dns_response_packet(
                packet,
                txt_answers=["v=spf1 include:_spf.example ~all"],
            )
        if qname == "_dmarc.northstarhvac.example" and qtype == 16:
            return _build_dns_response_packet(packet, txt_answers=["v=DMARC1; p=reject"])
        return _build_dns_response_packet(packet)

    # Sanity-check round-trip build + parse directly.
    raw_query = build_dns_query("nullmx.example", 15, tx_id=42)
    raw_resp = _udp_stub(raw_query, ("1.1.1.1", 53), 1.0)
    truncated, mx_recs, _txt = parse_dns_response(raw_resp)
    assert truncated is False
    assert mx_recs == [(0, ".")]

    oracle = MailOracleDnsAdapter(udp_transport=_udp_stub)
    null_topo = oracle.probe_domain("nullmx.example")
    assert null_topo.null_mx is True
    assert null_topo.mx_hosts == []
    assert null_topo.catch_all is False

    live_topo = oracle.probe_domain("northstarhvac.example")
    assert live_topo.null_mx is False
    assert live_topo.mx_hosts == ["mx1.northstarhvac.example", "mx2.northstarhvac.example"]
    assert live_topo.spf.startswith("v=spf1")
    assert live_topo.dmarc.startswith("v=DMARC1")


def test_verdict_cache_and_catch_all_pre_probe_ordering(tmp_path: Path) -> None:
    cache = SQLiteVerdictCache(tmp_path / "verdicts.sqlite")
    mock = MockVerifyAdapter(
        emails={"elena.vance@northstarhvac.example": "valid"},
        catch_all_domains={"catchall.example"},
    )
    composite = CompositeVerifyAdapter(
        dns_backend=mock,
        email_backend=mock,
        phone_backend=mock,
        cache=cache,
        probe_catch_all_first=True,
    )

    first = composite.verify_email("elena.vance@northstarhvac.example")
    assert first.status == "valid"
    assert first.cached is False
    # Synthetic non-existent mailbox probe MUST precede the real candidate mailbox!
    assert len(mock.email_calls) == 2
    assert mock.email_calls[0].startswith("prospect-nonexistent-probe-")
    assert mock.email_calls[1] == "elena.vance@northstarhvac.example"

    # Repeat lookup hits SHA-256 cache with 0 additional backend calls.
    second = composite.verify_email("ELENA.VANCE@northstarhvac.example")
    assert second.status == "valid"
    assert second.cached is True
    assert len(mock.email_calls) == 2

    # Catch-all domain short-circuits after synthetic probe without billing the real candidate.
    ca_verdict = composite.verify_email("owner@catchall.example")
    assert ca_verdict.status == "catch_all"
    assert "owner@catchall.example" not in mock.email_calls

    # Phone SHA-256 caching
    p1 = composite.verify_phone("+16145550142", full_name="Elena Vance")
    p2 = composite.verify_phone("+16145550142", full_name="Elena Vance")
    assert p1.cached is False and p2.cached is True
    assert len(mock.phone_calls) == 1
    cache.close()

    # HTTP verifiers fail closed when API keys are missing.
    assert VeriflyVerifyAdapter(api_key="").verify_email("a@b.example").status == "provider_error"
    assert (
        GenericHttpEmailVerifierAdapter(base_url="").verify_email("a@b.example").status
        == "provider_error"
    )
    twilio_res = CachedTwilioLookupAdapter(account_sid="", auth_token="").verify_phone(
        "+16145550142"
    )
    assert twilio_res.line_type == "provider_error"


# ---------------------------------------------------------------------------
# Sinks: merge-only strip_nulls, bisect isolation, ledgered deletes
# ---------------------------------------------------------------------------


def test_strip_nulls_and_sqlite_sink_bisect_and_ledgered_deletes(tmp_path: Path) -> None:
    merged = strip_nulls_for_merge(
        {"id": "1", "email": "elena@northstarhvac.example", "count": 42},
        {"id": "1", "email": "", "count": None, "city": "Columbus", "verified": False},
    )
    assert merged["email"] == "elena@northstarhvac.example"
    assert merged["count"] == 42
    assert merged["city"] == "Columbus"
    assert merged["verified"] is False

    def _reject_bad_row(_table: str, row: dict[str, Any]) -> None:
        if row.get("status") == "BAD_CONSTRAINT":
            raise ValueError("Simulated constraint violation")

    sink = SQLiteSink(tmp_path / "sink.sqlite", row_validator=_reject_bad_row)
    report = sink.upsert_rows(
        "accounts",
        [
            {"id": "a1", "company": "Northstar HVAC", "email": "elena@northstarhvac.example"},
            {"id": "a2", "company": "Broken Co", "status": "BAD_CONSTRAINT"},
            {"id": "a3", "company": "Harborview Cold"},
        ],
        key_field="id",
    )
    assert report.inserted == 2
    assert report.failed == 1
    assert len(report.bisected_failures) == 1
    assert report.bisected_failures[0]["key"] == "a2"
    assert report.readback_count == 2

    # Merge-only upsert preserves existing non-empty fields.
    sink.upsert_rows(
        "accounts",
        [{"id": "a1", "email": None, "company": "", "city": "Columbus"}],
        key_field="id",
    )
    rows = {r["id"]: r for r in sink.read_rows("accounts")}
    assert rows["a1"]["email"] == "elena@northstarhvac.example"
    assert rows["a1"]["company"] == "Northstar HVAC"
    assert rows["a1"]["city"] == "Columbus"

    # Double-guarded ledgered delete rejects bad token and empty reason.
    with pytest.raises(ValueError):
        sink.delete_rows("accounts", ["a3"], confirm_token="DELETE:accounts:1", reason="  ")
    with pytest.raises(PermissionError):
        sink.delete_rows("accounts", ["a3"], confirm_token="WRONG", reason="Duplicate")

    del_report = sink.delete_rows(
        "accounts",
        ["a3"],
        confirm_token="DELETE:accounts:1",
        reason="Confirmed duplicate record",
    )
    assert del_report.deleted == 1
    assert del_report.readback_count == 1
    ledger = sink.read_deletion_ledger("accounts")
    assert len(ledger) == 1
    assert ledger[0]["row_key"] == "a3"
    assert ledger[0]["snapshot"]["company"] == "Harborview Cold"
    sink.close()


def test_csv_jsonl_postgres_and_sheets_sinks(tmp_path: Path) -> None:
    csv_sink = CsvSink(tmp_path / "csv")
    csv_sink.upsert_rows("leads", [{"id": "1", "email": "a@b.example"}], key_field="id")
    r_csv = csv_sink.upsert_rows(
        "leads", [{"id": "1", "email": "", "city": "Columbus"}], key_field="id"
    )
    assert r_csv.readback_count == 1
    assert csv_sink.read_rows("leads")[0]["email"] == "a@b.example"

    jsonl_sink = JsonlSink(tmp_path / "jsonl")
    jsonl_sink.upsert_rows("leads", [{"id": "1", "email": "a@b.example"}], key_field="id")
    r_jsonl = jsonl_sink.upsert_rows(
        "leads", [{"id": "1", "email": None, "city": "Cleveland"}], key_field="id"
    )
    assert r_jsonl.readback_count == 1
    assert jsonl_sink.read_rows("leads")[0]["email"] == "a@b.example"

    # Postgres merge SQL + injection guard
    sql = build_merge_upsert_sql("accounts", ["id", "company", "email"], "id")
    assert "ON CONFLICT (id) DO UPDATE SET" in sql
    assert "COALESCE(NULLIF(EXCLUDED.email::text, '')::text, accounts.email)" in sql
    with pytest.raises(ValueError):
        build_merge_upsert_sql("accounts; DROP TABLE x", ["id"], "id")

    # Offline GoogleSheetsSafeSink with stub transport
    class _FakeSheetsTransport:
        def __init__(self) -> None:
            self.sheets: dict[str, list[dict[str, Any]]] = {
                "leads": [{"id": "1", "email": "elena@northstarhvac.example"}]
            }

        def read_sheet(self, _sheet_id: str, tab: str) -> list[dict[str, Any]]:
            return list(self.sheets.get(tab, []))

        def write_sheet(
            self,
            _sheet_id: str,
            tab: str,
            rows: list[dict[str, Any]],
            *,
            replace: bool = False,
        ) -> None:
            if replace:
                self.sheets[tab] = list(rows)
            else:
                self.sheets.setdefault(tab, []).extend(rows)

    sheets_sink = GoogleSheetsSafeSink(
        transport=_FakeSheetsTransport(),
        spreadsheet_id="sheet_123",
        backup_dir=tmp_path / "backups",
    )
    s_rep = sheets_sink.upsert_rows(
        "leads",
        [
            {"id": "1", "email": "", "city": "Columbus"},
            {"id": "2", "email": "owen@harborview.example"},
        ],
        key_field="id",
    )
    assert s_rep.readback_count == 2
    assert len(sheets_sink.backups) == 1
    assert list((tmp_path / "backups").glob("leads_backup_*.json"))
    assert sheets_sink.read_rows("leads")[0]["email"] == "elena@northstarhvac.example"


# ---------------------------------------------------------------------------
# CLI tests
# ---------------------------------------------------------------------------


def test_cli_compile_query_validate_envelope_and_check_skills(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc_a = cli_main(
        [
            "compile-query",
            "--intent",
            "person_profile",
            "--dialect",
            "dialect_a",
            "--person",
            "Elena Vance",
            "--company",
            "Northstar HVAC",
        ]
    )
    assert rc_a == 0
    out_a = json.loads(capsys.readouterr().out)
    assert 'site:linkedin.com/in "Elena Vance"' in out_a["query"]

    rc_b = cli_main(
        [
            "compile-query",
            "--intent",
            "person_profile",
            "--dialect",
            "dialect_b",
            "--person",
            "Elena Vance",
            "--domain",
            "northstarhvac.example",
        ]
    )
    assert rc_b == 0
    out_b = json.loads(capsys.readouterr().out)
    assert "site:" not in out_b["query"]
    assert out_b["query"].startswith("northstarhvac")

    # validate-envelope: valid (0), missing field (3), invariant breach (4)
    valid_env = Envelope.resolved(
        task="website_binding",
        subject_id="acct_1",
        value="northstarhvac.example",
        method="explicit",
        confidence=0.92,
        evidence=[EvidenceItem(url="https://northstarhvac.example/about", shows="Phone match")],
    )
    valid_file = tmp_path / "valid.json"
    valid_file.write_text(json.dumps(valid_env.to_dict()), encoding="utf-8")
    assert cli_main(["validate-envelope", str(valid_file)]) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True

    bad_schema = tmp_path / "bad_schema.json"
    bad_schema.write_text(json.dumps({"task": "x"}), encoding="utf-8")
    assert cli_main(["validate-envelope", str(bad_schema)]) == 3
    capsys.readouterr()

    bad_inv = valid_env.to_dict()
    bad_inv["evidence"] = []
    bad_inv_file = tmp_path / "bad_inv.json"
    bad_inv_file.write_text(json.dumps(bad_inv), encoding="utf-8")
    assert cli_main(["validate-envelope", str(bad_inv_file)]) == 4
    capsys.readouterr()

    # check-skills: valid synthetic workspace vs broken link / forced-fill / plugin mismatch
    proj = tmp_path / "proj"
    skill_dir = proj / "skills" / "00-test-skill"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "references" / "ref.md").write_text("# Ref\n", encoding="utf-8")
    (skill_dir / "SKILL.md").write_text(
        "---\nname: 00-test-skill\ndescription: Valid test skill\n---\n"
        "See [ref](references/ref.md).\n",
        encoding="utf-8",
    )
    (proj / "plugin.json").write_text(
        json.dumps({"name": "test", "skills": ["skills/00-test-skill"]}),
        encoding="utf-8",
    )
    assert cli_main(["check-skills", str(proj / "skills")]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Introduce forbidden forced-fill directive and broken relative link.
    (skill_dir / "SKILL.md").write_text(
        "---\nname: 00-test-skill\ndescription: Bad skill\n---\n"
        "Policy: no refusals allowed.\nSee [missing](references/missing.md).\n",
        encoding="utf-8",
    )
    ok, _cnt, errs = check_skills_directory(proj / "skills")
    assert ok is False
    assert any("forced-fill" in e for e in errs)
    assert any("broken relative link" in e for e in errs)


# ---------------------------------------------------------------------------
# MCP server tests (in-process + real subprocess stdio round-trip)
# ---------------------------------------------------------------------------


def test_mcp_server_in_process_all_tools() -> None:
    init = handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["result"]["serverInfo"]["name"] == "openprospect"
    assert handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    listed = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert listed is not None
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert tool_names == {t["name"] for t in TOOL_DEFINITIONS}
    assert len(tool_names) == 10

    def _call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        resp = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        assert resp is not None
        assert resp["result"]["isError"] is False
        return json.loads(resp["result"]["content"][0]["text"])

    compiled = _call(
        "openprospect_compile_query",
        {
            "intent": "website_phone",
            "dialect": "dialect_a",
            "phone": "614-555-0142",
            "company": "Northstar HVAC",
        },
    )
    assert "614-555-0142" in compiled["query"]

    spine_res = _call(
        "openprospect_check_spine",
        {
            "entity_id": "acct_1",
            "known_edges": [
                {"key_type": "phone", "raw_value": "614-555-0142"},
                {"key_type": "entity_name", "raw_value": "Northstar Industrial HVAC"},
            ],
            "candidate_edges": [
                {"key_type": "phone", "raw_value": "(614) 555-0142"},
                {"key_type": "entity_name", "raw_value": "Northstar Industrial HVAC LLC"},
            ],
        },
    )
    assert spine_res["accepted"] is True
    assert spine_res["independent_edges"] == 2

    bound = _call(
        "openprospect_bind_website",
        {
            "seed": {
                "subject_id": "acct_1",
                "name": "Northstar Industrial HVAC",
                "phone": "614-555-0142",
                "city": "Columbus",
                "region": "OH",
            },
            "candidates": [
                {
                    "url": "https://northstarhvac.example/",
                    "page_text": "Northstar Industrial HVAC Columbus OH 614-555-0142.",
                }
            ],
        },
    )
    assert bound["status"] == "resolved"
    assert bound["value"] == "northstarhvac.example"

    validated = _call("openprospect_validate_envelope", {"envelope": bound})
    assert validated["valid"] is True

    people = _call(
        "openprospect_extract_people",
        {
            "url": "https://northstarhvac.example/team",
            "markdown": "# Leadership\nElena Vance | VP Operations\n",
        },
    )
    assert people["people"][0]["full_name"] == "Elena Vance"

    sizing = _call(
        "openprospect_extract_sizing_metric",
        {
            "url": "https://northstarhvac.example/about",
            "markdown": "Founded 2018 in OH 43215. We run 42 vehicles.",
            "nouns": ["vehicles"],
        },
    )
    assert sizing["status"] == "resolved"
    assert sizing["value"] == 42

    pattern = _call(
        "openprospect_learn_email_pattern",
        {
            "domain": "northstarhvac.example",
            "source_policy": "first_party_only",
            "samples": [
                {
                    "first_name": "Marcus",
                    "last_name": "Chen",
                    "email": "marcus.chen@northstarhvac.example",
                    "source_url": "https://northstarhvac.example/team",
                },
                {
                    "first_name": "Priya",
                    "last_name": "Patel",
                    "email": "priya.patel@northstarhvac.example",
                    "source_url": "https://northstarhvac.example/press",
                },
            ],
        },
    )
    assert pattern["pattern"] == "first.last"

    li = _call(
        "openprospect_match_linkedin",
        {
            "subject_id": "dm_1",
            "full_name": "Elena Vance",
            "company": "Northstar Industrial HVAC",
            "domain": "northstarhvac.example",
            "hits": [
                {
                    "url": "https://www.linkedin.com/in/elena-vance-hvac",
                    "title": "Elena Vance - VP Operations - Northstar Industrial HVAC | LinkedIn",
                    "snippet": "VP Operations at Northstar Industrial HVAC in Columbus, Ohio.",
                }
            ],
        },
    )
    assert li["status"] == "resolved"
    assert li["value"]["tier"] == "verified"

    anec = _call(
        "openprospect_filter_anecdotes",
        {
            "subject_id": "dm_1",
            "candidates": [
                {
                    "category": "professional",
                    "claim": "Passionate about customer-first solutions.",
                    "source_url": "https://northstarhvac.example/team",
                }
            ],
        },
    )
    assert anec["status"] == "held"

    stack = _call(
        "openprospect_fingerprint_stack",
        {
            "url": "https://northstarhvac.example/book",
            "html": '<iframe src="https://scheduler.servicetitan.com/northstar"></iframe>',
            "links": ["https://boards.greenhouse.io/northstarhvac"],
        },
    )
    assert stack["status"] == "resolved"
    assert set(stack["value"]["slugs"]) == {"servicetitan", "greenhouse"}


def test_mcp_server_subprocess_stdio_roundtrip() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    # 1. Standard MCP newline-delimited JSON-RPC over stdio
    ndjson_messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "openprospect_compile_query",
                "arguments": {
                    "intent": "email_pattern",
                    "dialect": "dialect_b",
                    "domain": "northstarhvac.example",
                    "company": "Northstar HVAC",
                },
            },
        },
    ]
    stdin_payload = "\n".join(json.dumps(m) for m in ndjson_messages) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "openprospect.mcp_server"],
        input=stdin_payload.encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=15,
        check=True,
    )
    lines = [ln for ln in proc.stdout.decode("utf-8").splitlines() if ln.strip()]
    assert len(lines) == 3
    r1, r2, r3 = (json.loads(ln) for ln in lines)
    assert r1["id"] == 1 and r1["result"]["protocolVersion"] == "2024-11-05"
    assert r2["id"] == 2 and len(r2["result"]["tools"]) == 10
    assert r3["id"] == 3 and r3["result"]["isError"] is False
    compiled_out = json.loads(r3["result"]["content"][0]["text"])
    assert "northstarhvac" in compiled_out["query"]

    # 2. Content-Length framed JSON-RPC over stdio
    ping_body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
    framed_in = f"Content-Length: {len(ping_body)}\r\n\r\n".encode("ascii") + ping_body
    proc2 = subprocess.run(
        [sys.executable, "-m", "openprospect.mcp_server"],
        input=framed_in,
        capture_output=True,
        env=env,
        timeout=15,
        check=True,
    )
    raw_out = proc2.stdout.decode("utf-8")
    assert raw_out.startswith("Content-Length:")
    body_text = raw_out.split("\r\n\r\n", 1)[1]
    assert json.loads(body_text) == {"jsonrpc": "2.0", "id": 7, "result": {}}


def test_offline_demo_runs_and_passes_all_assertions(tmp_path: Path) -> None:
    demo_path = REPO_ROOT / "examples" / "demo.py"
    spec = importlib.util.spec_from_file_location("openprospect_demo_test", demo_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    summary = module.run_demo(output_dir=tmp_path / "demo", verbose=False)

    assert summary["page_bank_fetch_calls"] == 1
    assert summary["page_bank_second_from_cache"] is True
    assert summary["northstar_domain"] == "northstarhvac.example"
    assert summary["toll_free_rejected"] is True
    assert summary["json_ld_bridge"] == ["https://harborviewcold.example/"]
    assert summary["generic_brand_status"] == "held"
    assert summary["sizing_value"] == 42
    assert "Elena Vance" in summary["extracted_people"]
    assert "praise_quote_not_employment" in summary["praise_refusal_reasons"]
    assert summary["demo_roster_rejected"] is True
    assert summary["directory_sample_rejected"] is True
    assert summary["catch_all_probe_ran_first"] is True
    assert summary["verified_email_label"] == "verified"
    assert summary["catch_all_email_label"] == "pattern_verified"
    assert summary["anecdote_forced_fill_status"] == "held"
    assert summary["spine_pass2_blocked"] is True
    assert summary["merge_preserved_email"] == "elena.vance@northstarhvac.example"
    assert summary["sink_readback_count"] == 2
    assert set(summary["detected_stack_vendors"]) == {"ServiceTitan", "Stripe", "Greenhouse"}
    assert summary["prose_only_stack_status"] == "not_found"
