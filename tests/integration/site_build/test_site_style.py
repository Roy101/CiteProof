"""The look of the website and the browser edition: the shared tokens only, contrast, the
packaged fonts served from the site itself, no motion, state chips of the shared system and a
single blue primary action on the landing page."""

from __future__ import annotations

import html
import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
CSS_DIR = ROOT / "src" / "citeproof" / "web" / "static" / "css"
FONTS_DIR = ROOT / "src" / "citeproof" / "web" / "static" / "fonts"
SITE_CSS = ROOT / "docs" / "site" / "assets" / "site.css"
BROWSER = ROOT / "site" / "browser"
BROWSER_CSS = BROWSER / "browser.css"
HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(")
EXTERNAL = re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""", re.I)


def _load(name: str, path: Path) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _css(path: Path) -> str:
    return re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)


def _rule(css: str, selector: str) -> str:
    match = re.search(r"(?:^|\n)" + re.escape(selector) + r" \{([^}]*)\}", css)
    assert match is not None, selector
    return match.group(1)


# ----------------------------------------------------------------------------- tokens and contrast
@pytest.mark.parametrize("path", [SITE_CSS, BROWSER_CSS], ids=["site", "browser"])
def test_stylesheet_uses_the_shared_tokens_only(path: Path) -> None:
    css = _css(path)
    assert HEX.findall(css) == []
    defined = set(re.findall(r"(--[a-z0-9-]+):", _css(CSS_DIR / "citeproof.css")))
    used = set(re.findall(r"var\((--[a-z0-9-]+)\)", css))
    assert used and used <= defined, used - defined
    for banned in (
        "gradient",
        "box-shadow",
        "text-shadow",
        "@font-face",
        "@import",
        "animation",
        "transition",
    ):
        assert banned not in css, banned
    for radius in re.findall(r"border-radius:\s*(\d+)px", css):
        assert int(radius) <= 4


@pytest.mark.parametrize(
    ("files", "controls"),
    [
        (("citeproof.css", SITE_CSS), False),
        (("citeproof.css", "fonts.css", "app.css", BROWSER_CSS), True),
    ],
    ids=["site", "browser"],
)
def test_every_colour_pair_meets_wcag_aa(files: tuple[str | Path, ...], controls: bool) -> None:
    cc = _load("check_contrast", ROOT / "scripts" / "check_contrast.py")
    texts = [(f if isinstance(f, Path) else CSS_DIR / f).read_text(encoding="utf-8") for f in files]
    pairs = cc.check_cascade("site", texts, controls=controls)
    assert pairs
    assert [p.line() for p in pairs if not p.ok] == []


def test_motion_is_left_to_the_reduced_motion_rule_of_the_shared_stylesheet() -> None:
    shared = _css(CSS_DIR / "citeproof.css")
    assert "@media (prefers-reduced-motion: reduce)" in shared
    for path in (SITE_CSS, BROWSER_CSS):
        css = _css(path)
        assert "animation" not in css and "transition" not in css and "scroll-behavior: smooth" not in css


# ----------------------------------------------------------------------------- fonts on the site
def test_site_serves_the_packaged_fonts_and_licences(default_bundle: dict[str, bytes]) -> None:
    assert default_bundle["assets/fonts.css"] == (CSS_DIR / "fonts.css").read_bytes()
    packaged = sorted(p.name for p in FONTS_DIR.iterdir() if p.is_file())
    assert {"FONTS.md", "OFL-Archivo.txt", "OFL-JetBrainsMono.txt"} <= set(packaged)
    for name in packaged:
        assert default_bundle[f"fonts/{name}"] == (FONTS_DIR / name).read_bytes(), name
    # every font the stylesheet names resolves inside the bundle
    for url in re.findall(r'url\("([^"]+)"\)', default_bundle["assets/fonts.css"].decode()):
        assert url.startswith("../fonts/") and f"fonts/{url[len('../fonts/') :]}" in default_bundle


def test_pages_load_the_fonts_from_the_site_and_allow_only_that(
    site: ModuleType, full_bundle: dict[str, bytes]
) -> None:
    for page in site.PAGES:
        text = full_bundle[page.file].decode()
        head = text.split("</head>")[0]
        links = re.findall(r'<link rel="stylesheet" href="([^"]+)">', head)
        assert links == ["assets/citeproof.css", "assets/fonts.css", "assets/site.css"], page.file
        assert "font-src 'self'" in html.unescape(head)
    # the page for a missing address inlines its stylesheets and uses the system fonts
    missing = full_bundle["404.html"].decode()
    style = re.search(r"<style>(.*?)</style>", missing, re.S)
    assert style is not None
    assert "@font-face" not in style.group(1) and "url(" not in style.group(1)


def test_nothing_is_loaded_from_another_site(site: ModuleType, full_bundle: dict[str, bytes]) -> None:
    assert site.check_bundle(full_bundle) == []
    # the pages are covered by the link checker above; stylesheets, scripts and pictures name
    # no address at all
    for rel, data in full_bundle.items():
        if rel.endswith((".css", ".js", ".svg")):
            text = data.decode("utf-8")
            assert EXTERNAL.search(text) is None, rel
            for host in ("fonts.googleapis", "fonts.gstatic", "unpkg", "jsdelivr"):
                assert host not in text, (rel, host)
        if rel.endswith(".html"):
            head = data.decode("utf-8").split("</head>")[0]
            for url in re.findall(r'<(?:link rel="stylesheet"|script)[^>]* (?:href|src)="([^"]+)"', head):
                assert "//" not in url, (rel, url)


# ----------------------------------------------------------------------------- landing page
def test_landing_page_has_a_single_blue_primary_action(site: ModuleType, tmp_path: Path) -> None:
    browser = tmp_path / "browser"
    browser.mkdir()
    (browser / "index.html").write_text(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>B</title></head><body></body></html>\n',
        encoding="utf-8",
    )
    page = site.bundle_files(site.Settings(browser_dir=browser))["index.html"].decode()
    main = page[page.index("<main") : page.index("</main>")]
    assert main.count('class="button primary"') == 1
    # the link in the bar is drawn as a white outline on graphite, not as a second blue field
    css = _css(SITE_CSS)
    bar = _rule(css, ".site-header .button.primary")
    assert "background-color: var(--bar)" in bar and "var(--accent)" not in bar
    current = _rule(css, '.site-header .topnav a[aria-current="page"]')
    assert "border-bottom-color: var(--bar-accent)" in current


def test_icon_and_social_picture_use_the_palette() -> None:
    icon = (ROOT / "docs" / "site" / "assets" / "favicon.svg").read_text(encoding="utf-8")
    assert set(re.findall(r"#[0-9a-fA-F]{6}\b", icon)) == {"#15171c", "#ffffff"}
    assert (BROWSER / "favicon.svg").read_text(encoding="utf-8") == icon
    svg = (ROOT / "docs" / "site" / "social" / "social-preview.svg").read_text(encoding="utf-8")
    families = set(re.findall(r'font-family="([^",]+)', svg))
    assert families == {"Archivo", "JetBrains Mono"}
    # the only solid state field of the picture is the error chip
    assert re.search(r'<rect [^>]*fill="#c8102e"', svg)
    assert not re.search(r'<rect [^>]*fill="#0f7b4f"', svg)


def test_social_picture_is_drawn_with_the_packaged_fonts(site: ModuleType) -> None:
    for url in re.findall(r'url\("([^"]+)"\)', site._SOCIAL_PAGE):
        assert (FONTS_DIR / url).is_file(), url
    assert "http" not in site._SOCIAL_PAGE


# ----------------------------------------------------------------------------- browser edition
def test_browser_page_loads_the_fonts_in_the_web_interface_order() -> None:
    page = (BROWSER / "index.html").read_text(encoding="utf-8")
    links = re.findall(r'<link rel="stylesheet" href="([^"]+)">', page)
    assert links == ["css/citeproof.css", "css/fonts.css", "css/app.css", "browser.css"]
    assert "font-src" not in page  # default-src 'self' already allows the bundle's own fonts
    assert "default-src 'self'" in page


def test_browser_bundle_ships_the_fonts(tmp_path: Path) -> None:
    bb = _load("citeproof_build_browser_bundle", ROOT / "scripts" / "build_browser_bundle.py")
    copied = bb.copy_site(tmp_path)
    assert "css/fonts.css" in copied
    for path in FONTS_DIR.iterdir():
        assert f"fonts/{path.name}" in copied
        assert (tmp_path / "fonts" / path.name).read_bytes() == path.read_bytes()
    css = (tmp_path / "css" / "fonts.css").read_text(encoding="utf-8")
    for url in re.findall(r'url\("([^"]+)"\)', css):
        assert (tmp_path / "css" / url).resolve().is_file(), url
    notice = bb.notice_text([])
    assert "SIL Open Font License 1.1" in notice and "fonts/FONTS.md" in notice


def test_browser_state_words_are_chips_of_the_shared_system() -> None:
    css = _css(BROWSER_CSS)
    error = _rule(css, ".attention-list strong.tone-error")
    assert "background-color: var(--error)" in error and "color: var(--paper)" in error
    warning = _rule(css, ".attention-list strong.tone-warning")
    assert "background-color: var(--warning-tint)" in warning
    assert "var(--warning-band)" not in warning  # never a solid amber chip
    # the Passed / Failed line: graphite text on a tint, the colour only in a thin band
    for tone, band in (("error", "--error"), ("warning", "--warning-band"), ("verified", "--verified")):
        line = _rule(css, f".gate-line.tone-{tone}")
        assert "color: var(--ink)" in line and f"border-left-color: var({band})" in line
    assert "border-left: var(--rule-strong)" in _rule(css, ".gate-line")
    # the one place to act carries the blue rule
    assert "border-top: var(--rule-strong) solid var(--accent)" in _rule(css, ".check-form")


def test_narrow_screens_wrap_the_page_navigation_and_scroll_wide_tables() -> None:
    css = _css(SITE_CSS)
    narrow = css[css.index("@media (max-width: 720px)") :]
    nav = re.search(r"\n  \.topnav ul \{([^}]*)\}", narrow)
    assert nav is not None and "flex-wrap: wrap" in nav.group(1)
    assert "overflow-x: auto" not in (re.search(r"\n  \.topnav \{([^}]*)\}", narrow) or nav).group(1)
    assert "min-width: 640px" in _rule(css, "table.providers")
    privacy = (ROOT / "docs" / "site" / "pages" / "privacy.md").read_text(encoding="utf-8")
    assert '<table class="providers">' in privacy


def test_a_code_block_in_a_step_keeps_its_lines_on_a_wide_window() -> None:
    css = _css(SITE_CSS)
    wide = css.index("@media (min-width: 721px)")
    block = css[wide : css.index("\n}\n", wide)]
    # the nowrap of a word of code in a sentence does not reach the code of a block
    assert "white-space: nowrap" in block
    assert ".doc li code," not in block and ".doc li :not(pre) > code" in block
    keep = css.index("\n.doc pre code {\n  white-space: inherit;")
    assert keep > wide
    assert "white-space: pre;" in _rule(css, ".doc pre")


def test_rule_ids_breadcrumbs_and_questions_read_as_one_unit() -> None:
    css = _css(SITE_CSS)
    assert "white-space: nowrap" in _rule(css, '.doc a[href^="rules.html#"]')
    crumb = _rule(css, ".breadcrumbs li")
    assert "display: flex" in crumb and "min-width: 0" in crumb
    assert "flex: 1 1 0" in _rule(css, ".breadcrumbs li:last-child")
    assert _rule(css, ".parts.questions").strip() == "grid-template-columns: minmax(0, 1fr);"


def test_guide_questions_are_a_single_column(site: ModuleType) -> None:
    pages = site.render_pages(site.Settings(), ROOT / "docs" / "site")
    for name in ("fake-references.html", "check-dois.html", "accuracy.html"):
        page = pages[name].decode()
        questions = page.split('<section class="section" aria-labelledby="questions">', 1)[1]
        assert '<div class="parts questions">' in questions.split('<section class="section"', 1)[0], name
        # other sections with parts keep the side-by-side layout
        assert page.count('<div class="parts questions">') == 1, name
