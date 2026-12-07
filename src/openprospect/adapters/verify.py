"""DNS Mail-Oracle (RFC 1035/7505), SHA-256 verdict cache, and composite verification adapters."""

from __future__ import annotations

import base64
import json
import os
import random
import socket
import sqlite3
import struct
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Literal

from openprospect.contracts import sha256_text, utc_now_iso
from openprospect.ports import MailboxVerdict, MailTopology, PhoneVerdict, VerifyPort
from openprospect.spine import is_toll_free_phone

QTYPE_MX = 15
QTYPE_TXT = 16
QCLASS_IN = 1

DnsUdpTransport = Callable[[bytes, tuple[str, int], float], bytes]
DnsResolverHook = Callable[[str, str], list[Any]]
VerifyHttpTransport = Callable[[urllib.request.Request, float], tuple[int, str]]


def build_dns_query(domain: str, qtype: int, tx_id: int | None = None) -> bytes:
    """Build an RFC 1035 DNS query packet for a domain and QTYPE (MX=15, TXT=16)."""
    qid = tx_id if tx_id is not None else random.randint(1, 65535)
    header = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    labels = [part for part in domain.strip().strip(".").split(".") if part]
    qname = bytearray()
    for label in labels:
        encoded = label.encode("ascii")
        if len(encoded) > 63:
            raise ValueError(f"DNS label exceeds 63 bytes: {label!r}")
        qname.append(len(encoded))
        qname.extend(encoded)
    qname.append(0)
    question = bytes(qname) + struct.pack("!HH", qtype, QCLASS_IN)
    return header + question


def _read_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    jumped = False
    end_offset = offset
    cursor = offset
    jumps = 0

    while cursor < len(packet):
        length = packet[cursor]
        if length == 0:
            if not jumped:
                end_offset = cursor + 1
            break
        if (length & 0xC0) == 0xC0:
            if cursor + 1 >= len(packet):
                raise ValueError("Truncated DNS compression pointer")
            pointer = ((length & 0x3F) << 8) | packet[cursor + 1]
            if not jumped:
                end_offset = cursor + 2
                jumped = True
            cursor = pointer
            jumps += 1
            if jumps > 20:
                raise ValueError("DNS compression pointer loop detected")
            continue
        cursor += 1
        if cursor + length > len(packet):
            raise ValueError("Truncated DNS label")
        labels.append(packet[cursor : cursor + length].decode("ascii", errors="replace"))
        cursor += length
        if not jumped:
            end_offset = cursor

    return ".".join(labels).lower(), end_offset


def parse_dns_response(
    packet: bytes,
) -> tuple[bool, list[tuple[int, str]], list[str]]:
    """Parse an RFC 1035 DNS response packet into (truncated, mx_records, txt_records)."""
    if len(packet) < 12:
        raise ValueError("DNS response shorter than 12-byte header")
    _qid, flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
    truncated = bool(flags & 0x0200)
    rcode = flags & 0x0F
    if rcode != 0:
        return truncated, [], []

    offset = 12
    for _ in range(qdcount):
        _name, offset = _read_dns_name(packet, offset)
        offset += 4

    mx_records: list[tuple[int, str]] = []
    txt_records: list[str] = []

    for _ in range(ancount):
        if offset >= len(packet):
            break
        _name, offset = _read_dns_name(packet, offset)
        if offset + 10 > len(packet):
            break
        rtype, _rclass, _ttl, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
        offset += 10
        rdata_end = offset + rdlength
        if rdata_end > len(packet):
            break

        if rtype == QTYPE_MX and rdlength >= 3:
            preference = struct.unpack("!H", packet[offset : offset + 2])[0]
            exchange, _ = _read_dns_name(packet, offset + 2)
            mx_records.append((preference, exchange or "."))
        elif rtype == QTYPE_TXT:
            pos = offset
            chunks: list[str] = []
            while pos < rdata_end:
                seg_len = packet[pos]
                pos += 1
                if pos + seg_len > rdata_end:
                    break
                chunks.append(packet[pos : pos + seg_len].decode("utf-8", errors="replace"))
                pos += seg_len
            txt_records.append("".join(chunks))

        offset = rdata_end

    mx_records.sort(key=lambda pair: (pair[0], pair[1]))
    return truncated, mx_records, txt_records


def _system_nameserver(default: str = "1.1.1.1") -> str:
    resolv = Path("/etc/resolv.conf")
    if resolv.exists():
        try:
            for line in resolv.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped.startswith("nameserver "):
                    parts = stripped.split()
                    if len(parts) >= 2 and ":" not in parts[1]:
                        return parts[1]
        except OSError:
            pass
    return default


def _default_udp_query(packet: bytes, server: tuple[str, int], timeout: float) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(packet, server)
        data, _addr = sock.recvfrom(4096)
        return data


def _default_tcp_query(packet: bytes, server: tuple[str, int], timeout: float) -> bytes:
    with socket.create_connection(server, timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(struct.pack("!H", len(packet)) + packet)
        raw_len = sock.recv(2)
        if len(raw_len) < 2:
            return b""
        expected = struct.unpack("!H", raw_len)[0]
        chunks: list[bytes] = []
        received = 0
        while received < expected:
            chunk = sock.recv(expected - received)
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
        return b"".join(chunks)


class MailOracleDnsAdapter:
    """Pure-stdlib RFC 1035 UDP/TCP DNS resolver with RFC 7505 Null-MX, SPF, and DMARC checks."""

    def __init__(
        self,
        *,
        nameserver: str | None = None,
        port: int = 53,
        timeout: float = 4.0,
        udp_transport: DnsUdpTransport | None = None,
        tcp_transport: DnsUdpTransport | None = None,
        resolver_hook: DnsResolverHook | None = None,
    ) -> None:
        self.provider_name = "mail-oracle"
        self.nameserver = nameserver or _system_nameserver()
        self.port = port
        self.timeout = timeout
        self._udp = udp_transport or _default_udp_query
        self._tcp = tcp_transport or _default_tcp_query
        self._resolver_hook = resolver_hook

    def _query(self, domain: str, qtype: int) -> tuple[list[tuple[int, str]], list[str]]:
        packet = build_dns_query(domain, qtype)
        server = (self.nameserver, self.port)
        try:
            resp = self._udp(packet, server, self.timeout)
            truncated, mx, txt = parse_dns_response(resp)
            if truncated:
                tcp_resp = self._tcp(packet, server, self.timeout)
                _, mx, txt = parse_dns_response(tcp_resp)
            return mx, txt
        except OSError:
            return [], []

    def resolve_mx(self, domain: str) -> list[tuple[int, str]]:
        clean = domain.strip().lower().rstrip(".")
        if not clean:
            return []
        if self._resolver_hook is not None:
            raw = self._resolver_hook(clean, "MX")
            parsed: list[tuple[int, str]] = []
            for entry in raw:
                if isinstance(entry, tuple) and len(entry) == 2:
                    parsed.append((int(entry[0]), str(entry[1]).lower()))
                elif isinstance(entry, str):
                    parsed.append((10, entry.lower()))
            parsed.sort(key=lambda pair: (pair[0], pair[1]))
            return parsed
        mx, _txt = self._query(clean, QTYPE_MX)
        return mx

    def resolve_txt(self, domain: str) -> list[str]:
        clean = domain.strip().lower().rstrip(".")
        if not clean:
            return []
        if self._resolver_hook is not None:
            return [str(x) for x in self._resolver_hook(clean, "TXT")]
        _mx, txt = self._query(clean, QTYPE_TXT)
        return txt

    def probe_domain(self, domain: str) -> MailTopology:
        clean = domain.strip().lower().rstrip(".")
        mx_records = self.resolve_mx(clean)
        # RFC 7505 Null-MX: single MX record with preference 0 and root target "."
        is_null_mx = any(pref == 0 and host in ("", ".") for pref, host in mx_records)
        mx_hosts = (
            [] if is_null_mx else [host for _pref, host in mx_records if host not in ("", ".")]
        )

        txt_records = self.resolve_txt(clean)
        spf = next((t for t in txt_records if t.lower().startswith("v=spf1")), "")

        dmarc_records = self.resolve_txt(f"_dmarc.{clean}")
        dmarc = next((t for t in dmarc_records if t.lower().startswith("v=dmarc1")), "")

        return MailTopology(
            domain=clean,
            mx_hosts=mx_hosts,
            null_mx=is_null_mx,
            spf=spf,
            dmarc=dmarc,
            catch_all=False if is_null_mx else None,
            provider=self.provider_name,
        )


def _split_full_name(full_name: str | None) -> tuple[str, str]:
    if not full_name:
        return "", ""
    parts = [p for p in full_name.strip().split() if p]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0].lower(), ""
    return parts[0].lower(), parts[-1].lower()


class SQLiteVerdictCache:
    """SHA-256 keyed verification cache preventing repeat spend on email or phone lookups."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS verdict_cache (
                key_hash TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                cached_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    @staticmethod
    def email_key(email: str) -> str:
        return sha256_text(email.strip().lower())

    @staticmethod
    def phone_key(e164: str, first: str = "", last: str = "") -> str:
        return sha256_text(f"{e164.strip()}|{first.strip().lower()}|{last.strip().lower()}")

    def get_email(self, email: str) -> MailboxVerdict | None:
        row = self._conn.execute(
            "SELECT payload_json FROM verdict_cache WHERE key_hash = ? AND kind = 'email'",
            (self.email_key(email),),
        ).fetchone()
        if row is None:
            return None
        data = json.loads(row["payload_json"])
        return MailboxVerdict(
            email=str(data["email"]),
            status=data["status"],
            provider=str(data.get("provider", "")),
            cached=True,
            checked_at=str(data.get("checked_at", utc_now_iso())),
            detail=str(data.get("detail", "")),
        )

    def put_email(self, verdict: MailboxVerdict) -> None:
        if verdict.status == "provider_error":
            return
        payload = {
            "email": verdict.email,
            "status": verdict.status,
            "provider": verdict.provider,
            "checked_at": verdict.checked_at,
            "detail": verdict.detail,
        }
        self._conn.execute(
            """
            INSERT OR REPLACE INTO verdict_cache (key_hash, kind, payload_json, cached_at)
            VALUES (?, 'email', ?, ?)
            """,
            (self.email_key(verdict.email), json.dumps(payload), utc_now_iso()),
        )
        self._conn.commit()

    def get_phone(self, e164: str, first: str = "", last: str = "") -> PhoneVerdict | None:
        row = self._conn.execute(
            "SELECT payload_json FROM verdict_cache WHERE key_hash = ? AND kind = 'phone'",
            (self.phone_key(e164, first, last),),
        ).fetchone()
        if row is None:
            return None
        data = json.loads(row["payload_json"])
        return PhoneVerdict(
            phone_e164=str(data["phone_e164"]),
            line_type=data["line_type"],
            identity_match=data.get("identity_match"),
            provider=str(data.get("provider", "")),
            cached=True,
            checked_at=str(data.get("checked_at", utc_now_iso())),
        )

    def put_phone(self, verdict: PhoneVerdict, first: str = "", last: str = "") -> None:
        if verdict.line_type == "provider_error":
            return
        payload = {
            "phone_e164": verdict.phone_e164,
            "line_type": verdict.line_type,
            "identity_match": verdict.identity_match,
            "provider": verdict.provider,
            "checked_at": verdict.checked_at,
        }
        self._conn.execute(
            """
            INSERT OR REPLACE INTO verdict_cache (key_hash, kind, payload_json, cached_at)
            VALUES (?, 'phone', ?, ?)
            """,
            (self.phone_key(verdict.phone_e164, first, last), json.dumps(payload), utc_now_iso()),
        )
        self._conn.commit()

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS n FROM verdict_cache").fetchone()
        return int(row["n"]) if row is not None else 0

    def close(self) -> None:
        self._conn.close()


class MockVerifyAdapter:
    """Deterministic offline VerifyPort recording exact call sequences for tests and demos."""

    def __init__(
        self,
        *,
        domains: dict[str, MailTopology] | None = None,
        emails: (
            dict[str, Literal["valid", "invalid", "catch_all", "risky", "unknown"]] | None
        ) = None,
        phones: dict[str, PhoneVerdict] | None = None,
        catch_all_domains: set[str] | None = None,
        null_mx_domains: set[str] | None = None,
        provider_name: str = "mock",
    ) -> None:
        self.provider_name = provider_name
        self._domains = {k.lower(): v for k, v in (domains or {}).items()}
        self._emails = {k.lower(): v for k, v in (emails or {}).items()}
        self._phones = dict(phones or {})
        self._catch_all_domains = {d.lower() for d in (catch_all_domains or set())}
        self._null_mx_domains = {d.lower() for d in (null_mx_domains or set())}
        self.domain_calls: list[str] = []
        self.email_calls: list[str] = []
        self.phone_calls: list[str] = []

    def probe_domain(self, domain: str) -> MailTopology:
        clean = domain.strip().lower().rstrip(".")
        self.domain_calls.append(clean)
        if clean in self._domains:
            return self._domains[clean]
        if clean in self._null_mx_domains:
            return MailTopology(
                domain=clean,
                mx_hosts=[],
                null_mx=True,
                catch_all=False,
                provider=self.provider_name,
            )
        return MailTopology(
            domain=clean,
            mx_hosts=[f"mx1.{clean}"],
            null_mx=False,
            spf="v=spf1 include:_spf.example ~all",
            dmarc="v=DMARC1; p=quarantine",
            catch_all=(True if clean in self._catch_all_domains else None),
            provider=self.provider_name,
        )

    def verify_email(self, email: str) -> MailboxVerdict:
        clean = email.strip().lower()
        self.email_calls.append(clean)
        domain = clean.split("@", 1)[1] if "@" in clean else ""
        if domain in self._null_mx_domains:
            return MailboxVerdict(
                email=clean,
                status="invalid",
                provider=self.provider_name,
                detail="Null-MX domain",
            )
        if domain in self._catch_all_domains:
            return MailboxVerdict(
                email=clean,
                status="catch_all",
                provider=self.provider_name,
                detail="Domain accepts all mailboxes",
            )
        if clean in self._emails:
            return MailboxVerdict(
                email=clean,
                status=self._emails[clean],
                provider=self.provider_name,
            )
        if clean.startswith("prospect-nonexistent-probe-"):
            return MailboxVerdict(
                email=clean,
                status="invalid",
                provider=self.provider_name,
                detail="Synthetic probe rejected",
            )
        return MailboxVerdict(
            email=clean,
            status="unknown",
            provider=self.provider_name,
            detail="Unlisted in mock fixture",
        )

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict:
        self.phone_calls.append(e164)
        if e164 in self._phones:
            return self._phones[e164]
        if is_toll_free_phone(e164):
            return PhoneVerdict(
                phone_e164=e164,
                line_type="toll_free",
                identity_match=None,
                provider=self.provider_name,
            )
        return PhoneVerdict(
            phone_e164=e164,
            line_type="landline",
            identity_match=None,
            provider=self.provider_name,
        )


def _default_verify_http(
    request: urllib.request.Request,
    timeout: float,
) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode() or 200))
            return status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = str(exc)
        return int(exc.code), body


def _normalize_email_status(
    raw_status: str,
) -> Literal["valid", "invalid", "catch_all", "risky", "unknown", "provider_error"]:
    val = raw_status.strip().lower()
    if val in ("valid", "deliverable", "ok"):
        return "valid"
    if val in ("invalid", "undeliverable", "bounce", "bounced"):
        return "invalid"
    if val in ("catch_all", "catch-all", "accept_all", "accept-all"):
        return "catch_all"
    if val in ("risky", "disposable", "role"):
        return "risky"
    return "unknown"


class VeriflyVerifyAdapter:
    """HTTP email verifier adapter for Verifly (`VERIFLY_API_KEY`, fail-closed)."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = "https://api.verifly.example/v1/verify",
        timeout: float = 15.0,
        transport: VerifyHttpTransport | None = None,
    ) -> None:
        self.provider_name = "verifly"
        self.api_key = api_key if api_key is not None else os.environ.get("VERIFLY_API_KEY", "")
        self.base_url = base_url
        self.timeout = timeout
        self._transport = transport or _default_verify_http

    def verify_email(self, email: str) -> MailboxVerdict:
        clean = email.strip().lower()
        if not self.api_key:
            return MailboxVerdict(
                email=clean,
                status="provider_error",
                provider=self.provider_name,
                detail="Missing VERIFLY_API_KEY",
            )
        req = urllib.request.Request(
            self.base_url,
            data=json.dumps({"email": clean}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            status_code, body = self._transport(req, self.timeout)
            if status_code >= 400:
                return MailboxVerdict(
                    email=clean,
                    status="provider_error",
                    provider=self.provider_name,
                    detail=f"HTTP {status_code}",
                )
            data = json.loads(body)
            return MailboxVerdict(
                email=clean,
                status=_normalize_email_status(str(data.get("status", "unknown"))),
                provider=self.provider_name,
                detail=str(data.get("detail", "")),
            )
        except Exception as exc:
            return MailboxVerdict(
                email=clean,
                status="provider_error",
                provider=self.provider_name,
                detail=str(exc),
            )


class GenericHttpEmailVerifierAdapter:
    """Configurable HTTP email verifier (`VERIFY_EMAIL_URL`, fail-closed)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 15.0,
        transport: VerifyHttpTransport | None = None,
    ) -> None:
        self.provider_name = "http-generic"
        self.base_url = (base_url or os.environ.get("VERIFY_EMAIL_URL", "")).strip()
        self.api_key = (
            api_key if api_key is not None else os.environ.get("VERIFY_EMAIL_API_KEY", "")
        )
        self.timeout = timeout
        self._transport = transport or _default_verify_http

    def verify_email(self, email: str) -> MailboxVerdict:
        clean = email.strip().lower()
        if not self.base_url:
            return MailboxVerdict(
                email=clean,
                status="provider_error",
                provider=self.provider_name,
                detail="Missing VERIFY_EMAIL_URL",
            )
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            self.base_url,
            data=json.dumps({"email": clean}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            status_code, body = self._transport(req, self.timeout)
            if status_code >= 400:
                return MailboxVerdict(
                    email=clean,
                    status="provider_error",
                    provider=self.provider_name,
                    detail=f"HTTP {status_code}",
                )
            data = json.loads(body)
            return MailboxVerdict(
                email=clean,
                status=_normalize_email_status(str(data.get("status", "unknown"))),
                provider=self.provider_name,
                detail=str(data.get("detail", "")),
            )
        except Exception as exc:
            return MailboxVerdict(
                email=clean,
                status="provider_error",
                provider=self.provider_name,
                detail=str(exc),
            )


class CachedTwilioLookupAdapter:
    """Twilio Lookup v2 phone line-type verifier with SHA-256 cache (`TWILIO_*`, fail-closed)."""

    def __init__(
        self,
        *,
        account_sid: str | None = None,
        auth_token: str | None = None,
        cache: SQLiteVerdictCache | None = None,
        timeout: float = 15.0,
        transport: VerifyHttpTransport | None = None,
    ) -> None:
        self.provider_name = "twilio-lookup"
        self.account_sid = (
            account_sid if account_sid is not None else os.environ.get("TWILIO_ACCOUNT_SID", "")
        )
        self.auth_token = (
            auth_token if auth_token is not None else os.environ.get("TWILIO_AUTH_TOKEN", "")
        )
        self.cache = cache
        self.timeout = timeout
        self._transport = transport or _default_verify_http

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict:
        first, last = _split_full_name(full_name)
        if self.cache is not None:
            cached = self.cache.get_phone(e164, first, last)
            if cached is not None:
                return cached
        if not self.account_sid or not self.auth_token:
            return PhoneVerdict(
                phone_e164=e164,
                line_type="provider_error",
                identity_match=None,
                provider=self.provider_name,
            )

        encoded_phone = urllib.parse.quote(e164, safe="")
        url = f"https://lookups.twilio.com/v2/PhoneNumbers/{encoded_phone}?Fields=line_type_intelligence"
        creds = base64.b64encode(f"{self.account_sid}:{self.auth_token}".encode("utf-8")).decode(
            "ascii"
        )
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "Authorization": f"Basic {creds}"},
            method="GET",
        )
        try:
            status_code, body = self._transport(req, self.timeout)
            if status_code >= 400:
                return PhoneVerdict(
                    phone_e164=e164,
                    line_type="provider_error",
                    identity_match=None,
                    provider=self.provider_name,
                )
            data = json.loads(body)
            lti = data.get("line_type_intelligence") or {}
            raw_type = str(lti.get("type", "unknown")).lower()
            line_type: Literal[
                "mobile", "landline", "voip", "toll_free", "unknown", "provider_error"
            ] = "unknown"
            if raw_type in ("mobile", "wireless"):
                line_type = "mobile"
            elif raw_type == "landline":
                line_type = "landline"
            elif "voip" in raw_type:
                line_type = "voip"
            elif "toll" in raw_type or is_toll_free_phone(e164):
                line_type = "toll_free"
            verdict = PhoneVerdict(
                phone_e164=e164,
                line_type=line_type,
                identity_match=None,
                provider=self.provider_name,
            )
            if self.cache is not None:
                self.cache.put_phone(verdict, first, last)
            return verdict
        except Exception:
            return PhoneVerdict(
                phone_e164=e164,
                line_type="provider_error",
                identity_match=None,
                provider=self.provider_name,
            )


class CompositeVerifyAdapter:
    """VerifyPort orchestrating DNS Null-MX, synthetic catch-all pre-probe, and SHA-256 caching."""

    def __init__(
        self,
        *,
        dns_backend: Any,
        email_backend: Any | None = None,
        phone_backend: Any | None = None,
        cache: SQLiteVerdictCache | None = None,
        probe_catch_all_first: bool = True,
    ) -> None:
        self.dns_backend = dns_backend
        self.email_backend = email_backend
        self.phone_backend = phone_backend
        self.cache = cache
        self.probe_catch_all_first = probe_catch_all_first
        self._topology_cache: dict[str, MailTopology] = {}

    @staticmethod
    def synthetic_probe_address(domain: str) -> str:
        digest = sha256_text(domain.strip().lower())[:10]
        return f"prospect-nonexistent-probe-{digest}@{domain.strip().lower()}"

    def probe_domain(self, domain: str) -> MailTopology:
        clean = domain.strip().lower().rstrip(".")
        if clean in self._topology_cache:
            return self._topology_cache[clean]

        topo: MailTopology = self.dns_backend.probe_domain(clean)
        if topo.null_mx or not topo.mx_hosts:
            resolved = MailTopology(
                domain=clean,
                mx_hosts=list(topo.mx_hosts),
                null_mx=topo.null_mx,
                spf=topo.spf,
                dmarc=topo.dmarc,
                catch_all=False,
                provider=topo.provider,
            )
            self._topology_cache[clean] = resolved
            return resolved

        catch_all = topo.catch_all
        if self.probe_catch_all_first and self.email_backend is not None and catch_all is None:
            probe_addr = self.synthetic_probe_address(clean)
            probe_verdict: MailboxVerdict = self.email_backend.verify_email(probe_addr)
            if probe_verdict.status in ("valid", "catch_all"):
                catch_all = True
            elif probe_verdict.status == "invalid":
                catch_all = False

        resolved = MailTopology(
            domain=clean,
            mx_hosts=list(topo.mx_hosts),
            null_mx=topo.null_mx,
            spf=topo.spf,
            dmarc=topo.dmarc,
            catch_all=catch_all,
            provider=topo.provider,
        )
        self._topology_cache[clean] = resolved
        return resolved

    def verify_email(self, email: str) -> MailboxVerdict:
        clean = email.strip().lower()
        if self.cache is not None:
            cached = self.cache.get_email(clean)
            if cached is not None:
                return cached

        if "@" not in clean:
            return MailboxVerdict(
                email=clean,
                status="invalid",
                provider="composite",
                detail="Malformed email address",
            )

        domain = clean.split("@", 1)[1]
        if self.probe_catch_all_first:
            topo = self.probe_domain(domain)
            if topo.null_mx:
                verdict = MailboxVerdict(
                    email=clean,
                    status="invalid",
                    provider=topo.provider or "mail-oracle",
                    detail="RFC 7505 Null-MX domain does not accept mail",
                )
                if self.cache is not None:
                    self.cache.put_email(verdict)
                return verdict
            if topo.catch_all is True:
                verdict = MailboxVerdict(
                    email=clean,
                    status="catch_all",
                    provider=getattr(self.email_backend, "provider_name", "composite"),
                    detail="Domain accepted synthetic non-existent probe mailbox",
                )
                if self.cache is not None:
                    self.cache.put_email(verdict)
                return verdict

        if self.email_backend is None:
            return MailboxVerdict(
                email=clean,
                status="unknown",
                provider="off",
                detail="Email verification backend disabled",
            )

        verdict = self.email_backend.verify_email(clean)
        if self.cache is not None:
            self.cache.put_email(verdict)
        return verdict

    def verify_phone(self, e164: str, full_name: str | None = None) -> PhoneVerdict:
        first, last = _split_full_name(full_name)
        if self.cache is not None:
            cached = self.cache.get_phone(e164, first, last)
            if cached is not None:
                return cached

        if self.phone_backend is None:
            line_type: Literal[
                "mobile", "landline", "voip", "toll_free", "unknown", "provider_error"
            ] = "toll_free" if is_toll_free_phone(e164) else "unknown"
            return PhoneVerdict(
                phone_e164=e164,
                line_type=line_type,
                identity_match=None,
                provider="off",
            )

        verdict: PhoneVerdict = self.phone_backend.verify_phone(e164, full_name=full_name)
        if self.cache is not None:
            self.cache.put_phone(verdict, first, last)
        return verdict


__all__ = [
    "CachedTwilioLookupAdapter",
    "CompositeVerifyAdapter",
    "DnsResolverHook",
    "DnsUdpTransport",
    "GenericHttpEmailVerifierAdapter",
    "MailOracleDnsAdapter",
    "MockVerifyAdapter",
    "QTYPE_MX",
    "QTYPE_TXT",
    "SQLiteVerdictCache",
    "VeriflyVerifyAdapter",
    "VerifyPort",
    "build_dns_query",
    "parse_dns_response",
]
