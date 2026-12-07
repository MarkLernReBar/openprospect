"""Pluggable web search adapters implementing SearchPort with fail-closed transport handling."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from openprospect.dialect import SearchDialect
from openprospect.ports import SearchHit, SearchOutcome, SearchPort, SearchTransportStatus

HttpTransport = Callable[[urllib.request.Request, float], tuple[int, str, dict[str, str]]]

_CHALLENGE_MARKERS: tuple[str, ...] = (
    "captcha",
    "cf-browser-verification",
    "attention required",
    "verify you are human",
    "challenge-platform",
    "datadome",
    "perimeterx",
)


def _host_from_url(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _make_hit(raw: dict[str, Any], rank: int) -> SearchHit | None:
    url = str(raw.get("url") or raw.get("link") or raw.get("href") or "").strip()
    if not url:
        return None
    title = str(raw.get("title") or raw.get("name") or "").strip()
    snippet = str(
        raw.get("snippet")
        or raw.get("description")
        or raw.get("content")
        or raw.get("text")
        or raw.get("markdown")
        or ""
    ).strip()
    host = str(raw.get("host") or _host_from_url(url)).lower()
    explicit_rank = raw.get("rank")
    resolved_rank = int(explicit_rank) if isinstance(explicit_rank, int) else rank
    return SearchHit(url=url, title=title, snippet=snippet, rank=resolved_rank, host=host)


def _default_transport(
    request: urllib.request.Request,
    timeout: float,
) -> tuple[int, str, dict[str, str]]:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode() or 200))
            body = resp.read().decode("utf-8", errors="replace")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return status, body, headers
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = str(exc)
        headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        return int(exc.code), body, headers


def _has_challenge_marker(body: str) -> bool:
    lowered = body.lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


class _RatePacer:
    """Optional QPS pacer used by HTTP search adapters."""

    def __init__(
        self,
        max_qps: float = 0.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._min_interval = (1.0 / max_qps) if max_qps > 0 else 0.0
        self._clock = clock
        self._sleeper = sleeper
        self._last_ts: float | None = None

    def wait(self) -> None:
        if self._min_interval <= 0:
            return
        now = self._clock()
        if self._last_ts is not None:
            elapsed = now - self._last_ts
            if elapsed < self._min_interval:
                self._sleeper(self._min_interval - elapsed)
        self._last_ts = self._clock()


class CassetteSearchAdapter:
    """Deterministic offline search replay supporting exact and substring query matches."""

    def __init__(
        self,
        responses: dict[str, SearchOutcome | list[SearchHit]] | None = None,
        *,
        dialect_hint: SearchDialect | Literal["auto"] = "auto",
        provider_name: str = "cassette",
    ) -> None:
        self.provider_name = provider_name
        self.dialect_hint: SearchDialect | Literal["auto"] = dialect_hint
        self._responses: dict[str, SearchOutcome | list[SearchHit]] = dict(responses or {})
        self.calls: list[str] = []

    @classmethod
    def from_json(cls, path: str | Path) -> CassetteSearchAdapter:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Expected JSON object in cassette file {path}")

        provider_name = str(raw.get("provider_name", "cassette"))
        hint_raw = str(raw.get("dialect_hint", "auto"))
        if hint_raw not in ("auto", "dialect_a", "dialect_b"):
            raise ValueError(f"Invalid dialect_hint in {path}: {hint_raw!r}")
        dialect_hint: SearchDialect | Literal["auto"] = hint_raw  # type: ignore[assignment]

        raw_responses = raw.get("responses")
        entries: dict[str, Any] = raw_responses if isinstance(raw_responses, dict) else raw
        parsed: dict[str, SearchOutcome | list[SearchHit]] = {}
        for query_key, payload in entries.items():
            if query_key in ("provider_name", "dialect_hint"):
                continue
            if isinstance(payload, list):
                hits: list[SearchHit] = []
                for idx, item in enumerate(payload, start=1):
                    if isinstance(item, dict):
                        hit = _make_hit(item, idx)
                        if hit is not None:
                            hits.append(hit)
                parsed[str(query_key)] = hits
            elif isinstance(payload, dict):
                status_str = str(payload.get("status", "ok"))
                status: SearchTransportStatus = (
                    status_str  # type: ignore[assignment]
                    if status_str
                    in ("ok", "challenge", "rate_limited", "empty_verified", "provider_error")
                    else "provider_error"
                )
                raw_hits = payload.get("hits") or []
                hits = []
                for idx, item in enumerate(raw_hits, start=1):
                    if isinstance(item, dict):
                        hit = _make_hit(item, idx)
                        if hit is not None:
                            hits.append(hit)
                dialect_raw = payload.get("dialect")
                dialect_val: SearchDialect | None = (
                    dialect_raw if dialect_raw in ("dialect_a", "dialect_b") else None
                )
                parsed[str(query_key)] = SearchOutcome(
                    query=str(payload.get("query", query_key)),
                    status=status,
                    hits=hits,
                    provider=str(payload.get("provider", provider_name)),
                    dialect=dialect_val,
                    error=str(payload.get("error", "")),
                    latency_ms=int(payload.get("latency_ms", 0)),
                )

        return cls(responses=parsed, dialect_hint=dialect_hint, provider_name=provider_name)

    def _lookup(self, query: str) -> SearchOutcome | list[SearchHit] | None:
        if query in self._responses:
            return self._responses[query]
        q_lower = query.strip().lower()
        for key, value in self._responses.items():
            if key.strip().lower() == q_lower:
                return value
        # Substring fallback picks the longest matching cassette key deterministically.
        matches: list[tuple[int, str, SearchOutcome | list[SearchHit]]] = []
        for key, value in self._responses.items():
            k_lower = key.strip().lower()
            if k_lower and (k_lower in q_lower or q_lower in k_lower):
                matches.append((len(k_lower), key, value))
        if matches:
            matches.sort(key=lambda item: (-item[0], item[1]))
            return matches[0][2]
        return None

    def search(self, query: str, max_results: int = 10) -> SearchOutcome:
        self.calls.append(query)
        matched = self._lookup(query)
        if matched is None:
            return SearchOutcome(
                query=query,
                status="empty_verified",
                hits=[],
                provider=self.provider_name,
            )
        if isinstance(matched, SearchOutcome):
            return SearchOutcome(
                query=query,
                status=matched.status,
                hits=list(matched.hits[:max_results]),
                provider=matched.provider or self.provider_name,
                dialect=matched.dialect,
                error=matched.error,
                latency_ms=matched.latency_ms,
            )
        hits = list(matched[:max_results])
        status: SearchTransportStatus = "ok" if hits else "empty_verified"
        return SearchOutcome(
            query=query,
            status=status,
            hits=hits,
            provider=self.provider_name,
        )


class _BaseHttpSearchAdapter:
    """Shared fail-closed stdlib HTTP search lifecycle."""

    provider_name: str = "http"
    dialect_hint: SearchDialect | Literal["auto"] = "auto"

    def __init__(
        self,
        *,
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        self.timeout = timeout
        self._transport: HttpTransport = transport or _default_transport
        self._pacer = _RatePacer(max_qps=max_qps)
        if dialect_hint is not None:
            self.dialect_hint = dialect_hint

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        raise NotImplementedError

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        raise NotImplementedError

    def search(self, query: str, max_results: int = 10) -> SearchOutcome:
        req, config_error = self._build_request(query, max_results)
        if config_error or req is None:
            return SearchOutcome(
                query=query,
                status="provider_error",
                hits=[],
                provider=self.provider_name,
                error=config_error or "Search adapter misconfigured",
            )

        self._pacer.wait()
        started = time.monotonic()
        try:
            status_code, body, _headers = self._transport(req, self.timeout)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            return SearchOutcome(
                query=query,
                status="provider_error",
                hits=[],
                provider=self.provider_name,
                error=str(exc),
                latency_ms=latency_ms,
            )

        latency_ms = int((time.monotonic() - started) * 1000)
        if status_code == 429:
            return SearchOutcome(
                query=query,
                status="rate_limited",
                hits=[],
                provider=self.provider_name,
                error="HTTP 429 rate limited",
                latency_ms=latency_ms,
            )
        if status_code == 403 or (status_code >= 400 and _has_challenge_marker(body)):
            return SearchOutcome(
                query=query,
                status="challenge",
                hits=[],
                provider=self.provider_name,
                error=f"HTTP {status_code} challenge or forbidden",
                latency_ms=latency_ms,
            )
        if status_code >= 400:
            return SearchOutcome(
                query=query,
                status="provider_error",
                hits=[],
                provider=self.provider_name,
                error=f"HTTP {status_code}: {body[:200]}",
                latency_ms=latency_ms,
            )

        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            if _has_challenge_marker(body):
                return SearchOutcome(
                    query=query,
                    status="challenge",
                    hits=[],
                    provider=self.provider_name,
                    error="Challenge HTML returned instead of JSON",
                    latency_ms=latency_ms,
                )
            return SearchOutcome(
                query=query,
                status="provider_error",
                hits=[],
                provider=self.provider_name,
                error=f"Invalid JSON response: {exc}",
                latency_ms=latency_ms,
            )

        hits = self._parse_hits(data, max_results)[:max_results]
        result_status: SearchTransportStatus = "ok" if hits else "empty_verified"
        return SearchOutcome(
            query=query,
            status=result_status,
            hits=hits,
            provider=self.provider_name,
            latency_ms=latency_ms,
        )


def _extract_hit_list(items: Any, max_results: int) -> list[SearchHit]:
    if not isinstance(items, list):
        return []
    hits: list[SearchHit] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, dict):
            hit = _make_hit(item, idx)
            if hit is not None:
                hits.append(hit)
                if len(hits) >= max_results:
                    break
    return hits


class QuotebankSearchAdapter(_BaseHttpSearchAdapter):
    """Quotebank HTTP search adapter with optional bearer token auth."""

    provider_name = "quotebank"
    dialect_hint: SearchDialect | Literal["auto"] = "auto"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.base_url = (base_url or os.environ.get("QUOTEBANK_URL", "")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("QUOTEBANK_API_KEY", "")

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.base_url:
            return None, "Missing QUOTEBANK_URL for QuotebankSearchAdapter"
        endpoint = (
            self.base_url if self.base_url.endswith("/search") else f"{self.base_url}/search"
        )
        payload = json.dumps({"query": query, "max_results": max_results}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return urllib.request.Request(endpoint, data=payload, headers=headers, method="POST"), ""

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        items = payload.get("results") or payload.get("hits") or payload.get("items") or []
        return _extract_hit_list(items, max_results)


class FirecrawlSearchAdapter(_BaseHttpSearchAdapter):
    """Firecrawl Search API adapter (`FIRECRAWL_API_KEY`)."""

    provider_name = "firecrawl"
    dialect_hint: SearchDialect | Literal["auto"] = "auto"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.firecrawl.dev/v1/search",
        timeout: float = 20.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.api_key = api_key if api_key is not None else os.environ.get("FIRECRAWL_API_KEY", "")
        self.base_url = base_url

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.api_key:
            return None, "Missing FIRECRAWL_API_KEY for FirecrawlSearchAdapter"
        payload = json.dumps({"query": query, "limit": max_results}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        return (
            urllib.request.Request(self.base_url, data=payload, headers=headers, method="POST"),
            "",
        )

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        return _extract_hit_list(payload.get("data") or payload.get("results") or [], max_results)


class BraveSearchAdapter(_BaseHttpSearchAdapter):
    """Brave Web Search API adapter (`BRAVE_API_KEY`)."""

    provider_name = "brave"
    dialect_hint: SearchDialect | Literal["auto"] = "dialect_a"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.search.brave.com/res/v1/web/search",
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.api_key = api_key if api_key is not None else os.environ.get("BRAVE_API_KEY", "")
        self.base_url = base_url

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.api_key:
            return None, "Missing BRAVE_API_KEY for BraveSearchAdapter"
        params = urllib.parse.urlencode({"q": query, "count": max_results})
        url = f"{self.base_url}?{params}"
        headers = {"Accept": "application/json", "X-Subscription-Token": self.api_key}
        return urllib.request.Request(url, headers=headers, method="GET"), ""

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        raw_web = payload.get("web")
        web: dict[str, Any] = raw_web if isinstance(raw_web, dict) else {}
        return _extract_hit_list(web.get("results") or [], max_results)


class SerperSearchAdapter(_BaseHttpSearchAdapter):
    """Serper Google Search API adapter (`SERPER_API_KEY`)."""

    provider_name = "serper"
    dialect_hint: SearchDialect | Literal["auto"] = "dialect_a"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://google.serper.dev/search",
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.api_key = api_key if api_key is not None else os.environ.get("SERPER_API_KEY", "")
        self.base_url = base_url

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.api_key:
            return None, "Missing SERPER_API_KEY for SerperSearchAdapter"
        payload = json.dumps({"q": query, "num": max_results}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-API-KEY": self.api_key,
        }
        return (
            urllib.request.Request(self.base_url, data=payload, headers=headers, method="POST"),
            "",
        )

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        return _extract_hit_list(payload.get("organic") or [], max_results)


class TavilySearchAdapter(_BaseHttpSearchAdapter):
    """Tavily Search API adapter (`TAVILY_API_KEY`)."""

    provider_name = "tavily"
    dialect_hint: SearchDialect | Literal["auto"] = "dialect_b"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.tavily.com/search",
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.api_key = api_key if api_key is not None else os.environ.get("TAVILY_API_KEY", "")
        self.base_url = base_url

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.api_key:
            return None, "Missing TAVILY_API_KEY for TavilySearchAdapter"
        payload = json.dumps(
            {"api_key": self.api_key, "query": query, "max_results": max_results}
        ).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        return (
            urllib.request.Request(self.base_url, data=payload, headers=headers, method="POST"),
            "",
        )

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        return _extract_hit_list(payload.get("results") or [], max_results)


class ExaSearchAdapter(_BaseHttpSearchAdapter):
    """Exa Search API adapter (`EXA_API_KEY`)."""

    provider_name = "exa"
    dialect_hint: SearchDialect | Literal["auto"] = "dialect_b"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.exa.ai/search",
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.api_key = api_key if api_key is not None else os.environ.get("EXA_API_KEY", "")
        self.base_url = base_url

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.api_key:
            return None, "Missing EXA_API_KEY for ExaSearchAdapter"
        payload = json.dumps({"query": query, "numResults": max_results}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-api-key": self.api_key,
        }
        return (
            urllib.request.Request(self.base_url, data=payload, headers=headers, method="POST"),
            "",
        )

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        items = payload.get("results") or []
        hits: list[SearchHit] = []
        for idx, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            normalized = dict(item)
            if not normalized.get("snippet") and isinstance(item.get("highlights"), list):
                normalized["snippet"] = " ".join(str(h) for h in item["highlights"])
            hit = _make_hit(normalized, idx)
            if hit is not None:
                hits.append(hit)
                if len(hits) >= max_results:
                    break
        return hits


class SearxngSearchAdapter(_BaseHttpSearchAdapter):
    """Self-hosted SearXNG JSON search adapter (`SEARXNG_URL`, Dialect A capable)."""

    provider_name = "searxng"
    dialect_hint: SearchDialect | Literal["auto"] = "dialect_a"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout: float = 15.0,
        max_qps: float = 0.0,
        transport: HttpTransport | None = None,
        dialect_hint: SearchDialect | Literal["auto"] | None = None,
    ) -> None:
        super().__init__(
            timeout=timeout,
            max_qps=max_qps,
            transport=transport,
            dialect_hint=dialect_hint,
        )
        self.base_url = (base_url or os.environ.get("SEARXNG_URL", "")).rstrip("/")

    def _build_request(
        self,
        query: str,
        max_results: int,
    ) -> tuple[urllib.request.Request | None, str]:
        if not self.base_url:
            return None, "Missing SEARXNG_URL for SearxngSearchAdapter"
        endpoint = (
            self.base_url if self.base_url.endswith("/search") else f"{self.base_url}/search"
        )
        params = urllib.parse.urlencode({"q": query, "format": "json"})
        url = f"{endpoint}?{params}"
        headers = {"Accept": "application/json"}
        return urllib.request.Request(url, headers=headers, method="GET"), ""

    def _parse_hits(self, payload: Any, max_results: int) -> list[SearchHit]:
        if not isinstance(payload, dict):
            return []
        return _extract_hit_list(payload.get("results") or [], max_results)


class McpPassthroughSearchAdapter:
    """Bridge any host MCP web-search callable into the SearchPort contract."""

    def __init__(
        self,
        search_fn: Callable[[str, int], Any] | None = None,
        *,
        dialect_hint: SearchDialect | Literal["auto"] = "auto",
        provider_name: str = "mcp",
    ) -> None:
        self._search_fn = search_fn
        self.dialect_hint: SearchDialect | Literal["auto"] = dialect_hint
        self.provider_name = provider_name

    def search(self, query: str, max_results: int = 10) -> SearchOutcome:
        if self._search_fn is None:
            return SearchOutcome(
                query=query,
                status="provider_error",
                hits=[],
                provider=self.provider_name,
                error="No host MCP search callable configured",
            )
        started = time.monotonic()
        try:
            raw = self._search_fn(query, max_results)
        except Exception as exc:
            return SearchOutcome(
                query=query,
                status="provider_error",
                hits=[],
                provider=self.provider_name,
                error=str(exc),
                latency_ms=int((time.monotonic() - started) * 1000),
            )

        latency_ms = int((time.monotonic() - started) * 1000)
        if isinstance(raw, SearchOutcome):
            return raw

        hits: list[SearchHit] = []
        if isinstance(raw, list):
            for idx, item in enumerate(raw, start=1):
                if isinstance(item, SearchHit):
                    hits.append(item)
                elif isinstance(item, dict):
                    hit = _make_hit(item, idx)
                    if hit is not None:
                        hits.append(hit)
                if len(hits) >= max_results:
                    break
        elif isinstance(raw, dict):
            hits = _extract_hit_list(
                raw.get("hits") or raw.get("results") or raw.get("items") or [],
                max_results,
            )

        status: SearchTransportStatus = "ok" if hits else "empty_verified"
        return SearchOutcome(
            query=query,
            status=status,
            hits=hits[:max_results],
            provider=self.provider_name,
            latency_ms=latency_ms,
        )


__all__ = [
    "BraveSearchAdapter",
    "CassetteSearchAdapter",
    "ExaSearchAdapter",
    "FirecrawlSearchAdapter",
    "HttpTransport",
    "McpPassthroughSearchAdapter",
    "QuotebankSearchAdapter",
    "SearchPort",
    "SearxngSearchAdapter",
    "SerperSearchAdapter",
    "TavilySearchAdapter",
]
