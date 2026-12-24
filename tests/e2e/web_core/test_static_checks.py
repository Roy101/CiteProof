"""Static checks of the web templates, scripts and stylesheet: no inline scripts or styles,
CSRF tokens on every state-changing form, a keyboard map in which every interactive element is
a native control (or has a tabindex and a role), and the visual system of the report extended
to ``app.css``. Also the mounting of the web modules and the web filters."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from citeproof.api import app as app_module
from citeproof.web import filters
from tests.unit.report_html.test_visual_system import (
    EMOJI,
    css_without_comments,
    declarations,
    hex_colours,
    root_tokens,
)

WEB_DIR = Path(filters.__file__).resolve().parent
PAGES_DIR = WEB_DIR / "templates" / "pages"
APP_CSS = WEB_DIR / "static" / "css" / "app.css"
JS_DIR = WEB_DIR / "static" / "js"

#: Elements a keyboard reaches by themselves.
NATIVE_INTERACTIVE = frozenset({"a", "button", "input", "select", "textarea", "summary", "details", "label"})


def page_templates() -> list[Path]:
    return sorted(PAGES_DIR.glob("*.j2"))


def app_css() -> str:
    return re.sub(r"/\*.*?\*/", "", APP_CSS.read_text(encoding="utf-8"), flags=re.S)


# ----------------------------------------------------------------------------- templates
def test_the_core_pages_exist() -> None:
    names = {p.name for p in page_templates()}
    assert {
        "_layout.html.j2",
        "projects.html.j2",
        "project.html.j2",
        "run_overview.html.j2",
        "run_progress.html.j2",
        "references.html.j2",
        "reference_detail.html.j2",
        "error.html.j2",
        "login.html.j2",
    } <= names


@pytest.mark.parametrize("path", page_templates(), ids=lambda p: p.name)
def test_page_templates_have_no_inline_script_style_or_handlers(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    # The one inline block allowed is structured data, which browsers never run: exactly
    # {{ public_head.json_ld }}, escaped in views._json_ld so it cannot end the element.
    data = '<script type="application/ld+json">{{ public_head.json_ld }}</script>'
    text = text.replace(data, "")
    for tag in re.findall(r"<script\b[^>]*>", text, flags=re.I):
        assert re.search(r'\ssrc="', tag), f"inline script in {path.name}: {tag}"
    assert re.search(r"<script\b[^>]*>[^<\s]", text) is None
    assert "<style" not in text.lower()
    assert re.search(r"\sstyle\s*=", text) is None
    assert re.search(r"\son[a-z]+\s*=", text, flags=re.I) is None
    assert "javascript:" not in text.lower()
    for th in re.findall(r"<th\b[^>]*>", text):
        assert 'scope="col"' in th or 'scope="row"' in th, th


@pytest.mark.parametrize("path", page_templates(), ids=lambda p: p.name)
def test_page_templates_look_like_an_engineering_tool(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert not EMOJI.search(text)
    assert re.search(r"\bAI\b", text) is None
    assert re.search(r"\b(magic|smart|sparkle)\b", text, flags=re.I) is None
    assert "http://" not in text and "https://" not in text


@pytest.mark.parametrize("path", page_templates(), ids=lambda p: p.name)
def test_every_post_form_in_a_template_has_a_csrf_field(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for form in re.findall(r"<form\b[^>]*>.*?</form>", text, flags=re.S):
        opening = form.split(">", 1)[0]
        if 'method="post"' in opening:
            assert "forms.csrf(csrf_token, csrf_field)" in form, f"{path.name}: {opening}"
        else:
            assert 'method="get"' in opening, f"{path.name}: a form without an explicit method"


@pytest.mark.parametrize("path", page_templates(), ids=lambda p: p.name)
def test_keyboard_map_every_interactive_element_is_native_or_has_tabindex_and_role(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for match in re.finditer(r"<([a-z][a-z0-9]*)\b([^>]*)>", text):
        tag, attrs = match.group(1), match.group(2)
        clickable = re.search(r"\sdata-(?:href|click|action|toggle)\b", attrs) is not None
        focusable = "tabindex=" in attrs
        if tag in NATIVE_INTERACTIVE:
            continue
        if clickable or focusable:
            assert "tabindex=" in attrs and "role=" in attrs, f"{path.name}: <{tag}{attrs}>"
    # the only non-native focus target is <main tabindex="-1"> (the skip link's target)
    base = (WEB_DIR / "templates" / "base.html.j2").read_text(encoding="utf-8")
    assert '<main id="main" tabindex="-1">' in base


def test_scripts_create_only_native_controls() -> None:
    for script in sorted(JS_DIR.glob("*.js")):
        text = script.read_text(encoding="utf-8")
        for created in re.findall(r'createElement\("([a-z]+)"\)', text):
            assert created in NATIVE_INTERACTIVE | {"span", "li", "div", "p"}, (script.name, created)
        assert "innerHTML" not in text and "eval(" not in text and "document.write" not in text
        assert "http://" not in text and "https://" not in text
        # click handlers are attached to native controls or delegated from the document
        for target in re.findall(r"(\w+)\.addEventListener\(\"click\"", text):
            assert target in ("button", "document", "close"), (script.name, target)


def test_keyboard_shortcuts_are_documented_on_every_page() -> None:
    layout = (PAGES_DIR / "_layout.html.j2").read_text(encoding="utf-8")
    for key in ("<kbd>j</kbd>", "<kbd>k</kbd>", "<kbd>Enter</kbd>", "<kbd>/</kbd>", "<kbd>?</kbd>"):
        assert key in layout
    keys = (JS_DIR / "keys.js").read_text(encoding="utf-8")
    for key in ('"j"', '"k"', '"/"', '"?"', '"Escape"'):
        assert key in keys, key


# ----------------------------------------------------------------------------- app.css
#: Selectors that may fill with the accent: the primary action (with white text) and its hover.
ACCENT_FILLS = ("button.primary", "button.primary:hover")


def css_blocks(text: str) -> list[tuple[str, dict[str, str]]]:
    """(selector, declarations) of every rule of the stylesheet."""
    blocks: list[tuple[str, dict[str, str]]] = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
        decls = {}
        for decl in body.split(";"):
            if ":" in decl:
                prop, _, value = decl.partition(":")
                decls[prop.strip().lower()] = value.strip().lower()
        blocks.append((selector.strip(), decls))
    return blocks


def test_app_css_uses_only_the_tokens_of_the_visual_system() -> None:
    text = app_css()
    assert hex_colours(text) == [], "app.css uses a colour literal instead of a token"
    tokens = set(root_tokens(css_without_comments()))
    used = set(re.findall(r"var\((--[\w-]+)", text))
    assert used and used <= tokens, sorted(used - tokens)
    for word in ("rgb(", "rgba(", "hsl(", "hsla(", "color-mix(", "gradient", "url(", "@import"):
        assert word not in text.lower(), word


def test_the_accent_fills_only_the_primary_action() -> None:
    for selector, decls in css_blocks(app_css()):
        for prop in ("background", "background-color"):
            value = decls.get(prop, "")
            if re.search(r"var\(--accent(?:-hover)?\)", value):
                assert selector in ACCENT_FILLS, selector
                assert decls.get("color") == "var(--paper)", selector


def test_app_css_shapes_and_motion() -> None:
    decls = declarations(app_css())
    for prop, value in decls:
        if prop == "border-radius":
            assert all(int(n) <= 4 for n in re.findall(r"(\d+)px", value)), value
        if prop.startswith("border") and prop != "border-radius":
            assert all(int(n) <= 4 for n in re.findall(r"(\d+)px", value)), (prop, value)
        if prop == "box-shadow":
            assert value == "none", value
        if prop in ("animation", "transition"):
            assert value.startswith("none"), (prop, value)
    assert "@keyframes" not in app_css()
    assert not EMOJI.search(APP_CSS.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- mounting and filters
def test_web_modules_are_mounted_from_a_fixed_tuple() -> None:
    assert app_module.WEB_MODULES == ("views", "views_review", "views_more", "views_workspace")


def test_display_path_and_filesize() -> None:
    assert filters.display_path("uploads/8e81ab0a66fd3f99/refs.bib:2:1") == "refs.bib:2:1"
    assert filters.display_path("uploads/8e81ab0a66fd3f99/paper/main.tex") == "paper/main.tex"
    assert (
        filters.display_path("paper/uploads/8e81ab0a66fd3f99/x.bib") == "paper/uploads/8e81ab0a66fd3f99/x.bib"
    )
    assert filters.display_path("uploads/notanid/x.bib") == "uploads/notanid/x.bib"
    assert filters.display_path(None) == ""
    assert filters.filesize(256 * 1024 * 1024) == "256 MiB"
    assert filters.filesize(10618) == "10.4 KiB"
    assert filters.filesize(512) == "512 B"
    assert filters.filesize(None) == ""
    assert filters.plural(1, "record") == "1 record" and filters.plural(2, "entry", "entries") == "2 entries"
