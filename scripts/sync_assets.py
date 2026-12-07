#!/usr/bin/env python3
"""Synchronize root plugin assets into src/openprospect/_assets for PyPI wheels."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_ROOT = REPO_ROOT / "src" / "openprospect" / "_assets"

SYNCED_FILES: tuple[str, ...] = (
    "AGENTS.md",
    "mcp_config.json",
    "plugin.json",
    "rules/openprospect.md",
    ".claude-plugin/plugin.json",
    ".cursor/rules/openprospect.mdc",
)

SYNCED_DIRS: tuple[str, ...] = ("skills",)

_SKIP_NAMES: frozenset[str] = frozenset({".DS_Store", "__pycache__"})


def collect_expected_assets(repo_root: Path = REPO_ROOT) -> dict[Path, bytes]:
    """Return mapping of relative asset path -> file bytes from repo_root."""
    expected: dict[Path, bytes] = {}
    for rel_str in SYNCED_FILES:
        rel = Path(rel_str)
        src = repo_root / rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing required root asset: {src}")
        expected[rel] = src.read_bytes()

    for dir_str in SYNCED_DIRS:
        base = repo_root / dir_str
        if not base.is_dir():
            raise FileNotFoundError(f"Missing required root asset directory: {base}")
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(repo_root)
            if any(part in _SKIP_NAMES for part in rel.parts):
                continue
            expected[rel] = path.read_bytes()
    return expected


def check_assets(
    repo_root: Path = REPO_ROOT,
    assets_root: Path = ASSETS_ROOT,
) -> list[str]:
    """Return list of drift errors between repo_root assets and assets_root."""
    expected = collect_expected_assets(repo_root)
    errors: list[str] = []

    actual_paths: set[Path] = set()
    if assets_root.is_dir():
        for path in sorted(assets_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(assets_root)
            if any(part in _SKIP_NAMES for part in rel.parts):
                continue
            actual_paths.add(rel)

    for rel, expected_bytes in sorted(expected.items()):
        dst = assets_root / rel
        if not dst.is_file():
            errors.append(f"Missing bundled asset: {rel.as_posix()}")
        elif dst.read_bytes() != expected_bytes:
            errors.append(f"Out-of-sync bundled asset: {rel.as_posix()}")

    for extra in sorted(actual_paths - set(expected)):
        errors.append(f"Stale extra file in _assets: {extra.as_posix()}")

    return errors


def sync_assets(
    repo_root: Path = REPO_ROOT,
    assets_root: Path = ASSETS_ROOT,
) -> tuple[int, int]:
    """Copy canonical root assets into assets_root and prune stale files."""
    expected = collect_expected_assets(repo_root)
    written = 0
    removed = 0

    for rel, data in sorted(expected.items()):
        dst = assets_root / rel
        if dst.is_file() and dst.read_bytes() == data:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        written += 1

    if assets_root.is_dir():
        for path in sorted(assets_root.rglob("*"), reverse=True):
            if path.is_file():
                rel = path.relative_to(assets_root)
                if rel not in expected:
                    path.unlink()
                    removed += 1
            elif path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass

    return written, removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync root plugin assets into src/openprospect/_assets."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail with non-zero exit code if bundled assets differ from repo root.",
    )
    args = parser.parse_args(argv)

    if args.check:
        errors = check_assets()
        if errors:
            for err in errors:
                print(f"DRIFT: {err}", file=sys.stderr)
            print("Run: python3 scripts/sync_assets.py", file=sys.stderr)
            return 1
        print(f"OK: {len(collect_expected_assets())} bundled assets match repo root.")
        return 0

    written, removed = sync_assets()
    total = len(collect_expected_assets())
    print(f"Synced {total} assets into {ASSETS_ROOT} (written={written}, removed={removed}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
