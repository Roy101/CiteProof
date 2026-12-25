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
DOMAIN = "citeproof.usask.ca"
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
    # 13.25 harmful corrections and the 13.26 re-scoring; the pasted-list held-out results of
    # 13.30 (corpus-v3: hard gates, per style misread / could not be read on clean text, the real
    # lists, the lists read as another style) and the first paste test of 13.29
    # 13.25 fabrication recall over every fabricated reference of the held-out test (108/204;
    # 108/113 at design is written as "Of the 113 ... it flagged 108"), recorded with an
    # OpenAlex key, as the page says
    ("108", "204"),
    ("0", "968"),
    ("0", "438"),
    ("106", "14,301"),
    ("67", "252"),
    ("2,309", "18,770"),
    ("151", "438"),
    ("24", "1,059"),
    ("141", "1,484"),
    ("13", "1,062"),
    ("134", "1,498"),
    ("2", "1,282"),
    ("96", "1,495"),
    ("0", "1,275"),
    ("94", "1,476"),
    ("14", "1,086"),
    ("167", "1,516"),
    ("1", "1,207"),
    ("164", "1,528"),
    ("14", "1,280"),
    ("72", "1,484"),
    ("0", "1,264"),
    ("153", "1,503"),
    ("10", "1,132"),
    ("152", "1,423"),
    ("7", "1,129"),
    ("144", "1,445"),
    ("2", "51"),
    ("5", "108"),
    ("4", "54"),
    ("2", "53"),
    ("198", "15,499"),
    ("4", "1,158"),
    ("1,111", "1,128"),
    # the pasted-list held-out results of 13.32 (corpus-v4 and test-real-2: hard gates, per style
    # misread / could not be read on clean text, the real lists, the lists checked in full)
    ("0", "962"),
    ("0", "2,166"),
    ("308", "308"),
    ("42", "14,548"),
    ("235", "1,153"),
    ("2,104", "18,663"),
    ("808", "2,166"),
    ("7", "1,072"),
    ("142", "1,488"),
    ("5", "1,134"),
    ("124", "1,498"),
    ("0", "1,256"),
    ("75", "1,479"),
    ("0", "1,248"),
    ("86", "1,472"),
    ("8", "1,157"),
    ("139", "1,497"),
    ("0", "1,243"),
    ("155", "1,501"),
    ("2", "1,241"),
    ("84", "1,478"),
    ("0", "1,241"),
    ("163", "1,494"),
    ("6", "1,168"),
    ("144", "1,421"),
    ("6", "1,134"),
    ("146", "1,446"),
    ("49", "54"),
    ("51", "54"),
    ("52", "54"),
    ("3", "51"),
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
    # the home page is the product name at the left of the bar
    assert '<a class="product" href="./">CiteProof</a>' in home
    for listed in site.PAGES:
        if listed.file == "index.html":
            continue
        assert listed.file in bar or listed.file in footer, listed.file
    for name in GUIDES:
        assert name in footer, name
    # the bar holds four items (no "Home": the product name is the way home); the reference
    # lists guide is one of the guides; the reference and project pages are in the footer
    assert [label for _, label, _ in _bar(home)] == ["Guides", "Quick start", "Accuracy", "FAQ"]
    assert "reference-lists.html" in footer
    for name in ("privacy.html", "ci.html", "rules.html", "metrics.html", "usage.html", "deployment.html"):
        assert name in footer, name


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
    # the page for checking without an upload (reviewers, confidential drafts); the online
    # checker itself is the home page, so the two titles do not compete
    assert "browser" in title and "no upload" in title and len(title) <= 60
    from citeproof.branding import HOME_TITLE

    assert title != HOME_TITLE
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
    assert 'href="reference-lists.html"' in main
    intro = _text(re.search(r'<p class="section-intro">(.*?)</p>', main, re.S).group(1))  # type: ignore[union-attr]
    assert intro.startswith("CiteProof checks every scholarly reference")
    for registry in ("Crossref", "OpenAlex", "DBLP", "DataCite", "PubMed", "arXiv"):
        assert registry in intro, registry
    assert "no AI" in intro
    text = _text(main)
    assert "fake or hallucinated citations" in text and "DOIs that point to another paper" in text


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
        "Pasted reference lists in Harvard, Chicago author-date, Chicago notes-bibliography or MLA style: checked in full, with or without a DOI.",
        "new input path, previously seen works",
        "520 lists with 18,469 references",
        "section 13.29",
    ):
        assert needle in accuracy, needle


def test_accuracy_page_states_the_doi_only_styles(bundle: dict[str, bytes]) -> None:
    """The page names the styles checked in full (the grammars outside ``DOI_ONLY_STYLES``) and
    says every other style is checked by DOI only; if the cap list changes, this test fails until
    the page says so."""
    from citeproof.formats import reflist
    from citeproof.report.reflist_exports import STYLE_NAMES

    assert set(STYLE_NAMES) - reflist.DOI_ONLY_STYLES == {"chicago", "harvard", "mla"}
    accuracy = _text(_main(_page(bundle, "accuracy.html")))
    for needle in (
        "checked in full, with or without a DOI, only in the Harvard, Chicago author-date, Chicago "
        "notes-bibliography and MLA styles",
        "Lists in every other style are checked by DOI only in this version",
        "section 13.32",
    ):
        assert needle in accuracy, needle
    page = (ROOT / "docs" / "site" / "pages" / "accuracy.md").read_text(encoding="utf-8")
    # the key column comes second, so it stays on screen on a phone
    rows = [[c.strip() for c in line.split("|")[1:-1]] for line in page.splitlines() if line.startswith("| ")]
    # the latest test's table says what each style gets from the program's own list
    checked = {
        r[0]: m.group(1)
        for r in rows
        if len(r) > 1 and (m := re.fullmatch(r'\{\{ style_check\("([a-z-]+)"\) \}\}', r[1]))
    }
    full = {name for name, style in checked.items() if style not in reflist.DOI_ONLY_STYLES}
    capped = {name for name, style in checked.items() if style in reflist.DOI_ONLY_STYLES}
    assert full == {"Chicago (author-date)", "Chicago (notes and bibliography)", "Harvard", "MLA 9"}
    assert capped == {
        "ACM",
        "APA 7",
        "Elsevier Harvard",
        "IEEE",
        "Springer (numbered)",
        "Vancouver",
    }
    evaluation = (ROOT / "EVALUATION.md").read_text(encoding="utf-8")
    assert "### 13.30 Paste track: corpus-v3 held-out scoring, scored once (CiteProof 0.2.0)" in evaluation
    assert "### 13.29 Paste track: held-out scoring, scored once (CiteProof 0.2.0)" in evaluation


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


# ----------------------------------------------------------------------------- reference lists
#: The rows of the page's style table and what each gets in this version (DOI_ONLY_STYLES).
STYLES = (
    ("Harvard", "In full"),
    ("Chicago author-date", "In full"),
    ("Chicago notes-bibliography", "In full"),
    ("APA", "By DOI only"),
    ("MLA", "In full"),
    ("IEEE", "By DOI only"),
    ("Vancouver", "By DOI only"),
    ("ACM", "By DOI only"),
    ("Springer", "By DOI only"),
    ("Elsevier", "By DOI only"),
)


def test_the_reference_list_page_covers_pasting_styles_not_checked_corrections_and_privacy(
    site: ModuleType, bundle: dict[str, bytes]
) -> None:
    (listed,) = [p for p in site.PAGES if p.file == "reference-lists.html"]
    assert listed.footer == "Reference lists" and listed.group == "Guides"
    assert "reference-lists.html" in site.ARTICLE_PAGES
    page = _page(bundle, "reference-lists.html")
    (heading,) = re.findall(r"<h1[^>]*>([^<]*)</h1>", page)
    assert heading == "Check a reference list"
    (lead,) = re.findall(r'<p class="lead">(.*?)</p>', _main(page), re.S)
    lead = _text(lead)
    assert "CiteProof" in lead and "with or without a DOI" in lead and "no AI" in lead
    heads = re.findall(r'<h2 id="([^"]+)">', page)
    # one short page: no questions or related guides that repeat the page, the footer and the Guides page
    assert heads == [
        "steps",
        "styles-and-what-is-checked",
        "references-that-could-not-be-read",
        "the-corrected-list-and-review-marks",
        "limits",
    ]
    styles = page.split('id="styles-and-what-is-checked"', 1)[1].split("<h2", 1)[0]
    rows = re.findall(r"<tr>\s*<td>([^<]+)</td>.*?<td>([^<]+)</td>\s*</tr>", styles, re.S)
    assert [(name, checked) for name, checked in rows] == list(STYLES)
    # the styles checked in full are exactly the grammars left out of the cap
    from citeproof.core.refparse.reasons import DOI_ONLY_STYLES
    from citeproof.report.reflist_exports import STYLE_NAMES

    assert sorted(set(STYLE_NAMES) - DOI_ONLY_STYLES) == ["chicago", "harvard", "mla"]
    text = _text(_main(page))
    assert "not checked" in text and "marked Review" in text and "references.corrected.txt" in text
    # the user's words, never the verdict codes
    assert "LIKELY_FABRICATED" not in text and "UNVERIFIED" not in text
    assert 'href="accuracy.html"' in page and 'href="privacy.html"' in page
    assert f"<loc>https://{DOMAIN}/reference-lists.html</loc>" in bundle["sitemap.xml"].decode()
    # the read-as styles named on the page are exactly those the program accepts
    from citeproof.formats.reflist import READ_AS_STYLES

    names = {
        "apa": "APA",
        "mla": "MLA",
        "ieee": "IEEE",
        "harvard": "Harvard",
        "vancouver": "Vancouver",
        "chicago": "Chicago author-date",
    }
    assert set(READ_AS_STYLES) == set(names)
    assert (
        "offers "
        + ", ".join(names[k] for k in ("apa", "mla", "ieee", "harvard", "vancouver"))
        + " and Chicago author-date"
        in text
    )


def test_the_site_pages_say_which_lists_are_checked_by_doi_only(bundle: dict[str, bytes]) -> None:
    """In 0.2.2 a list read as Harvard, Chicago author-date, MLA or Chicago notes-bibliography is
    checked in full and any other list by DOI only: the pages about pasted lists say so, and none
    says that every readable reference of any list is checked in full."""
    from citeproof.branding import PASTE_SCOPE

    for name in ("index.html", "reference-lists.html"):
        assert PASTE_SCOPE in _text(bundle[name].decode("utf-8")), name
    for name in ("faq.html", "quick-start.html", "accuracy.html"):
        text = _text(bundle[name].decode("utf-8"))
        for style in ("Harvard", "Chicago author-date", "MLA", "Chicago notes-bibliography"):
            assert style in text, (name, style)
        assert "by DOI only" in text, name
    for name, data in bundle.items():
        if name.endswith((".html", ".md", ".txt")):
            text = _text(data.decode("utf-8"))
            assert "Every reference that can be read is checked in full" not in text, name
            assert "every change to a partly read reference" not in text, name


def test_the_merged_guide_has_one_address(site: ModuleType, bundle: dict[str, bytes]) -> None:
    """hallucinated-citations.html was never published, so the merged guide needs no moved page."""
    assert not hasattr(site, "REDIRECTS")
    assert "hallucinated-citations.html" not in bundle
    guide = _page(bundle, "fake-references.html")
    (heading,) = re.findall(r"<h1[^>]*>([^<]*)</h1>", guide)
    assert heading == "How to check a paper for fake or hallucinated citations"
    for needed in ("what-a-hallucinated-citation-looks-like", "steps", "what-citeproof-reports", "limits"):
        assert f'<h2 id="{needed}">' in guide, needed


def test_the_home_paste_box_hands_the_list_to_the_browser_edition_only(site: ModuleType) -> None:
    """The home page's box has no name (the form submits nothing) and its script keeps the
    list in the tab's session storage under the key the browser edition reads."""
    browser = ROOT / "site" / "browser"
    files = site.bundle_files(site.Settings(domain=DOMAIN, browser_dir=browser))
    home = files["index.html"].decode()
    form = home.split('<form id="paste-form"', 1)[1].split("</form>", 1)[0]
    assert 'action="browser/" method="get"' in form
    assert "<textarea" in form and " name=" not in form.split("<textarea", 1)[1].split(">", 1)[0]
    assert '<label for="home-pasted">Paste your reference list</label>' in form
    assert '<script src="assets/handoff.js" defer></script>' in home
    csp = html.unescape(re.search(r'http-equiv="Content-Security-Policy" content="([^"]*)"', home).group(1))  # type: ignore[union-attr]
    assert "script-src 'self'" in csp and "form-action 'self'" in csp and "connect-src" not in csp
    script = files["assets/handoff.js"].decode()
    app = (browser / "app.js").read_text(encoding="utf-8")
    assert 'const KEY = "citeproof.pasted"' in script and 'const HANDOVER_KEY = "citeproof.pasted"' in app
    assert "fetch(" not in script and "XMLHttpRequest" not in script and "sendBeacon" not in script
    # every other page still runs no script, and a build without the browser edition has no box
    for name, data in files.items():
        if name.endswith(".html") and not name.startswith("browser/") and name != "index.html":
            assert 'handoff.js" defer' not in data.decode(), name
    plain = site.bundle_files(site.Settings(domain=DOMAIN))
    assert "assets/handoff.js" not in plain and "paste-form" not in plain["index.html"].decode()


def test_the_home_example_draws_the_identifier_row_like_the_app(bundle: dict[str, bytes]) -> None:
    """The example board carries each row's verdict code, so the shared stylesheet draws an
    identifier that points elsewhere in amber on the home page as it does in the app."""
    page = _page(bundle, "index.html")
    assert re.search(r'<li class="tally-row is-error"[^>]*><span data-code="ID_POINTS_ELSEWHERE">', page)
    assert re.search(r'<rect class="s-error" data-code="ID_POINTS_ELSEWHERE"', page)
    assert re.search(r'<li class="tally-row is-error"[^>]*><span data-code="LIKELY_FABRICATED">', page)
    assert 'data-state="id_points_elsewhere"' in page
