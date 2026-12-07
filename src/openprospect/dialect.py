"""Search dialect detection (Dialect A vs Dialect B) and semantic query compilation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Literal
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from openprospect.ports import SearchPort

SearchDialect = Literal["dialect_a", "dialect_b"]
QueryIntentKind = Literal[
    "person_profile",
    "company_people",
    "website_phone",
    "website_name_locality",
    "website_official",
    "email_pattern",
    "published_email",
    "anecdote_angle",
    "directory_listing",
]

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

_OPERATORS_RE = re.compile(r"\b(?:site|inurl|intitle|filetype|ext|or|and):\S*", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_STOP_OPERATORS: frozenset[str] = frozenset({"or", "and", "not"})


@dataclass(frozen=True)
class QueryIntent:
    """Backend-agnostic research query intent compiled into Dialect A or Dialect B."""

    kind: QueryIntentKind
    company: str = ""
    domain: str = ""
    person_name: str = ""
    first_name: str = ""
    last_name: str = ""
    title: str = ""
    city: str = ""
    region: str = ""
    phone: str = ""
    topic: str = ""
    target_site: str = ""


def extract_domain_stem(domain_or_url: str) -> str:
    """Extract the primary registrable domain stem without scheme, www, or TLD."""
    raw = domain_or_url.strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = urlsplit(raw).hostname or ""
    else:
        host = raw.split("/")[0].split(":")[0]
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""

    labels = [part for part in host.split(".") if part]
    if len(labels) == 1:
        return labels[0]
    if len(labels) >= 3 and ".".join(labels[-2:]) in _MULTI_PART_TLDS:
        return labels[-3]
    return labels[-2]


def _clean_host(domain_or_url: str) -> str:
    raw = domain_or_url.strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = urlsplit(raw).hostname or ""
    else:
        host = raw.split("/")[0].split(":")[0]
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def sanitize_bow_tokens(parts: Iterable[str], max_tokens: int = 7) -> str:
    """Build a Dialect B bag-of-words query: lowercase tokens, no quotes or operators."""
    seen: set[str] = set()
    tokens: list[str] = []
    for part in parts:
        cleaned = _OPERATORS_RE.sub(" ", part.lower())
        for token in _TOKEN_RE.findall(cleaned):
            if token in _STOP_OPERATORS:
                continue
            if token in seen:
                continue
            seen.add(token)
            tokens.append(token)
            if len(tokens) >= max_tokens:
                return " ".join(tokens)
    return " ".join(tokens)


def _quote(text: str) -> str:
    cleaned = " ".join(text.strip().replace('"', "").split())
    return f'"{cleaned}"' if cleaned else ""


def _digits(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def _format_us_phone(digits: str) -> str:
    if len(digits) == 10:
        return f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    return digits


def compile_query(intent: QueryIntent, dialect: SearchDialect) -> str:
    """Compile a semantic QueryIntent into Dialect A (operator) or Dialect B (bag-of-words)."""
    host = _clean_host(intent.domain)
    stem = extract_domain_stem(intent.domain)
    full_name = intent.person_name.strip() or " ".join(
        p for p in (intent.first_name.strip(), intent.last_name.strip()) if p
    )

    if dialect == "dialect_a":
        if intent.kind == "person_profile":
            site = intent.target_site.strip() or "linkedin.com/in"
            pieces = [f"site:{site}", _quote(full_name)]
            if intent.company:
                pieces.append(_quote(intent.company))
            elif stem:
                pieces.append(_quote(stem))
            if intent.title:
                pieces.append(_quote(intent.title))
            return " ".join(p for p in pieces if p)

        if intent.kind == "company_people":
            site = intent.target_site.strip() or "linkedin.com/in"
            pieces = [f"site:{site}", _quote(intent.company or stem)]
            if intent.title:
                pieces.append(_quote(intent.title))
            if intent.city:
                pieces.append(_quote(intent.city))
            return " ".join(p for p in pieces if p)

        if intent.kind == "website_phone":
            d = _digits(intent.phone)
            formatted = _format_us_phone(d)
            pieces = [_quote(formatted)] if formatted else []
            if intent.company:
                pieces.append(_quote(intent.company))
            if intent.city:
                pieces.append(_quote(intent.city))
            return " ".join(p for p in pieces if p)

        if intent.kind == "website_name_locality":
            pieces = [_quote(intent.company), _quote(intent.city), _quote(intent.region)]
            return " ".join(p for p in pieces if p)

        if intent.kind == "website_official":
            pieces = [_quote(intent.company), "official website"]
            if intent.city:
                pieces.append(_quote(intent.city))
            if intent.region:
                pieces.append(_quote(intent.region))
            return " ".join(p for p in pieces if p)

        if intent.kind == "email_pattern":
            pieces = [_quote(f"@{host}") if host else _quote(intent.company)]
            if intent.company and host:
                pieces.append(_quote(intent.company))
            pieces.append("email")
            return " ".join(p for p in pieces if p)

        if intent.kind == "published_email":
            pieces = []
            if host:
                pieces.append(f"site:{host}")
            if full_name:
                pieces.append(_quote(full_name))
            pieces.append(_quote(f"@{host}") if host else "email")
            return " ".join(p for p in pieces if p)

        if intent.kind == "anecdote_angle":
            pieces = [_quote(full_name)]
            if intent.company:
                pieces.append(_quote(intent.company))
            if intent.topic:
                pieces.append(intent.topic.strip())
            else:
                pieces.append("(podcast OR interview OR award OR board)")
            return " ".join(p for p in pieces if p)

        if intent.kind == "directory_listing":
            pieces = []
            if intent.target_site:
                pieces.append(f"site:{intent.target_site.strip()}")
            pieces.extend([_quote(intent.company), _quote(intent.city), _quote(intent.region)])
            return " ".join(p for p in pieces if p)

    # Dialect B: bag-of-words, domain stem first where applicable, 3-7 lowercase tokens.
    if intent.kind == "person_profile":
        return sanitize_bow_tokens(
            [stem, full_name, intent.company, "linkedin", intent.title],
            max_tokens=7,
        )

    if intent.kind == "company_people":
        return sanitize_bow_tokens(
            [stem, intent.company, intent.title or "leadership", "linkedin", intent.city],
            max_tokens=7,
        )

    if intent.kind == "website_phone":
        d = _digits(intent.phone)
        return sanitize_bow_tokens([d, intent.company, intent.city, intent.region], max_tokens=6)

    if intent.kind == "website_name_locality":
        return sanitize_bow_tokens([intent.company, intent.city, intent.region], max_tokens=6)

    if intent.kind == "website_official":
        return sanitize_bow_tokens(
            [intent.company, intent.city, intent.region, "official", "website"],
            max_tokens=6,
        )

    if intent.kind == "email_pattern":
        return sanitize_bow_tokens([stem, host, "email", "contact", intent.company], max_tokens=6)

    if intent.kind == "published_email":
        return sanitize_bow_tokens([stem, full_name, "email", "contact"], max_tokens=6)

    if intent.kind == "anecdote_angle":
        return sanitize_bow_tokens(
            [full_name, intent.company, intent.topic or "interview", "award", "podcast"],
            max_tokens=7,
        )

    return sanitize_bow_tokens(
        [intent.company, intent.city, intent.region, intent.target_site],
        max_tokens=6,
    )


def compile_ladder(intent: QueryIntent, dialect: SearchDialect) -> list[str]:
    """Return an ordered query ladder from highest precision to safe fallback."""
    queries: list[str] = []

    def _add(q: str) -> None:
        normalized = " ".join(q.split())
        if normalized and normalized not in queries:
            queries.append(normalized)

    _add(compile_query(intent, dialect))

    if intent.kind == "website_phone":
        if intent.company and (intent.city or intent.region):
            _add(
                compile_query(
                    QueryIntent(
                        kind="website_name_locality",
                        company=intent.company,
                        city=intent.city,
                        region=intent.region,
                    ),
                    dialect,
                )
            )
        if intent.company:
            _add(
                compile_query(
                    QueryIntent(
                        kind="website_official",
                        company=intent.company,
                        city=intent.city,
                        region=intent.region,
                    ),
                    dialect,
                )
            )
    elif intent.kind == "person_profile":
        if intent.title:
            _add(
                compile_query(
                    QueryIntent(
                        kind="person_profile",
                        person_name=intent.person_name,
                        first_name=intent.first_name,
                        last_name=intent.last_name,
                        company=intent.company,
                        domain=intent.domain,
                        target_site=intent.target_site,
                    ),
                    dialect,
                )
            )
        if intent.company and intent.domain:
            _add(
                compile_query(
                    QueryIntent(
                        kind="person_profile",
                        person_name=intent.person_name,
                        first_name=intent.first_name,
                        last_name=intent.last_name,
                        domain=intent.domain,
                        target_site=intent.target_site,
                    ),
                    dialect,
                )
            )
    elif intent.kind == "published_email" and intent.domain:
        _add(
            compile_query(
                QueryIntent(
                    kind="email_pattern",
                    company=intent.company,
                    domain=intent.domain,
                ),
                dialect,
            )
        )

    return queries


class DialectProber:
    """Detect Dialect A vs Dialect B once per search provider and cache the result."""

    PROBE_QUERY = 'site:iana.org "example domains"'
    PROBE_HOST_SUFFIX = "iana.org"

    def __init__(self) -> None:
        self._cache: dict[str, SearchDialect] = {}

    def detect(
        self,
        search_port: SearchPort,
        override: SearchDialect | Literal["auto"] = "auto",
    ) -> SearchDialect:
        if override in ("dialect_a", "dialect_b"):
            return override

        key = search_port.provider_name
        if key in self._cache:
            return self._cache[key]

        hint = getattr(search_port, "dialect_hint", "auto")
        if hint == "dialect_a":
            self._cache[key] = "dialect_a"
            return "dialect_a"
        if hint == "dialect_b":
            self._cache[key] = "dialect_b"
            return "dialect_b"

        outcome = search_port.search(self.PROBE_QUERY, max_results=5)
        if outcome.status != "ok" or not outcome.hits:
            # Conservative fallback when probe cannot verify operator compliance.
            self._cache[key] = "dialect_b"
            return "dialect_b"

        matching = 0
        for hit in outcome.hits:
            host = (urlsplit(hit.url).hostname or "").lower()
            if host == self.PROBE_HOST_SUFFIX or host.endswith(f".{self.PROBE_HOST_SUFFIX}"):
                matching += 1

        dialect: SearchDialect = (
            "dialect_a" if matching >= max(1, len(outcome.hits) // 2) else "dialect_b"
        )
        self._cache[key] = dialect
        return dialect
