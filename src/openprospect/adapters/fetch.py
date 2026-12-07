"""Fetch adapters, SSRF guards, anomaly detectors, and persistent PageBank backends."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urljoin, urlsplit

from openprospect.contracts import SourceTier, canonicalize_url, sha256_text, utc_now_iso
from openprospect.ports import (
    FetchPort,
    FetchTransportStatus,
    PageBank,
    RenderMode,
    RetainedPage,
)

FetchHttpTransport = Callable[
    [urllib.request.Request, float],
    tuple[int, str, str, list[str]],
]

_BLOCKED_HOSTNAMES: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
        "instance-data",
    }
)

_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
)

_ARCHIVE_HOSTS: frozenset[str] = frozenset(
    {
        "web.archive.org",
        "archive.today",
        "archive.is",
        "archive.ph",
        "archive.md",
        "archive.li",
        "archive.vn",
        "webcache.googleusercontent.com",
        "timetravel.mementoweb.org",
        "wayback.archive-it.org",
    }
)

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

_STRONG_CAPTCHA_MARKERS: tuple[str, ...] = (
    "cf-browser-verification",
    "checking your browser before accessing",
    "attention required! | cloudflare",
    "just a moment...",
    "verify you are human",
    "are you a robot",
    "px-captcha",
    "captcha-delivery",
    "datadome",
    "perimeterx",
    "challenge-platform",
    "cf-turnstile",
)

_WEAK_CAPTCHA_MARKERS: tuple[str, ...] = (
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "recaptcha/api.js",
    "access denied",
    "bot detection",
)

_JS_SHELL_MARKERS: tuple[str, ...] = (
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    'id="__next"',
    'id="__nuxt"',
    "you need to enable javascript",
    "please enable javascript",
    "javascript is required",
    "enable javascript to run this app",
)

_SCRIPT_STYLE_RE = re.compile(
    r"<(?:script|style|noscript|svg|template)\b[^>]*>.*?</(?:script|style|noscript|svg|template)>",
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_SITEMAP_LOC_RE = re.compile(r"<loc>(.*?)</loc>", re.IGNORECASE)


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return True
    if str(ip_obj) == "169.254.169.254":
        return True
    return False


def check_public_url(url: str, *, resolve_dns: bool = False) -> tuple[bool, str]:
    """Validate that a URL uses http(s) and does not point at loopback, private, or metadata IPs."""
    raw = url.strip()
    if not raw:
        return False, "Empty URL"
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        return False, f"Malformed URL: {exc}"

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False, f"Blocked non-HTTP(S) scheme: {scheme!r}"

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False, "URL missing hostname"
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False, f"Blocked local/internal hostname: {host!r}"

    # Check direct IP literals including IPv4, IPv6, and integer IPv4 notation.
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_disallowed_ip(ip_obj):
            return False, f"Blocked non-public IP address: {host}"
        return True, ""
    except ValueError:
        pass

    if host.isdigit():
        try:
            ip_int = ipaddress.IPv4Address(int(host))
            if _is_disallowed_ip(ip_int):
                return False, f"Blocked numeric private IP: {ip_int}"
        except ValueError:
            return False, f"Invalid numeric hostname: {host}"

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80))
            for info in infos:
                addr = info[4][0]
                ip_resolved = ipaddress.ip_address(addr)
                if _is_disallowed_ip(ip_resolved):
                    return False, f"Hostname {host!r} resolves to non-public IP {addr}"
        except OSError:
            # DNS failure is handled as a transport error rather than an SSRF block.
            pass

    return True, ""


def is_safe_public_url(url: str, *, resolve_dns: bool = False) -> bool:
    """Return True only when URL is a safe public HTTP(S) target."""
    ok, _reason = check_public_url(url, resolve_dns=resolve_dns)
    return ok


def is_archive_url(url: str) -> bool:
    """Return True when URL points to Wayback Machine or another historical web archive."""
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host in _ARCHIVE_HOSTS:
        return True
    if host == "archive.org" and parsed.path.lower().startswith("/web/"):
        return True
    return False


def _visible_text(html_text: str) -> str:
    stripped = _SCRIPT_STYLE_RE.sub(" ", html_text)
    stripped = _TAG_RE.sub(" ", stripped)
    return " ".join(stripped.split())


def detect_fetch_anomaly(
    status_code: int,
    html_text: str,
) -> Literal["ok", "captcha_200", "js_shell"]:
    """Detect silent HTTP 200 CAPTCHA interstitials and unrendered JavaScript shells."""
    lowered = html_text.lower()
    visible = _visible_text(html_text)

    if any(marker in lowered for marker in _STRONG_CAPTCHA_MARKERS):
        return "captcha_200"
    if len(visible) < 600 and any(marker in lowered for marker in _WEAK_CAPTCHA_MARKERS):
        return "captcha_200"

    if status_code == 200 and len(visible) < 120:
        has_shell_marker = any(marker in lowered for marker in _JS_SHELL_MARKERS)
        script_count = lowered.count("<script")
        if has_shell_marker or (script_count >= 2 and len(visible) < 40):
            return "js_shell"

    return "ok"


class _MinimalHtmlExtractor(HTMLParser):
    """Zero-dependency HTML -> Markdown + JSON-LD + links extractor."""

    _SKIP_TAGS = frozenset({"script", "style", "svg", "template"})
    _BLOCK_TAGS = frozenset(
        {"p", "div", "section", "article", "header", "footer", "main", "tr", "blockquote"}
    )
    _HEADING_TAGS = {
        "h1": "#",
        "h2": "##",
        "h3": "###",
        "h4": "####",
        "h5": "#####",
        "h6": "######",
    }

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self._skip_depth = 0
        self._in_json_ld = False
        self._json_ld_buf: list[str] = []
        self._chunks: list[str] = []
        self.json_ld: list[dict[str, Any]] = []
        self.links: list[str] = []
        self._seen_links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "script":
            script_type = attr_map.get("type", "").lower()
            if "ld+json" in script_type:
                self._in_json_ld = True
                self._json_ld_buf = []
                return
            self._skip_depth += 1
            return
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                resolved = urljoin(self._base_url, href) if self._base_url else href
                if (
                    resolved.startswith(("http://", "https://"))
                    and resolved not in self._seen_links
                ):
                    self._seen_links.add(resolved)
                    self.links.append(resolved)
        elif t in self._HEADING_TAGS:
            self._chunks.append(f"\n{self._HEADING_TAGS[t]} ")
        elif t == "li":
            self._chunks.append("\n- ")
        elif t == "br" or t in self._BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self._in_json_ld:
            raw_json = "".join(self._json_ld_buf).strip()
            self._in_json_ld = False
            self._json_ld_buf = []
            if raw_json:
                self._ingest_json_ld(raw_json)
            return
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth == 0 and (t in self._BLOCK_TAGS or t in self._HEADING_TAGS):
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_ld_buf.append(data)
            return
        if self._skip_depth > 0:
            return
        cleaned = " ".join(data.split())
        if cleaned:
            if self._chunks and not self._chunks[-1].endswith(("\n", " ")):
                self._chunks.append(" ")
            self._chunks.append(cleaned)

    def _ingest_json_ld(self, raw_json: str) -> None:
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            return
        if isinstance(parsed, dict):
            if isinstance(parsed.get("@graph"), list):
                for node in parsed["@graph"]:
                    if isinstance(node, dict):
                        self.json_ld.append(node)
            else:
                self.json_ld.append(parsed)
        elif isinstance(parsed, list):
            for node in parsed:
                if isinstance(node, dict):
                    self.json_ld.append(node)

    def markdown(self) -> str:
        raw = "".join(self._chunks)
        lines = [line.strip() for line in raw.splitlines()]
        non_empty = [line for line in lines if line]
        return "\n".join(non_empty)


def extract_html_artifacts(
    html_text: str,
    base_url: str = "",
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Extract clean markdown text, parsed JSON-LD blocks, and absolute HTTP(S) links."""
    parser = _MinimalHtmlExtractor(base_url=base_url)
    parser.feed(html_text)
    parser.close()
    return parser.markdown(), parser.json_ld, parser.links


def _page_to_dict(page: RetainedPage) -> dict[str, Any]:
    return {
        "requested_url": page.requested_url,
        "final_url": page.final_url,
        "status_code": page.status_code,
        "transport_status": page.transport_status,
        "sha256": page.sha256,
        "markdown": page.markdown,
        "html_excerpt": page.html_excerpt,
        "json_ld": list(page.json_ld),
        "links": list(page.links),
        "render_complete": page.render_complete,
        "render_mode": page.render_mode,
        "source_tier": page.source_tier,
        "redirect_chain": list(page.redirect_chain),
        "fetched_at": page.fetched_at,
        "from_cache": page.from_cache,
        "error": page.error,
    }


def _page_from_dict(raw: dict[str, Any], *, from_cache: bool = True) -> RetainedPage:
    return RetainedPage(
        requested_url=str(raw.get("requested_url", "")),
        final_url=str(raw.get("final_url", "")),
        status_code=int(raw.get("status_code", 0)),
        transport_status=str(raw.get("transport_status", "provider_error")),  # type: ignore[arg-type]
        sha256=str(raw.get("sha256", "")),
        markdown=str(raw.get("markdown", "")),
        html_excerpt=str(raw.get("html_excerpt", "")),
        json_ld=list(raw.get("json_ld") or []),
        links=[str(u) for u in (raw.get("links") or [])],
        render_complete=bool(raw.get("render_complete", True)),
        render_mode=str(raw.get("render_mode", "http")),  # type: ignore[arg-type]
        source_tier=str(raw.get("source_tier", "first_party_page")),  # type: ignore[arg-type]
        redirect_chain=[str(u) for u in (raw.get("redirect_chain") or [])],
        fetched_at=str(raw.get("fetched_at", utc_now_iso())),
        from_cache=from_cache,
        error=str(raw.get("error", "")),
    )


def _safe_canonical(url: str) -> str:
    try:
        return canonicalize_url(url)
    except ValueError:
        return url.strip()


class SQLitePageBank:
    """Persistent SQLite PageBank keyed on (canonical_url, render_mode)."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS page_bank (
                canonical_url TEXT NOT NULL,
                render_mode TEXT NOT NULL,
                final_canonical_url TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                PRIMARY KEY (canonical_url, render_mode)
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_page_bank_final
                ON page_bank (final_canonical_url, render_mode)
            """
        )
        self._conn.commit()

    def get(self, canonical_url: str, render_mode: RenderMode = "http") -> RetainedPage | None:
        key = _safe_canonical(canonical_url)
        row = self._conn.execute(
            """
            SELECT payload_json FROM page_bank
            WHERE (canonical_url = ? OR final_canonical_url = ?) AND render_mode = ?
            LIMIT 1
            """,
            (key, key, render_mode),
        ).fetchone()
        if row is None:
            return None
        return _page_from_dict(json.loads(row["payload_json"]), from_cache=True)

    def put(self, page: RetainedPage) -> None:
        canon_req = _safe_canonical(page.requested_url)
        canon_final = _safe_canonical(page.final_url or page.requested_url)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO page_bank
                (canonical_url, render_mode, final_canonical_url, payload_json, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                canon_req,
                page.render_mode,
                canon_final,
                json.dumps(_page_to_dict(page)),
                page.fetched_at,
            ),
        )
        self._conn.commit()

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM page_bank").fetchone()
        return int(row["n"]) if row is not None else 0

    def flush(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


class ChunkedDiskPageBank:
    """Disk-backed PageBank flushing pages to JSONL chunks every chunk_flush_size writes."""

    def __init__(self, directory: str | Path, chunk_flush_size: int = 300) -> None:
        if chunk_flush_size < 1:
            raise ValueError("chunk_flush_size must be >= 1")
        self.directory = Path(directory)
        self.chunk_flush_size = chunk_flush_size
        self._index: dict[tuple[str, RenderMode], RetainedPage] = {}
        self._final_alias: dict[tuple[str, RenderMode], tuple[str, RenderMode]] = {}
        self._pending: list[RetainedPage] = []
        self._next_chunk_id = 0
        self._load_existing()

    def _load_existing(self) -> None:
        if not self.directory.exists():
            return
        chunk_files = sorted(self.directory.glob("pages_chunk_*.jsonl"))
        for chunk_file in chunk_files:
            stem = chunk_file.stem
            suffix = stem.replace("pages_chunk_", "")
            if suffix.isdigit():
                self._next_chunk_id = max(self._next_chunk_id, int(suffix) + 1)
            for line in chunk_file.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                page = _page_from_dict(json.loads(stripped), from_cache=True)
                self._store_in_memory(page)

    def _store_in_memory(self, page: RetainedPage) -> None:
        key = (_safe_canonical(page.requested_url), page.render_mode)
        self._index[key] = page
        if page.final_url:
            final_key = (_safe_canonical(page.final_url), page.render_mode)
            self._final_alias[final_key] = key

    def get(self, canonical_url: str, render_mode: RenderMode = "http") -> RetainedPage | None:
        key = (_safe_canonical(canonical_url), render_mode)
        page = self._index.get(key)
        if page is None and key in self._final_alias:
            page = self._index.get(self._final_alias[key])
        if page is None:
            return None
        return replace(page, from_cache=True)

    def put(self, page: RetainedPage) -> None:
        self._store_in_memory(page)
        self._pending.append(page)
        if len(self._pending) >= self.chunk_flush_size:
            self.flush()

    def count(self) -> int:
        return len(self._index)

    def flush(self) -> None:
        if not self._pending:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"pages_chunk_{self._next_chunk_id:04d}.jsonl"
        tmp = target.with_suffix(".jsonl.tmp")
        lines = [json.dumps(_page_to_dict(page)) for page in self._pending]
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(target)
        self._next_chunk_id += 1
        self._pending.clear()


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects that jump into private, loopback, or metadata networks."""

    def __init__(self, chain: list[str], *, resolve_dns: bool = False) -> None:
        super().__init__()
        self._chain = chain
        self._resolve_dns = resolve_dns

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        ok, reason = check_public_url(newurl, resolve_dns=self._resolve_dns)
        if not ok:
            raise PermissionError(f"SSRF redirect blocked: {reason}")
        self._chain.append(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class CassetteFetchAdapter:
    """Offline FetchPort backed by an in-memory cassette and optional PageBank."""

    def __init__(
        self,
        pages: dict[str, RetainedPage],
        site_maps: dict[str, list[str]] | None = None,
        *,
        page_bank: PageBank | None = None,
        provider_name: str = "cassette",
    ) -> None:
        self.provider_name = provider_name
        self._pages: dict[str, RetainedPage] = {}
        for url_key, page in pages.items():
            self._pages[url_key] = page
            self._pages[_safe_canonical(url_key)] = page
        self._site_maps = dict(site_maps or {})
        self.page_bank = page_bank
        self.fetch_calls = 0

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        host = (urlsplit(url).hostname or "").lower()
        urls = (
            self._site_maps.get(url)
            or self._site_maps.get(_safe_canonical(url))
            or self._site_maps.get(host)
            or []
        )
        if filter_regex:
            pattern = re.compile(filter_regex, re.IGNORECASE)
            return [u for u in urls if pattern.search(u)]
        return list(urls)

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage:
        ok, reason = check_public_url(url)
        if not ok:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=reason,
            )

        canon = _safe_canonical(url)
        if self.page_bank is not None:
            cached = self.page_bank.get(canon, render_mode=mode)
            if cached is not None:
                return cached

        self.fetch_calls += 1
        page = self._pages.get(url) or self._pages.get(canon)
        if page is None:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=404,
                transport_status="http_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error="Page not found in cassette",
            )

        tier: SourceTier = (
            "historical_archive"
            if is_archive_url(page.final_url or page.requested_url)
            else page.source_tier
        )
        normalized = replace(
            page,
            requested_url=url,
            render_mode=mode,
            source_tier=tier,
            from_cache=False,
        )
        if self.page_bank is not None:
            self.page_bank.put(normalized)
        return normalized


class HttpFetchAdapter:
    """Stdlib HTTP fetcher with SSRF blocking, per-host pacing, archive tagging, and PageBank."""

    def __init__(
        self,
        *,
        page_bank: PageBank | None = None,
        host_pace_seconds: float = 0.0,
        timeout: float = 15.0,
        user_agent: str = "openprospect/0.1 (+https://github.com/MarkLernReBar/openprospect)",
        provider_name: str = "httpx",
        resolve_dns: bool = False,
        transport: FetchHttpTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider_name = provider_name
        self.page_bank = page_bank
        self.host_pace_seconds = host_pace_seconds
        self.timeout = timeout
        self.user_agent = user_agent
        self._resolve_dns = resolve_dns
        self._transport = transport
        self._clock = clock
        self._sleeper = sleeper
        self._last_host_ts: dict[str, float] = {}
        self.fetch_calls = 0

    def _pace_host(self, url: str) -> None:
        if self.host_pace_seconds <= 0:
            return
        host = (urlsplit(url).hostname or "").lower()
        if not host:
            return
        now = self._clock()
        last = self._last_host_ts.get(host)
        if last is not None:
            elapsed = now - last
            if elapsed < self.host_pace_seconds:
                self._sleeper(self.host_pace_seconds - elapsed)
        self._last_host_ts[host] = self._clock()

    def _raw_get(self, url: str) -> tuple[int, str, str, list[str]]:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": self.user_agent, "Accept": "text/html,application/json,*/*"},
            method="GET",
        )
        if self._transport is not None:
            return self._transport(req, self.timeout)

        chain: list[str] = [url]
        opener = urllib.request.build_opener(
            _SafeRedirectHandler(chain, resolve_dns=self._resolve_dns)
        )
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                status = int(getattr(resp, "status", resp.getcode() or 200))
                final_url = str(resp.geturl() or url)
                body = resp.read().decode("utf-8", errors="replace")
                return status, final_url, body, chain
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                body = str(exc)
            return int(exc.code), str(exc.geturl() or url), body, chain

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage:
        ok, reason = check_public_url(url, resolve_dns=self._resolve_dns)
        if not ok:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=reason,
            )

        canon = _safe_canonical(url)
        if self.page_bank is not None:
            cached = self.page_bank.get(canon, render_mode=mode)
            if cached is not None:
                return cached

        self._pace_host(url)
        self.fetch_calls += 1
        try:
            status_code, final_url, html_text, chain = self._raw_get(url)
        except PermissionError as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )
        except TimeoutError as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="timeout",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )

        final_ok, final_reason = check_public_url(final_url, resolve_dns=self._resolve_dns)
        if not final_ok:
            return RetainedPage(
                requested_url=url,
                final_url=final_url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                redirect_chain=chain,
                error=final_reason,
            )

        source_tier: SourceTier = (
            "historical_archive"
            if (is_archive_url(url) or is_archive_url(final_url))
            else "first_party_page"
        )

        if status_code >= 400:
            page = RetainedPage(
                requested_url=url,
                final_url=final_url,
                status_code=status_code,
                transport_status="http_error",
                sha256=sha256_text(html_text) if html_text else "",
                markdown="",
                html_excerpt=html_text[:1000],
                render_complete=False,
                render_mode=mode,
                source_tier=source_tier,
                redirect_chain=chain,
                error=f"HTTP {status_code}",
            )
            return page

        anomaly = detect_fetch_anomaly(status_code, html_text)
        markdown, json_ld, links = extract_html_artifacts(html_text, base_url=final_url)
        transport_status: FetchTransportStatus = anomaly
        render_complete = anomaly == "ok"

        page = RetainedPage(
            requested_url=url,
            final_url=final_url,
            status_code=status_code,
            transport_status=transport_status,
            sha256=sha256_text(markdown or html_text),
            markdown=markdown,
            html_excerpt=html_text[:1000],
            json_ld=json_ld,
            links=links,
            render_complete=render_complete,
            render_mode=mode,
            source_tier=source_tier,
            redirect_chain=chain,
        )
        if self.page_bank is not None and transport_status == "ok":
            self.page_bank.put(page)
        return page

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        ok, _reason = check_public_url(url, resolve_dns=self._resolve_dns)
        if not ok:
            return []
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        found: list[str] = []
        seen: set[str] = set()

        def _add(candidate: str) -> None:
            cleaned = candidate.strip()
            if cleaned.startswith(("http://", "https://")) and cleaned not in seen:
                seen.add(cleaned)
                found.append(cleaned)

        # 1. Try /sitemap.xml
        try:
            status, _final, body, _chain = self._raw_get(f"{origin}/sitemap.xml")
            if status == 200 and "<loc>" in body.lower():
                try:
                    root = ET.fromstring(body)
                    for elem in root.iter():
                        if elem.tag.endswith("loc") and elem.text:
                            _add(elem.text)
                except ET.ParseError:
                    for match in _SITEMAP_LOC_RE.findall(body):
                        _add(match)
        except Exception:
            pass

        # 2. Try WordPress REST pages index
        try:
            status, _final, body, _chain = self._raw_get(
                f"{origin}/wp-json/wp/v2/pages?per_page=100"
            )
            if status == 200 and body.lstrip().startswith("["):
                items = json.loads(body)
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and isinstance(item.get("link"), str):
                            _add(item["link"])
        except Exception:
            pass

        if filter_regex:
            pattern = re.compile(filter_regex, re.IGNORECASE)
            return [u for u in found if pattern.search(u)]
        return found


class EvidenceWebFetchAdapter:
    """Thin configurable wrapper for an evidence-web fetcher service or local HttpFetchAdapter."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        page_bank: PageBank | None = None,
        host_pace_seconds: float = 0.0,
        fetch_fn: Callable[[str, RenderMode], RetainedPage] | None = None,
    ) -> None:
        self.provider_name = "evidence-web"
        self.base_url = (base_url or os.environ.get("EVIDENCE_WEB_URL", "")).rstrip("/")
        self.api_key = (
            api_key if api_key is not None else os.environ.get("EVIDENCE_WEB_API_KEY", "")
        )
        self.page_bank = page_bank
        self._fetch_fn = fetch_fn
        self._http = HttpFetchAdapter(
            page_bank=page_bank,
            host_pace_seconds=host_pace_seconds,
            provider_name="evidence-web",
        )

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        return self._http.map_site(url, filter_regex=filter_regex)

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage:
        ok, reason = check_public_url(url)
        if not ok:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=reason,
            )
        if self._fetch_fn is not None:
            return self._fetch_fn(url, mode)
        if not self.base_url:
            return self._http.fetch(url, mode=mode)

        payload = json.dumps({"url": url, "mode": mode}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/fetch",
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                page = _page_from_dict(data, from_cache=False)
                if self.page_bank is not None and page.transport_status == "ok":
                    self.page_bank.put(page)
                return page
        except Exception as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )


class QuotebankFetchAdapter:
    """Thin configurable FetchPort wrapper for a Quotebank capture endpoint."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        page_bank: PageBank | None = None,
        fetch_fn: Callable[[str, RenderMode], RetainedPage] | None = None,
    ) -> None:
        self.provider_name = "quotebank"
        self.base_url = (base_url or os.environ.get("QUOTEBANK_URL", "")).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("QUOTEBANK_API_KEY", "")
        self.page_bank = page_bank
        self._fetch_fn = fetch_fn

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        return []

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage:
        ok, reason = check_public_url(url)
        if not ok:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=reason,
            )
        if self.page_bank is not None:
            cached = self.page_bank.get(_safe_canonical(url), render_mode=mode)
            if cached is not None:
                return cached
        if self._fetch_fn is not None:
            page = self._fetch_fn(url, mode)
            if self.page_bank is not None and page.transport_status == "ok":
                self.page_bank.put(page)
            return page
        if not self.base_url:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error="Missing QUOTEBANK_URL for QuotebankFetchAdapter",
            )
        payload = json.dumps({"url": url, "mode": mode}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/fetch",
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                markdown = str(data.get("markdown", ""))
                final_url = str(data.get("final_url") or url)
                tier: SourceTier = (
                    "historical_archive"
                    if (is_archive_url(url) or is_archive_url(final_url))
                    else "first_party_page"
                )
                page = RetainedPage(
                    requested_url=url,
                    final_url=final_url,
                    status_code=int(data.get("status_code", 200)),
                    transport_status="ok",
                    sha256=str(data.get("sha256") or sha256_text(markdown)),
                    markdown=markdown,
                    json_ld=list(data.get("json_ld") or []),
                    links=[str(u) for u in (data.get("links") or [])],
                    render_mode=mode,
                    source_tier=tier,
                )
                if self.page_bank is not None:
                    self.page_bank.put(page)
                return page
        except Exception as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )


class FirecrawlFetchAdapter:
    """Thin configurable FetchPort wrapper for Firecrawl scrape and map endpoints."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.firecrawl.dev/v1",
        page_bank: PageBank | None = None,
        fetch_fn: Callable[[str, RenderMode], RetainedPage] | None = None,
    ) -> None:
        self.provider_name = "firecrawl"
        self.api_key = api_key if api_key is not None else os.environ.get("FIRECRAWL_API_KEY", "")
        self.base_url = base_url.rstrip("/")
        self.page_bank = page_bank
        self._fetch_fn = fetch_fn

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        if not is_safe_public_url(url) or not self.api_key:
            return []
        payload = json.dumps({"url": url}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/map",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                links = [str(u) for u in (data.get("links") or [])]
        except Exception:
            return []
        if filter_regex:
            pattern = re.compile(filter_regex, re.IGNORECASE)
            return [u for u in links if pattern.search(u)]
        return links

    def fetch(self, url: str, mode: RenderMode = "http") -> RetainedPage:
        ok, reason = check_public_url(url)
        if not ok:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=reason,
            )
        if self.page_bank is not None:
            cached = self.page_bank.get(_safe_canonical(url), render_mode=mode)
            if cached is not None:
                return cached
        if self._fetch_fn is not None:
            page = self._fetch_fn(url, mode)
            if self.page_bank is not None and page.transport_status == "ok":
                self.page_bank.put(page)
            return page
        if not self.api_key:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error="Missing FIRECRAWL_API_KEY for FirecrawlFetchAdapter",
            )
        payload = json.dumps({"url": url, "formats": ["markdown", "html", "links"]}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/scrape",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                raw = json.loads(resp.read().decode("utf-8", errors="replace"))
                data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
                markdown = str(data.get("markdown") or "")
                html_text = str(data.get("html") or "")
                links = [str(u) for u in (data.get("links") or [])]
                _, json_ld, extracted_links = (
                    extract_html_artifacts(html_text, base_url=url) if html_text else ("", [], [])
                )
                tier: SourceTier = (
                    "historical_archive" if is_archive_url(url) else "first_party_page"
                )
                page = RetainedPage(
                    requested_url=url,
                    final_url=url,
                    status_code=200,
                    transport_status="ok",
                    sha256=sha256_text(markdown or html_text),
                    markdown=markdown,
                    html_excerpt=html_text[:1000],
                    json_ld=json_ld,
                    links=links or extracted_links,
                    render_mode=mode,
                    source_tier=tier,
                )
                if self.page_bank is not None:
                    self.page_bank.put(page)
                return page
        except Exception as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )


class PlaywrightFetchAdapter:
    """Thin configurable FetchPort wrapper for headless browser rendering via render_fn."""

    def __init__(
        self,
        *,
        render_fn: Callable[[str], tuple[int, str, str]] | None = None,
        page_bank: PageBank | None = None,
    ) -> None:
        self.provider_name = "playwright"
        self._render_fn = render_fn
        self.page_bank = page_bank

    def map_site(self, url: str, filter_regex: str | None = None) -> list[str]:
        return []

    def fetch(self, url: str, mode: RenderMode = "browser") -> RetainedPage:
        ok, reason = check_public_url(url)
        if not ok:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="ssrf_blocked",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=reason,
            )
        if self.page_bank is not None:
            cached = self.page_bank.get(_safe_canonical(url), render_mode=mode)
            if cached is not None:
                return cached
        if self._render_fn is None:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error="Playwright render_fn not configured",
            )
        try:
            status_code, final_url, html_text = self._render_fn(url)
        except Exception as exc:
            return RetainedPage(
                requested_url=url,
                final_url=url,
                status_code=0,
                transport_status="provider_error",
                sha256="",
                markdown="",
                render_complete=False,
                render_mode=mode,
                error=str(exc),
            )

        anomaly = detect_fetch_anomaly(status_code, html_text)
        markdown, json_ld, links = extract_html_artifacts(html_text, base_url=final_url)
        tier: SourceTier = (
            "historical_archive"
            if (is_archive_url(url) or is_archive_url(final_url))
            else "first_party_page"
        )
        page = RetainedPage(
            requested_url=url,
            final_url=final_url,
            status_code=status_code,
            transport_status=anomaly if status_code < 400 else "http_error",
            sha256=sha256_text(markdown or html_text),
            markdown=markdown,
            html_excerpt=html_text[:1000],
            json_ld=json_ld,
            links=links,
            render_complete=(status_code < 400 and anomaly == "ok"),
            render_mode=mode,
            source_tier=tier,
        )
        if self.page_bank is not None and page.transport_status == "ok":
            self.page_bank.put(page)
        return page


__all__ = [
    "CassetteFetchAdapter",
    "ChunkedDiskPageBank",
    "EvidenceWebFetchAdapter",
    "FetchHttpTransport",
    "FetchPort",
    "FirecrawlFetchAdapter",
    "HttpFetchAdapter",
    "PageBank",
    "PlaywrightFetchAdapter",
    "QuotebankFetchAdapter",
    "SQLitePageBank",
    "check_public_url",
    "detect_fetch_anomaly",
    "extract_html_artifacts",
    "is_archive_url",
    "is_safe_public_url",
]
