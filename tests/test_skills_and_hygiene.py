"""Hygiene, structure, and progressive-disclosure tests for skills, rules, and README."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_JSON = REPO_ROOT / "plugin.json"
CLAUDE_PLUGIN_JSON = REPO_ROOT / ".claude-plugin" / "plugin.json"
CURSOR_RULE_MDC = REPO_ROOT / ".cursor" / "rules" / "openprospect.mdc"
AGENTS_MD = REPO_ROOT / "AGENTS.md"
SKILLS_DIR = REPO_ROOT / "skills"
RULES_DIR = REPO_ROOT / "rules"
README_MD = REPO_ROOT / "README.md"

MAX_SKILL_BYTES = 15360

_LOCAL_HOME_PATH_RE = re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|C:\\Users\\[A-Za-z0-9._-]+\\)")
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk" + r"-or-v1-[A-Za-z0-9]{16,}"),
    re.compile(r"sk" + r"-(?:proj|ant)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:AK" + r"IA|AS" + r"IA)[0-9A-Z]{16}\b"),
    re.compile(r"\bghp" + r"_[A-Za-z0-9]{20,}\b"),
    re.compile("-----BEGIN " + r"(?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile("postgres" + r"ql://[^\s\"']+:[^\s\"']+@"),
)

_FORCED_FILL_PHRASES: tuple[str, ...] = (
    "no refusals",
    "always strive to fill",
    "fill all 6 slots",
    "always fill all 6",
)

_AI_SLOP_PATTERNS: tuple[str, ...] = (
    r"\bdelve\b",
    r"\bvibrant\b",
    r"\btestament\b",
    r"\bpivotal\b",
    r"\bshowcase[sd]?\b",
    r"\bunderscore[sd]?\b",
    r"\blandscape\b",
    r"\bseamless(?:ly)?\b",
    r"\bfoster(?:ing|ed|s)?\b",
    r"\butilize[sd]?\b",
    r"\bleverage[sd]?\b",
    r"\bparadigm\b",
    r"\bflywheel\b",
    r"\bnorth star\b",
    r"\bsubstrate\b",
    r"\bnexus\b",
    r"\bcutting-edge\b",
    r"\bnext-generation\b",
    r"\brevolutionary\b",
    r"\brobust\b",
    r"\bcomprehensive\b",
    r"\bharness\b",
)

_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def _strip_fenced_blocks(text: str) -> str:
    lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            lines.append(line)
    return "\n".join(lines)


def _iter_doc_files() -> list[Path]:
    files: list[Path] = []
    if SKILLS_DIR.exists():
        files.extend(sorted(p for p in SKILLS_DIR.rglob("*.md") if p.is_file()))
    if RULES_DIR.exists():
        files.extend(sorted(p for p in RULES_DIR.rglob("*.md") if p.is_file()))
    if README_MD.exists():
        files.append(README_MD)
    if AGENTS_MD.exists():
        files.append(AGENTS_MD)
    if CURSOR_RULE_MDC.exists():
        files.append(CURSOR_RULE_MDC)
    return files


def _parse_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    raw = path.read_text(encoding="utf-8")
    assert raw.startswith("---\n"), f"{path} must start with YAML frontmatter delimiter"
    end_idx = raw.find("\n---\n", 4)
    assert end_idx != -1, f"{path} is missing closing YAML frontmatter delimiter"
    frontmatter_raw = raw[4:end_idx]
    body = raw[end_idx + 5 :]
    parsed = yaml.safe_load(frontmatter_raw)
    assert isinstance(parsed, dict), f"{path} frontmatter must parse as a YAML mapping"
    return parsed, body


def test_plugin_manifest_skills_and_rules_exist() -> None:
    manifest = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    skill_paths = manifest.get("skills", [])
    assert len(skill_paths) == 8, f"Expected 8 skills in plugin.json, got {len(skill_paths)}"

    for rel_dir in skill_paths:
        skill_dir = REPO_ROOT / rel_dir
        skill_md = skill_dir / "SKILL.md"
        assert skill_dir.is_dir(), f"Missing skill directory: {rel_dir}"
        assert skill_md.is_file(), f"Missing SKILL.md in: {rel_dir}"

    for rel_rule in manifest.get("rules", []):
        assert (REPO_ROOT / rel_rule).is_file(), f"Missing rule file: {rel_rule}"

    claude_manifest = json.loads(CLAUDE_PLUGIN_JSON.read_text(encoding="utf-8"))
    assert claude_manifest["name"] == "openprospect"
    assert (REPO_ROOT / claude_manifest["skills"]).is_dir()
    assert (REPO_ROOT / claude_manifest["mcpServers"]).is_file()
    for rel_rule in claude_manifest.get("rules", []):
        assert (REPO_ROOT / rel_rule).is_file(), f"Missing Claude rule file: {rel_rule}"

    cursor_frontmatter, _ = _parse_frontmatter(CURSOR_RULE_MDC)
    assert cursor_frontmatter.get("alwaysApply") is False
    assert isinstance(cursor_frontmatter.get("description"), str)


def test_skill_frontmatter_size_and_links() -> None:
    manifest = json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))
    for rel_dir in manifest["skills"]:
        skill_dir = REPO_ROOT / rel_dir
        skill_md = skill_dir / "SKILL.md"
        size = skill_md.stat().st_size
        assert size < MAX_SKILL_BYTES, (
            f"{skill_md.relative_to(REPO_ROOT)} is {size} bytes (limit {MAX_SKILL_BYTES})"
        )

        frontmatter, _ = _parse_frontmatter(skill_md)
        name = frontmatter.get("name")
        description = frontmatter.get("description")
        assert isinstance(name, str) and name.strip() == skill_dir.name, (
            f"{skill_md} frontmatter name {name!r} must match directory {skill_dir.name!r}"
        )
        assert isinstance(description, str) and len(description.strip()) >= 30, (
            f"{skill_md} frontmatter description must be non-empty and descriptive"
        )


def test_relative_markdown_links_resolve() -> None:
    broken: list[str] = []
    for doc_path in _iter_doc_files():
        prose = _strip_fenced_blocks(doc_path.read_text(encoding="utf-8"))
        for match in _LINK_RE.finditer(prose):
            raw_target = match.group(1).strip()
            if not raw_target or raw_target.startswith(
                ("http://", "https://", "mailto:", "data:", "#")
            ):
                continue
            clean_target = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not clean_target:
                continue
            resolved = (doc_path.parent / clean_target).resolve()
            if not resolved.exists():
                rel_doc = doc_path.relative_to(REPO_ROOT)
                broken.append(f"{rel_doc} -> {raw_target}")

    assert not broken, "Broken relative Markdown links:\n" + "\n".join(broken)


def test_zero_local_paths_or_secrets_in_docs() -> None:
    hits: list[str] = []

    for doc_path in _iter_doc_files():
        text = doc_path.read_text(encoding="utf-8")
        rel_doc = doc_path.relative_to(REPO_ROOT)
        if _LOCAL_HOME_PATH_RE.search(text):
            hits.append(f"{rel_doc}: contains local user home path")
        for pat in _SECRET_PATTERNS:
            if pat.search(text):
                hits.append(f"{rel_doc}: matched secret pattern {pat.pattern!r}")

    assert not hits, "Hygiene leakage found:\n" + "\n".join(hits)


def test_zero_forced_fill_instructions() -> None:
    hits: list[str] = []
    for doc_path in _iter_doc_files():
        text_lower = doc_path.read_text(encoding="utf-8").lower()
        rel_doc = doc_path.relative_to(REPO_ROOT)
        for phrase in _FORCED_FILL_PHRASES:
            if phrase in text_lower:
                hits.append(f"{rel_doc}: contains forced-fill phrase {phrase!r}")

    assert not hits, "Forced-fill directives found:\n" + "\n".join(hits)


def test_zero_dashes_and_ai_slop_in_prose() -> None:
    issues: list[str] = []
    slop_regexes = [re.compile(pat, re.IGNORECASE) for pat in _AI_SLOP_PATTERNS]

    for doc_path in _iter_doc_files():
        raw = doc_path.read_text(encoding="utf-8")
        rel_doc = doc_path.relative_to(REPO_ROOT)
        for line_no, line in enumerate(raw.splitlines(), start=1):
            if "\u2014" in line or "\u2013" in line:
                issues.append(f"{rel_doc}:{line_no}: contains em/en dash")

        prose = _strip_fenced_blocks(raw)
        for pat in slop_regexes:
            match = pat.search(prose)
            if match:
                issues.append(f"{rel_doc}: contains AI slop term {match.group(0)!r}")

    assert not issues, "Prose hygiene violations found:\n" + "\n".join(issues)


def test_bundled_wheel_assets_match_repo_root() -> None:
    assets_root = REPO_ROOT / "src" / "openprospect" / "_assets"
    assert assets_root.is_dir(), "Missing wheel asset directory src/openprospect/_assets"

    expected_files: dict[Path, bytes] = {}
    root_files = (
        "AGENTS.md",
        "mcp_config.json",
        "plugin.json",
        "rules/openprospect.md",
        ".claude-plugin/plugin.json",
        ".cursor/rules/openprospect.mdc",
    )
    for rel_str in root_files:
        rel = Path(rel_str)
        expected_files[rel] = (REPO_ROOT / rel).read_bytes()

    for path in sorted(SKILLS_DIR.rglob("*")):
        if path.is_file() and path.name != ".DS_Store":
            expected_files[path.relative_to(REPO_ROOT)] = path.read_bytes()

    actual_files = {
        p.relative_to(assets_root)
        for p in sorted(assets_root.rglob("*"))
        if p.is_file() and p.name != ".DS_Store" and "__pycache__" not in p.parts
    }

    missing = sorted(set(expected_files) - actual_files)
    extra = sorted(actual_files - set(expected_files))
    drifted = sorted(
        rel
        for rel, expected_bytes in expected_files.items()
        if rel in actual_files and (assets_root / rel).read_bytes() != expected_bytes
    )

    assert not missing and not extra and not drifted, (
        "Bundled wheel assets drifted from repo root (run: python3 scripts/sync_assets.py):\n"
        f"  missing={missing}\n"
        f"  extra={extra}\n"
        f"  drifted={drifted}"
    )
