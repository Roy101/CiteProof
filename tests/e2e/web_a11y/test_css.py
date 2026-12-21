"""The stylesheets and scripts: WCAG AA contrast of every declared colour pair (through
``scripts/check_contrast.py``), a visible focus ring on every focusable element, no motion, and
``prefers-reduced-motion`` honoured."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "check_contrast.py"
CSS_DIR = ROOT / "src" / "citeproof" / "web" / "static" / "css"
JS_DIR = ROOT / "src" / "citeproof" / "web" / "static" / "js"
STYLESHEETS = (CSS_DIR / "citeproof.css", CSS_DIR / "app.css", CSS_DIR / "fonts.css")
FOCUSABLE = ("a", "button", "input", "select", "textarea", "summary", "[tabindex]")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_contrast", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_contrast"] = module
    spec.loader.exec_module(module)
    return module


cc = _load()


def css_text(path: Path) -> str:
    return re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)


# ----------------------------------------------------------------------------- contrast
def test_contrast_formula_matches_known_values() -> None:
    assert cc.contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert cc.contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)
    assert cc.contrast("#fff", "#ffffff") == pytest.approx(1.0)
    assert cc.contrast("#59636e", "#ffffff") == pytest.approx(6.15, abs=0.05)


def test_every_declared_colour_pair_meets_wcag_aa() -> None:
    pairs = cc.default_pairs()
    failures = [p.line() for p in pairs if not p.ok]
    assert failures == []
    kinds = {(p.cascade, p.kind) for p in pairs}
    assert {
        ("report", "text"),
        ("report", "focus"),
        ("web", "text"),
        ("web", "focus"),
        ("web", "control"),
    } <= kinds
    # the state colours (resolved from their tokens) are checked as text: error, warning, info,
    # verified, neutral, plus ink, slate and the accent
    texts = {p.foreground for p in pairs if p.kind == "text"}
    for colour in ("#c8102e", "#8a5300", "#3d4350", "#0f7b4f", "#5a6070", "#15171c", "#0057ff"):
        assert colour in texts, colour
    # text set in a state colour without a ground of its own is checked on every page surface
    on = {p.background for p in pairs if p.kind == "text" and p.selector == ".muted"}
    assert {"#ffffff", "#f1f3f6", "#fef6f7"} <= on
    # the coloured fields: white on the accent (primary action), on the error field, on the bar
    for background in ("#0057ff", "#c8102e", "#15171c"):
        assert any(p.foreground == "#ffffff" and p.background == background and p.ok for p in pairs)


def test_custom_properties_are_resolved() -> None:
    props = cc.custom_properties([":root { --a: #111111; --b: var(--a); }", ":root { --a: #222222; }"])
    assert props == {"--a": "#222222", "--b": "#222222"}
    assert cc.resolve_vars("1px solid var(--missing, #333333)", props) == "1px solid #333333"
    rules = cc.effective_rules([":root { --ink: #15171c; }", ".x { color: var(--ink); }"])
    assert rules[".x"]["color"] == "#15171c"


def test_text_inside_a_coloured_field_is_checked_against_the_field() -> None:
    css = """
    .bar { color: #ffffff; background-color: #15171c; }
    .bar .item { color: #ffffff; }
    .bar :focus-visible { outline: 2px solid #5c8dff; }
    .loose { color: #ffffff; }
    """
    pairs = cc.check_cascade("t", [css], controls=False)
    item = [p for p in pairs if p.selector == ".bar .item"]
    assert [(p.background, p.ok) for p in item] == [("#15171c", True)]
    ring = [p for p in pairs if p.selector == ".bar :focus-visible"]
    assert [p.background for p in ring] == ["#15171c"]
    # white text outside any field is checked on the page, and fails there
    assert any(p.selector == ".loose" and not p.ok for p in pairs)


def test_the_report_has_no_form_controls_so_its_cascade_skips_control_borders() -> None:
    from tests.unit.report_html.helpers import render_sample

    html = render_sample().decode("utf-8")
    assert re.search(r"<(?:input|select|textarea|button)\b", html) is None
    assert cc.CASCADES["report"] == (("citeproof.css",), False)


def test_the_checker_finds_failing_pairs() -> None:
    css = """
    body { color: #1f2328; background-color: #ffffff; }
    .faint { color: #999999; }
    .chip { color: #ffffff; background-color: #9a6700; }
    .well { background-color: #59636e; }
    a:focus-visible { outline: 2px solid #eeeeee; }
    input { border: 1px solid #d1d9e0; }
    input[type="checkbox"] { border: 1px solid #eeeeee; }
    @media print { .p { color: #eeeeee; } }
    """
    pairs = cc.check_cascade("t", [css], controls=True)
    bad = {(p.kind, p.selector) for p in pairs if not p.ok}
    assert ("text", ".faint") in bad  # grey text on white: 2.85:1
    assert ("text", ".well") in bad  # inherited dark text on a dark background
    assert ("focus", "a:focus-visible") in bad
    assert ("control", "input") in bad
    assert ("text", ".chip") not in bad  # white on the warning colour: 4.9:1
    assert all(p.selector != 'input[type="checkbox"]' for p in pairs if p.kind == "control")
    assert all(p.selector != ".p" for p in pairs)  # print rules are not screen colours


def test_the_cascade_lets_a_later_rule_fix_an_earlier_one() -> None:
    first = "input, button { border: 1px solid #d1d9e0; }"
    second = "input { border-color: #59636e; }"
    assert any(not p.ok for p in cc.check_cascade("t", [first], controls=True))
    assert all(p.ok for p in cc.check_cascade("t", [first, second], controls=True))
    merged = cc.effective_rules([first, second, "button { border: 0; }"])
    assert merged["input"]["border"] == "#59636e" and "border" not in merged["button"]


def test_the_command_line(tmp_path: Path) -> None:
    ok = subprocess.run([sys.executable, "-I", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert re.search(r"^\d+ colour pairs checked, 0 below WCAG 2.1 AA\.$", ok.stdout, flags=re.M)
    bad = tmp_path / "bad.css"
    bad.write_text(".x { color: #aaaaaa; }\n", encoding="utf-8")
    failed = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(bad)], capture_output=True, text=True, check=False
    )
    assert failed.returncode == 1
    assert "FAIL" in failed.stdout and ".x" in failed.stdout


# ----------------------------------------------------------------------------- focus, motion
def test_every_focusable_element_gets_a_visible_focus_ring() -> None:
    rules = cc.effective_rules([css_text(p) for p in STYLESHEETS])
    for element in FOCUSABLE:
        entry = rules.get(f"{element}:focus-visible", {})
        assert entry.get("outline") == "#0057ff", element
    text = css_text(CSS_DIR / "citeproof.css")
    assert re.search(r"\[tabindex\]:focus-visible\s*\{\s*outline:\s*2px solid var\(--accent\)", text)
    # the focus ring is never removed without a replacement
    for path in STYLESHEETS:
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css_text(path)):
            if re.search(r"outline\s*:\s*(none|0)\b", body):
                assert "focus" not in selector, (path.name, selector)


def test_the_skip_link_becomes_visible_on_focus() -> None:
    text = css_text(CSS_DIR / "citeproof.css")
    hidden = re.search(r"\.skip-link\s*\{([^}]*)\}", text)
    shown = re.search(r"\.skip-link:focus\s*\{([^}]*)\}", text)
    assert hidden is not None and shown is not None
    assert "position: absolute" in hidden.group(1)
    assert re.search(r"(left|top|clip|transform|position)\s*:", shown.group(1))


@pytest.mark.parametrize("path", STYLESHEETS, ids=lambda p: p.name)
def test_no_motion(path: Path) -> None:
    text = css_text(path)
    assert "@keyframes" not in text
    for prop, value in re.findall(r"(animation|transition|scroll-behavior)[a-z-]*\s*:\s*([^;}]+)", text):
        value = value.replace("!important", "").strip()
        assert value in ("none", "auto"), (path.name, prop, value)


def test_reduced_motion_is_honoured() -> None:
    text = css_text(CSS_DIR / "citeproof.css")
    block = re.search(r"@media \(prefers-reduced-motion: reduce\)\s*\{(.*?\})\s*\}", text, flags=re.S)
    assert block is not None
    body = block.group(1)
    for rule in (
        "animation: none !important",
        "transition: none !important",
        "scroll-behavior: auto !important",
    ):
        assert rule in body, rule


@pytest.mark.parametrize("path", sorted(JS_DIR.glob("*.js")), ids=lambda p: p.name)
def test_scripts_add_no_motion(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert '"smooth"' not in text and "'smooth'" not in text
    assert ".animate(" not in text and "requestAnimationFrame" not in text
    assert ".style." not in text  # presentation stays in the stylesheet
    # focus moves only to elements a keyboard user can see and leave
    assert "blur()" not in text


def test_a_date_field_shows_the_ring_on_its_parts_too() -> None:
    rules = cc.effective_rules([css_text(p) for p in STYLESHEETS])
    assert rules['input[type="date"]:focus-within'].get("outline") == "#0057ff"


def test_narrow_windows_reflow_the_report_contents() -> None:
    text = css_text(CSS_DIR / "citeproof.css")
    block = re.search(r"@media \(max-width: (\d+)px\)\s*\{[^@]*?\.layout\s*\{([^}]*)\}", text)
    assert block is not None and int(block.group(1)) >= 640
    assert "flex-direction: column" in block.group(2)
    narrow = text[block.start() :]
    assert re.search(r"\.toc\s*\{[^}]*position:\s*static", narrow)


def test_the_run_sections_are_one_scrolling_tab_row() -> None:
    text = css_text(CSS_DIR / "app.css")
    assert re.search(r"\n\.layout\s*\{\s*display:\s*block;", text)
    assert re.search(r"\.toc\.run-nav\s*\{[^}]*position:\s*static", text)
    assert re.search(r"\.toc\.run-nav ul\s*\{[^}]*display:\s*flex;[^}]*overflow-x:\s*auto", text)
    narrow = text[text.index("@media (max-width: 720px)") :]
    assert re.search(r"\.toc\.run-nav ul\s*\{[^}]*flex-wrap:\s*nowrap", narrow)
    # the current tab is marked by the accent rule and by weight, not by colour alone
    current = re.search(r'\.toc\.run-nav a\[aria-current="page"\]\s*\{([^}]*)\}', text)
    assert current is not None
    assert "font-weight: 700" in current.group(1) and "var(--accent)" in current.group(1)


def test_phone_tables_scroll_instead_of_squeezing_their_columns() -> None:
    text = css_text(CSS_DIR / "app.css")
    narrow = text[text.index("@media (max-width: 720px)") :]
    # the row key keeps a readable width; file positions and identifiers keep their line
    key = re.search(r"\.table-wrap table\.data > tbody > tr > th:first-child\s*\{([^}]*)\}", narrow)
    assert key is not None and "min-width: 9rem" in key.group(1)
    cells = re.search(r"\.table-wrap table\.data td,[^{]*\{([^}]*)\}", narrow)
    assert cells is not None and "overflow-wrap: normal" in cells.group(1)


def test_the_focus_ring_of_the_scrolling_tab_rows_is_drawn_inside_the_link() -> None:
    """The run sections and the phone bar scroll sideways and clip what lies outside them, so
    their links draw the 2px ring inside (an inset offset), where it stays whole."""
    text = css_text(CSS_DIR / "app.css")
    ring = re.search(
        r"\.toc\.run-nav a:focus-visible,\s*\.site-header \.topnav a:focus-visible\s*\{([^}]*)\}", text
    )
    assert ring is not None and "outline-offset: -2px" in ring.group(1)
    # the first tab has room for the left edge of the ring and keeps the text on the page edge
    first = re.search(r"\.toc\.run-nav li:first-child a\s*\{([^}]*)\}", text)
    assert first is not None
    assert "margin-left: -4px" in first.group(1) and "padding-left: 4px" in first.group(1)
    narrow = text[text.index("@media (max-width: 720px)") :]
    bar = re.search(r"\.site-header \.topnav li:first-child a\s*\{([^}]*)\}", narrow)
    assert bar is not None and "padding-left: 4px" in bar.group(1)


def test_hidden_cell_text_cannot_widen_the_page() -> None:
    """Visually hidden labels in table cells are absolutely positioned; the table's scroll box
    is their containing block, so they never push the page past a 320px viewport."""
    text = css_text(CSS_DIR / "citeproof.css")
    wrap = re.search(r"\n\.table-wrap\s*\{([^}]*)\}", text)
    assert wrap is not None and "position: relative" in wrap.group(1)


def test_phone_reference_rows_keep_one_line() -> None:
    text = css_text(CSS_DIR / "app.css")
    narrow = text[text.index("@media (max-width: 720px)") :]
    cell = re.search(r"\.table-wrap table\.data td\.records-cell\s*\{([^}]*)\}", narrow)
    assert cell is not None and "white-space: nowrap" in cell.group(1)


def test_the_help_panel_gives_the_focus_back() -> None:
    keys = (JS_DIR / "keys.js").read_text(encoding="utf-8")
    assert "returnFocus = document.activeElement" in keys
    assert "returnFocus.focus()" in keys
