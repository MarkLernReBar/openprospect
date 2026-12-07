"""Pure-stdlib JSON-RPC 2.0 stdio MCP server exposing deterministic openprospect guard tools."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, is_dataclass
from typing import Any, BinaryIO, Literal, cast

from openprospect.adapters.judge import DeterministicJudgeAdapter
from openprospect.contracts import (
    ContactsContract,
    ICPContract,
    RefusalReceipt,
    SizingMetricContract,
    SourceTier,
    sha256_text,
)
from openprospect.dialect import (
    QueryIntent,
    QueryIntentKind,
    SearchDialect,
    compile_ladder,
    compile_query,
)
from openprospect.ports import RetainedPage, SearchHit
from openprospect.spine import IdentifierSpine, KeyType, SpineEdge

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "openprospect", "version": "0.1.0"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "openprospect_validate_envelope",
        "description": "Validate a canonical 6-status openprospect Envelope JSON object.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "envelope": {"type": "object", "description": "Serialized Envelope dict."}
            },
            "required": ["envelope"],
        },
    },
    {
        "name": "openprospect_compile_query",
        "description": "Compile a semantic QueryIntent into Dialect A or Dialect B search strings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "intent": {
                    "type": "string",
                    "enum": [
                        "person_profile",
                        "company_people",
                        "website_phone",
                        "website_name_locality",
                        "website_official",
                        "email_pattern",
                        "published_email",
                        "anecdote_angle",
                        "directory_listing",
                    ],
                },
                "dialect": {"type": "string", "enum": ["dialect_a", "dialect_b"]},
                "company": {"type": "string"},
                "domain": {"type": "string"},
                "person_name": {"type": "string"},
                "first_name": {"type": "string"},
                "last_name": {"type": "string"},
                "title": {"type": "string"},
                "city": {"type": "string"},
                "region": {"type": "string"},
                "phone": {"type": "string"},
                "topic": {"type": "string"},
                "target_site": {"type": "string"},
                "ladder": {"type": "boolean", "default": False},
            },
            "required": ["intent", "dialect"],
        },
    },
    {
        "name": "openprospect_bind_website",
        "description": "Bind an account seed to its official website with multi-key corroboration.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "seed": {
                    "type": "object",
                    "properties": {
                        "subject_id": {"type": "string"},
                        "name": {"type": "string"},
                        "phone": {"type": "string"},
                        "city": {"type": "string"},
                        "region": {"type": "string"},
                        "address": {"type": "string"},
                        "registry_id": {"type": "string"},
                    },
                    "required": ["subject_id", "name"],
                },
                "candidates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "page_text": {"type": "string"},
                            "json_ld": {"type": "array", "items": {"type": "object"}},
                            "source_tier": {"type": "string"},
                        },
                        "required": ["url", "page_text"],
                    },
                },
                "contract": {"type": "object"},
                "prior_refusals": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["seed", "candidates"],
        },
    },
    {
        "name": "openprospect_extract_people",
        "description": "Extract grounded decision-makers from a page with praise and demo guards.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "markdown": {"type": "string"},
                "decision_maker_titles": {"type": "array", "items": {"type": "string"}},
                "require_same_page_name_and_title": {"type": "boolean", "default": True},
                "source_tier": {"type": "string", "default": "first_party_page"},
            },
            "required": ["url", "markdown"],
        },
    },
    {
        "name": "openprospect_extract_sizing_metric",
        "description": "Extract a conservative sizing count while rejecting years and ZIPs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "markdown": {"type": "string"},
                "field": {"type": "string", "default": "active_units"},
                "role": {"type": "string", "enum": ["filter", "correlate"], "default": "filter"},
                "min_value": {"type": "integer", "default": 1},
                "max_plausible": {"type": "integer", "default": 10000},
                "nouns": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["url", "markdown"],
        },
    },
    {
        "name": "openprospect_learn_email_pattern",
        "description": "Infer a domain email pattern from coworker samples under source_policy.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "source_policy": {
                    "type": "string",
                    "enum": ["first_party_only", "allow_pattern_directories"],
                    "default": "first_party_only",
                },
                "samples": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "first_name": {"type": "string"},
                            "last_name": {"type": "string"},
                            "email": {"type": "string"},
                            "source_url": {"type": "string"},
                            "source_tier": {"type": "string"},
                        },
                        "required": ["first_name", "last_name", "email"],
                    },
                },
            },
            "required": ["domain", "samples"],
        },
    },
    {
        "name": "openprospect_match_linkedin",
        "description": "Match a contact to LinkedIn search hits with employer disambiguation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject_id": {"type": "string"},
                "full_name": {"type": "string"},
                "company": {"type": "string"},
                "domain": {"type": "string", "default": ""},
                "generic_tokens": {"type": "array", "items": {"type": "string"}},
                "hits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "title": {"type": "string"},
                            "snippet": {"type": "string"},
                            "rank": {"type": "integer"},
                            "host": {"type": "string"},
                        },
                        "required": ["url", "title", "snippet"],
                    },
                },
            },
            "required": ["subject_id", "full_name", "company", "hits"],
        },
    },
    {
        "name": "openprospect_check_spine",
        "description": "Evaluate Identifier Spine binding rules (authoritative or 2+ edges).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string"},
                "known_edges": {"type": "array", "items": {"type": "object"}},
                "candidate_edges": {"type": "array", "items": {"type": "object"}},
                "refusals": {"type": "array", "items": {"type": "object"}},
                "candidate_id": {"type": "string"},
            },
            "required": ["entity_id", "known_edges", "candidate_edges"],
        },
    },
    {
        "name": "openprospect_filter_anecdotes",
        "description": "Filter prospect anecdotes for grounded specificity with zero forced-fill.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject_id": {"type": "string"},
                "candidates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "category": {
                                "type": "string",
                                "enum": ["personal", "professional"],
                                "default": "professional",
                            },
                            "claim": {"type": "string"},
                            "text": {"type": "string"},
                            "source_url": {"type": "string"},
                            "source_tier": {"type": "string"},
                            "excerpt": {"type": "string"},
                        },
                        "required": ["source_url"],
                    },
                },
                "contract": {"type": "object"},
                "use_deterministic_judge": {"type": "boolean", "default": True},
            },
            "required": ["subject_id", "candidates"],
        },
    },
    {
        "name": "openprospect_fingerprint_stack",
        "description": (
            "Deterministically fingerprint operational software (PMS, FSM, EHR, ATS, CRM, ERP, "
            "booking, payments, portals) from retained HTML, Markdown, and links."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Canonical page URL."},
                "html": {
                    "type": "string",
                    "default": "",
                    "description": "Retained HTML excerpt containing script, iframe, or link tags.",
                },
                "markdown": {
                    "type": "string",
                    "default": "",
                    "description": "Retained Markdown text containing outbound portal links.",
                },
                "links": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Extracted outbound HTTP(S) links observed on the page.",
                },
                "categories": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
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
                        ],
                    },
                    "description": "Optional subset of software categories to scan.",
                },
                "subject_id": {"type": "string"},
                "source_tier": {"type": "string", "default": "first_party_page"},
            },
            "required": ["url"],
        },
    },
]


def _serialize_item(obj: Any) -> Any:
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return obj.to_dict()
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    return obj


def _make_retained_page(
    url: str,
    markdown: str,
    source_tier: str = "first_party_page",
) -> RetainedPage:
    return RetainedPage(
        requested_url=url,
        final_url=url,
        status_code=200,
        transport_status="ok",
        sha256=sha256_text(markdown),
        markdown=markdown,
        source_tier=cast(SourceTier, source_tier),
    )


def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "openprospect_validate_envelope":
        from openprospect.guards.envelope_validator import validate_envelope_dict

        env = args.get("envelope")
        if not isinstance(env, dict):
            raise ValueError("'envelope' must be a JSON object")
        code, errors = validate_envelope_dict(env)
        return {"valid": code == 0, "exit_code": code, "errors": errors}

    if name == "openprospect_compile_query":
        intent = QueryIntent(
            kind=cast(QueryIntentKind, str(args["intent"])),
            company=str(args.get("company", "")),
            domain=str(args.get("domain", "")),
            person_name=str(args.get("person_name", "")),
            first_name=str(args.get("first_name", "")),
            last_name=str(args.get("last_name", "")),
            title=str(args.get("title", "")),
            city=str(args.get("city", "")),
            region=str(args.get("region", "")),
            phone=str(args.get("phone", "")),
            topic=str(args.get("topic", "")),
            target_site=str(args.get("target_site", "")),
        )
        dialect = cast(SearchDialect, str(args["dialect"]))
        if args.get("ladder"):
            return {
                "intent": intent.kind,
                "dialect": dialect,
                "queries": compile_ladder(intent, dialect),
            }
        return {
            "intent": intent.kind,
            "dialect": dialect,
            "query": compile_query(intent, dialect),
        }

    if name == "openprospect_bind_website":
        from openprospect.guards.website_binder import AccountSeed, CandidateSite, bind_website

        seed_raw = args["seed"]
        seed = AccountSeed(
            subject_id=str(seed_raw["subject_id"]),
            name=str(seed_raw.get("name", "")),
            phone=str(seed_raw.get("phone", "")),
            city=str(seed_raw.get("city", "")),
            region=str(seed_raw.get("region", "")),
            address=str(seed_raw.get("address", "")),
            registry_id=str(seed_raw.get("registry_id", "")),
        )
        candidates = [
            CandidateSite(
                url=str(c["url"]),
                page_text=str(c.get("page_text", "")),
                json_ld=list(c.get("json_ld") or []),
                source_tier=cast(SourceTier, str(c.get("source_tier", "first_party_page"))),
            )
            for c in args["candidates"]
        ]
        contract = (
            ICPContract.from_dict(args["contract"])
            if isinstance(args.get("contract"), dict)
            else ICPContract(campaign="mcp-bind")
        )
        spine = IdentifierSpine(":memory:")
        try:
            for ref in args.get("prior_refusals") or []:
                if isinstance(ref, dict):
                    spine.record_refusal(RefusalReceipt.from_dict(ref))
            envelope = bind_website(seed, candidates, contract, spine=spine)
            return envelope.to_dict()
        finally:
            spine.close()

    if name == "openprospect_extract_people":
        from openprospect.guards.person_guard import extract_people_from_page

        page = _make_retained_page(
            str(args["url"]),
            str(args["markdown"]),
            str(args.get("source_tier", "first_party_page")),
        )
        titles = tuple(
            str(t)
            for t in (args.get("decision_maker_titles") or ContactsContract().decision_maker_titles)
        )
        require_same = bool(args.get("require_same_page_name_and_title", True))
        people, refusals = extract_people_from_page(
            page,
            titles,
            require_same_page_name_and_title=require_same,
        )
        return {
            "people": [_serialize_item(p) for p in people],
            "refusals": [r.to_dict() for r in refusals],
        }

    if name == "openprospect_extract_sizing_metric":
        from openprospect.guards.unit_guards import extract_sizing_metric

        page = _make_retained_page(str(args["url"]), str(args["markdown"]))
        role_val = cast(Literal["filter", "correlate"], str(args.get("role", "filter")))
        sizing = SizingMetricContract(
            field=str(args.get("field", "active_units")),
            role=role_val,
            min_value=int(args.get("min_value", 1)),
            max_plausible=int(args.get("max_plausible", 10000)),
            nouns=tuple(
                str(n).lower()
                for n in (args.get("nouns") or ("units", "locations", "facilities", "vehicles"))
            ),
        )
        envelope = extract_sizing_metric(page, sizing)
        return envelope.to_dict()

    if name == "openprospect_learn_email_pattern":
        from openprospect.guards.email_patterns import CoworkerEmail, learn_domain_pattern

        domain = str(args["domain"]).strip().lower()
        policy = cast(
            Literal["first_party_only", "allow_pattern_directories"],
            str(args.get("source_policy", "first_party_only")),
        )
        samples = [
            CoworkerEmail(
                first_name=str(sample["first_name"]),
                last_name=str(sample["last_name"]),
                email=str(sample["email"]),
                source_url=str(sample.get("source_url", f"https://{domain}/team")),
                source_tier=cast(SourceTier, str(sample.get("source_tier", "first_party_page"))),
            )
            for sample in args["samples"]
        ]
        pattern, supporting, refusals = learn_domain_pattern(domain, samples, policy)
        return {
            "domain": domain,
            "pattern": pattern,
            "supporting": [_serialize_item(item) for item in supporting],
            "refusals": [r.to_dict() for r in refusals],
        }

    if name == "openprospect_match_linkedin":
        from openprospect.guards.linkedin_matcher import match_linkedin_hits

        hits = [
            SearchHit(
                url=str(h["url"]),
                title=str(h.get("title", "")),
                snippet=str(h.get("snippet", "")),
                rank=int(h.get("rank", idx)),
                host=str(h.get("host", "")),
            )
            for idx, h in enumerate(args["hits"], start=1)
        ]
        generic = tuple(str(t).lower() for t in (args.get("generic_tokens") or ()))
        envelope = match_linkedin_hits(
            subject_id=str(args["subject_id"]),
            full_name=str(args["full_name"]),
            company=str(args["company"]),
            domain=str(args.get("domain", "")),
            hits=hits,
            generic_tokens=generic,
        )
        return envelope.to_dict()

    if name == "openprospect_check_spine":
        entity_id = str(args["entity_id"])
        spine = IdentifierSpine(":memory:")
        try:
            for item in args.get("known_edges") or []:
                spine.add_observation(
                    entity_id=entity_id,
                    key_type=cast(KeyType, str(item["key_type"])),
                    raw_value=str(item["raw_value"]),
                    source_url=str(item.get("source_url", "https://seed.example/")),
                    snippet=str(item.get("snippet", "")),
                    source_tier=cast(SourceTier, str(item.get("source_tier", "first_party_page"))),
                )
            for ref in args.get("refusals") or []:
                spine.record_refusal(RefusalReceipt.from_dict(ref))

            candidate_edges: list[SpineEdge] = []
            for item in args.get("candidate_edges") or []:
                key_type = cast(KeyType, str(item["key_type"]))
                raw_val = str(item["raw_value"])
                edge = spine.add_observation(
                    entity_id="__tmp_eval__",
                    key_type=key_type,
                    raw_value=raw_val,
                    source_url=str(item.get("source_url", "https://candidate.example/")),
                    snippet=str(item.get("snippet", "")),
                    source_tier=cast(SourceTier, str(item.get("source_tier", "first_party_page"))),
                )
                if edge is not None:
                    candidate_edges.append(edge)

            decision = spine.evaluate_binding(
                entity_id,
                candidate_edges,
                candidate_id=args.get("candidate_id"),
            )
            return asdict(decision)
        finally:
            spine.close()

    if name == "openprospect_filter_anecdotes":
        from openprospect.guards.anecdote_guard import AnecdoteCandidate, filter_anecdotes

        anecdote_candidates = [
            AnecdoteCandidate(
                category=cast(
                    Literal["personal", "professional"],
                    str(cand.get("category", "professional")),
                ),
                claim=str(cand.get("claim") or cand.get("text") or ""),
                source_url=str(cand.get("source_url") or cand.get("url") or ""),
                source_tier=cast(SourceTier, str(cand.get("source_tier", "first_party_page"))),
                excerpt=str(cand.get("excerpt", "")),
            )
            for cand in args["candidates"]
        ]
        contract = (
            ICPContract.from_dict(args["contract"])
            if isinstance(args.get("contract"), dict)
            else ICPContract(campaign="mcp-anecdotes")
        )
        judge = (
            DeterministicJudgeAdapter() if bool(args.get("use_deterministic_judge", True)) else None
        )
        envelope = filter_anecdotes(
            subject_id=str(args["subject_id"]),
            candidates=anecdote_candidates,
            contract=contract,
            judge_port=judge,
        )
        return envelope.to_dict()

    if name == "openprospect_fingerprint_stack":
        from openprospect.guards.stack_fingerprinter import StackCategory, fingerprint_stack

        url = str(args["url"])
        html_text = str(args.get("html") or "")
        markdown = str(args.get("markdown") or "")
        links = [str(u) for u in (args.get("links") or [])]
        source_tier = cast(SourceTier, str(args.get("source_tier", "first_party_page")))
        page = RetainedPage(
            requested_url=url,
            final_url=url,
            status_code=200,
            transport_status="ok",
            sha256=sha256_text(html_text or markdown or url),
            markdown=markdown,
            html_excerpt=html_text,
            links=links,
            source_tier=source_tier,
        )
        raw_cats = args.get("categories")
        cats = [cast(StackCategory, str(c)) for c in raw_cats] if raw_cats else None
        subject_arg = str(args["subject_id"]) if args.get("subject_id") else None
        envelope = fingerprint_stack(page, subject_id=subject_arg, categories=cats)
        return envelope.to_dict()

    raise KeyError(f"Unknown tool: {name}")


def _jsonrpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_request(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one decoded JSON-RPC 2.0 MCP message and return a response dict or None."""
    if not isinstance(msg, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request: expected JSON object")

    method = msg.get("method")
    msg_id = msg.get("id")
    raw_params = msg.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

    if method == "notifications/initialized":
        return None
    if isinstance(method, str) and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return _jsonrpc_result(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": dict(SERVER_INFO),
            },
        )

    if method == "ping":
        return _jsonrpc_result(msg_id, {})

    if method == "tools/list":
        return _jsonrpc_result(msg_id, {"tools": TOOL_DEFINITIONS})

    if method == "tools/call":
        tool_name = params.get("name")
        tool_args = params.get("arguments")
        if not isinstance(tool_name, str) or not tool_name:
            return _jsonrpc_error(msg_id, -32602, "tools/call requires string 'name'")
        if tool_args is None:
            tool_args = {}
        if not isinstance(tool_args, dict):
            return _jsonrpc_error(msg_id, -32602, "tools/call 'arguments' must be an object")
        try:
            output = _call_tool(tool_name, tool_args)
            return _jsonrpc_result(
                msg_id,
                {
                    "content": [{"type": "text", "text": json.dumps(output)}],
                    "isError": False,
                },
            )
        except KeyError as exc:
            return _jsonrpc_error(msg_id, -32601, str(exc))
        except Exception as exc:
            return _jsonrpc_result(
                msg_id,
                {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                },
            )

    return _jsonrpc_error(msg_id, -32601, f"Method not found: {method!r}")


def _write_framed(stdout: BinaryIO, payload: dict[str, Any], *, content_length_mode: bool) -> None:
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if content_length_mode:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stdout.write(header + encoded)
    else:
        stdout.write(encoded + b"\n")
    stdout.flush()


def run_stdio(
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    """Run stdio JSON-RPC 2.0 loop supporting newline-delimited and Content-Length framing."""
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer

    while True:
        line = in_stream.readline()
        if not line:
            return 0
        stripped = line.strip()
        if not stripped:
            continue

        content_length_mode = False
        raw_body: bytes
        if stripped.lower().startswith(b"content-length:"):
            content_length_mode = True
            length_str = stripped.split(b":", 1)[1].strip()
            try:
                content_length = int(length_str)
            except ValueError:
                _write_framed(
                    out_stream,
                    _jsonrpc_error(None, -32700, "Invalid Content-Length header"),
                    content_length_mode=True,
                )
                continue
            # Drain remaining headers until blank line.
            while True:
                hdr = in_stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            raw_body = in_stream.read(content_length)
            if not raw_body:
                return 0
        else:
            raw_body = stripped

        try:
            msg = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            _write_framed(
                out_stream,
                _jsonrpc_error(None, -32700, f"Parse error: {exc}"),
                content_length_mode=content_length_mode,
            )
            continue

        response = handle_request(msg)
        if response is not None:
            _write_framed(out_stream, response, content_length_mode=content_length_mode)


def main() -> int:
    """Entrypoint for `python3 -m openprospect.mcp_server` and `openprospect-mcp`."""
    return run_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
