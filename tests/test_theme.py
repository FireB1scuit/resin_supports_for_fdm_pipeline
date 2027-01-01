"""The page wears Fire's Toolbox's colours, not a look of its own.

The hub's rule (usage/toolbox-integrate/THEME.md in the hub repository) is that a
tool points its own colour names at the kit's ``--tb-*`` variables, never repeats
the kit's hex values, and has only the kit's dark version. This tool's signal hues
(model, support, contact, failure, plate) are exempt, by the same document and by
CLAUDE.md, so only the neutrals are held to it here.
"""

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src" / "rsupport" / "web" / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
APP = (STATIC / "app.js").read_text(encoding="utf-8")
KIT = (STATIC / "toolbox" / "theme.css").read_text(encoding="utf-8")

# The names everything neutral on the page is painted with.
NEUTRALS = ("--desk", "--sheet", "--well", "--well-2", "--rule", "--rule-2", "--ink",
            "--ink-2", "--title", "--chosen", "--focus", "--ok", "--warn", "--err")


def _root_blocks(css: str) -> list[str]:
    return re.findall(r":root[^{]*\{([^}]*)\}", css)


def _declarations(block: str) -> dict[str, str]:
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
    return {m[0]: m[1].strip() for m in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block)}


def test_there_is_one_root_block_and_it_is_dark():
    blocks = _root_blocks(INDEX)
    assert len(blocks) == 1, "a second :root block is a second theme; the toolbox has one"
    assert "color-scheme: dark" in blocks[0]
    assert "data-theme" not in INDEX
    assert "prefers-color-scheme" not in APP
    assert 'id="theme"' not in INDEX


def test_the_neutrals_are_the_kits_variables():
    decl = _declarations(_root_blocks(INDEX)[0])
    for name in NEUTRALS:
        assert name in decl, name
        assert re.fullmatch(r"var\(--tb-[\w-]+\)", decl[name]), f"{name}: {decl[name]}"


def test_no_kit_colour_is_copied_by_value():
    kit_hex = {h.lower() for h in re.findall(r"#[0-9a-fA-F]{6}\b", _root_blocks(KIT)[0])}
    style = INDEX[INDEX.index("<style>"):INDEX.index("</style>")]
    copied = {h.lower() for h in re.findall(r"#[0-9a-fA-F]{6}\b", style)} & kit_hex
    assert not copied, f"use the --tb-* variable instead of {sorted(copied)}"


def test_every_kit_variable_used_is_one_the_kit_defines():
    defined = set(_declarations(_root_blocks(KIT)[0]))
    used = set(re.findall(r"var\((--tb-[\w-]+)\)", INDEX))
    assert used, "the page should be drawing on the kit"
    assert used <= defined, sorted(used - defined)


def test_the_3d_view_stands_in_the_kits_stage_light():
    assert re.search(r"#stage\s*\{[^}]*background:\s*var\(--tb-stage\)", INDEX)
    assert "alpha: true" in APP, "an opaque canvas would paint over the stage light"
    assert "scene.background" not in APP


def test_the_browser_chrome_matches_the_bar():
    assert '<meta name="theme-color" content="#0f1b36">' in INDEX
    assert "--tb-panel: #0f1b36;" in KIT
