"""CLI (`openprospect`) for validation, dialect probing, stack fingerprinting, and install."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from openprospect.adapters.registry import build_search_port
from openprospect.dialect import (
    DialectProber,
    QueryIntent,
    QueryIntentKind,
    SearchDialect,
    compile_ladder,
    compile_query,
)
from openprospect.ports import ProviderConfig

MAX_SKILL_BYTES = 24 * 1024

_VALID_INTENT_KINDS: tuple[str, ...] = (
    "person_profile",
    "company_people",
    "website_phone",
    "website_name_locality",
    "website_official",
    "email_pattern",
    "published_email",
    "anecdote_angle",
    "directory_listing",
)

_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_FORBIDDEN_FORCED_FILL_RE = re.compile(
    r"\b(?:no\s+refusals?|never\s+refuse|always\s+fill\s+(?:all|every)\s+\w+|"
    r"never\s+leave\s+(?:blank|empty))\b",
    re.IGNORECASE,
)
_ANTI_PATTERN_CONTEXT_RE = re.compile(
    r"\b(?:forbid|forbidden|ban|banned|anti-pattern|avoid|never\s+demand|"
    r"do\s+not\s+demand|cause\s+fabricated|must\s+not\s+require)\b",
    re.IGNORECASE,
)


def _split_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text, "Missing YAML frontmatter opening '---'"
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return None, text, "Unterminated YAML frontmatter (missing closing '---')"

    fm_text = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    try:
        parsed = yaml.safe_load(fm_text)
    except yaml.YAMLError as exc:
        return None, body, f"Invalid YAML frontmatter: {exc}"
    if not isinstance(parsed, dict):
        return None, body, "YAML frontmatter must be a mapping"
    return parsed, body, None


def check_skills_directory(skills_dir: str | Path) -> tuple[bool, int, list[str]]:
    """Validate all SKILL.md files under skills_dir and cross-check plugin.json if present."""
    root = Path(skills_dir).resolve()
    errors: list[str] = []
    if not root.exists() or not root.is_dir():
        return False, 0, [f"Skills directory does not exist: {root}"]

    skill_files = sorted(root.rglob("SKILL.md"))
    if not skill_files:
        return False, 0, [f"No SKILL.md files found under {root}"]

    discovered_dirs: set[str] = set()
    for skill_md in skill_files:
        rel_dir = skill_md.parent.relative_to(root).as_posix()
        discovered_dirs.add(rel_dir)

        size_bytes = skill_md.stat().st_size
        if size_bytes >= MAX_SKILL_BYTES:
            errors.append(
                f"{skill_md}: size {size_bytes} bytes exceeds limit ({MAX_SKILL_BYTES} bytes)"
            )

        content = skill_md.read_text(encoding="utf-8")
        fm, body, fm_err = _split_frontmatter(content)
        if fm_err or fm is None:
            errors.append(f"{skill_md}: {fm_err}")
        else:
            name = fm.get("name")
            desc = fm.get("description")
            if not isinstance(name, str) or not name.strip():
                errors.append(f"{skill_md}: frontmatter missing non-empty 'name'")
            if not isinstance(desc, str) or not desc.strip():
                errors.append(f"{skill_md}: frontmatter missing non-empty 'description'")

        # Verify relative links resolve to existing files on disk.
        in_fence = False
        for line_no, raw_line in enumerate(body.splitlines(), start=1):
            stripped = raw_line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue

            for target_raw in _LINK_RE.findall(raw_line):
                target = target_raw.strip().split()[0].strip("<>")
                if not target or target.startswith(
                    ("#", "http://", "https://", "mailto:", "file:")
                ):
                    continue
                path_part = target.split("#", 1)[0]
                if not path_part:
                    continue
                resolved = (skill_md.parent / path_part).resolve()
                if not resolved.exists():
                    errors.append(
                        f"{skill_md}:{line_no}: broken relative link {target!r}"
                    )

            # Check for forbidden forced-fill instructions outside inline code / anti-pattern notes.
            scrubbed = _INLINE_CODE_RE.sub("", raw_line)
            if _FORBIDDEN_FORCED_FILL_RE.search(scrubbed) and not _ANTI_PATTERN_CONTEXT_RE.search(
                scrubbed
            ):
                errors.append(
                    f"{skill_md}:{line_no}: forbidden forced-fill instruction detected"
                )

    plugin_json = root.parent / "plugin.json"
    if plugin_json.exists():
        try:
            plugin_data = json.loads(plugin_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"{plugin_json}: invalid JSON: {exc}")
        else:
            raw_entries = plugin_data.get("skills")
            if not isinstance(raw_entries, list):
                errors.append(f"{plugin_json}: 'skills' must be a list")
            else:
                listed_dirs: set[str] = set()
                for entry in raw_entries:
                    entry_path = (root.parent / str(entry)).resolve()
                    if not (entry_path / "SKILL.md").exists():
                        errors.append(
                            f"{plugin_json}: listed skill {entry!r} missing SKILL.md"
                        )
                    try:
                        listed_dirs.add(entry_path.relative_to(root).as_posix())
                    except ValueError:
                        errors.append(
                            f"{plugin_json}: listed skill {entry!r} is outside {root}"
                        )
                unlisted = sorted(discovered_dirs - listed_dirs)
                for extra in unlisted:
                    errors.append(
                        f"{plugin_json}: skill directory {extra!r} not registered in plugin.json"
                    )

    return len(errors) == 0, len(skill_files), errors


def _cmd_validate_envelope(args: argparse.Namespace) -> int:
    from openprospect.guards.envelope_validator import (
        EXIT_SCHEMA_ERROR,
        EXIT_USAGE,
        validate_envelope_dict,
    )

    source = args.path
    try:
        if source == "-":
            raw_text = sys.stdin.read()
        else:
            raw_text = Path(source).read_text(encoding="utf-8")
    except OSError as exc:
        print(json.dumps({"valid": False, "exit_code": EXIT_USAGE, "errors": [str(exc)]}))
        return EXIT_USAGE

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(
            json.dumps(
                {
                    "valid": False,
                    "exit_code": EXIT_SCHEMA_ERROR,
                    "errors": [f"Invalid JSON: {exc}"],
                }
            )
        )
        return EXIT_SCHEMA_ERROR

    exit_code, errors = validate_envelope_dict(payload)
    print(json.dumps({"valid": exit_code == 0, "exit_code": exit_code, "errors": errors}))
    return exit_code


def _cmd_probe_dialect(args: argparse.Namespace) -> int:
    if args.config:
        cfg = ProviderConfig.from_yaml(args.config)
        if args.provider:
            cfg = ProviderConfig(
                search_provider=args.provider,
                search_dialect=cfg.search_dialect,
                search_max_qps=cfg.search_max_qps,
                search_options=dict(cfg.search_options),
                fetch_provider=cfg.fetch_provider,
                page_bank=cfg.page_bank,
                chunk_flush_size=cfg.chunk_flush_size,
                host_pace_seconds=cfg.host_pace_seconds,
                fetch_options=dict(cfg.fetch_options),
                judge_provider=cfg.judge_provider,
                judge_model=cfg.judge_model,
                judge_batch_size=cfg.judge_batch_size,
                judge_options=dict(cfg.judge_options),
                verify_dns=cfg.verify_dns,
                verify_email=cfg.verify_email,
                verify_phone=cfg.verify_phone,
                probe_catch_all_first=cfg.probe_catch_all_first,
                verify_options=dict(cfg.verify_options),
                working_store=cfg.working_store,
                destination=cfg.destination,
                sink_options=dict(cfg.sink_options),
            )
    else:
        cfg = ProviderConfig(search_provider=args.provider)

    overrides: dict[str, Any] = {}
    if args.cassette:
        overrides["cassette_path"] = args.cassette

    port = build_search_port(cfg, **overrides)
    prober = DialectProber()
    override: SearchDialect | Literal["auto"] = cast(
        SearchDialect | Literal["auto"],
        args.dialect_override or "auto",
    )
    detected = prober.detect(port, override=override)
    print(json.dumps({"provider": port.provider_name, "dialect": detected}))
    return 0


def _cmd_compile_query(args: argparse.Namespace) -> int:
    intent = QueryIntent(
        kind=cast(QueryIntentKind, args.intent),
        company=args.company or "",
        domain=args.domain or "",
        person_name=args.person or "",
        first_name=args.first_name or "",
        last_name=args.last_name or "",
        title=args.title or "",
        city=args.city or "",
        region=args.region or "",
        phone=args.phone or "",
        topic=args.topic or "",
        target_site=args.target_site or "",
    )
    dialect = cast(SearchDialect, args.dialect)
    if args.ladder:
        queries = compile_ladder(intent, dialect)
        print(json.dumps({"intent": intent.kind, "dialect": dialect, "queries": queries}))
    else:
        query = compile_query(intent, dialect)
        print(json.dumps({"intent": intent.kind, "dialect": dialect, "query": query}))
    return 0


def _cmd_check_skills(args: argparse.Namespace) -> int:
    ok, count, errors = check_skills_directory(args.skills_dir)
    print(json.dumps({"ok": ok, "skills_checked": count, "errors": errors}, indent=2))
    return 0 if ok else 1


def _cmd_run_demo(args: argparse.Namespace) -> int:
    from openprospect.demo import run_demo

    output_dir = Path(args.output_dir) if args.output_dir else None
    summary = run_demo(output_dir=output_dir, verbose=not args.json)
    if args.json:
        print(json.dumps(summary, indent=2))
    return 0


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from openprospect.mcp_server import main as mcp_main

    return mcp_main()


def _cmd_install(args: argparse.Namespace) -> int:
    from openprospect.installer import (
        InstallScope,
        format_install_report,
        install_hosts,
    )

    try:
        report = install_hosts(
            host=args.host,
            scope=cast(InstallScope, args.scope),
            target_dir=args.target_dir,
            dry_run=bool(args.dry_run),
            source_root=args.source_dir,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_install_report(report))
    return 0


def _cmd_fingerprint_stack(args: argparse.Namespace) -> int:
    from openprospect.contracts import SourceTier, sha256_text
    from openprospect.guards.stack_fingerprinter import StackCategory, fingerprint_stack
    from openprospect.ports import RetainedPage

    html_text = args.html or ""
    if args.html_file:
        html_text = Path(args.html_file).read_text(encoding="utf-8")
    markdown = args.markdown or ""
    if args.markdown_file:
        markdown = Path(args.markdown_file).read_text(encoding="utf-8")

    page = RetainedPage(
        requested_url=args.url,
        final_url=args.url,
        status_code=200,
        transport_status="ok",
        sha256=sha256_text(html_text or markdown or args.url),
        markdown=markdown,
        html_excerpt=html_text,
        links=list(args.link or []),
        source_tier=cast(SourceTier, args.source_tier),
    )
    categories = [cast(StackCategory, c) for c in args.category] if args.category else None
    env = fingerprint_stack(page, subject_id=args.subject_id or None, categories=categories)
    print(json.dumps(env.to_dict(), indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the openprospect CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="openprospect",
        description=(
            "Open-source prospect research, list building, stack fingerprinting, "
            "and multi-IDE agent plugin CLI."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-envelope", help="Validate a JSON Envelope file or stdin (-)")
    p_val.add_argument("path", help="Path to envelope JSON file, or '-' for stdin")
    p_val.set_defaults(func=_cmd_validate_envelope)

    p_probe = sub.add_parser("probe-dialect", help="Detect Dialect A vs Dialect B for a provider")
    p_probe.add_argument("--provider", required=True, help="Search provider name")
    p_probe.add_argument("--config", help="Optional path to providers.yaml")
    p_probe.add_argument("--cassette", help="Optional JSON cassette file when provider=cassette")
    p_probe.add_argument(
        "--dialect-override",
        choices=("auto", "dialect_a", "dialect_b"),
        default="auto",
        help="Optional explicit dialect override",
    )
    p_probe.set_defaults(func=_cmd_probe_dialect)

    p_comp = sub.add_parser("compile-query", help="Compile a QueryIntent into Dialect A or B")
    p_comp.add_argument("--intent", required=True, choices=_VALID_INTENT_KINDS)
    p_comp.add_argument("--dialect", required=True, choices=("dialect_a", "dialect_b"))
    p_comp.add_argument("--company", default="")
    p_comp.add_argument("--domain", default="")
    p_comp.add_argument("--person", default="")
    p_comp.add_argument("--first-name", default="")
    p_comp.add_argument("--last-name", default="")
    p_comp.add_argument("--title", default="")
    p_comp.add_argument("--city", default="")
    p_comp.add_argument("--region", default="")
    p_comp.add_argument("--phone", default="")
    p_comp.add_argument("--topic", default="")
    p_comp.add_argument("--target-site", default="")
    p_comp.add_argument("--ladder", action="store_true", help="Emit full ordered query ladder")
    p_comp.set_defaults(func=_cmd_compile_query)

    p_skills = sub.add_parser("check-skills", help="Audit SKILL.md files and plugin.json sync")
    p_skills.add_argument("skills_dir", help="Path to skills directory")
    p_skills.set_defaults(func=_cmd_check_skills)

    p_demo = sub.add_parser("run-demo", help="Run the offline cassette demonstration")
    p_demo.add_argument("--output-dir", default=None, help="Optional directory for demo artifacts")
    p_demo.add_argument("--json", action="store_true", help="Print machine-readable summary JSON")
    p_demo.set_defaults(func=_cmd_run_demo)

    p_mcp = sub.add_parser("mcp", help="Launch the stdio JSON-RPC 2.0 MCP server")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_inst = sub.add_parser(
        "install",
        help="Install skills, rules, and MCP config into supported AI agent hosts",
    )
    p_inst.add_argument(
        "--host",
        required=True,
        help=(
            "Target agent host ('all', single host, or comma-separated list from "
            "antigravity, claude-code, codex, cursor, opencode, hermes)"
        ),
    )
    p_inst.add_argument(
        "--scope",
        choices=("user", "project"),
        default="user",
        help="Install into user home paths or project-local paths (default: user)",
    )
    p_inst.add_argument(
        "--target-dir",
        default=None,
        help="Override base directory (useful for isolated or custom installs)",
    )
    p_inst.add_argument(
        "--source-dir",
        default=None,
        help="Optional path to openprospect checkout containing skills/ and rules/",
    )
    p_inst.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan installation actions without modifying any files",
    )
    p_inst.add_argument("--json", action="store_true", help="Print JSON install report")
    p_inst.set_defaults(func=_cmd_install)

    p_fp = sub.add_parser(
        "fingerprint-stack",
        help="Deterministically detect operational portals, widgets, and software stack",
    )
    p_fp.add_argument("--url", required=True, help="Canonical page URL")
    p_fp.add_argument("--html", default="", help="Inline HTML content to inspect")
    p_fp.add_argument("--html-file", default=None, help="Path to saved HTML file")
    p_fp.add_argument("--markdown", default="", help="Inline Markdown content to inspect")
    p_fp.add_argument("--markdown-file", default=None, help="Path to saved Markdown file")
    p_fp.add_argument(
        "--link",
        action="append",
        default=[],
        help="Outbound URL observed on the page (repeatable)",
    )
    p_fp.add_argument(
        "--category",
        action="append",
        default=[],
        help="Restrict scan to software category (repeatable)",
    )
    p_fp.add_argument("--subject-id", default="", help="Optional subject ID for Envelope")
    p_fp.add_argument(
        "--source-tier",
        default="first_party_page",
        choices=(
            "authoritative_filing",
            "first_party_page",
            "third_party_directory",
            "search_snippet",
            "historical_archive",
        ),
    )
    p_fp.set_defaults(func=_cmd_fingerprint_stack)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning process exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
