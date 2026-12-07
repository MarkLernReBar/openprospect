"""Tests for the multi-IDE installer and zero-LLM operational stack fingerprinter."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from openprospect import installer
from openprospect.cli import main as cli_main
from openprospect.contracts import sha256_text
from openprospect.guards.envelope_validator import validate_envelope
from openprospect.guards.stack_fingerprinter import (
    StackSignature,
    fingerprint_stack,
)
from openprospect.installer import (
    SUPPORTED_HOSTS,
    bundled_assets_root,
    install_hosts,
    parse_host_targets,
    resolve_source_root,
)
from openprospect.ports import RetainedPage

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Multi-IDE installer tests
# ---------------------------------------------------------------------------


def test_installer_dry_run_creates_zero_files(tmp_path: Path) -> None:
    target = tmp_path / "dry-target"
    report = install_hosts(
        host="all",
        scope="user",
        target_dir=target,
        dry_run=True,
        source_root=REPO_ROOT,
    )
    assert report.dry_run is True
    assert len(report.hosts) == len(SUPPORTED_HOSTS)
    assert not target.exists()
    for host_res in report.hosts:
        assert host_res.actions
        assert all(act.status == "planned" for act in host_res.actions)


def test_installer_all_hosts_user_scope_and_idempotency(tmp_path: Path) -> None:
    target = tmp_path / "user-install"
    first = install_hosts(
        host="all",
        scope="user",
        target_dir=target,
        source_root=REPO_ROOT,
    )
    assert len(first.hosts) == len(SUPPORTED_HOSTS)

    # Verify every host installed all 8 skills, rule file, and MCP config.
    for host_res in first.hosts:
        skills_path = Path(host_res.skills_dir)
        installed_skills = sorted(p.parent.name for p in skills_path.rglob("SKILL.md"))
        assert len(installed_skills) == 8, f"{host_res.host} missing skills: {installed_skills}"
        assert Path(host_res.rule_path).is_file(), f"{host_res.host} missing rule file"
        assert Path(host_res.mcp_config_path).is_file(), f"{host_res.host} missing mcp config"

    # Verify Antigravity plugin bundle carries plugin.json and mcp_config.json.
    agy_plugin = target / ".gemini" / "config" / "plugins" / "openprospect"
    assert (agy_plugin / "plugin.json").is_file()
    assert (agy_plugin / "src" / "openprospect" / "mcp_server.py").is_file()

    # Verify Cursor rule has frontmatter with alwaysApply: false.
    cursor_mdc = (target / ".cursor" / "rules" / "openprospect.mdc").read_text(encoding="utf-8")
    assert "alwaysApply: false" in cursor_mdc

    # Verify Codex TOML snippet contains expected server command.
    codex_toml = (target / ".codex" / "openprospect.mcp.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.openprospect]" in codex_toml
    assert "openprospect.mcp_server" in codex_toml

    # Running a second time must be 100% idempotent (every action unchanged).
    second = install_hosts(
        host="all",
        scope="user",
        target_dir=target,
        source_root=REPO_ROOT,
    )
    for host_res in second.hosts:
        assert all(act.status == "unchanged" for act in host_res.actions), (
            f"{host_res.host} had non-unchanged actions on repeat run: {host_res.actions}"
        )


def test_installer_project_scope_preserves_existing_mcp_and_agents_md(tmp_path: Path) -> None:
    proj = tmp_path / "sample-project"
    proj.mkdir()

    # Seed existing .mcp.json and AGENTS.md with unrelated user entries.
    (proj / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"other_tool": {"command": "node", "args": ["index.js"]}}}),
        encoding="utf-8",
    )
    (proj / "AGENTS.md").write_text("# Custom Repo Guide\n\nKeep this intact.\n", encoding="utf-8")

    install_hosts(host="claude-code", scope="project", target_dir=proj, source_root=REPO_ROOT)
    install_hosts(host="codex", scope="project", target_dir=proj, source_root=REPO_ROOT)

    merged_mcp = json.loads((proj / ".mcp.json").read_text(encoding="utf-8"))
    assert "other_tool" in merged_mcp["mcpServers"]
    assert "openprospect" in merged_mcp["mcpServers"]

    agents_text = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert "# Custom Repo Guide" in agents_text
    assert "Keep this intact." in agents_text
    assert "<!-- OPENPROSPECT_START -->" in agents_text

    # Re-running codex project install must not duplicate the AGENTS.md block.
    again = install_hosts(host="codex", scope="project", target_dir=proj, source_root=REPO_ROOT)
    agents_text_2 = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert agents_text_2.count("<!-- OPENPROSPECT_START -->") == 1
    assert all(act.status == "unchanged" for act in again.hosts[0].actions)


def test_cli_install_and_fingerprint_stack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    install_dir = tmp_path / "cli-install"
    rc = cli_main(
        [
            "install",
            "--host",
            "cursor",
            "--scope",
            "project",
            "--target-dir",
            str(install_dir),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hosts"][0]["host"] == "cursor"
    assert (install_dir / ".cursor" / "rules" / "openprospect.mdc").is_file()
    assert (install_dir / ".cursor" / "mcp.json").is_file()

    rc_fp = cli_main(
        [
            "fingerprint-stack",
            "--url",
            "https://harborpm.example/residents",
            "--html",
            '<iframe src="https://harborpm.appfolio.com/connect"></iframe>',
            "--link",
            "https://checkout.stripe.com/pay/cs_test",
        ]
    )
    assert rc_fp == 0
    fp_out = json.loads(capsys.readouterr().out)
    assert fp_out["status"] == "resolved"
    assert set(fp_out["value"]["slugs"]) == {"appfolio", "stripe"}


def test_installer_wheel_bundled_assets_outside_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Simulate a wheel install executed outside any git checkout where REPO_ROOT/skills is absent.
    outside_cwd = tmp_path / "outside-cwd"
    outside_cwd.mkdir()
    monkeypatch.chdir(outside_cwd)
    monkeypatch.setattr(installer, "_CHECKOUT_ROOT", tmp_path / "no-checkout")

    resolved = resolve_source_root()
    assert resolved == bundled_assets_root()

    # Single host install via CLI without --source-dir must succeed from bundled wheel assets.
    claude_target = tmp_path / "claude-wheel"
    rc_claude = cli_main(
        [
            "install",
            "--host",
            "claude-code",
            "--target-dir",
            str(claude_target),
            "--json",
        ]
    )
    assert rc_claude == 0
    claude_payload = json.loads(capsys.readouterr().out)
    assert claude_payload["source_root"] == str(bundled_assets_root())
    installed_skills = sorted(
        p.parent.name for p in (claude_target / ".claude" / "skills").rglob("SKILL.md")
    )
    assert len(installed_skills) == 8
    assert (claude_target / ".claude" / "rules" / "openprospect.md").is_file()
    claude_mcp = json.loads(
        (claude_target / ".claude" / "openprospect.mcp.json").read_text(encoding="utf-8")
    )
    assert claude_mcp["mcpServers"]["openprospect"] == {
        "command": "python3",
        "args": ["-m", "openprospect.mcp_server"],
    }

    # Comma-separated multi-host install and full --host all install both work from wheel assets.
    assert parse_host_targets("claude-code,codex,cursor") == ("claude-code", "codex", "cursor")
    all_target = tmp_path / "all-wheel"
    report_all = install_hosts(host="all", scope="user", target_dir=all_target)
    assert len(report_all.hosts) == len(SUPPORTED_HOSTS)
    for host_res in report_all.hosts:
        assert len(list(Path(host_res.skills_dir).rglob("SKILL.md"))) == 8
        assert Path(host_res.rule_path).is_file()
        assert Path(host_res.mcp_config_path).is_file()

    agy_plugin = all_target / ".gemini" / "config" / "plugins" / "openprospect"
    assert (agy_plugin / "plugin.json").is_file()
    assert (agy_plugin / "src" / "openprospect" / "mcp_server.py").is_file()

    # Invalid host name returns exit code 2 cleanly.
    assert cli_main(["install", "--host", "unknown-host", "--target-dir", str(all_target)]) == 2
    capsys.readouterr()

    # run-demo also works from outside the repo checkout.
    assert cli_main(["run-demo", "--json"]) == 0
    demo_out = json.loads(capsys.readouterr().out)
    assert demo_out["sink_readback_count"] == 2
    assert demo_out["sizing_value"] == 42


# ---------------------------------------------------------------------------
# Zero-LLM operational stack fingerprinter tests
# ---------------------------------------------------------------------------


def test_stack_fingerprinter_detects_embeds_portals_and_markers() -> None:
    page = RetainedPage(
        requested_url="https://harborclinic.example/book",
        final_url="https://harborclinic.example/book",
        status_code=200,
        transport_status="ok",
        sha256=sha256_text("clinic-book"),
        markdown="Book online at https://harborclinic.janeapp.com/ or view careers.",
        html_excerpt=(
            "<html><body>"
            '<script src="https://js.hs-scripts.com/123456.js"></script>'
            '<a href="https://jobs.ashbyhq.com/harborclinic">Careers</a>'
            '<div class="calendly-inline-widget" data-url="https://calendly.com/harbor"></div>'
            "</body></html>"
        ),
        links=["https://jobs.ashbyhq.com/harborclinic"],
    )
    env = fingerprint_stack(page, subject_id="acct_harborclinic")
    assert validate_envelope(env)[0] == 0
    assert env.status == "resolved"
    assert env.value is not None
    assert set(env.value["slugs"]) == {"hubspot", "janeapp", "ashby", "calendly"}
    by_slug = {d["slug"]: d for d in env.value["detections"]}
    assert by_slug["hubspot"]["signal_kind"] == "script_or_iframe"
    assert by_slug["hubspot"]["confidence"] == pytest.approx(0.94)
    assert by_slug["janeapp"]["signal_kind"] == "portal_link"
    assert by_slug["calendly"]["signal_kind"] == "html_marker"


def test_stack_fingerprinter_ignores_plain_prose_brand_mentions() -> None:
    blog = RetainedPage(
        requested_url="https://northstarhvac.example/blog/tools-guide",
        final_url="https://northstarhvac.example/blog/tools-guide",
        status_code=200,
        transport_status="ok",
        sha256=sha256_text("blog"),
        markdown=(
            "Many operators compare AppFolio, ServiceTitan, Jobber, Stripe, Salesforce, "
            "HubSpot, Zendesk, Greenhouse, and Shopify before choosing software."
        ),
        html_excerpt="<p>We wrote a neutral review of Salesforce, HubSpot, and Stripe.</p>",
    )
    env = fingerprint_stack(blog, subject_id="acct_blog")
    assert validate_envelope(env)[0] == 0
    assert env.status == "not_found"
    assert env.value is None


def test_stack_fingerprinter_caps_archive_confidence_and_supports_filters_and_custom_sigs() -> None:
    archived_page = RetainedPage(
        requested_url="https://web.archive.org/web/20210101/https://oldshop.example/",
        final_url="https://web.archive.org/web/20210101/https://oldshop.example/",
        status_code=200,
        transport_status="ok",
        sha256=sha256_text("archived"),
        markdown="",
        html_excerpt='<script src="https://cdn.shopify.com/s/files/app.js"></script>',
        links=["https://portal.customdispatch.example/login"],
        source_tier="historical_archive",
    )
    custom = StackSignature(
        vendor="CustomDispatch",
        slug="customdispatch",
        category="fsm",
        url_patterns=(re.compile(r"(?:^|\.)customdispatch\.example(?:/|$)", re.IGNORECASE),),
    )

    env_all = fingerprint_stack(archived_page, extra_signatures=[custom])
    assert validate_envelope(env_all)[0] == 0
    assert env_all.status == "resolved"
    assert env_all.confidence <= 0.59
    assert set(env_all.value["slugs"]) == {"shopify", "customdispatch"}

    env_fsm_only = fingerprint_stack(
        archived_page,
        categories=["fsm"],
        extra_signatures=[custom],
    )
    assert env_fsm_only.status == "resolved"
    assert env_fsm_only.value["slugs"] == ["customdispatch"]

    empty_env = fingerprint_stack([])
    assert validate_envelope(empty_env)[0] == 0
    assert empty_env.status == "insufficient_input"
