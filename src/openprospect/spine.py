"""Append-only Identifier Spine with independent-edge binding and refusal persistence."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence
from urllib.parse import urlsplit

from openprospect.contracts import RefusalReceipt, SourceTier, utc_now_iso

KeyType = Literal["phone", "domain", "entity_name", "address", "registry_id", "email_local"]

_MULTI_PART_TLDS: frozenset[str] = frozenset(
    {
        "co.uk",
        "org.uk",
        "ac.uk",
        "gov.uk",
        "com.au",
        "net.au",
        "org.au",
        "co.nz",
        "org.nz",
        "com.br",
        "com.mx",
        "co.jp",
        "co.za",
        "com.sg",
    }
)

_NANP_TOLL_FREE_PREFIXES: frozenset[str] = frozenset(
    {"800", "833", "844", "855", "866", "877", "888"}
)

_LEGAL_SUFFIXES: frozenset[str] = frozenset(
    {
        "llc",
        "inc",
        "incorporated",
        "corp",
        "corporation",
        "ltd",
        "limited",
        "co",
        "company",
        "lp",
        "llp",
        "pllc",
        "pc",
        "pa",
        "plc",
        "gmbh",
        "pty",
        "sarl",
        "bv",
        "ag",
    }
)

_STREET_SUBS: dict[str, str] = {
    "street": "st",
    "avenue": "ave",
    "boulevard": "blvd",
    "road": "rd",
    "drive": "dr",
    "lane": "ln",
    "court": "ct",
    "circle": "cir",
    "parkway": "pkwy",
    "highway": "hwy",
    "place": "pl",
    "terrace": "ter",
    "suite": "ste",
    "apartment": "apt",
    "building": "bldg",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
}


def normalize_phone_e164(raw: str, default_country: str = "1") -> str | None:
    """Normalize a phone string into E.164 format, or return None if invalid."""
    text = raw.strip()
    if not text:
        return None
    has_plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    if has_plus:
        if 8 <= len(digits) <= 15:
            return f"+{digits}"
        return None
    if len(digits) == 10 and default_country == "1":
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1") and default_country == "1":
        return f"+{digits}"
    if 8 <= len(digits) <= 15:
        return f"+{digits}"
    return None


def is_toll_free_phone(e164: str) -> bool:
    """Return True if an E.164 phone number is a toll-free switchboard number."""
    digits = re.sub(r"\D", "", e164)
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:4] in _NANP_TOLL_FREE_PREFIXES
    if digits.startswith(("44800", "44808", "611800", "64800")):
        return True
    return False


def normalize_domain(raw: str) -> str | None:
    """Normalize a URL or host string to its lowercase registrable domain."""
    text = raw.strip().lower()
    if not text:
        return None
    if "://" in text:
        host = urlsplit(text).hostname or ""
    else:
        host = text.split("/")[0].split(":")[0]
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    if "." not in host or " " in host:
        return None

    labels = [p for p in host.split(".") if p]
    if len(labels) < 2:
        return None
    if len(labels) >= 3 and ".".join(labels[-2:]) in _MULTI_PART_TLDS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def normalize_entity_name(raw: str) -> str:
    """Normalize a business name by lowercasing, cleaning punctuation, and trimming legal terms."""
    cleaned = re.sub(r"[&]", " and ", raw.lower())
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    tokens = [t for t in cleaned.split() if t]
    while len(tokens) > 1 and tokens[-1] in _LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def normalize_address(raw: str) -> str:
    """Normalize a street address into comparable lowercase tokens."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", raw.lower())
    tokens = [_STREET_SUBS.get(tok, tok) for tok in cleaned.split() if tok]
    return " ".join(tokens)


def normalize_registry_id(raw: str) -> str:
    """Normalize an authoritative filing ID (EIN, DOT, NPI, company number)."""
    return re.sub(r"[^A-Z0-9]", "", raw.strip().upper())


def normalize_email_local(email: str) -> str | None:
    """Extract normalized email local-part as a non-binding hint only."""
    cleaned = email.strip().lower()
    if "@" not in cleaned:
        return None
    local = cleaned.split("@", 1)[0].strip()
    return local or None


def normalize_key(key_type: KeyType, raw_value: str) -> str | None:
    """Dispatch normalization for any supported Identifier Spine key type."""
    if key_type == "phone":
        return normalize_phone_e164(raw_value)
    if key_type == "domain":
        return normalize_domain(raw_value)
    if key_type == "entity_name":
        val = normalize_entity_name(raw_value)
        return val or None
    if key_type == "address":
        val = normalize_address(raw_value)
        return val or None
    if key_type == "registry_id":
        val = normalize_registry_id(raw_value)
        return val or None
    if key_type == "email_local":
        return normalize_email_local(raw_value)
    return None


@dataclass(frozen=True)
class SpineEdge:
    """One normalized identifier observation attached to an entity."""

    entity_id: str
    key_type: KeyType
    normalized_value: str
    raw_value: str
    source_url: str
    snippet: str = ""
    source_tier: SourceTier = "first_party_page"
    observed_at: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True)
class BindingDecision:
    """Audit-ready verdict on whether candidate evidence binds to an entity."""

    accepted: bool
    reason: str
    matched_keys: list[str] = field(default_factory=list)
    authoritative_edges: int = 0
    independent_edges: int = 0
    blocked_by_refusal: bool = False


class IdentifierSpine:
    """Append-only SQLite identifier ledger with negative-constraint refusal tracking."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS spine_edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_id TEXT NOT NULL,
                key_type TEXT NOT NULL,
                normalized_value TEXT NOT NULL,
                raw_value TEXT NOT NULL,
                source_url TEXT NOT NULL,
                snippet TEXT NOT NULL DEFAULT '',
                source_tier TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                UNIQUE(entity_id, key_type, normalized_value, source_url)
            );
            CREATE INDEX IF NOT EXISTS idx_spine_lookup
                ON spine_edges(key_type, normalized_value);
            CREATE INDEX IF NOT EXISTS idx_spine_entity
                ON spine_edges(entity_id);

            CREATE TABLE IF NOT EXISTS refusal_receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id TEXT NOT NULL,
                candidate_value TEXT NOT NULL,
                reason TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                recorded_at TEXT NOT NULL,
                UNIQUE(subject_id, candidate_value, reason)
            );
            CREATE INDEX IF NOT EXISTS idx_refusal_lookup
                ON refusal_receipts(subject_id, candidate_value);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def add_observation(
        self,
        *,
        entity_id: str,
        key_type: KeyType,
        raw_value: str,
        source_url: str,
        snippet: str = "",
        source_tier: SourceTier = "first_party_page",
    ) -> SpineEdge | None:
        """Normalize and append an identifier edge if valid."""
        normalized = normalize_key(key_type, raw_value)
        if not normalized:
            return None
        edge = SpineEdge(
            entity_id=entity_id,
            key_type=key_type,
            normalized_value=normalized,
            raw_value=raw_value,
            source_url=source_url,
            snippet=snippet,
            source_tier=source_tier,
        )
        self.add_edge(edge)
        return edge

    def add_edge(self, edge: SpineEdge) -> bool:
        """Append an edge idempotently. Returns True if newly inserted."""
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO spine_edges
                (entity_id, key_type, normalized_value, raw_value,
                 source_url, snippet, source_tier, observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                edge.entity_id,
                edge.key_type,
                edge.normalized_value,
                edge.raw_value,
                edge.source_url,
                edge.snippet,
                edge.source_tier,
                edge.observed_at,
            ),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def edges_for(self, entity_id: str) -> list[SpineEdge]:
        rows = self._conn.execute(
            "SELECT * FROM spine_edges WHERE entity_id = ? ORDER BY id ASC",
            (entity_id,),
        ).fetchall()
        return [
            SpineEdge(
                entity_id=row["entity_id"],
                key_type=row["key_type"],
                normalized_value=row["normalized_value"],
                raw_value=row["raw_value"],
                source_url=row["source_url"],
                snippet=row["snippet"],
                source_tier=row["source_tier"],
                observed_at=row["observed_at"],
            )
            for row in rows
        ]

    def find_entities_by_key(self, key_type: KeyType, raw_value: str) -> list[str]:
        normalized = normalize_key(key_type, raw_value)
        if not normalized:
            return []
        rows = self._conn.execute(
            """
            SELECT DISTINCT entity_id
            FROM spine_edges
            WHERE key_type = ? AND normalized_value = ?
            """,
            (key_type, normalized),
        ).fetchall()
        return [str(row["entity_id"]) for row in rows]

    def record_refusal(self, receipt: RefusalReceipt) -> None:
        """Persist a negative-constraint receipt so later passes never re-bind this candidate."""
        candidate_norm = receipt.candidate_value.strip().lower()
        self._conn.execute(
            """
            INSERT OR IGNORE INTO refusal_receipts
                (subject_id, candidate_value, reason, detail, source_url, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                receipt.subject_id,
                candidate_norm,
                receipt.reason,
                receipt.detail,
                receipt.source_url,
                receipt.recorded_at,
            ),
        )
        self._conn.commit()

    def get_refusal(self, subject_id: str, candidate_value: str) -> RefusalReceipt | None:
        candidate_norm = candidate_value.strip().lower()
        row = self._conn.execute(
            """
            SELECT * FROM refusal_receipts
            WHERE subject_id = ? AND candidate_value = ?
            ORDER BY id DESC LIMIT 1
            """,
            (subject_id, candidate_norm),
        ).fetchone()
        if row is None:
            return None
        return RefusalReceipt(
            subject_id=row["subject_id"],
            candidate_value=row["candidate_value"],
            reason=row["reason"],
            detail=row["detail"],
            source_url=row["source_url"],
            recorded_at=row["recorded_at"],
        )

    def refusals_for(self, subject_id: str) -> list[RefusalReceipt]:
        rows = self._conn.execute(
            "SELECT * FROM refusal_receipts WHERE subject_id = ? ORDER BY id ASC",
            (subject_id,),
        ).fetchall()
        return [
            RefusalReceipt(
                subject_id=row["subject_id"],
                candidate_value=row["candidate_value"],
                reason=row["reason"],
                detail=row["detail"],
                source_url=row["source_url"],
                recorded_at=row["recorded_at"],
            )
            for row in rows
        ]

    def evaluate_binding(
        self,
        entity_id: str,
        candidate_edges: Sequence[SpineEdge],
        *,
        candidate_id: str | None = None,
    ) -> BindingDecision:
        """Enforce the spine binding rule: >=1 authoritative edge OR >=2 independent edges.

        Rules enforced deterministically:
        - Any persisted RefusalReceipt matching candidate_id or a candidate domain blocks binding.
        - email_local is a hint only and never counts as a binding edge.
        - Toll-free phone numbers never count as a binding edge.
        - historical_archive edges never prove live identity bindings.
        """
        if candidate_id and self.get_refusal(entity_id, candidate_id) is not None:
            return BindingDecision(
                accepted=False,
                reason=f"Blocked by persisted refusal receipt for {candidate_id}",
                blocked_by_refusal=True,
            )

        for cand in candidate_edges:
            if cand.key_type == "domain":
                refusal = self.get_refusal(entity_id, cand.normalized_value)
                if refusal is not None:
                    return BindingDecision(
                        accepted=False,
                        reason=(
                            f"Blocked by persisted refusal receipt ({refusal.reason}) "
                            f"for {cand.normalized_value}"
                        ),
                        blocked_by_refusal=True,
                    )

        known = self.edges_for(entity_id)
        known_index: dict[tuple[str, str], list[SpineEdge]] = {}
        for edge in known:
            known_index.setdefault((edge.key_type, edge.normalized_value), []).append(edge)

        matched_key_types: set[str] = set()
        authoritative_count = 0

        for cand in candidate_edges:
            if cand.key_type == "email_local":
                continue
            if cand.source_tier == "historical_archive":
                continue
            if cand.key_type == "phone" and is_toll_free_phone(cand.normalized_value):
                continue

            hits = known_index.get((cand.key_type, cand.normalized_value))
            if not hits:
                continue

            matched_key_types.add(cand.key_type)
            if cand.source_tier == "authoritative_filing" or any(
                h.source_tier == "authoritative_filing" for h in hits
            ):
                authoritative_count += 1

        matched_sorted = sorted(matched_key_types)
        if authoritative_count >= 1:
            return BindingDecision(
                accepted=True,
                reason="Matched via authoritative filing edge",
                matched_keys=matched_sorted,
                authoritative_edges=authoritative_count,
                independent_edges=len(matched_sorted),
            )

        if len(matched_sorted) >= 2:
            return BindingDecision(
                accepted=True,
                reason="Matched via two or more independent identifier edges",
                matched_keys=matched_sorted,
                authoritative_edges=0,
                independent_edges=len(matched_sorted),
            )

        return BindingDecision(
            accepted=False,
            reason=(
                "Insufficient independent identifier edges "
                f"(matched={matched_sorted}, require >=1 authoritative or >=2 independent)"
            ),
            matched_keys=matched_sorted,
            authoritative_edges=authoritative_count,
            independent_edges=len(matched_sorted),
        )
