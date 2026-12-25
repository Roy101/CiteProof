"""The public pages of 0.2.2: what the home page and the About page claim, the display of the
server's counts (the "Used" row, the "Online use" fragment and the live parts of the website's
pages), the shared bar of the website and the checker, and the structured data.

The counts are drawn from the three fixtures of the public summary (``tests/fixtures/usage``),
the object ``citeproof.pipeline.usage.public_summary`` returns; the templates are rendered
directly, so these tests need no counting code."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from citeproof import __version__, branding
from citeproof.web.about import CITATION_AUTHOR, CITATION_YEAR, citation_bibtex
from citeproof.web.views import ABOUT_DESCRIPTION, TEMPLATES

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "usage"
#: What each live part of a server page holds when the server counts nothing (DESIGN 0.3).
FALLBACKS = {
    "usage-online": '<p class="notice">This server counts no visits.</p>',
    "counting-note": "This server counts nothing.",
}
MARKER = re.compile(r"<!--citeproof:([a-z-]+)-->(.*?)<!--/citeproof:([a-z-]+)-->", re.S)
WHO = re.compile(r"\b(people|persons?|users?|researchers?|visitors? used)\b", re.I)


def _summary(name: str = "public_summary") -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data


def _text(markup: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", markup).split())


@pytest.fixture(scope="module")
def server_bundle(site: ModuleType) -> dict[str, bytes]:
    settings = site.resolve_settings(
        domain=None,
        repository="https://github.com/Roy101/CiteProof",
        browser=None,
        environ={},
        layout=site.LAYOUT_SERVER,
    )
    return dict(site.bundle_files(settings))


@pytest.fixture(scope="module")
def static_bundle(site: ModuleType) -> dict[str, bytes]:
    return dict(site.bundle_files(site.Settings(domain="citeproof.usask.ca")))


# ----------------------------------------------------------------------------- the fixtures
def test_the_fixtures_are_the_three_forms_of_the_public_summary() -> None:
    full = _summary()
    assert full["format"] == 1 and full["counting"] is True and full["available"] is True
    assert _summary("public_summary_off") == {"format": 1, "counting": False}
    assert _summary("public_summary_unavailable") == {"format": 1, "counting": True, "available": False}
    for row in full["checks_by_continent"] + full["visits_by_continent"]:
        assert row["total"] == sum(c["count"] for c in row["countries"]), row["continent"]
        counts = [c["count"] for c in row["countries"]]
        assert counts == sorted(counts, reverse=True), row["continent"]


# ----------------------------------------------------------------------------- the home page
def _home_intro(usage: dict[str, Any] | None) -> str:
    template = TEMPLATES.get_template("pages/_home_intro.html.j2")
    return template.render(
        home_headline=branding.HOME_HEADLINE, home_browser=True, server_offline=False, usage=usage
    )


def _used_row(text: str) -> str | None:
    found = re.search(r"<dt>Used</dt><dd>(.*?)</dd>", text, re.S)
    return None if found is None else _text(found.group(1))


def test_the_used_row_shows_finished_checks_and_countries_once_ready() -> None:
    row = _used_row(_home_intro(_summary()))
    assert row == (
        "870 checks from 23 countries on 5 continents since January 2027 · Usage numbers · countries by DB-IP"
    )
    assert 'href="/usage.html"' in _home_intro(_summary())
    # the DB-IP licence asks for its link where results drawn from it are shown
    assert 'href="https://db-ip.com"' in _home_intro(_summary())
    assert row is not None and not WHO.search(row)


@pytest.mark.parametrize("name", ["public_summary_off", "public_summary_unavailable"])
def test_the_used_row_is_absent_without_numbers(name: str) -> None:
    assert _used_row(_home_intro(_summary(name))) is None
    assert _used_row(_home_intro(None)) is None


def test_the_used_row_waits_for_a_week_of_counts() -> None:
    usage = _summary()
    usage["home_ready"] = False
    assert _used_row(_home_intro(usage)) is None


def test_the_used_row_says_one_country_and_never_at_least() -> None:
    usage = copy.deepcopy(_summary())
    usage["countries"]["checks"] = 1
    usage["continents"]["checks"] = 1
    usage["totals"]["checks_finished"] = 1
    # the daily cap limits visits, never checks: the number of checks is never a lower bound
    usage["lower_bound"] = True
    usage["incomplete_days"] = 2
    assert _used_row(_home_intro(usage)) == (
        "1 check from 1 country on 1 continent since January 2027 · Usage numbers · countries by DB-IP"
    )


def test_the_used_row_names_no_country_without_a_known_one() -> None:
    usage = copy.deepcopy(_summary())
    usage["countries"]["checks"] = 0
    usage["continents"]["checks"] = 0
    row = _used_row(_home_intro(usage))
    assert row == "870 checks since January 2027 · Usage numbers"
    assert "db-ip.com" not in _home_intro(usage)


def test_the_measured_line_is_the_accuracy_page_result() -> None:
    text = _home_intro(None)
    assert f"<dt>Measured</dt><dd>{branding.ACCURACY_LINE}" in text
    accuracy = (ROOT / "docs" / "site" / "pages" / "accuracy.md").read_text(encoding="utf-8")
    numbers = re.findall(r"\d[\d,]*", branding.ACCURACY_LINE)
    assert numbers == ["1,112", "53", "108", "108", "0", "944"]
    for phrase in ("1,112 references", "53 bibliographies", "108 of 108", "0 of 944"):
        assert phrase in accuracy, phrase


def test_the_measured_line_agrees_with_the_accuracy_page_description(site: ModuleType) -> None:
    (page,) = [p for p in site.PAGES if p.file == "accuracy.html"]
    for phrase in ("53 bibliographies", "1,112 references", "108 of 108", "0 of 944"):
        assert phrase in page.description, phrase


def test_the_home_lead_names_only_real_registries(site: ModuleType) -> None:
    names = set(site.PROVIDER_TITLES.values())
    providers = {p.stem for p in (ROOT / "src" / "citeproof" / "providers").glob("*.py")}
    by_title = {title: key for key, title in site.PROVIDER_TITLES.items()}
    for registry in branding.HOME_REGISTRIES:
        assert registry in names, registry
        assert by_title[registry] in providers, registry
        assert registry in branding.HOME_LEAD, registry
    assert "No AI" in branding.HOME_LEAD and "MIT" in branding.HOME_LEAD


def test_home_heading_title_and_description_fit_a_search_result() -> None:
    assert len(branding.HOME_TITLE) <= 60
    assert len(branding.HOME_DESCRIPTION) <= 155
    assert len(ABOUT_DESCRIPTION) <= 155
    for word in ("BibTeX", "LaTeX", "PDF"):
        assert word in branding.HOME_H1


# ----------------------------------------------------------------------------- About
def test_how_to_cite_is_the_citation_file() -> None:
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    version = re.search(r'^version:\s*"?([^"\s]+)"?', cff, re.M)
    released = re.search(r'^date-released:\s*"?(\d{4})-', cff, re.M)
    family = re.search(r"family-names:\s*(.+)", cff)
    given = re.search(r"given-names:\s*(.+)", cff)
    url = re.search(r'^url:\s*"?([^"\s]+)"?', cff, re.M)
    title = re.search(r"^title:\s*(.+)$", cff, re.M)
    assert version and released and family and given and url and title
    assert int(released.group(1)) == CITATION_YEAR
    assert (family.group(1).strip(), given.group(1).strip()) == CITATION_AUTHOR
    entry = citation_bibtex(version.group(1))
    assert entry.startswith("@software{roy_citeproof_")
    fields = dict(re.findall(r"^\s+(\w+)\s+= \{(.*)\},?$", entry, re.M))
    assert fields == {
        "author": f"{family.group(1).strip()}, {given.group(1).strip()}",
        "title": title.group(1).strip(),
        "version": version.group(1),
        "year": released.group(1),
        "url": url.group(1),
        "license": "MIT",
    }
    assert version.group(1) == __version__


def test_the_identity_sentence_states_the_tagline_facts() -> None:
    for link in branding.TAGLINE_LINKS:
        assert link.name in branding.IDENTITY
    assert "University of Saskatchewan" in branding.IDENTITY


# ----------------------------------------------------------------------------- Online use
def _online(usage: dict[str, Any]) -> str:
    return TEMPLATES.get_template("site/_usage_online.html.j2").render(usage=usage)


def test_online_use_with_numbers_shows_the_figures_tables_and_definitions() -> None:
    text = _online(_summary())
    flat = _text(text)
    assert "<script" not in text
    assert "3,120 Visits" in flat and "870 Checks finished" in flat
    assert "23 Countries with a finished check, on 5 continents" in flat
    assert (
        "Counted by this server since 5 January 2027 (15 days), up to the end of 19 January 2027 (UTC). "
        "The current day is added after it ends." in flat
    )
    # 15 days counted: a "last 30 days" column would repeat the totals
    assert "Since 5 January 2027" in flat and "Last 30 days" not in flat
    for row in (
        "Visits 3,120 Page",
        "Page views 5,870 Checks",
        "Checks started 912 Checks",
        "Checks finished 870",
    ):
        assert row in flat, row
    assert "Finished checks by country" in flat and "Canada (410)" in flat and "Country not known: 3." in flat
    assert "Visits by country" in flat and "Country not known: 12." in flat
    # the definitions, what is not counted, and the known errors
    for words in ("A visit", "A page view", "A check", "Not counted:", "/browser/", "Known errors:"):
        assert words in flat, words
    assert 'href="https://db-ip.com"' in text and "CC BY 4.0" in text
    assert not WHO.search(flat.replace("A visit is not a person", ""))


def test_online_use_names_the_database_only_when_one_was_used() -> None:
    usage = _summary()
    usage["geo_source"] = None
    assert "db-ip.com" not in _online(usage)


def test_online_use_shows_the_last_30_days_once_longer() -> None:
    usage = _summary()
    usage["days_counted"] = 45
    flat = _text(_online(usage))
    assert "Last 30 days" in flat
    for row in (
        "Visits 3,120 2,900",
        "Page views 5,870 5,400",
        "Checks started 912 850",
        "Checks finished 870 812",
    ):
        assert row in flat, row


def test_online_use_says_incomplete_when_a_day_was_capped() -> None:
    usage = _summary()
    usage["lower_bound"] = True
    usage["incomplete_days"] = 2
    flat = _text(_online(usage))
    # the cap can be reached by outside inflation: "at least" would then be false
    assert "Visits, at least" not in flat and "lower bound" not in flat
    assert (
        "On 2 days the visits reached a daily limit, so the visit counts of those days are incomplete."
        in flat
    )


def test_online_use_without_a_known_country_shows_no_tile_of_zero() -> None:
    usage = copy.deepcopy(_summary())
    usage["countries"]["checks"] = 0
    flat = _text(_online(usage))
    assert "0 Countries" not in flat and "15 Days counted" in flat


def test_online_use_before_the_first_whole_day() -> None:
    usage = copy.deepcopy(_summary())
    usage["days_counted"] = 0
    assert _text(_online(usage)) == (
        "Counting started on 5 January 2027. The numbers are published by whole UTC days: "
        "the first appear after the end of that day."
    )


def test_online_use_without_numbers() -> None:
    assert _text(_online(_summary("public_summary_unavailable"))) == (
        "Counting has started. The numbers are published by whole UTC days: the first appear after the end "
        "of the first day."
    )
    assert _online(_summary("public_summary_off")).strip() == FALLBACKS["usage-online"]


# ----------------------------------------------------------------------------- live parts
def test_the_server_pages_mark_their_live_parts_with_the_true_fallback(
    site: ModuleType, server_bundle: dict[str, bytes]
) -> None:
    seen: dict[str, int] = {}
    for name, data in server_bundle.items():
        if not name.endswith(".html"):
            continue
        text = data.decode("utf-8")
        for start, inner, end in MARKER.findall(text):
            assert start == end and start in site.LIVE_PARTS, (name, start)
            if start in FALLBACKS:
                assert inner == FALLBACKS[start], (name, start)
            seen[start] = seen.get(start, 0) + 1
        assert text.count("<!--citeproof:") == text.count("<!--/citeproof:"), name
        if name.startswith("browser/"):
            assert "<!--citeproof:" not in text, name  # hash-pinned: never rewritten
    assert seen["usage-online"] == 1
    pages = [n for n in server_bundle if n.endswith(".html") and not n.startswith("browser/")]
    assert seen["counting-note"] == len(pages) + 1  # every footer, and the FAQ's privacy answer
    usage = server_bundle["usage.html"].decode()
    assert "<title>Usage: online use, GitHub and PyPI figures | CiteProof</title>" in usage
    assert '<ul class="figures"' not in usage.split("<!--citeproof:usage-online-->", 1)[0]


def test_the_plain_text_copies_leave_the_live_parts_out(server_bundle: dict[str, bytes]) -> None:
    for name in ("faq.html.md", "usage.html.md", "llms-full.txt"):
        text = server_bundle[name].decode("utf-8")
        assert "This server counts nothing." not in text, name
        assert "This server counts no visits." not in text, name
        assert "<!--citeproof:" not in text, name


def test_a_static_build_has_no_live_parts(static_bundle: dict[str, bytes]) -> None:
    for name, data in static_bundle.items():
        if name.endswith((".html", ".md", ".txt")):
            assert b"<!--citeproof:" not in data, name


def test_the_static_usage_page_shows_no_tile_of_zero(site: ModuleType) -> None:
    usage = site.UsageStats(as_of="2026-12-24", stars=0, forks=0, release_downloads=12, pypi_last_month=None)
    pages = site.render_pages(site.Settings(domain="citeproof.usask.ca", usage=usage), ROOT / "docs" / "site")
    text = pages["usage.html"].decode()
    strip = text.split('<ul class="figures"', 1)[1].split("</ul>", 1)[0]
    tiles = re.findall(r'<span class="figure">([^<]*)</span>', strip)
    assert tiles == ["12"]
    # the zeros stay in the table of the project's figures
    assert "Stars on GitHub" in text.split('aria-labelledby="project"', 1)[1]
    nothing = site.UsageStats(as_of="2026-12-24", stars=0, forks=0, release_downloads=0)
    pages = site.render_pages(
        site.Settings(domain="citeproof.usask.ca", usage=nothing), ROOT / "docs" / "site"
    )
    assert '<ul class="figures"' not in pages["usage.html"].decode()


# ----------------------------------------------------------------------------- structured data
def _blocks(text: str) -> Iterator[dict[str, Any]]:
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', text, re.S):
        data = json.loads(block)
        assert data["@context"] == "https://schema.org"
        yield data


def _nodes(data: dict[str, Any]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = data.get("@graph", [data])
    return nodes


def test_every_structured_data_block_parses_and_claims_no_rating(
    site: ModuleType, static_bundle: dict[str, bytes], server_bundle: dict[str, bytes]
) -> None:
    required = {
        "WebSite": {"@id", "name"},
        "SoftwareApplication": {"@id", "name", "description", "softwareVersion", "datePublished", "url"},
        "TechArticle": {"@id", "headline", "description", "url", "author"},
        "FAQPage": {"mainEntity"},
        "BreadcrumbList": {"itemListElement"},
        "Person": {"@id", "name", "url"},
    }
    found: set[str] = set()
    for bundle in (static_bundle, server_bundle):
        for name, data in bundle.items():
            if not name.endswith(".html"):
                continue
            text = data.decode("utf-8")
            assert "aggregateRating" not in text and '"review"' not in text, name
            for block in _blocks(text):
                for node in _nodes(block):
                    kind = node["@type"]
                    found.add(kind)
                    missing = required.get(kind, set()) - set(node)
                    assert not missing, (name, kind, missing)
    assert {"WebSite", "SoftwareApplication", "TechArticle", "FAQPage", "BreadcrumbList"} <= found
    home = json.loads(server_bundle["site.json"])["home_json_ld"]
    assert "aggregateRating" not in json.dumps(home) and '"review"' not in json.dumps(home)


def test_the_first_publication_date_is_fixed(site: ModuleType, tmp_path: Path) -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    dates = re.findall(r"^## \d+(?:\.\d+)+ \((\d{4}-\d{2}-\d{2})\)", changelog, re.M)
    assert site.first_release_date(ROOT) == min(dates)
    software = site.software_application(site.Settings(domain="citeproof.usask.ca"), ROOT)
    assert software["datePublished"] == min(dates)
    # a newer release heading does not move it
    (tmp_path / "CHANGELOG.md").write_text("## 9.9.9 (2099-01-01)\n\n" + changelog, encoding="utf-8")
    assert site.first_release_date(tmp_path) == min(dates)


def test_quick_start_and_ci_are_technical_articles(static_bundle: dict[str, bytes]) -> None:
    for name in ("quick-start.html", "ci.html"):
        kinds = [n["@type"] for b in _blocks(static_bundle[name].decode()) for n in _nodes(b)]
        assert "TechArticle" in kinds, name


# ----------------------------------------------------------------------------- the bar
def test_the_bar_of_the_website_is_the_shared_bar(site: ModuleType, server_bundle: dict[str, bytes]) -> None:
    for name in ("faq.html", "guides.html", "usage.html"):
        nav = server_bundle[name].decode().split('<nav class="topnav" aria-label="Site">', 1)[1]
        nav = nav.split("</nav>", 1)[0]
        labels = re.findall(r">([^<>]+)</a>", nav)
        assert labels == [label for label, _ in branding.SERVER_BAR], name
        head = (
            server_bundle[name].decode().split('<header class="site-header">', 1)[1].split("</header>", 1)[0]
        )
        assert f'<a class="button primary small" href="./">{branding.CHECK_BUTTON}</a>' in head
    assert [label for label, _ in branding.SERVER_BAR] == [
        "Guides",
        "Quick start",
        "Accuracy",
        "FAQ",
        "About",
    ]


# ----------------------------------------------------------------------------- page wording
_RULE_ID = re.compile(r"\bCP-[A-Z]+-\d{3}\b")


def test_every_rule_id_on_a_page_is_in_the_catalogue(
    site: ModuleType, static_bundle: dict[str, bytes]
) -> None:
    known = {row.rule.id for section in site.rule_sections() for row in section.rows}
    assert len(known) > 50
    for name, data in static_bundle.items():
        if name.endswith(".html"):
            for rule_id in set(_RULE_ID.findall(data.decode("utf-8"))):
                assert rule_id in known, (name, rule_id)


def test_no_page_names_people_as_counted(
    static_bundle: dict[str, bytes], server_bundle: dict[str, bytes]
) -> None:
    for bundle in (static_bundle, server_bundle):
        text = _text(bundle["usage.html"].decode())
        for phrase in ("people used", "users used", "researchers used", "researchers have used"):
            assert phrase not in text.lower(), phrase


# ----------------------------------------------------------------------------- guides (0.2.2)
def _browser_folder(tmp: Path) -> Path:
    (tmp / "index.html").write_text(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Browser</title></head>'
        '<body><a href="../">Home</a></body></html>\n',
        encoding="utf-8",
    )
    return tmp


@pytest.mark.parametrize("layout", ["static", "server"])
def test_the_reference_list_steps_are_one_item_each(site: ModuleType, tmp_path: Path, layout: str) -> None:
    settings = site.resolve_settings(
        domain=None,
        repository=None,
        browser=str(_browser_folder(tmp_path)),
        environ={},
        layout=site.LAYOUT_SERVER if layout == "server" else site.LAYOUT_STATIC,
    )
    pages = site.render_pages(settings, ROOT / "docs" / "site")
    text = pages["reference-lists.html"].decode()
    steps = text.split('id="steps"', 1)[1].split("</ol>", 1)[0]
    items = re.findall(r"<li>(.*?)</li>", steps, re.S)
    assert len(items) == 5, items
    assert _text(items[1]).startswith("Paste the list")
    assert "2." not in _text(items[0])


def test_the_style_table_is_what_doi_only_styles_says(
    site: ModuleType, static_bundle: dict[str, bytes]
) -> None:
    from citeproof.core.refparse.reasons import DOI_ONLY_STYLES

    text = static_bundle["reference-lists.html"].decode()
    assert f"<strong>{branding.FULL_CHECK_HINT}</strong>" in text
    section = text.split('id="styles-and-what-is-checked"', 1)[1].split("</table>", 1)[0]
    rows = re.findall(r"<tr>\s*<td>([^<]+)</td>.*?<td>([^<]+)</td>\s*</tr>", section, re.S)
    got = dict(rows)
    for name in ("Harvard", "Chicago author-date", "Chicago notes-bibliography", "MLA"):
        assert got[name] == "In full", name
    for name in ("APA", "IEEE", "Vancouver", "ACM", "Springer", "Elsevier"):
        assert got[name] == "By DOI only", name
    for style in ("apa", "ieee", "vancouver", "acm", "lncs", "elsevier-num", "elsevier-harv"):
        assert style in DOI_ONLY_STYLES and site.style_check(style) == "By DOI only"
    for style in ("harvard", "chicago", "mla"):
        assert style not in DOI_ONLY_STYLES and site.style_check(style) == "In full"
    with pytest.raises(site.SiteError):
        site.style_check("no-such-style")
    assert "not yet used to look the reference up" in _text(text)


def test_the_submission_rules_are_built_in_with_their_titles(
    site: ModuleType, static_bundle: dict[str, bytes]
) -> None:
    spec = (ROOT / "RULE_SPECIFICATION.md").read_text(encoding="utf-8")
    titles = dict(re.findall(r"^\| (CP-[A-Z]+-\d{3}) \| ([^|(]+?) \(`", spec, re.M))
    assert 8 <= len(site.SUBMISSION_RULES) <= 10
    for rule_id, title in site.SUBMISSION_RULES:
        assert titles[rule_id] == title, rule_id
    rules = static_bundle["rules.html"].decode()
    block = rules.split('id="before-a-submission"', 1)[1].split("</section>", 1)[0]
    assert re.findall(r'<a href="#(CP-[A-Z]+-\d{3})">', block) == [r for r, _ in site.SUBMISSION_RULES]


def test_the_venue_policies_are_dated_sourced_and_claim_no_endorsement(
    static_bundle: dict[str, bytes],
) -> None:
    text = static_bundle["fake-references.html"].decode()
    section = text.split('id="some-computer-science-venues-now-check-references"', 1)[1].split(
        "</section>", 1
    )[0]
    for source in (
        "https://blog.iclr.cc/2025/11/19/iclr-2026-response-to-llm-generated-papers-and-reviews/",
        "https://icml.cc/Conferences/2027/PeerReviewEthics",
        "https://blog.neurips.cc/2026/12/04/reflections-on-the-neurips-2026-position-paper-track/",
    ):
        assert f'href="{source}"' in section, source
    flat = _text(section)
    assert "none of these venues uses or endorses CiteProof" in flat
    assert re.search(r"read on \d{1,2} \w+ \d{4}", flat)
    assert "Check a reference by hand" in _text(text) and "Checking a paper you review" in _text(text)


def test_guides_and_faq_cover_the_computer_science_questions(static_bundle: dict[str, bytes]) -> None:
    guides = _text(static_bundle["guides.html"].decode())
    assert "Before you submit a paper" in guides
    faq = _text(static_bundle["faq.html"].decode())
    for question in (
        "Does it find the published version of my arXiv citation?",
        "Does it check ICLR, NeurIPS and ICML papers that have no DOI?",
        "Can I check a paper I am reviewing without uploading it?",
        "Which styles of a pasted list get a full check?",
    ):
        assert question in faq, question
    assert "has not been measured" in faq
    dois = _text(static_bundle["check-dois.html"].decode())
    assert "Many ICLR, NeurIPS and ICML papers have no DOI and no such link" in dois
    assert (
        "DBLP"
        not in dois.split("arXiv preprints that have a published version", 1)[1].split(
            "Where corrections", 1
        )[0]
    )


def test_the_version_is_never_hard_coded_on_the_accuracy_page(static_bundle: dict[str, bytes]) -> None:
    text = _text(static_bundle["accuracy.html"].decode())
    assert "in version 0.2.0." not in text and "in versions 0.2.0 and 0.2.1" not in text
    assert "In this version" in text
    assert "108 of 204" in text and "OpenAlex API key" in text


# ----------------------------------------------------------------------------- technical SEO
def test_robots_keeps_every_snapshot_address_out(site: ModuleType, server_bundle: dict[str, bytes]) -> None:
    robots = server_bundle["robots.txt"].decode()
    assert re.search(r"^Disallow: /snapshots$", robots, re.M)


def test_a_change_to_the_shared_frame_does_not_move_every_lastmod(site: ModuleType) -> None:
    for page in site.PAGES:
        sources = site.page_sources(page)
        assert "docs/site/templates/base.html.j2" not in sources, page.file
        assert "docs/site/templates/_macros.html.j2" not in sources, page.file


def test_the_server_build_loads_the_checkers_own_fonts(
    server_bundle: dict[str, bytes], static_bundle: dict[str, bytes]
) -> None:
    assert not [name for name in server_bundle if name.startswith("fonts/") or name == "assets/fonts.css"]
    for name, data in server_bundle.items():
        if name.endswith(".html") and not name.startswith("browser/"):
            text = data.decode()
            assert 'href="static/css/fonts.css"' in text, name
            assert not re.search(r'(?:href|src)="(?:\.\./|/)?fonts/', text), name
    assert "fonts/archivo-latin.woff2" in static_bundle


# ----------------------------------------------------------------------------- Markdown copies
def _numbered_lists(text: str) -> list[list[int]]:
    """The numbers of each top-level numbered list of a Markdown text (a list ends at a line
    that is neither an item, an indented continuation nor blank)."""
    lists: list[list[int]] = []
    current: list[int] | None = None
    for line in text.splitlines():
        item = re.match(r"(\d+)\.(?: |$)", line)
        if item:
            if current is None:
                current = []
                lists.append(current)
            current.append(int(item.group(1)))
        elif line.startswith(" ") or not line.strip():
            continue
        else:
            current = None
    return lists


def test_every_numbered_list_of_the_markdown_copies_runs_from_one(server_bundle: dict[str, bytes]) -> None:
    """A step with a code block keeps its number and its code stays under it (the copies that
    answer engines read must not scramble a procedure)."""
    checked = 0
    for name, data in server_bundle.items():
        if not (name.endswith(".md") or name == "llms-full.txt"):
            continue
        for numbers in _numbered_lists(data.decode("utf-8")):
            assert numbers == list(range(1, len(numbers) + 1)), (name, numbers)
            checked += 1
    assert checked >= 5
    retracted = server_bundle["retracted-references.html.md"].decode("utf-8")
    steps = retracted.split("## Steps", 1)[1].split("\n## ", 1)[0]
    assert re.search(r"\n2\. Or install CiteProof .*:\n   ```\n   # once", steps), steps


def test_a_server_build_has_a_markdown_copy_of_about(server_bundle: dict[str, bytes]) -> None:
    """/about is a page of the checker: the build writes its Markdown copy from the same
    sources (identity, how to cite), and llms.txt and llms-full.txt include it."""
    about = server_bundle["about.md"].decode("utf-8")
    assert about.startswith("# About CiteProof\n")
    assert branding.IDENTITY in about
    assert "## How to cite" in about and "@software{roy_citeproof_" in about
    assert "privacy.html#counting-on-this-website" in about
    assert "<!--citeproof:" not in about and "This server counts" not in about
    assert "/about.md):" in server_bundle["llms.txt"].decode("utf-8")
    full = server_bundle["llms-full.txt"].decode("utf-8")
    assert "# About CiteProof" in full and full.index("# About CiteProof") < full.index("## How to cite") + 1


def test_a_static_build_has_no_about_copy(static_bundle: dict[str, bytes]) -> None:
    assert "about.md" not in static_bundle


def test_the_paste_results_link_names_a_heading_of_the_evaluation(site: ModuleType) -> None:
    """The accuracy page links the latest held-out test of pasted lists by its GitHub anchor."""
    evaluation = (ROOT / "EVALUATION.md").read_text(encoding="utf-8")
    anchors = {
        "#" + re.sub(r"[^\w\- ]", "", line[4:].strip().lower()).replace(" ", "-")
        for line in evaluation.splitlines()
        if line.startswith("### ")
    }
    assert site.EVALUATION_PASTE_ANCHOR in anchors
    assert site.EVALUATION_PASTE_ANCHOR.startswith("#1332-")
