"""Every surface of CiteProof says the same: the closing line ("tagline") with its three links,
the one-sentence description, the version and the wording of the paste feature.

The surfaces are the command line (``--version``, the root ``--help``), the web app's and the
static report's ``base.html.j2``, the documentation site (its templates, its built pages and
humans.txt), the browser edition's ``index.html``, the README, the package metadata, the
container labels, CITATION.cff and the OpenAPI description. The line itself lives in
:mod:`citeproof.branding`; this test fails when a surface drifts from it or still carries an
earlier form of it.
"""

from __future__ import annotations

import html
import re
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from citeproof import __version__, branding
from citeproof.branding import (
    SUMMARY,
    TAGLINE_ASCII,
    TAGLINE_LINKS,
    TAGLINE_TERMINAL,
    TAGLINE_TEXT,
    tagline_html,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]

#: The tagline word for word; the constant must never drift from it.
EXPECTED_TAGLINE = (
    "Made with \u2665 for researchers around the world by Palash Roy at the Software Research Lab "
    "and the Interactive Software Engineering Lab"
)
EXPECTED_LINKS = (
    ("Palash Roy", "https://palashroy.me/"),
    ("Software Research Lab", "https://srlab.usask.ca/"),
    ("Interactive Software Engineering Lab", "https://ise.usask.ca/"),
)

#: The footer paragraph of every HTML surface.
FOOTER = f'<p class="tagline">{tagline_html()}</p>'
#: What a template writes in place of the footer paragraph's content.
TEMPLATE_FOOTER = '<p class="tagline">{{ tagline_html }}</p>'

#: Earlier forms of the line that must not survive anywhere.
OLD_FORMS = (
    "for researchers around the world</p>",
    'around the world"',
    "Made with love for researchers around the world",
)
#: "around the world" not followed by the rest of the line.
CUT_SHORT = re.compile(r"around the world(?! by )")

#: The files that make up the surfaces (generated or copied data such as fixtures excluded).
SURFACE_GLOBS = (
    "README.md",
    "ARCHITECTURE.md",
    "CITATION.cff",
    "Dockerfile",
    "pyproject.toml",
    "src/citeproof/**/*.py",
    "src/citeproof/web/templates/**/*.j2",
    "src/citeproof/web/static/**/*.js",
    "src/citeproof/web/static/**/*.css",
    "docs/site/**/*.j2",
    "docs/site/**/*.md",
    "site/browser/*.html",
    "site/browser/*.js",
    "scripts/*.py",
    "tests/golden/*/expected/*.html",
    "tests/unit/report_html/expected/*.html",
)

#: The label of the paste box and of its tab, the same on every surface that has the box.
PASTE_TAB = "Paste references"


def _surface_files() -> list[Path]:
    files: set[Path] = set()
    for pattern in SURFACE_GLOBS:
        files.update(p for p in ROOT.glob(pattern) if p.is_file())
    assert len(files) > 100
    return sorted(files)


def _plain(markdown: str) -> str:
    """Markdown with each link reduced to its text and runs of white space to one space."""
    return " ".join(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", markdown).split())


# ----------------------------------------------------------------------------- the source
def test_the_constant_is_the_expected_text() -> None:
    assert TAGLINE_TEXT == EXPECTED_TAGLINE
    assert EXPECTED_TAGLINE.replace("\u2665", "<3") == TAGLINE_ASCII and TAGLINE_ASCII.isascii()
    assert TAGLINE_TERMINAL.replace("\ufe0e", "") == EXPECTED_TAGLINE
    assert tuple((link.name, link.url) for link in TAGLINE_LINKS) == EXPECTED_LINKS
    for name, _url in EXPECTED_LINKS:
        assert TAGLINE_TEXT.count(name) == 1


def test_the_html_line_reads_as_the_text_and_links_each_name() -> None:
    html = tagline_html()
    for name, url in EXPECTED_LINKS:
        assert f'<a href="{url}" rel="noopener">{name}</a>' in html
    assert html.count("<a ") == 3
    # the heart is hidden from screen readers, which say "love" instead
    assert '<span aria-hidden="true">&#x2665;&#xFE0E;</span><span class="visually-hidden">love</span>' in html
    spoken = re.sub(r'<span aria-hidden="true">[^<]*</span>', "", html)
    spoken = re.sub(r"<[^>]+>", "", spoken)
    assert spoken == EXPECTED_TAGLINE.replace("\u2665", "love")
    shown = re.sub(r'<span class="visually-hidden">[^<]*</span>', "", html)
    shown = re.sub(r"<[^>]+>", "", shown).replace("&#x2665;&#xFE0E;", "\u2665")
    assert shown == EXPECTED_TAGLINE


# ----------------------------------------------------------------------------- every surface
def test_no_surface_keeps_an_old_or_shortened_line() -> None:
    offenders = []
    for path in _surface_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for old in OLD_FORMS:
            if old in text:
                offenders.append(f"{path.relative_to(ROOT)}: {old!r}")
        flat = " ".join(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text).split())
        for match in CUT_SHORT.finditer(flat):
            offenders.append(
                f"{path.relative_to(ROOT)}: ...{flat[max(0, match.start() - 40) : match.end() + 20]}"
            )
    assert offenders == []


def test_templates_print_the_line_from_the_source() -> None:
    for rel in ("src/citeproof/web/templates/base.html.j2", "docs/site/templates/base.html.j2"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert text.count(TEMPLATE_FOOTER) == 1, rel
        assert "Made with" not in text, rel


def test_browser_edition_carries_the_generated_line() -> None:
    page = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    footer = page.split('<footer class="site-footer">', 1)[1]
    assert footer.count(FOOTER) == 1
    assert page.count('<p class="tagline">') == 1


def test_web_pages_carry_the_line() -> None:
    from citeproof.web.views import TEMPLATES

    html = TEMPLATES.from_string(
        '{% extends "base.html.j2" %}{% block content %}<h1>x</h1>{% endblock %}'
    ).render(page_title="x", css_href="/static/css/citeproof.css", header_context="")
    assert html.split('<footer class="site-footer">', 1)[1].count(FOOTER) == 1


def test_static_report_carries_the_line() -> None:
    from tests.unit.report_html.helpers import render_sample

    html = render_sample().decode("utf-8")
    assert html.split('<footer class="site-footer">', 1)[1].count(FOOTER) == 1
    for rel in (
        "tests/golden/full_check/expected/report.html",
        "tests/golden/paste_check/expected/report.html",
        "tests/unit/report_html/expected/sample_report.html",
    ):
        assert (ROOT / rel).read_text(encoding="utf-8").count(FOOTER) == 1, rel


def test_documentation_site_carries_the_line() -> None:
    from tests.integration.site_build.conftest import load_build_site

    pytest.importorskip("markdown_it")
    site = load_build_site()
    bundle = dict(site.bundle_files(site.Settings()))
    pages = {n: d.decode("utf-8") for n, d in bundle.items() if n.endswith(".html")}
    assert len(pages) > 5
    for name, page in pages.items():
        assert page.split('<footer class="site-footer">', 1)[1].count(FOOTER) == 1, name
    assert TAGLINE_TEXT in bundle["humans.txt"].decode("utf-8").splitlines()
    assert site.SITE_SUMMARY == SUMMARY


def test_readme_ends_with_the_line_and_its_links() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert _plain(readme).endswith(EXPECTED_TAGLINE)
    tail = readme[readme.rindex("Made with") :]
    for name, url in EXPECTED_LINKS:
        assert f"[{name}]({url})" in " ".join(tail.split())


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_cli_version_prints_the_version_and_the_line(args: list[str]) -> None:
    from citeproof.cli.app import build_app

    result = CliRunner().invoke(build_app(), args)
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [f"citeproof {__version__}", TAGLINE_TERMINAL]
    ascii_result = CliRunner(charset="ascii").invoke(build_app(), args)
    assert ascii_result.stdout_bytes.decode("ascii").splitlines()[-1] == TAGLINE_ASCII


def test_cli_help_ends_with_the_line() -> None:
    from citeproof.cli.app import build_app

    result = CliRunner().invoke(build_app(), ["--help"])
    assert result.stdout.rstrip().splitlines()[-1].strip() == TAGLINE_TERMINAL


# ----------------------------------------------------------------------------- description and version
def test_one_description_everywhere() -> None:
    from citeproof.api.app import OPENAPI_DESCRIPTION

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["description"] == SUMMARY
    assert f'org.opencontainers.image.description="{SUMMARY}"' in (ROOT / "Dockerfile").read_text(
        encoding="utf-8"
    )
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    assert f'abstract: "{SUMMARY}"' in cff
    assert f"**{SUMMARY}**" in _plain((ROOT / "README.md").read_text(encoding="utf-8"))
    assert OPENAPI_DESCRIPTION.startswith(SUMMARY)


def test_the_version_comes_from_one_place() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" in pyproject["project"]["dynamic"] and "version" not in pyproject["project"]
    assert pyproject["tool"]["hatch"]["version"]["path"] == "src/citeproof/__init__.py"
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    assert f'version: "{__version__}"' in cff
    # no other module of the package spells the version out
    literal = re.compile(r"""__version__\s*=\s*["']""")
    owners = [
        p for p in (ROOT / "src" / "citeproof").rglob("*.py") if literal.search(p.read_text(encoding="utf-8"))
    ]
    assert owners == [ROOT / "src" / "citeproof" / "__init__.py"]
    # the browser edition shows the version of the package it loads, never a written one
    page = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    assert __version__ not in page


def test_openapi_reports_the_package_version_and_description(tmp_path: Path) -> None:
    from citeproof.api.app import OPENAPI_DESCRIPTION, ApiSettings, create_app

    app = create_app(ApiSettings(workspace=tmp_path))
    info = app.openapi()["info"]
    assert info["version"] == __version__
    assert info["description"] == OPENAPI_DESCRIPTION


# ----------------------------------------------------------------------------- the paste feature
def test_the_paste_box_has_the_same_words_everywhere() -> None:
    label = branding.PASTE_LABEL
    web = (ROOT / "src/citeproof/web/templates/pages/_forms.html.j2").read_text(encoding="utf-8")
    browser = (ROOT / "site/browser/index.html").read_text(encoding="utf-8")
    guide = (ROOT / "docs/site/pages/quick-start.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f'-pasted">{label}</label>' in web
    assert f'<label for="pasted">{label}</label>' in browser
    assert f'"paste": "{PASTE_TAB}"' in web
    assert f">{PASTE_TAB}</label>" in browser
    assert label in guide
    assert label in readme and PASTE_TAB in readme


def test_the_sample_list_and_the_paste_hint_are_the_same_in_the_app_and_the_browser() -> None:
    """ "Use a sample list" fills the paste box with one list (citeproof.web.samples) in the web
    app and the browser edition, and both boxes carry the same one-line hint; no surface says
    that a list is checked by its DOI only."""
    from html.parser import HTMLParser

    from citeproof.web.samples import SAMPLE_LIST, SAMPLE_PLACEHOLDER

    class Samples(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.found: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            values = dict(attrs)
            if tag == "button" and values.get("id") == "paste-sample":
                self.found.append(values.get("data-sample") or "")

    browser = (ROOT / "site/browser/index.html").read_text(encoding="utf-8")
    parser = Samples()
    parser.feed(browser)
    assert parser.found == [SAMPLE_LIST]
    web = (ROOT / "src/citeproof/web/templates/pages/_forms.html.j2").read_text(encoding="utf-8")
    assert 'data-sample="{{ paste_sample | data_text }}"' in web
    # one hint (citeproof.branding.PASTE_HINT): the web app and the home page render the
    # constant, the browser edition's static page carries a copy
    assert "{{ paste_hint }}" in web and branding.PASTE_HINT in browser
    home = (ROOT / "docs/site/templates/index.html.j2").read_text(encoding="utf-8")
    assert "{{ paste_hint }}" in home and "{{ paste_placeholder }}" in home and "{{ paste_sample }}" in home
    build = (ROOT / "scripts/build_site.py").read_text(encoding="utf-8")
    assert "paste_hint=PASTE_HINT" in build and "paste_label=PASTE_LABEL" in build
    # the placeholder is the sample's first reference everywhere, never a made-up one
    assert html.escape(SAMPLE_PLACEHOLDER, quote=True) in browser and "{{ paste_placeholder }}" in web
    # the style list of the command line's help and the REST API's description
    for path in ("src/citeproof/cli/check.py", "src/citeproof/api/routes/projects.py"):
        flat = " ".join((ROOT / path).read_text(encoding="utf-8").replace('"', " ").split())
        assert " ".join(branding.PASTE_STYLES.split()) in flat, path
    # the mark of a change to look at is written as the chip writes it: Review
    for text in (web, browser, home):
        assert "marked <em>review</em>" not in text.lower()
    # what a pasted list gets in this version (citeproof.branding.PASTE_SCOPE), beside every box
    assert "{{ paste_scope }}" in web and "{{ paste_scope }}" in home
    assert branding.PASTE_SCOPE in " ".join(browser.split())
    assert "paste_scope=PASTE_SCOPE" in build


def test_what_a_pasted_list_gets_is_worded_the_same_everywhere() -> None:
    """Harvard, Chicago author-date, MLA and Chicago notes-bibliography lists are checked in full,
    every other style by DOI only (core.refparse.reasons.DOI_ONLY_STYLES), and a partly read
    reference is never changed:
    "compare by hand". Every surface says so, and none says that every style is checked in full."""
    from citeproof.cli.app import build_app

    scope = branding.PASTE_SCOPE
    check = " ".join(CliRunner().invoke(build_app(), ["check", "--help"]).stdout.split())
    assert scope in check and "compare by hand" in check
    # the help is built from the one source of the wording, so the two cannot drift apart
    assert " ".join(branding.PARTLY_READ.split()) in check
    cli = (ROOT / "src/citeproof/cli/check.py").read_text(encoding="utf-8")
    assert "{PASTE_SCOPE} {PARTLY_READ}" in cli
    # "Read as Chicago" reads the Chicago author-date grammar, and every surface names it so
    assert "chicago (Chicago author-date)" in check
    flat = {
        name: " ".join((ROOT / name).read_text(encoding="utf-8").split())
        for name in (
            "README.md",
            "CHANGELOG.md",
            "docs/site/pages/reference-lists.md",
            "docs/site/pages/faq.md",
            "docs/site/pages/quick-start.md",
            "docs/site/pages/accuracy.md",
            "docs/site/templates/index.html.j2",
            "site/browser/index.html",
        )
    }
    for name, text in flat.items():
        for style in ("Harvard", "Chicago author-date", "MLA", "Chicago notes-bibliography"):
            assert style in text, (name, style)
        assert "by DOI only" in text, name
        assert "Every reference that can be read is checked in full" not in text, name
        assert "every change to a partly read reference" not in text, name
    assert scope in flat["docs/site/pages/reference-lists.md"]
    assert scope in flat["docs/site/templates/index.html.j2"]
    for name in ("README.md", "docs/site/pages/reference-lists.md", "docs/site/pages/accuracy.md"):
        assert "compare" in flat[name] and "by hand" in flat[name], name


def test_the_reference_list_input_is_named_on_every_site_surface() -> None:
    """The home page (start panel, "Reads" row), llms.txt, the structured data and both meta
    descriptions name pasted lists and .txt/.docx/.odt files, as the apps offer them."""
    words = branding.LIST_INPUT
    home = (ROOT / "docs/site/templates/index.html.j2").read_text(encoding="utf-8")
    assert home.count(words) == 1  # the start panel without the browser edition
    # with it, the paste box and the file types beside it
    assert '<label for="home-pasted">{{ paste_label }}</label>' in home
    assert "a list as <code>.txt</code>, <code>.docx</code> or <code>.odt</code>" in home
    assert "or a reference list in any style, pasted or as a <code>.txt</code>" in home  # "Reads"
    build = (ROOT / "scripts/build_site.py").read_text(encoding="utf-8")
    assert build.count("LIST_INPUT") >= 3  # import, featureList, llms.txt
    # home meta description, shared by the static home page and the server's home page
    assert "BibTeX, LaTeX, PDF and pasted reference lists" in branding.HOME_DESCRIPTION
    assert "HOME_TITLE, HOME_DESCRIPTION)" in build
    browser = (ROOT / "site/browser/index.html").read_text(encoding="utf-8")
    meta = re.search(r'<meta name="description" content="([^"]*)">', browser)
    assert meta is not None and "pasted" in meta.group(1)
    assert "Up to 500 references or 200,000 characters." in browser


def test_the_lifetime_of_a_workspace_is_worded_the_same_everywhere() -> None:
    """People read "after your last visit" (web pages), documents "after its last visit"."""
    web = (ROOT / "src/citeproof/web/views.py").read_text(encoding="utf-8")
    assert "after your last visit." in web
    files = [
        "README.md",
        "docs/site/pages/privacy.md",
        "docs/site/pages/deployment.md",
        "deploy/README.md",
        "deploy/docker-run.sh",
        "src/citeproof/cli/serve.py",
    ]
    for name in files:
        text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
        assert "after its last visit" in text, name
        for other in ("after its last use", "browser's last visit", "after their last visit"):
            assert other not in text, (name, other)


def test_the_terminal_paste_hint_is_worded_once() -> None:
    """The root help, ``check --help``, the README and the quick start give the same key hint,
    and ``check --help`` names every list file a folder scan leaves out."""
    from citeproof.cli.app import build_app

    hint = "paste the list, then Ctrl-D; on Windows Ctrl-Z, Enter"
    root = " ".join(CliRunner().invoke(build_app(), ["--help"]).stdout.split())
    check = " ".join(CliRunner().invoke(build_app(), ["check", "--help"]).stdout.split())
    assert hint in root and hint in check
    assert "never picks up .txt, .docx or .odt files" in check
    for name in ("README.md", "docs/site/pages/quick-start.md"):
        assert hint in (ROOT / name).read_text(encoding="utf-8"), name
