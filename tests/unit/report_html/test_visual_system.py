"""The visual system (ARCHITECTURE.md section 19): contrast of every declared colour, the palette,
shapes and typography, plus a lint of the templates and the stylesheet."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.report_html.helpers import CSS_PATH, TEMPLATE_DIR, template_files

#: The light page surfaces: white, the two cool greys and the state tints. Text in any text
#: colour of the palette must reach 4.5:1 on each of them.
BACKGROUNDS = ("#ffffff", "#f6f7f9", "#f1f3f6", "#fdecee", "#fef6f7", "#fdf3dc", "#e8f5ee", "#e8efff")
#: Token name -> colour (ARCHITECTURE.md section 19). Rules use the tokens only.
TOKENS = {
    "--ink": "#15171c",
    "--slate": "#5a6070",
    "--slate-strong": "#3d4350",
    "--hairline": "#dfe2e7",
    "--surface": "#f6f7f9",
    "--surface-strong": "#f1f3f6",
    "--paper": "#ffffff",
    "--bar": "#15171c",
    "--bar-text": "#ffffff",
    "--bar-muted": "#a9afb9",
    "--bar-accent": "#5c8dff",
    "--accent": "#0057ff",
    "--accent-hover": "#0044cc",
    "--accent-tint": "#e8efff",
    "--error": "#c8102e",
    "--error-tint": "#fdecee",
    "--error-wash": "#fef6f7",
    "--warning": "#8a5300",
    "--warning-band": "#f2b200",
    "--warning-line": "#d99a00",
    "--warning-tint": "#fdf3dc",
    "--info": "#3d4350",
    "--verified": "#0f7b4f",
    "--verified-tint": "#e8f5ee",
    "--verified-fill": "#8fceb0",
    "--neutral": "#5a6070",
    "--del-text": "#a50e26",
    "--del-tint": "#fdecee",
    "--ins-text": "#0b6540",
    "--ins-tint": "#e8f5ee",
}
PALETTE = set(TOKENS.values())
#: Tokens used as text on the light surfaces.
TEXT_TOKENS = (
    "--ink",
    "--slate",
    "--slate-strong",
    "--accent",
    "--accent-hover",
    "--error",
    "--warning",
    "--info",
    "--verified",
    "--neutral",
    "--del-text",
    "--ins-text",
)


def css() -> str:
    return CSS_PATH.read_text(encoding="utf-8")


def css_without_comments() -> str:
    return re.sub(r"/\*.*?\*/", "", css(), flags=re.S)


def declarations(text: str) -> list[tuple[str, str]]:
    """(property, value) pairs of every declaration in the stylesheet."""
    out: list[tuple[str, str]] = []
    for block in re.findall(r"\{([^{}]*)\}", text):
        for decl in block.split(";"):
            if ":" in decl:
                prop, _, value = decl.partition(":")
                out.append((prop.strip().lower(), value.strip().lower()))
    return out


def _channel(c: int) -> float:
    s = c / 255
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


def luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def hex_colours(value: str) -> list[str]:
    return [c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", value)]


def root_tokens(text: str) -> dict[str, str]:
    """Custom properties of the first top-level ``:root`` rule."""
    block = re.search(r"(?:^|\n):root\s*\{([^}]*)\}", text)
    assert block is not None
    return {
        prop.strip(): value.strip().lower()
        for prop, _, value in (d.partition(":") for d in block.group(1).split(";"))
        if prop.strip().startswith("--")
    }


def rule_body(text: str, selector: str) -> str:
    match = re.search(r"(?:^|\n)" + re.escape(selector) + r"\s*\{([^}]*)\}", text)
    assert match is not None, selector
    return match.group(1)


# ----------------------------------------------------------------------------- tokens and contrast
def test_contrast_formula_matches_known_values() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)
    assert contrast("#15171c", "#ffffff") == pytest.approx(17.93, abs=0.01)


def test_the_palette_tokens_are_defined_with_their_values() -> None:
    tokens = root_tokens(css_without_comments())
    for name, colour in TOKENS.items():
        assert tokens.get(name) == colour, name


def test_colours_are_given_only_as_tokens() -> None:
    text = css_without_comments()
    root = re.search(r"(?:^|\n):root\s*\{[^}]*\}", text)
    assert root is not None
    outside = text[: root.start()] + text[root.end() :]
    assert hex_colours(outside) == [], "a rule uses a colour literal instead of a token"
    used = set(re.findall(r"var\((--[\w-]+)", text))
    assert used <= set(root_tokens(text)), sorted(used - set(root_tokens(text)))


def test_only_palette_colours_are_used() -> None:
    used = set(hex_colours(css_without_comments()))
    assert used <= PALETTE, sorted(used - PALETTE)
    for word in ("rgb(", "rgba(", "hsl(", "hsla(", "color-mix("):
        assert word not in css_without_comments()


def test_every_text_colour_meets_wcag_aa_on_every_light_surface() -> None:
    for name in TEXT_TOKENS:
        for background in BACKGROUNDS:
            ratio = contrast(TOKENS[name], background)
            assert ratio >= 4.5, f"{name} {TOKENS[name]} on {background}: {ratio:.2f}:1"


def test_text_on_the_coloured_fields_meets_wcag_aa() -> None:
    assert contrast(TOKENS["--bar-text"], TOKENS["--bar"]) >= 4.5
    assert contrast(TOKENS["--bar-muted"], TOKENS["--bar"]) >= 4.5
    assert contrast(TOKENS["--paper"], TOKENS["--accent"]) >= 4.5
    assert contrast(TOKENS["--paper"], TOKENS["--accent-hover"]) >= 4.5
    assert contrast(TOKENS["--paper"], TOKENS["--error"]) >= 4.5
    assert contrast(TOKENS["--ink"], TOKENS["--warning-band"]) >= 4.5


def test_focus_rings_reach_3_to_1() -> None:
    # non-text UI components need 3:1 (WCAG 1.4.11)
    for background in BACKGROUNDS:
        assert contrast(TOKENS["--accent"], background) >= 3.0, background
    assert contrast(TOKENS["--bar-accent"], TOKENS["--bar"]) >= 3.0
    assert contrast(TOKENS["--ink"], TOKENS["--error"]) >= 3.0


def test_the_accent_is_not_a_state_colour() -> None:
    states = {
        TOKENS[n] for n in ("--error", "--warning", "--warning-band", "--info", "--verified", "--neutral")
    }
    assert TOKENS["--accent"] not in states
    # info is slate, never blue
    assert TOKENS["--info"] != TOKENS["--accent"]
    text = css_without_comments()
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
        if re.search(r"\.tone-|\.tally-row|\.strip|\.headline", selector):
            assert "var(--accent" not in body, selector.strip()


# ----------------------------------------------------------------------------- state chips
def test_only_the_error_chip_is_solid() -> None:
    text = css_without_comments()
    assert "background-color: var(--error)" in rule_body(text, ".tone-error")
    assert "color: var(--paper)" in rule_body(text, ".tone-error")
    grounds = {
        ".tone-warning": "var(--warning-tint)",
        ".tone-info": "var(--paper)",
        ".tone-verified": "var(--paper)",
        ".tone-neutral": "var(--paper)",
    }
    for selector, ground in grounds.items():
        body = rule_body(text, selector)
        assert f"background-color: {ground}" in body, selector
        assert "border-color:" in body, selector  # an outline in the state colour
    corrected = re.search(
        r'\.tone-corrected,\s*\.badge\[data-verdict="VERIFIED_WITH_CORRECTIONS"\]\s*\{([^}]*)\}', text
    )
    assert corrected is not None
    assert "background-color: var(--verified-tint)" in corrected.group(1)
    assert "border-color: var(--verified)" in corrected.group(1)
    assert "color: var(--info)" in rule_body(text, ".tone-info")


def test_warning_rows_are_a_thin_band_not_a_filled_row() -> None:
    text = css_without_comments()
    body = rule_body(text, ".tally-row.is-warning")
    assert "border-left: var(--band) solid var(--warning-band)" in body
    assert "background" not in body
    assert root_tokens(text)["--band"] in ("4px", "6px", "8px")
    # amber is never a text colour
    assert "color: var(--warning-band)" not in text
    # the error row: a red band on the page's white (quiet: no tint, never a solid red field)
    error = rule_body(text, ".tally-row.is-error")
    assert "border-left: var(--band) solid var(--error)" in error
    assert "background" not in error
    assert "background-color: var(--error);" not in rule_body(text, ".tally-row.is-error > span")
    # red is kept for likely fabricated: another error verdict takes the amber band and ink
    other = '.tally-row.is-error:has(> [data-code]:not([data-code="LIKELY_FABRICATED"]))'
    assert "border-left: var(--band) solid var(--warning-band)" in rule_body(text, other)
    assert "color: var(--ink)" in rule_body(text, other + " > a,\n" + other + " > span")
    # a chip: solid red only for likely fabricated; a retracted work, the error severity and
    # every other error chip are ink on white with the amber band
    chip = rule_body(
        text,
        '.badge.tone-error:not([data-verdict="LIKELY_FABRICATED"]):not([data-state="likely_fabricated"])',
    )
    assert "color: var(--ink)" in chip and "background-color: var(--paper)" in chip
    assert "border-left: var(--band) solid var(--warning-band)" in chip
    # likely fabricated table rows: a pale wash under the chip, its text keeps AA contrast
    tokens = root_tokens(text)
    for name in ("--error", "--slate", "--ink"):
        assert contrast(tokens[name], tokens["--error-wash"]) >= 4.5, name


# ----------------------------------------------------------------------------- shape and type
def test_rules_are_at_most_4px_and_radius_at_most_4px() -> None:
    text = css_without_comments()
    tokens = root_tokens(text)
    assert tokens["--radius"] == "2px"
    assert tokens["--rule-strong"] == "4px" and tokens["--rule"] == "2px"
    for prop, value in declarations(text):
        if prop == "border-radius":
            value = value.replace("var(--radius)", tokens["--radius"])
            assert all(int(n) <= 4 for n in re.findall(r"(\d+)px", value)), value
        if prop.startswith("border") and prop != "border-radius" and "px" in value:
            assert all(int(n) <= 4 for n in re.findall(r"(\d+)px", value)), (prop, value)


def test_typography() -> None:
    text = css_without_comments()
    tokens = root_tokens(text)
    assert tokens["--text-base"] == "14px" and tokens["--text-sm"] == "13px"
    sans = [f.strip() for f in tokens["--font-sans"].split(",")]
    mono = [f.strip() for f in tokens["--font-mono"].split(",")]
    assert sans[0] == '"archivo"' and "system-ui" in sans and sans[-1] == "sans-serif"
    assert mono[0] == '"jetbrains mono"' and "ui-monospace" in mono and mono[-1] == "monospace"
    # the wide cut is toned down: nothing is set wider than 110 %
    for name, value in tokens.items():
        if name.startswith("--stretch-"):
            assert 100 <= int(value.rstrip("%")) <= 110, (name, value)
    for prop, value in declarations(text):
        if prop == "font-stretch" and value.endswith("%"):
            assert int(value.rstrip("%")) <= 110, value


def test_focus_ring_is_2px_accent() -> None:
    decls = declarations(css_without_comments())
    assert ("outline", "2px solid var(--accent)") in decls


def test_tables_are_dense_with_sticky_headers_and_right_aligned_numbers() -> None:
    text = css_without_comments()
    assert 28 <= int(root_tokens(text)["--row-height"].rstrip("px")) <= 32
    assert re.search(r"th,\s*td\s*\{[^}]*height:\s*var\(--row-height\)", text)
    assert re.search(r"thead th\s*\{[^}]*position:\s*sticky", text)
    assert re.search(r"\.num\s*\{[^}]*text-align:\s*right", text)


def test_the_sentence_comes_before_the_figures_on_a_phone() -> None:
    """The sentence is first in the source, so a phone shows it first without CSS reordering
    (which would part the focus order from the visual order); a wide screen places the board
    in the left column with explicit grid positions, and a narrow one resets them."""
    text = css_without_comments()
    assert "order: -1" not in text and "order:-1" not in text
    assert re.search(r"\.board > \.tally-col\s*\{\s*grid-column:\s*1;\s*grid-row:\s*1 / span 2;", text)
    assert re.search(r"\.board > \.summary\s*\{\s*grid-column:\s*2;\s*grid-row:\s*1;", text)
    narrow = text[text.index("@media (max-width: 1099px)") :]
    assert re.search(r"\.board > \.summary,\s*\.board > \.board-findings\s*\{\s*grid-row:\s*auto;", narrow)


def test_reduced_motion_is_respected_and_nothing_animates() -> None:
    text = css_without_comments()
    assert "@media (prefers-reduced-motion: reduce)" in text
    assert "@keyframes" not in text
    for prop, value in declarations(text):
        if prop in ("animation", "transition"):
            assert value.startswith("none"), (prop, value)


# ----------------------------------------------------------------------------- lint
EMOJI = re.compile("[\U0001f000-\U0001faff\U00002600-\U000027bf\U0001f900-\U0001f9ff\U00002b00-\U00002bff️‍]")


def lint_files() -> list[Path]:
    return [*template_files(), CSS_PATH]


def test_lint_targets_exist() -> None:
    names = {p.relative_to(TEMPLATE_DIR).as_posix() for p in template_files()}
    assert {"base.html.j2", "_macros/ui.html.j2", "_macros/diff.html.j2", "report/report.html.j2"} <= names


@pytest.mark.parametrize("path", lint_files(), ids=lambda p: p.name)
def test_lint_forbidden_constructs(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "gradient" not in lowered
    for match in re.finditer(r"box-shadow\s*:\s*([^;]+)", lowered):
        value = match.group(1).strip()
        assert value == "none" or re.fullmatch(r"(0 ){2,3}1px [^,]+", value), value
    assert not EMOJI.search(text), "emoji code point"
    assert "<script" not in lowered
    assert re.search(r"\bAI\b", text) is None
    assert re.search(r"\b(magic|smart)\b", lowered) is None
    assert "http://" not in lowered and "https://" not in lowered
    assert "@import" not in lowered and "url(" not in lowered


@pytest.mark.parametrize("path", template_files(), ids=lambda p: p.name)
def test_templates_have_no_inline_styles_or_handlers(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert re.search(r"\sstyle\s*=", text) is None
    assert re.search(r"\son[a-z]+\s*=", text) is None
    # every header cell declares its scope
    for th in re.findall(r"<th\b[^>]*>", text):
        assert 'scope="col"' in th or 'scope="row"' in th, th


def test_report_footer_and_meta_stay_out_of_hashed_outputs() -> None:
    import json

    from citeproof.core import hashing
    from citeproof.report.json_report import json_report
    from tests.unit.report_html.helpers import render_sample
    from tests.unit.report_html.sample import sample_report

    html = render_sample().decode("utf-8")
    from citeproof.branding import tagline_html

    line = f'<p class="tagline">{tagline_html()}</p>'
    footer = html[html.index('<footer class="site-footer">') :]
    assert html.count(line) == 1 and line in footer
    meta = f'<meta name="generator-id" content="{hashing._DS_TAG.hex()}">'
    assert html.count(meta) == 1 and html.index(meta) < html.index("</head>")
    # neither appears in the machine-readable report
    text = json_report(sample_report()).decode("utf-8")
    assert "researchers around the world" not in text and "Palash Roy" not in text
    assert hashing._DS_TAG.hex() not in text
    assert json.loads(text)


def test_red_marks_likely_fabricated_only_among_the_verdicts() -> None:
    """An identifier that points elsewhere is an error verdict, but its chip is an ink outline
    with the amber band, as its row on the numbers board and its block on the strip; so is every
    other error chip (a retracted work, the error severity): only LIKELY_FABRICATED keeps the
    solid red chip."""
    text = css_without_comments()
    chip = re.search(
        r'\.badge\.tone-error:not\(\[data-verdict="LIKELY_FABRICATED"\]\)'
        r':not\(\[data-state="likely_fabricated"\]\)\s*\{([^}]*)\}',
        text,
    )
    assert chip is not None
    assert "color: var(--ink)" in chip.group(1) and "background-color: var(--paper)" in chip.group(1)
    assert "border-left: var(--band) solid var(--warning-band)" in chip.group(1)
    assert re.search(r'\.strip \.s-error\[data-code\]:not\(\[data-code="LIKELY_FABRICATED"\]\)', text)
    assert re.search(
        r'\.tally-row\.is-error:has\(> \[data-code\]:not\(\[data-code="LIKELY_FABRICATED"\]\)\)', text
    )
    # every surface that draws a verdict chip gives the stylesheet its code
    pages = TEMPLATE_DIR / "pages"
    findings = (pages / "_findings.html.j2").read_text(encoding="utf-8")
    assert "ui.badge(f.tone, f.label, f.code)" in findings
    overview = (pages / "run_overview.html.j2").read_text(encoding="utf-8")
    assert 'data-verdict="{{ row.code }}"' in overview
