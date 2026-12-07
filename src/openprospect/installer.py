"""Idempotent multi-IDE and multi-agent installer for openprospect."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Sequence, cast

HostName = Literal["antigravity", "claude-code", "codex", "cursor", "opencode", "hermes"]
InstallTarget = Literal[
    "all", "antigravity", "claude-code", "codex", "cursor", "opencode", "hermes"
]
InstallScope = Literal["user", "project"]
ActionStatus = Literal["created", "updated", "unchanged", "planned"]
ActionKind = Literal[
    "copy_skill",
    "write_rule",
    "write_manifest",
    "merge_mcp_config",
    "copy_plugin",
]

SUPPORTED_HOSTS: tuple[HostName, ...] = (
    "antigravity",
    "claude-code",
    "codex",
    "cursor",
    "opencode",
    "hermes",
)

_PACKAGE_ROOT = Path(__file__).resolve().parent
_CHECKOUT_ROOT = Path(__file__).resolve().parents[2]

_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)
_SKIP_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo", ".egg-info")

_AGENTS_BLOCK_START = "<!-- OPENPROSPECT_START -->"
_AGENTS_BLOCK_END = "<!-- OPENPROSPECT_END -->"
_AGENTS_BLOCK_RE = re.compile(
    rf"{re.escape(_AGENTS_BLOCK_START)}.*?{re.escape(_AGENTS_BLOCK_END)}",
    re.DOTALL,
)


@dataclass(frozen=True)
class InstallAction:
    """Single filesystem action performed or planned by the installer."""

    host: HostName
    kind: ActionKind
    destination: str
    status: ActionStatus


@dataclass(frozen=True)
class HostInstallResult:
    """Summary of all files installed or planned for one agent host."""

    host: HostName
    scope: InstallScope
    skills_dir: str
    rule_path: str
    mcp_config_path: str
    actions: list[InstallAction] = field(default_factory=list)


@dataclass(frozen=True)
class InstallReport:
    """Complete result of running openprospect install."""

    source_root: str
    scope: InstallScope
    target_root: str
    dry_run: bool
    hosts: list[HostInstallResult]
    mcp_snippets: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        """Serialize report into a JSON-compatible dictionary."""
        return {
            "source_root": self.source_root,
            "scope": self.scope,
            "target_root": self.target_root,
            "dry_run": self.dry_run,
            "hosts": [
                {
                    "host": h.host,
                    "scope": h.scope,
                    "skills_dir": h.skills_dir,
                    "rule_path": h.rule_path,
                    "mcp_config_path": h.mcp_config_path,
                    "actions": [asdict(a) for a in h.actions],
                }
                for h in self.hosts
            ],
            "mcp_snippets": self.mcp_snippets,
        }


def bundled_assets_root() -> Path:
    """Return the wheel-bundled asset root inside the installed openprospect package."""
    return _PACKAGE_ROOT / "_assets"


def _is_valid_source_root(path: Path) -> bool:
    return (path / "skills").is_dir() and (path / "rules" / "openprospect.md").is_file()


def parse_host_targets(host: str | Sequence[str]) -> tuple[HostName, ...]:
    """Parse 'all', a single host name, a comma-separated list, or a sequence of hosts."""
    raw_tokens: list[str] = []
    if isinstance(host, str):
        raw_tokens.extend(part.strip() for part in host.split(","))
    else:
        for item in host:
            raw_tokens.extend(part.strip() for part in str(item).split(","))

    tokens = [tok for tok in raw_tokens if tok]
    if not tokens:
        raise ValueError(f"Unsupported empty host list; expected 'all' or one of {SUPPORTED_HOSTS}")

    selected: list[HostName] = []
    for tok in tokens:
        if tok == "all":
            return SUPPORTED_HOSTS
        if tok not in SUPPORTED_HOSTS:
            raise ValueError(
                f"Unsupported host {tok!r}; expected 'all' or one of {SUPPORTED_HOSTS}"
            )
        typed_host = cast(HostName, tok)
        if typed_host not in selected:
            selected.append(typed_host)
    return tuple(selected)


def resolve_source_root(source_root: str | Path | None = None) -> Path:
    """Locate openprospect skills/ and rules/, falling back to wheel-bundled assets."""
    if source_root is not None:
        explicit = Path(source_root).expanduser().resolve()
        if _is_valid_source_root(explicit):
            return explicit
        raise FileNotFoundError(
            f"Explicit source_root does not contain skills/ and rules/openprospect.md: "
            f"{explicit}"
        )

    candidates = [
        _CHECKOUT_ROOT,
        Path.cwd().resolve(),
        bundled_assets_root(),
    ]
    for cand in candidates:
        if _is_valid_source_root(cand):
            return cand

    searched = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(
        f"Could not locate openprospect skills/ and rules/ directory (checked: {searched}). "
        "Reinstall openprospect, run from a checkout, or pass --source-dir."
    )


def _should_skip(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in _SKIP_DIR_NAMES or part.endswith(".egg-info"):
            return True
    if rel_path.name == ".DS_Store" or rel_path.name.endswith(_SKIP_SUFFIXES):
        return True
    return False


def _atomic_write_bytes(path: Path, data: bytes, *, dry_run: bool) -> ActionStatus:
    existed = path.exists()
    if existed and path.is_file() and path.read_bytes() == data:
        return "unchanged"
    if dry_run:
        return "planned"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp_path.write_bytes(data)
    tmp_path.replace(path)
    return "updated" if existed else "created"


def _copy_file(src: Path, dst: Path, *, dry_run: bool) -> ActionStatus:
    return _atomic_write_bytes(dst, src.read_bytes(), dry_run=dry_run)


def _sync_tree(
    src_dir: Path,
    dst_dir: Path,
    *,
    dry_run: bool,
) -> ActionStatus:
    """Copy a directory tree idempotently and return aggregate status."""
    statuses: list[ActionStatus] = []
    for src_file in sorted(src_dir.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(src_dir)
        if _should_skip(rel):
            continue
        statuses.append(_copy_file(src_file, dst_dir / rel, dry_run=dry_run))

    if not statuses:
        return "unchanged"
    if any(s == "planned" for s in statuses):
        return "planned"
    if all(s == "unchanged" for s in statuses):
        return "unchanged"
    if all(s == "created" for s in statuses):
        return "created"
    return "updated"


def _discover_skill_dirs(source_root: Path) -> list[Path]:
    skills_root = source_root / "skills"
    return sorted(p.parent for p in skills_root.rglob("SKILL.md") if p.is_file())


def build_mcp_server_entry(
    source_root: Path,
    *,
    python_executable: str = "python3",
) -> dict[str, Any]:
    """Build a runnable stdio MCP server config entry for checkout or installed wheel."""
    entry: dict[str, Any] = {
        "command": python_executable,
        "args": ["-m", "openprospect.mcp_server"],
    }
    checkout_src = source_root / "src"
    if (checkout_src / "openprospect").is_dir():
        entry["env"] = {
            "PYTHONPATH": str(checkout_src.resolve()),
        }
    return entry


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_codex_mcp_toml(entry: dict[str, Any]) -> str:
    """Render a Codex config.toml block for the openprospect MCP server."""
    cmd = _toml_escape(str(entry["command"]))
    args_rendered = ", ".join(f'"{_toml_escape(str(a))}"' for a in entry["args"])
    lines = [
        "[mcp_servers.openprospect]",
        f'command = "{cmd}"',
        f"args = [{args_rendered}]",
    ]
    env_map = entry.get("env") or {}
    if env_map:
        lines.extend(["", "[mcp_servers.openprospect.env]"])
        for key, val in sorted(env_map.items()):
            lines.append(f'{key} = "{_toml_escape(str(val))}"')
    return "\n".join(lines) + "\n"


def build_mcp_snippets(
    source_root: Path,
    *,
    python_executable: str = "python3",
) -> dict[str, Any]:
    """Return ready-to-paste MCP configuration snippets for major agent hosts."""
    entry = build_mcp_server_entry(source_root, python_executable=python_executable)
    json_payload = {"mcpServers": {"openprospect": entry}}
    src_path = (entry.get("env") or {}).get("PYTHONPATH")
    if src_path:
        claude_cli = (
            f"claude mcp add openprospect -e PYTHONPATH={src_path} -- "
            f"{python_executable} -m openprospect.mcp_server"
        )
    else:
        claude_cli = (
            f"claude mcp add openprospect -- {python_executable} -m openprospect.mcp_server"
        )
    return {
        "claude_desktop": json_payload,
        "claude_code_mcp_json": json_payload,
        "claude_code_cli": claude_cli,
        "cursor_mcp_json": json_payload,
        "codex_config_toml": build_codex_mcp_toml(entry),
    }


def _merge_mcp_json(
    dst: Path,
    server_name: str,
    entry: dict[str, Any],
    *,
    dry_run: bool,
) -> ActionStatus:
    """Idempotently merge one server entry into an mcpServers JSON file."""
    existing: dict[str, Any] = {}
    if dst.exists() and dst.is_file():
        try:
            loaded = json.loads(dst.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except json.JSONDecodeError:
            existing = {}

    servers = existing.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        existing["mcpServers"] = servers
    servers[server_name] = entry

    rendered = (json.dumps(existing, indent=2) + "\n").encode("utf-8")
    return _atomic_write_bytes(dst, rendered, dry_run=dry_run)


def _install_skills(
    host: HostName,
    skill_dirs: Sequence[Path],
    dest_skills_dir: Path,
    *,
    dry_run: bool,
) -> list[InstallAction]:
    actions: list[InstallAction] = []
    for skill_dir in skill_dirs:
        dst = dest_skills_dir / skill_dir.name
        status = _sync_tree(skill_dir, dst, dry_run=dry_run)
        actions.append(
            InstallAction(
                host=host,
                kind="copy_skill",
                destination=str(dst),
                status=status,
            )
        )
    return actions


def _upsert_agents_md(source_agents_md: Path, dst: Path, *, dry_run: bool) -> ActionStatus:
    """Write or idempotently update the openprospect block inside AGENTS.md."""
    block_body = source_agents_md.read_text(encoding="utf-8").strip()
    marked = f"{_AGENTS_BLOCK_START}\n{block_body}\n{_AGENTS_BLOCK_END}\n"

    if not dst.exists():
        return _atomic_write_bytes(dst, marked.encode("utf-8"), dry_run=dry_run)

    current = dst.read_text(encoding="utf-8")
    if _AGENTS_BLOCK_RE.search(current):
        updated = _AGENTS_BLOCK_RE.sub(marked.strip(), current, count=1)
        if not updated.endswith("\n"):
            updated += "\n"
        return _atomic_write_bytes(dst, updated.encode("utf-8"), dry_run=dry_run)

    separator = "\n\n" if current.strip() else ""
    combined = current.rstrip() + separator + marked
    return _atomic_write_bytes(dst, combined.encode("utf-8"), dry_run=dry_run)


def _install_antigravity(
    source_root: Path,
    base_dir: Path,
    scope: InstallScope,
    skill_dirs: Sequence[Path],
    mcp_entry: dict[str, Any],
    *,
    dry_run: bool,
) -> HostInstallResult:
    actions: list[InstallAction] = []
    if scope == "user":
        plugin_dir = base_dir / ".gemini" / "config" / "plugins" / "openprospect"
        root_files = (
            "plugin.json",
            "mcp_config.json",
            "pyproject.toml",
            "README.md",
            "LICENSE",
            "AGENTS.md",
        )
        for fname in root_files:
            src_f = source_root / fname
            if src_f.is_file():
                st = _copy_file(src_f, plugin_dir / fname, dry_run=dry_run)
                actions.append(
                    InstallAction(
                        host="antigravity",
                        kind="write_manifest" if fname.endswith(".json") else "copy_plugin",
                        destination=str(plugin_dir / fname),
                        status=st,
                    )
                )

        rule_src = source_root / "rules" / "openprospect.md"
        rule_dst = plugin_dir / "rules" / "openprospect.md"
        actions.append(
            InstallAction(
                host="antigravity",
                kind="write_rule",
                destination=str(rule_dst),
                status=_copy_file(rule_src, rule_dst, dry_run=dry_run),
            )
        )

        actions.extend(
            _install_skills("antigravity", skill_dirs, plugin_dir / "skills", dry_run=dry_run)
        )

        pkg_src = source_root / "src" / "openprospect"
        if not pkg_src.is_dir():
            pkg_src = _PACKAGE_ROOT
        if pkg_src.is_dir():
            dst_pkg = plugin_dir / "src" / "openprospect"
            actions.append(
                InstallAction(
                    host="antigravity",
                    kind="copy_plugin",
                    destination=str(dst_pkg),
                    status=_sync_tree(pkg_src, dst_pkg, dry_run=dry_run),
                )
            )

        for subdir in ("examples", ".claude-plugin", ".cursor"):
            src_sub = source_root / subdir
            if src_sub.is_dir():
                dst_sub = plugin_dir / subdir
                st = _sync_tree(src_sub, dst_sub, dry_run=dry_run)
                actions.append(
                    InstallAction(
                        host="antigravity",
                        kind="copy_plugin",
                        destination=str(dst_sub),
                        status=st,
                    )
                )

        return HostInstallResult(
            host="antigravity",
            scope=scope,
            skills_dir=str(plugin_dir / "skills"),
            rule_path=str(rule_dst),
            mcp_config_path=str(plugin_dir / "mcp_config.json"),
            actions=actions,
        )

    # Project scope installs into .agents/
    skills_dst = base_dir / ".agents" / "skills"
    rule_dst = base_dir / ".agents" / "rules" / "openprospect.md"
    mcp_dst = base_dir / ".agents" / "mcp_config.json"

    actions.extend(_install_skills("antigravity", skill_dirs, skills_dst, dry_run=dry_run))
    actions.append(
        InstallAction(
            host="antigravity",
            kind="write_rule",
            destination=str(rule_dst),
            status=_copy_file(
                source_root / "rules" / "openprospect.md",
                rule_dst,
                dry_run=dry_run,
            ),
        )
    )
    actions.append(
        InstallAction(
            host="antigravity",
            kind="merge_mcp_config",
            destination=str(mcp_dst),
            status=_merge_mcp_json(mcp_dst, "openprospect", mcp_entry, dry_run=dry_run),
        )
    )
    return HostInstallResult(
        host="antigravity",
        scope=scope,
        skills_dir=str(skills_dst),
        rule_path=str(rule_dst),
        mcp_config_path=str(mcp_dst),
        actions=actions,
    )


def _install_claude_code(
    source_root: Path,
    base_dir: Path,
    scope: InstallScope,
    skill_dirs: Sequence[Path],
    mcp_entry: dict[str, Any],
    *,
    dry_run: bool,
) -> HostInstallResult:
    skills_dst = base_dir / ".claude" / "skills"
    rule_dst = base_dir / ".claude" / "rules" / "openprospect.md"
    mcp_dst = (
        base_dir / ".claude" / "openprospect.mcp.json"
        if scope == "user"
        else base_dir / ".mcp.json"
    )

    actions = _install_skills("claude-code", skill_dirs, skills_dst, dry_run=dry_run)
    actions.append(
        InstallAction(
            host="claude-code",
            kind="write_rule",
            destination=str(rule_dst),
            status=_copy_file(
                source_root / "rules" / "openprospect.md",
                rule_dst,
                dry_run=dry_run,
            ),
        )
    )
    actions.append(
        InstallAction(
            host="claude-code",
            kind="merge_mcp_config",
            destination=str(mcp_dst),
            status=_merge_mcp_json(mcp_dst, "openprospect", mcp_entry, dry_run=dry_run),
        )
    )
    return HostInstallResult(
        host="claude-code",
        scope=scope,
        skills_dir=str(skills_dst),
        rule_path=str(rule_dst),
        mcp_config_path=str(mcp_dst),
        actions=actions,
    )


def _install_codex(
    source_root: Path,
    base_dir: Path,
    scope: InstallScope,
    skill_dirs: Sequence[Path],
    mcp_entry: dict[str, Any],
    *,
    dry_run: bool,
) -> HostInstallResult:
    if scope == "user":
        skills_dst = base_dir / ".codex" / "skills"
        rule_dst = base_dir / ".codex" / "rules" / "openprospect.md"
        mcp_dst = base_dir / ".codex" / "openprospect.mcp.toml"
        rule_status = _copy_file(
            source_root / "rules" / "openprospect.md",
            rule_dst,
            dry_run=dry_run,
        )
    else:
        skills_dst = base_dir / ".agents" / "skills"
        rule_dst = base_dir / "AGENTS.md"
        mcp_dst = base_dir / ".codex" / "openprospect.mcp.toml"
        agents_src = source_root / "AGENTS.md"
        if not agents_src.is_file():
            agents_src = source_root / "rules" / "openprospect.md"
        rule_status = _upsert_agents_md(agents_src, rule_dst, dry_run=dry_run)

    actions = _install_skills("codex", skill_dirs, skills_dst, dry_run=dry_run)
    actions.append(
        InstallAction(
            host="codex",
            kind="write_rule",
            destination=str(rule_dst),
            status=rule_status,
        )
    )
    toml_bytes = build_codex_mcp_toml(mcp_entry).encode("utf-8")
    actions.append(
        InstallAction(
            host="codex",
            kind="merge_mcp_config",
            destination=str(mcp_dst),
            status=_atomic_write_bytes(mcp_dst, toml_bytes, dry_run=dry_run),
        )
    )
    return HostInstallResult(
        host="codex",
        scope=scope,
        skills_dir=str(skills_dst),
        rule_path=str(rule_dst),
        mcp_config_path=str(mcp_dst),
        actions=actions,
    )


def _install_cursor(
    source_root: Path,
    base_dir: Path,
    scope: InstallScope,
    skill_dirs: Sequence[Path],
    mcp_entry: dict[str, Any],
    *,
    dry_run: bool,
) -> HostInstallResult:
    skills_dst = base_dir / ".cursor" / "skills"
    rule_dst = base_dir / ".cursor" / "rules" / "openprospect.mdc"
    mcp_dst = base_dir / ".cursor" / "mcp.json"

    mdc_src = source_root / ".cursor" / "rules" / "openprospect.mdc"
    if mdc_src.is_file():
        rule_status = _copy_file(mdc_src, rule_dst, dry_run=dry_run)
    else:
        rule_body = (source_root / "rules" / "openprospect.md").read_text(encoding="utf-8")
        mdc_text = (
            "---\n"
            "description: Prospect research, identity binding, stack fingerprinting, and rules.\n"
            "alwaysApply: false\n"
            "---\n\n"
            f"{rule_body}"
        )
        rule_status = _atomic_write_bytes(rule_dst, mdc_text.encode("utf-8"), dry_run=dry_run)

    actions = _install_skills("cursor", skill_dirs, skills_dst, dry_run=dry_run)
    actions.append(
        InstallAction(
            host="cursor",
            kind="write_rule",
            destination=str(rule_dst),
            status=rule_status,
        )
    )
    actions.append(
        InstallAction(
            host="cursor",
            kind="merge_mcp_config",
            destination=str(mcp_dst),
            status=_merge_mcp_json(mcp_dst, "openprospect", mcp_entry, dry_run=dry_run),
        )
    )
    return HostInstallResult(
        host="cursor",
        scope=scope,
        skills_dir=str(skills_dst),
        rule_path=str(rule_dst),
        mcp_config_path=str(mcp_dst),
        actions=actions,
    )


def _install_opencode(
    source_root: Path,
    base_dir: Path,
    scope: InstallScope,
    skill_dirs: Sequence[Path],
    mcp_entry: dict[str, Any],
    *,
    dry_run: bool,
) -> HostInstallResult:
    root = base_dir / ".config" / "opencode" if scope == "user" else base_dir / ".opencode"
    skills_dst = root / "skills"
    rule_dst = root / "rules" / "openprospect.md"
    mcp_dst = root / ("openprospect.mcp.json" if scope == "user" else "mcp.json")

    actions = _install_skills("opencode", skill_dirs, skills_dst, dry_run=dry_run)
    actions.append(
        InstallAction(
            host="opencode",
            kind="write_rule",
            destination=str(rule_dst),
            status=_copy_file(
                source_root / "rules" / "openprospect.md",
                rule_dst,
                dry_run=dry_run,
            ),
        )
    )
    actions.append(
        InstallAction(
            host="opencode",
            kind="merge_mcp_config",
            destination=str(mcp_dst),
            status=_merge_mcp_json(mcp_dst, "openprospect", mcp_entry, dry_run=dry_run),
        )
    )
    return HostInstallResult(
        host="opencode",
        scope=scope,
        skills_dir=str(skills_dst),
        rule_path=str(rule_dst),
        mcp_config_path=str(mcp_dst),
        actions=actions,
    )


def _install_hermes(
    source_root: Path,
    base_dir: Path,
    scope: InstallScope,
    skill_dirs: Sequence[Path],
    mcp_entry: dict[str, Any],
    *,
    dry_run: bool,
) -> HostInstallResult:
    root = base_dir / ".hermes"
    skills_dst = root / "skills"
    rule_dst = root / "rules" / "openprospect.md"
    mcp_dst = root / ("openprospect.mcp.json" if scope == "user" else "mcp.json")

    actions = _install_skills("hermes", skill_dirs, skills_dst, dry_run=dry_run)
    actions.append(
        InstallAction(
            host="hermes",
            kind="write_rule",
            destination=str(rule_dst),
            status=_copy_file(
                source_root / "rules" / "openprospect.md",
                rule_dst,
                dry_run=dry_run,
            ),
        )
    )
    actions.append(
        InstallAction(
            host="hermes",
            kind="merge_mcp_config",
            destination=str(mcp_dst),
            status=_merge_mcp_json(mcp_dst, "openprospect", mcp_entry, dry_run=dry_run),
        )
    )
    return HostInstallResult(
        host="hermes",
        scope=scope,
        skills_dir=str(skills_dst),
        rule_path=str(rule_dst),
        mcp_config_path=str(mcp_dst),
        actions=actions,
    )


def install_hosts(
    host: str | Sequence[str] = "all",
    *,
    scope: InstallScope = "user",
    target_dir: str | Path | None = None,
    dry_run: bool = False,
    source_root: str | Path | None = None,
    python_executable: str = "python3",
) -> InstallReport:
    """Install openprospect skills, rules, and MCP config into one or more hosts."""
    selected_hosts = parse_host_targets(host)
    if scope not in ("user", "project"):
        raise ValueError(f"Unsupported scope {scope!r}; expected 'user' or 'project'")

    src_root = resolve_source_root(source_root)
    skill_dirs = _discover_skill_dirs(src_root)
    if not skill_dirs:
        raise FileNotFoundError(f"No SKILL.md files found under {src_root / 'skills'}")

    if target_dir is not None:
        base_dir = Path(target_dir).expanduser().resolve()
    elif scope == "user":
        base_dir = Path.home().resolve()
    else:
        base_dir = Path.cwd().resolve()

    mcp_entry = build_mcp_server_entry(src_root, python_executable=python_executable)

    dispatch = {
        "antigravity": _install_antigravity,
        "claude-code": _install_claude_code,
        "codex": _install_codex,
        "cursor": _install_cursor,
        "opencode": _install_opencode,
        "hermes": _install_hermes,
    }

    results: list[HostInstallResult] = []
    for host_name in selected_hosts:
        results.append(
            dispatch[host_name](
                src_root,
                base_dir,
                scope,
                skill_dirs,
                mcp_entry,
                dry_run=dry_run,
            )
        )

    return InstallReport(
        source_root=str(src_root),
        scope=scope,
        target_root=str(base_dir),
        dry_run=dry_run,
        hosts=results,
        mcp_snippets=build_mcp_snippets(src_root, python_executable=python_executable),
    )


def format_install_report(report: InstallReport) -> str:
    """Format a human-readable summary plus copy-paste MCP snippets."""
    mode = "DRY RUN (no files written)" if report.dry_run else "INSTALLED"
    lines = [
        f"openprospect installer [{mode}]",
        f"Source root: {report.source_root}",
        f"Target root: {report.target_root} (scope={report.scope})",
        "",
    ]
    for h in report.hosts:
        counts: dict[str, int] = {}
        for act in h.actions:
            counts[act.status] = counts.get(act.status, 0) + 1
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        lines.extend(
            [
                f"[{h.host}] ({summary})",
                f"  skills: {h.skills_dir}",
                f"  rules:  {h.rule_path}",
                f"  mcp:    {h.mcp_config_path}",
            ]
        )

    claude_json = json.dumps(report.mcp_snippets["claude_desktop"], indent=2)
    lines.extend(
        [
            "",
            "--- Copy-paste MCP config (Claude Desktop, Claude Code, Cursor) ---",
            claude_json,
            "",
            "--- Claude Code CLI ---",
            str(report.mcp_snippets["claude_code_cli"]),
            "",
            "--- Codex (~/.codex/config.toml) ---",
            str(report.mcp_snippets["codex_config_toml"]).rstrip(),
        ]
    )
    return "\n".join(lines)


__all__ = [
    "ActionKind",
    "ActionStatus",
    "HostInstallResult",
    "HostName",
    "InstallAction",
    "InstallReport",
    "InstallScope",
    "InstallTarget",
    "SUPPORTED_HOSTS",
    "build_codex_mcp_toml",
    "build_mcp_server_entry",
    "build_mcp_snippets",
    "bundled_assets_root",
    "format_install_report",
    "install_hosts",
    "parse_host_targets",
    "resolve_source_root",
]
