"""The task guides and the accuracy page: each builds as one page with one heading, its own
title and description, an answer in its first paragraph, a place in the sitemap, the bar or the
footer, commands and rules that exist, and only the approved benchmark figures."""

from __future__ import annotations

import html
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
DOMAIN = "citeproof.palashroy.me"
REPOSITORY = "https://github.com/Roy101/CiteProof"

GUIDES = (
    "fake-references.html",
    "check-dois.html",
    "retracted-references.html",
    "latex-pdf-references.html",
    "bibtex-duplicates.html",
)
NEW_PAGES = (*GUIDES, "accuracy.html")

#: The held-out figures of EVALUATION.md section 13.25 that the site may quote, and nothing else.
APPROVED_FIGURES = {
    ("108", "108"),
    ("0", "944"),
    ("1,115", "1,128"),
    ("47", "47"),
}

#: Figures quoted on the accuracy page only, so that the correction figure is not read alone:
#: the harmful corrections of 13.25 and the re-scoring of the released code in 13.26.
ACCURACY_ONLY_FIGURES = {
    ("4", "1,158"),
    ("1,111", "1,128"),
}


@pytest.fixture(scope="module")
def bundle(site: ModuleType) -> dict[str, bytes]:
    settings = site.resolve_settings(domain=None, repository=REPOSITORY, browser=None, environ={})
    assert settings.domain == DOMAIN
    return dict(site.bundle_files(settings))


def _page(bundle: dict[str, bytes], name: str) -> str:
    return bundle[name].decode("utf-8")


def _text(page: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))


def _main(page: str) -> str:
    return page.split('<main id="main"', 1)[1].split("</main>", 1)[0]


def _meta(page: str, key: str) -> str:
    (value,) = re.findall(rf'<meta name="{key}" content="([^"]*)">', page)
    return html.unescape(value)


def test_every_new_page_is_listed_and_built(site: ModuleType, bundle: dict[str, bytes]) -> None:
    files = [p.file for p in site.PAGES]
    for name in NEW_PAGES:
        assert files.count(name) == 1, name
        assert name in bundle, name
        source = next(p.source for p in site.PAGES if p.file == name)
        assert (ROOT / "docs" / "site" / "pages" / source).is_file(), source
    assert site.check_bundle(bundle, own_origin=f"https://{DOMAIN}") == []


def test_every_new_page_has_one_heading_and_its_own_title_and_description(
    site: ModuleType, bundle: dict[str, bytes]
) -> None:
    titles: set[str] = set()
    descriptions: set[str] = set()
    for listed in site.PAGES:
        page = _page(bundle, listed.file)
        titles.add(html.unescape(re.findall(r"<title>([^<]*)</title>", page)[0]))
        descriptions.add(_meta(page, "description"))
    assert len(titles) == len(site.PAGES) and len(descriptions) == len(site.PAGES)
    for name in NEW_PAGES:
        page = _page(bundle, name)
        assert len(re.findall(r"<h1\b", page)) == 1, name
        (title,) = re.findall(r"<title>([^<]*)</title>", page)
        title = html.unescape(title)
        assert 30 <= len(title) <= 60 and "CiteProof" in title, (name, title)
        assert 100 <= len(_meta(page, "description")) <= 155, name
        # the heading is a question or a task, as researchers search for it
        (heading,) = re.findall(r"<h1[^>]*>([^<]*)</h1>", page)
        assert heading.startswith("How "), (name, heading)


def test_every_new_page_opens_with_a_quotable_answer(bundle: dict[str, bytes]) -> None:
    for name in NEW_PAGES:
        main = _main(_page(bundle, name))
        leads = re.findall(r'<p class="lead">(.*?)</p>', main, re.S)
        assert len(leads) == 1, name
        lead = _text(leads[0]).strip()
        sentences = [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", lead) if s]
        assert 2 <= len(sentences) <= 4, (name, sentences)
        assert "CiteProof" in lead, name
        assert 200 <= len(lead) <= 800, (name, len(lead))


def test_every_new_page_has_steps_limits_questions_and_related_guides(bundle: dict[str, bytes]) -> None:
    for name in NEW_PAGES:
        page = _page(bundle, name)
        heads = re.findall(r'<h2 id="([^"]+)">', page)
        assert "limits" in heads or "what-the-numbers-do-not-say" in heads, name
        assert "questions" in heads and "related-guides" in heads, name
        # at least two questions, each a heading of its own
        questions = re.findall(r"<h3 id=\"[^\"]+\">([^<]+)</h3>", page)
        assert len([q for q in questions if q.endswith("?")]) >= 2, name
        related = page.split('id="related-guides"', 1)[1]
        for other in NEW_PAGES:
            if other != name and other != "accuracy.html":
                assert f'href="{other}"' in related, (name, other)
        if name in GUIDES:
            assert "steps" in heads, name
            assert 'href="accuracy.html"' in related, name


def test_new_pages_are_in_the_sitemap(bundle: dict[str, bytes]) -> None:
    locs = set(re.findall(r"<loc>([^<]+)</loc>", bundle["sitemap.xml"].decode()))
    for name in NEW_PAGES:
        assert f"https://{DOMAIN}/{name}" in locs, name


def _bar(page: str) -> list[tuple[str, str, str | None]]:
    nav = page.split('<nav class="topnav" aria-label="Site">', 1)[1].split("</nav>", 1)[0]
    return [
        (href, label, current or None)
        for href, current, label in re.findall(
            r'<a href="([^"]+)"(?: aria-current="([^"]+)")?>([^<]+)</a>', nav
        )
    ]


def _footer_links(page: str) -> list[str]:
    nav = page.split('<nav class="footer-nav"', 1)[1].split("</nav>", 1)[0]
    return re.findall(r'<a href="([^"]+)"', nav)


def test_new_pages_are_in_the_bar_or_the_footer(site: ModuleType, bundle: dict[str, bytes]) -> None:
    home = _page(bundle, "index.html")
    bar = {href for href, _, _ in _bar(home)}
    footer = set(_footer_links(home))
    # the bar's "Guides" item leads to the list of guides, not to one of them
    assert "guides.html" in bar and "accuracy.html" in bar and "fake-references.html" not in bar
    assert [label for href, label, _ in _bar(home) if href == "guides.html"] == ["Guides"]
    for listed in site.PAGES:
        target = "./" if listed.file == "index.html" else listed.file
        assert target in bar or target in footer, listed.file
    for name in GUIDES:
        assert name in footer, name
    # the bar keeps its length: Usage and Deployment moved to the footer
    assert len(_bar(home)) == 9
    assert "usage.html" in footer and "deployment.html" in footer


def test_the_guides_item_of_the_bar_is_current_on_every_guide(bundle: dict[str, bytes]) -> None:
    for name in GUIDES:
        current = [(href, state) for href, _, state in _bar(_page(bundle, name)) if state]
        assert current == [("guides.html", "true")], name
        footer = _page(bundle, name).split('<nav class="footer-nav"', 1)[1].split("</nav>", 1)[0]
        assert f'<a href="{name}" aria-current="page">' in footer, name
    current = [(href, state) for href, _, state in _bar(_page(bundle, "guides.html")) if state]
    assert current == [("guides.html", "page")]
    current = [(href, state) for href, _, state in _bar(_page(bundle, "accuracy.html")) if state]
    assert current == [("accuracy.html", "page")]


def test_the_guides_page_lists_every_guide_in_a_table(bundle: dict[str, bytes]) -> None:
    main = _main(_page(bundle, "guides.html"))
    table = main.split("<table", 1)[1].split("</table>", 1)[0]
    for name in GUIDES:
        assert f'href="{name}"' in table, name
    assert 'href="accuracy.html"' in main
    assert "card" not in main
    assert 'href="guides.html"' in main_home(bundle)
    assert f'href="https://{DOMAIN}/guides.html"' in _page(bundle, "404.html")
    assert f"<loc>https://{DOMAIN}/guides.html</loc>" in bundle["sitemap.xml"].decode()


def main_home(bundle: dict[str, bytes]) -> str:
    return _main(_page(bundle, "index.html"))


def test_browser_edition_bar_matches_the_site_bar(bundle: dict[str, bytes]) -> None:
    site_bar = [(href, label) for href, label, _ in _bar(_page(bundle, "index.html"))]
    browser = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    browser_bar = [(href, label) for href, label, _ in _bar(browser)]
    assert browser_bar == [("../" if h == "./" else f"../{h}", label) for h, label in site_bar]


def test_browser_edition_page_names_its_intent() -> None:
    page = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    (title,) = re.findall(r"<title>([^<]*)</title>", page)
    assert "online" in title and "BibTeX" in title and "browser" in title
    description = _meta(page, "description")
    for word in ("online", "free", "fake", "DOI", "retraction"):
        assert word in description, word
    text = _text(page.split("<main", 1)[1])
    assert "hallucinated" in text and "DOIs that point to another paper" in text
    assert 'href="../fake-references.html"' in page and 'href="../retracted-references.html"' in page


def test_404_page_lists_the_new_pages(bundle: dict[str, bytes]) -> None:
    page = _page(bundle, "404.html")
    for name in NEW_PAGES:
        assert f'href="https://{DOMAIN}/{name}"' in page, name


def test_home_links_every_guide_and_the_accuracy_page(bundle: dict[str, bytes]) -> None:
    main = _main(_page(bundle, "index.html"))
    for name in NEW_PAGES:
        assert f'href="{name}"' in main, name
    intro = _text(re.search(r'<p class="section-intro">(.*?)</p>', main, re.S).group(1))  # type: ignore[union-attr]
    assert intro.startswith("CiteProof checks every reference")
    assert "fake or hallucinated citations" in intro and "wrong DOIs" in intro


# ----------------------------------------------------------------------------- facts
def _figures(text: str) -> set[tuple[str, str]]:
    return set(re.findall(r"\b(\d[\d,]*) of (\d[\d,]*)\b", text))


def test_only_the_approved_benchmark_figures_appear(bundle: dict[str, bytes]) -> None:
    for name, data in bundle.items():
        if name.endswith(".html"):
            found = _figures(_text(data.decode("utf-8")))
            allowed = APPROVED_FIGURES | (ACCURACY_ONLY_FIGURES if name == "accuracy.html" else set())
            assert found <= allowed, (name, found - allowed)
    accuracy = _text(_main(_page(bundle, "accuracy.html")))
    assert _figures(accuracy) == APPROVED_FIGURES | ACCURACY_ONLY_FIGURES
    for needle in (
        "53 bibliographies",
        "1,112 references",
        "never used for tuning",
        "Of 1,128 in-scope suggested corrections, 1,115 were correct (99%)",
        "35 suggested corrections came from the record of a different work",
        "Semantic Scholar, PubMed, Europe PMC and the Retraction Watch data were switched off",
        "Crossref contact address",
        "(99%)",
        "registry-derived",
        "not human-verified",
        "does not catch every fabricated reference",
        "section 13.26",
    ):
        assert needle in accuracy, needle


def test_figures_always_come_with_the_ground_truth_caveat_and_the_source(bundle: dict[str, bytes]) -> None:
    link = f'href="{REPOSITORY}/blob/main/EVALUATION.md#fresh-held-out-test-split-benchmark-v2-scored-once"'
    for name, data in bundle.items():
        if not name.endswith(".html") or name == "404.html":
            continue
        page = data.decode("utf-8")
        main = _text(_main(page))
        if _figures(main):
            assert "registry-derived" in main and "not human-verified" in main, name
            assert link in page, name
    # the heading in EVALUATION.md that the link names
    evaluation = (ROOT / "EVALUATION.md").read_text(encoding="utf-8")
    assert "#### Fresh held-out test split (benchmark v2), scored once" in evaluation
    for figure in (
        "**108/108**",
        "0/944",
        "1115/1128",
        "47/47",
        "1,112 references, 53 cases",
        "4/1158",
        "| wrong-work substitutions | 35 |",
        "1111/1128; 4/1158",
        "Semantic Scholar, PubMed, Europe PMC and Retraction Watch disabled",
    ):
        assert figure in evaluation, figure


def test_without_a_repository_the_figures_name_their_source_in_words(site: ModuleType) -> None:
    files = site.bundle_files(site.Settings(domain=DOMAIN))
    text = _text(_main(files["accuracy.html"].decode()))
    assert "EVALUATION.md, section 13.25, in the CiteProof source repository" in text


def test_guides_cite_only_real_rules(bundle: dict[str, bytes]) -> None:
    rules = _page(bundle, "rules.html")
    known = set(re.findall(r'<tr id="(CP-[A-Z]+-\d{3})">', rules))
    assert len(known) >= 90
    for name in (*NEW_PAGES, "faq.html", "index.html"):
        cited = set(re.findall(r"\bCP-[A-Z]+-\d{3}\b", _page(bundle, name)))
        assert cited <= known, (name, cited - known)
    for name in GUIDES:
        assert re.search(r'href="rules\.html#CP-[A-Z]+-\d{3}"', _page(bundle, name)), name


def _help(*command: str) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "citeproof", *command, "--help"],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
        env={**os.environ, "NO_COLOR": "1", "COLUMNS": "200"},
    )
    return done.stdout


def test_guide_commands_and_options_exist(bundle: dict[str, bytes]) -> None:
    commands: set[str] = set()
    for name in (*NEW_PAGES, "faq.html"):
        text = html.unescape(_page(bundle, name))
        for code in re.findall(r"<code[^>]*>(.*?)</code>", text, re.S):
            for line in code.splitlines():
                line = line.strip()
                if line.startswith("citeproof "):
                    commands.add(line)
    assert len(commands) >= 15
    top = _help()
    known: dict[str, str] = {}
    for line in sorted(commands):
        words = line.split()
        sub = words[1]
        assert re.search(rf"^\s+{re.escape(sub)}\s", top, re.M), line
        path = [sub] + ([words[2]] if sub == "data" and len(words) > 2 else [])
        key = " ".join(path)
        if key not in known:
            known[key] = _help(*path)
        for option in re.findall(r"(?<!\S)(--[a-z][a-z-]*)", line):
            assert option in known[key], (line, option)
