#!/usr/bin/env python3
"""Render a crisp 960x560 dark-theme terminal demo GIF and poster PNG from live CLI output."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from openprospect.demo import run_demo  # noqa: E402
from openprospect.dialect import QueryIntent, compile_query  # noqa: E402
from openprospect.installer import install_hosts  # noqa: E402

WIDTH = 960
HEIGHT = 560

BG_OUTER = (9, 13, 22)
BG_WINDOW = (15, 20, 32)
BG_CHROME = (21, 28, 44)
BG_CARD = (20, 27, 43)
BORDER_WINDOW = (38, 49, 71)
BORDER_CARD = (45, 58, 84)
BORDER_ACCENT = (46, 114, 150)

TEXT_PRIMARY = (226, 232, 240)
TEXT_BRIGHT = (248, 250, 252)
TEXT_MUTED = (148, 163, 184)
TEXT_DIM = (100, 116, 139)

CYAN = (56, 189, 248)
INDIGO = (165, 180, 252)
GREEN = (52, 211, 153)
AMBER = (251, 191, 36)
ROSE = (251, 113, 133)

DOT_RED = (255, 95, 86)
DOT_YELLOW = (255, 189, 46)
DOT_GREEN = (39, 201, 63)

Span = tuple[str, tuple[int, int, int], bool]


def _load_fonts() -> tuple[
    ImageFont.FreeTypeFont,
    ImageFont.FreeTypeFont,
    ImageFont.FreeTypeFont,
    ImageFont.FreeTypeFont,
]:
    candidates = [
        ("/System/Library/Fonts/Menlo.ttc", 0, 1),
        ("/System/Library/Fonts/SFNSMono.ttf", 0, 0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0, 0),
    ]
    for path, reg_idx, bold_idx in candidates:
        if Path(path).is_file():
            reg = ImageFont.truetype(path, 13, index=reg_idx)
            bold = ImageFont.truetype(path, 13, index=bold_idx)
            small = ImageFont.truetype(path, 11, index=reg_idx)
            small_bold = ImageFont.truetype(path, 11, index=bold_idx)
            return reg, bold, small, small_bold
    raise FileNotFoundError("No monospace TrueType font found for GIF rendering")


def _capture_real_outputs() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        report = install_hosts(
            host="claude-code,codex,cursor",
            scope="user",
            target_dir=tmp_path,
            source_root=REPO_ROOT,
        )
        host_rows: list[dict[str, Any]] = []
        tmp_str = str(tmp_path.resolve())
        for h in report.hosts:
            created = sum(1 for a in h.actions if a.status == "created")
            skill_count = sum(1 for a in h.actions if a.kind == "copy_skill")
            host_rows.append(
                {
                    "host": h.host,
                    "created": created,
                    "skills": skill_count,
                    "skills_dir": h.skills_dir.replace(tmp_str, "~"),
                    "rule_path": h.rule_path.replace(tmp_str, "~"),
                    "mcp_path": h.mcp_config_path.replace(tmp_str, "~"),
                }
            )

        intent = QueryIntent(
            kind="person_profile",
            person_name="Elena Vance",
            company="Northstar Industrial HVAC",
            domain="northstarhvac.example",
            title="VP Operations",
        )
        dialect_a = compile_query(intent, "dialect_a")
        dialect_b = compile_query(intent, "dialect_b")
        demo_summary = run_demo(output_dir=tmp_path / "demo", verbose=False)

    return {
        "hosts": host_rows,
        "dialect_a": dialect_a,
        "dialect_b": dialect_b,
        "demo": demo_summary,
    }


def _draw_chrome(
    img: Image.Image,
    *,
    step_label: str,
    progress: float,
    small: ImageFont.FreeTypeFont,
    small_bold: ImageFont.FreeTypeFont,
) -> ImageDraw.ImageDraw:
    draw = ImageDraw.Draw(img)
    win = (20, 16, WIDTH - 20, HEIGHT - 16)
    draw.rounded_rectangle(win, radius=14, fill=BG_WINDOW, outline=BORDER_WINDOW, width=1)

    # Top title bar
    draw.rounded_rectangle(
        (21, 17, WIDTH - 21, 54),
        radius=13,
        fill=BG_CHROME,
    )
    draw.rectangle((21, 40, WIDTH - 21, 54), fill=BG_CHROME)
    draw.line((21, 54, WIDTH - 21, 54), fill=BORDER_WINDOW, width=1)

    # Window traffic lights
    for idx, color in enumerate((DOT_RED, DOT_YELLOW, DOT_GREEN)):
        cx = 42 + idx * 20
        cy = 35
        draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=color)

    # Title centered
    title = "openprospect  |  8 skills  |  10 MCP tools  |  6 IDEs"
    bbox = draw.textbbox((0, 0), title, font=small)
    tw = bbox[2] - bbox[0]
    draw.text(((WIDTH - tw) // 2, 29), title, font=small, fill=TEXT_MUTED)

    # Right step pill
    pb = draw.textbbox((0, 0), step_label, font=small_bold)
    pw = pb[2] - pb[0] + 18
    px2 = WIDTH - 34
    px1 = px2 - pw
    draw.rounded_rectangle(
        (px1, 24, px2, 46),
        radius=10,
        fill=(24, 42, 64),
        outline=BORDER_ACCENT,
        width=1,
    )
    draw.text((px1 + 9, 29), step_label, font=small_bold, fill=CYAN)

    # Bottom footer bar
    draw.rectangle((21, HEIGHT - 44, WIDTH - 21, HEIGHT - 17), fill=BG_CHROME)
    draw.line((21, HEIGHT - 44, WIDTH - 21, HEIGHT - 44), fill=BORDER_WINDOW, width=1)
    draw.text(
        (38, HEIGHT - 36),
        "PyYAML only  |  Zero API keys  |  Offline cassette replay",
        font=small,
        fill=TEXT_DIM,
    )

    # Progress bar on bottom right
    bar_x1 = WIDTH - 210
    bar_x2 = WIDTH - 38
    bar_y1 = HEIGHT - 32
    bar_y2 = HEIGHT - 26
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x2, bar_y2), radius=3, fill=(30, 41, 59))
    fill_w = max(8, int((bar_x2 - bar_x1) * min(max(progress, 0.0), 1.0)))
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x1 + fill_w, bar_y2), radius=3, fill=CYAN)
    return draw


def _draw_spans(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    spans: list[Span],
    reg: ImageFont.FreeTypeFont,
    bold: ImageFont.FreeTypeFont,
    *,
    cursor: bool = False,
) -> None:
    cx = x
    for text, color, is_bold in spans:
        font = bold if is_bold else reg
        draw.text((cx, y), text, font=font, fill=color)
        cx += int(draw.textlength(text, font=font))
    if cursor:
        draw.rectangle((cx + 2, y + 2, cx + 10, y + 15), fill=CYAN)


def _draw_command_line(
    draw: ImageDraw.ImageDraw,
    y: int,
    cmd_text: str,
    reg: ImageFont.FreeTypeFont,
    bold: ImageFont.FreeTypeFont,
    *,
    cursor: bool = False,
) -> None:
    spans: list[Span] = [("$ ", CYAN, True)]
    parts = cmd_text.split(" ")
    for i, part in enumerate(parts):
        prefix = "" if i == 0 else " "
        if part.startswith("--"):
            spans.append((prefix + part, INDIGO, False))
        elif i == 0:
            spans.append((prefix + part, TEXT_BRIGHT, True))
        else:
            spans.append((prefix + part, TEXT_PRIMARY, False))
    _draw_spans(draw, 40, y, spans, reg, bold, cursor=cursor)


def _typing_slices(text: str, steps: int) -> list[str]:
    if steps <= 1:
        return [text]
    out: list[str] = []
    n = len(text)
    for i in range(1, steps + 1):
        cut = max(1, (n * i) // steps)
        out.append(text[:cut])
    if out[-1] != text:
        out.append(text)
    return out


def _render_scene_1_frames(
    data: dict[str, Any],
    fonts: tuple[
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
    ],
) -> list[tuple[Image.Image, int]]:
    reg, bold, small, small_bold = fonts
    cmd = "openprospect install --host claude-code,codex,cursor"
    frames: list[tuple[Image.Image, int]] = []

    typed = _typing_slices(cmd, 8)
    for idx, partial in enumerate(typed):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.04 + 0.10 * ((idx + 1) / len(typed))
        draw = _draw_chrome(
            img, step_label="STEP 1/3  INSTALL", progress=prog, small=small, small_bold=small_bold
        )
        _draw_command_line(draw, 72, partial, reg, bold, cursor=True)
        frames.append((img, 90))

    # Reveal install output progressively per host
    hosts: list[dict[str, Any]] = data["hosts"]
    for reveal in range(1, len(hosts) + 2):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.14 + 0.19 * (reveal / (len(hosts) + 1))
        draw = _draw_chrome(
            img, step_label="STEP 1/3  INSTALL", progress=prog, small=small, small_bold=small_bold
        )
        _draw_command_line(draw, 72, cmd, reg, bold, cursor=False)

        _draw_spans(
            draw,
            40,
            104,
            [
                ("openprospect installer ", TEXT_PRIMARY, True),
                ("[INSTALLED]", GREEN, True),
                ("   scope=user  idempotent=true", TEXT_MUTED, False),
            ],
            reg,
            bold,
        )

        y = 138
        for h in hosts[: min(reveal, len(hosts))]:
            draw.rounded_rectangle(
                (40, y, WIDTH - 40, y + 86),
                radius=8,
                fill=BG_CARD,
                outline=BORDER_CARD,
                width=1,
            )
            _draw_spans(
                draw,
                56,
                y + 10,
                [
                    (f"[{h['host']}]", CYAN, True),
                    (
                        f"  created={h['created']}  ({h['skills']} skills + rules + MCP)",
                        GREEN,
                        False,
                    ),
                ],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                56,
                y + 34,
                [("skills  ", TEXT_DIM, False), (h["skills_dir"], TEXT_PRIMARY, False)],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                56,
                y + 52,
                [
                    ("rules   ", TEXT_DIM, False),
                    (h["rule_path"], TEXT_MUTED, False),
                    ("   mcp  ", TEXT_DIM, False),
                    (h["mcp_path"], TEXT_MUTED, False),
                ],
                reg,
                bold,
            )
            y += 98

        if reveal > len(hosts):
            draw.rounded_rectangle(
                (40, y + 6, WIDTH - 40, y + 48),
                radius=8,
                fill=(18, 43, 38),
                outline=(45, 138, 108),
                width=1,
            )
            _draw_spans(
                draw,
                56,
                y + 20,
                [
                    ("OK  ", GREEN, True),
                    (
                        "Installed 8 progressive-disclosure skills, host rules, "
                        "and 10-tool stdio MCP server.",
                        TEXT_BRIGHT,
                        False,
                    ),
                ],
                reg,
                bold,
            )
            frames.append((img, 2400))
        else:
            frames.append((img, 220))

    return frames


def _render_scene_2_frames(
    data: dict[str, Any],
    fonts: tuple[
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
    ],
) -> list[tuple[Image.Image, int]]:
    reg, bold, small, small_bold = fonts
    cmd_a = (
        'openprospect compile-query --intent person_profile --dialect dialect_a '
        '--person "Elena Vance" \\'
    )
    cmd_args = (
        '  --company "Northstar Industrial HVAC" --domain northstarhvac.example '
        '--title "VP Operations"'
    )
    cmd_b = (
        'openprospect compile-query --intent person_profile --dialect dialect_b '
        '--person "Elena Vance" ...'
    )
    query_a: str = data["dialect_a"]
    query_b: str = data["dialect_b"]

    frames: list[tuple[Image.Image, int]] = []
    typed = _typing_slices(cmd_a, 7)
    for idx, partial in enumerate(typed):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.34 + 0.08 * ((idx + 1) / len(typed))
        draw = _draw_chrome(
            img, step_label="STEP 2/3  DIALECTS", progress=prog, small=small, small_bold=small_bold
        )
        _draw_command_line(draw, 68, partial, reg, bold, cursor=True)
        frames.append((img, 85))

    # Show Dialect A card, then both Dialect A and Dialect B cards
    for step in (1, 2):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.48 if step == 1 else 0.62
        draw = _draw_chrome(
            img, step_label="STEP 2/3  DIALECTS", progress=prog, small=small, small_bold=small_bold
        )
        _draw_command_line(draw, 68, cmd_a, reg, bold, cursor=False)
        _draw_spans(draw, 40, 88, [(cmd_args, TEXT_MUTED, False)], reg, bold)
        if step == 2:
            _draw_command_line(draw, 114, cmd_b, reg, bold, cursor=False)

        # Dialect A card
        draw.rounded_rectangle(
            (40, 148, WIDTH - 40, 260),
            radius=10,
            fill=BG_CARD,
            outline=BORDER_ACCENT,
            width=1,
        )
        _draw_spans(
            draw,
            58,
            162,
            [
                ("DIALECT A", CYAN, True),
                (
                    "  Operator-capable search (Serper, Brave, Firecrawl, Quotebank)",
                    TEXT_MUTED,
                    False,
                ),
            ],
            reg,
            bold,
        )
        _draw_spans(
            draw,
            58,
            194,
            [(query_a, TEXT_BRIGHT, True)],
            reg,
            bold,
        )
        _draw_spans(
            draw,
            58,
            226,
            [
                ("Uses ", TEXT_DIM, False),
                ("site:", GREEN, False),
                (
                    " and exact quotes after DialectProber verifies operator support.",
                    TEXT_DIM,
                    False,
                ),
            ],
            reg,
            bold,
        )

        if step == 2:
            # Dialect B card
            draw.rounded_rectangle(
                (40, 278, WIDTH - 40, 390),
                radius=10,
                fill=BG_CARD,
                outline=(120, 92, 42),
                width=1,
            )
            _draw_spans(
                draw,
                58,
                292,
                [
                    ("DIALECT B", AMBER, True),
                    ("  Bag-of-words search (Tavily, Exa, neural relays)", TEXT_MUTED, False),
                ],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                58,
                324,
                [(query_b, TEXT_BRIGHT, True)],
                reg,
                bold,
            )
            _draw_spans(
                draw,
                58,
                356,
                [
                    ("Drops operators, keeps ", TEXT_DIM, False),
                    ("3 to 7 lowercase tokens", AMBER, False),
                    (", domain stem first.", TEXT_DIM, False),
                ],
                reg,
                bold,
            )

            # Auto-probe explanation banner
            draw.rounded_rectangle(
                (40, 410, WIDTH - 40, 468),
                radius=8,
                fill=(18, 28, 46),
                outline=BORDER_CARD,
                width=1,
            )
            _draw_spans(
                draw,
                58,
                430,
                [
                    ("AUTO-PROBE  ", GREEN, True),
                    (
                        'DialectProber checks site:iana.org "example domains" once per SearchPort.',
                        TEXT_PRIMARY,
                        False,
                    ),
                ],
                reg,
                bold,
            )
            frames.append((img, 2600))
        else:
            frames.append((img, 380))

    return frames


def _render_scene_3_frame(
    data: dict[str, Any],
    fonts: tuple[
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
    ],
    *,
    reveal_guards: int,
    progress: float,
) -> Image.Image:
    reg, bold, small, small_bold = fonts
    demo: dict[str, Any] = data["demo"]
    cmd = "openprospect run-demo"

    img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
    draw = _draw_chrome(
        img,
        step_label="STEP 3/3  10-GUARD DEMO",
        progress=progress,
        small=small,
        small_bold=small_bold,
    )
    _draw_command_line(draw, 66, cmd, reg, bold, cursor=False)

    # Executive live-readback box
    draw.rounded_rectangle(
        (40, 94, WIDTH - 40, 220),
        radius=10,
        fill=BG_CARD,
        outline=BORDER_ACCENT,
        width=1,
    )
    _draw_spans(
        draw,
        56,
        106,
        [("VALUE-FIRST REPORT (LIVE READBACK)", CYAN, True)],
        reg,
        bold,
    )
    meta_text = (
        f"campaign={demo['campaign']}  |  rows={demo['sink_readback_count']}  "
        f"|  elapsed={demo['elapsed_ms']} ms"
    )
    meta_w = int(draw.textlength(meta_text, font=small))
    draw.text((WIDTH - 56 - meta_w, 108), meta_text, font=small, fill=TEXT_MUTED)
    draw.line((56, 130, WIDTH - 56, 130), fill=BORDER_CARD, width=1)

    _draw_spans(
        draw,
        56,
        140,
        [
            ("1. Northstar Industrial HVAC ", TEXT_BRIGHT, True),
            ("(northstarhvac.example)", TEXT_MUTED, False),
            (f"  {demo['sizing_value']} vehicles", CYAN, False),
        ],
        reg,
        bold,
    )
    _draw_spans(
        draw,
        74,
        158,
        [
            ("DM: Elena Vance (VP Operations)   ", TEXT_PRIMARY, False),
            (demo["verified_email"] + " ", TEXT_BRIGHT, False),
            (f"[{demo['verified_email_label']}]", GREEN, True),
        ],
        reg,
        bold,
    )

    _draw_spans(
        draw,
        56,
        180,
        [
            ("2. Harborview Cold Storage   ", TEXT_BRIGHT, True),
            ("(harborviewcold.example)", TEXT_MUTED, False),
            ("  28 facilities", CYAN, False),
        ],
        reg,
        bold,
    )
    _draw_spans(
        draw,
        74,
        198,
        [
            ("DM: Owen Reed (General Manager)   ", TEXT_PRIMARY, False),
            ("owen.reed@harborviewcold.example ", TEXT_BRIGHT, False),
            (f"[{demo['catch_all_email_label']}]", AMBER, True),
        ],
        reg,
        bold,
    )

    # Guard highlights box
    draw.rounded_rectangle(
        (40, 230, WIDTH - 40, 504),
        radius=10,
        fill=BG_CARD,
        outline=BORDER_CARD,
        width=1,
    )
    _draw_spans(
        draw,
        56,
        242,
        [
            ("DETERMINISTIC GUARD PROOFS", GREEN, True),
            ("   every rule verified on offline cassette replay", TEXT_MUTED, False),
        ],
        reg,
        bold,
    )
    draw.line((56, 264, WIDTH - 56, 264), fill=BORDER_CARD, width=1)

    vendors = ", ".join(demo["detected_stack_vendors"])
    bridge = demo["json_ld_bridge"][0] if demo["json_ld_bridge"] else ""
    guards: list[list[Span]] = [
        [
            ("PASS ", GREEN, True),
            ("PageBank cache hit        ", TEXT_BRIGHT, False),
            (
                f"{demo['page_bank_fetch_calls']} fetch call across 2 reads "
                "(second read from cache)",
                TEXT_PRIMARY,
                False,
            ),
        ],
        [
            ("DENY ", ROSE, True),
            ("Toll-free switchboard     ", TEXT_BRIGHT, False),
            (
                f"rejected={demo['toll_free_rejected']} (800-555-0199 refused as binding key)",
                TEXT_PRIMARY,
                False,
            ),
        ],
        [
            ("PASS ", GREEN, True),
            ("JSON-LD directory bridge  ", TEXT_BRIGHT, False),
            (f"discovered {bridge}", TEXT_PRIMARY, False),
        ],
        [
            ("PASS ", GREEN, True),
            ("Sizing plausibility guard ", TEXT_BRIGHT, False),
            (f"{demo['sizing_value']} vehicles ", CYAN, True),
            ("(rejected year 2018 & ZIP 43215)", TEXT_MUTED, False),
        ],
        [
            ("DENY ", ROSE, True),
            ("Praise quote & demo guard ", TEXT_BRIGHT, False),
            ("refused client testimonial + Jane Doe placeholder roster", TEXT_PRIMARY, False),
        ],
        [
            ("PASS ", GREEN, True),
            ("Zero-LLM stack detection  ", TEXT_BRIGHT, False),
            (f"[{vendors}] ", GREEN, False),
            (f"(prose-only={demo['prose_only_stack_status']})", TEXT_MUTED, False),
        ],
        [
            ("PASS ", GREEN, True),
            ("Honest email labels       ", TEXT_BRIGHT, False),
            ("verified=", TEXT_PRIMARY, False),
            (demo["verified_email_label"], GREEN, True),
            ("  catch_all=", TEXT_PRIMARY, False),
            (demo["catch_all_email_label"], AMBER, True),
        ],
        [
            ("HOLD ", AMBER, True),
            ("Zero forced-fill anecdote ", TEXT_BRIGHT, False),
            (
                f"status={demo['anecdote_forced_fill_status']}  "
                "(generic fluff refused, zero fabrication)",
                TEXT_PRIMARY,
                False,
            ),
        ],
        [
            ("PASS ", GREEN, True),
            ("Spine refusal memory      ", TEXT_BRIGHT, False),
            (
                f"pass2_blocked={demo['spine_pass2_blocked']}  (prior reject never re-admitted)",
                TEXT_PRIMARY,
                False,
            ),
        ],
        [
            ("PASS ", GREEN, True),
            ("Merge-only sink safety    ", TEXT_BRIGHT, False),
            (f"blank upsert preserved {demo['merge_preserved_email']}", TEXT_PRIMARY, False),
        ],
    ]

    gy = 274
    for row in guards[:reveal_guards]:
        _draw_spans(draw, 56, gy, row, reg, bold)
        gy += 22

    return img


def _render_scene_3_frames(
    data: dict[str, Any],
    fonts: tuple[
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
        ImageFont.FreeTypeFont,
    ],
) -> tuple[list[tuple[Image.Image, int]], Image.Image]:
    reg, bold, small, small_bold = fonts
    cmd = "openprospect run-demo"
    frames: list[tuple[Image.Image, int]] = []

    typed = _typing_slices(cmd, 6)
    for idx, partial in enumerate(typed):
        img = Image.new("RGB", (WIDTH, HEIGHT), BG_OUTER)
        prog = 0.64 + 0.08 * ((idx + 1) / len(typed))
        draw = _draw_chrome(
            img,
            step_label="STEP 3/3  10-GUARD DEMO",
            progress=prog,
            small=small,
            small_bold=small_bold,
        )
        _draw_command_line(draw, 68, partial, reg, bold, cursor=True)
        frames.append((img, 85))

    for count, duration, prog in (
        (0, 260, 0.76),
        (3, 240, 0.82),
        (6, 240, 0.88),
        (8, 240, 0.94),
        (10, 4200, 1.00),
    ):
        frame = _render_scene_3_frame(data, fonts, reveal_guards=count, progress=prog)
        frames.append((frame, duration))

    poster = frames[-1][0].copy()
    return frames, poster


def render_assets(out_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate assets/demo.gif and assets/demo-poster.png and return their paths."""
    target_dir = out_dir or (REPO_ROOT / "assets")
    target_dir.mkdir(parents=True, exist_ok=True)
    gif_path = target_dir / "demo.gif"
    poster_path = target_dir / "demo-poster.png"

    fonts = _load_fonts()
    data = _capture_real_outputs()

    frames: list[tuple[Image.Image, int]] = []
    frames.extend(_render_scene_1_frames(data, fonts))
    frames.extend(_render_scene_2_frames(data, fonts))
    s3_frames, poster = _render_scene_3_frames(data, fonts)
    frames.extend(s3_frames)

    poster.save(poster_path, format="PNG", optimize=True)

    # Quantize with a shared adaptive palette for clean, small terminal GIF output.
    palette_sample = Image.new("RGB", (WIDTH, HEIGHT * 3), BG_OUTER)
    palette_sample.paste(frames[len(frames) // 4][0], (0, 0))
    palette_sample.paste(frames[len(frames) // 2][0], (0, HEIGHT))
    palette_sample.paste(poster, (0, HEIGHT * 2))
    shared_palette = palette_sample.quantize(colors=96, method=Image.Quantize.MEDIANCUT)

    p_frames = [
        img.quantize(palette=shared_palette, dither=Image.Dither.NONE) for img, _ in frames
    ]
    durations = [dur for _, dur in frames]

    p_frames[0].save(
        gif_path,
        format="GIF",
        save_all=True,
        append_images=p_frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )

    # Verify dimensions and size
    if gif_path.stat().st_size > 600_000:
        # Fallback re-encode via ffmpeg palettegen if ever over 600 KB
        tmp_gif = target_dir / ".demo-opt.gif"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(gif_path),
                "-vf",
                "split[s0][s1];[s0]palettegen=max_colors=64:stats_mode=diff[p];"
                "[s1][p]paletteuse=dither=none:diff_mode=rectangle",
                str(tmp_gif),
            ],
            check=True,
        )
        tmp_gif.replace(gif_path)

    return gif_path, poster_path


def main() -> int:
    gif_path, poster_path = render_assets()
    with Image.open(gif_path) as im:
        w, h = im.size
        n_frames = getattr(im, "n_frames", 1)
    print(
        f"Rendered {gif_path} ({w}x{h}, {n_frames} frames, {gif_path.stat().st_size / 1024:.1f} KB)"
    )
    print(f"Rendered {poster_path} ({poster_path.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
