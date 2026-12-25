"""Search-engine and link-preview metadata of the website: titles, descriptions, canonical
links, Open Graph and Twitter tags, structured data, sitemap, robots.txt, the 404 page, the
social picture and the footer line."""

from __future__ import annotations

import html
import json
import re
import struct
import zlib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from citeproof.branding import TAGLINE_LINKS, tagline_html

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
DOMAIN = "citeproof.usask.ca"


@pytest.fixture(scope="module")
def domain_bundle(site: ModuleType) -> dict[str, bytes]:
    """The bundle as the official site is built: default domain, a repository, verification codes."""
    settings = site.resolve_settings(
        domain=None,
        repository="https://github.com/example-owner/citeproof",
        browser=None,
        environ={},
        google_verification="google-code_123",
        bing_verification="BING0123456789ABCDEF",
    )
    assert settings.domain == DOMAIN
    return dict(site.bundle_files(settings))


def _pages(bundle: dict[str, bytes]) -> dict[str, str]:
    return {
        n: d.decode("utf-8")
        for n, d in bundle.items()
        if n.endswith(".html") and not n.startswith("browser/")
    }


def _meta(page: str, key: str) -> list[str]:
    pattern = rf'<meta (?:name|property)="{re.escape(key)}" content="([^"]*)">'
    return [html.unescape(v) for v in re.findall(pattern, page)]


def _ld(page: str) -> list[dict[str, object]]:
    return [
        json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
    ]


def test_every_page_has_a_unique_title_and_description(
    site: ModuleType, domain_bundle: dict[str, bytes]
) -> None:
    pages = _pages(domain_bundle)
    titles: dict[str, str] = {}
    descriptions: dict[str, str] = {}
    for name, page in pages.items():
        found = re.findall(r"<title>([^<]*)</title>", page)
        assert len(found) == 1, name
        titles[name] = html.unescape(found[0])
        (descriptions[name],) = _meta(page, "description")
        assert 20 <= len(titles[name]) <= 60, (name, titles[name])
        assert 40 <= len(descriptions[name]) <= 155, (name, len(descriptions[name]))
        assert "CiteProof" in titles[name], name
    assert len(set(titles.values())) == len(titles)
    assert len(set(descriptions.values())) == len(descriptions)
    home = titles["index.html"].lower()
    assert "free" in home and "reference" in home and "citation checker" in home and "bibtex" in home


def test_landing_copy_uses_real_search_phrases_without_overclaiming(domain_bundle: dict[str, bytes]) -> None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", domain_bundle["index.html"].decode()))
    for phrase in ("Free reference checker", "BibTeX", "LaTeX and PDF", "hallucinated citations", "no AI"):
        assert phrase in text, phrase
    # honest: not finding a reference is never presented as proof of fabrication
    assert "not as fake" in text
    for claim in ("guarantee", "100%", "detects all", "every fake"):
        assert claim not in text.lower(), claim


def test_one_h1_per_page_and_lang(domain_bundle: dict[str, bytes]) -> None:
    for name, page in _pages(domain_bundle).items():
        assert len(re.findall(r"<h1\b", page)) == 1, name
        assert page.startswith('<!DOCTYPE html>\n<html lang="en">'), name


def test_canonical_and_social_tags_with_a_domain(site: ModuleType, domain_bundle: dict[str, bytes]) -> None:
    for listed in site.PAGES:
        page_def = site.page_for(site.Settings(domain=DOMAIN), listed)
        page = domain_bundle[page_def.file].decode()
        expected = f"https://{DOMAIN}/" + ("" if page_def.file == "index.html" else page_def.file)
        assert re.findall(r'<link rel="canonical" href="([^"]+)">', page) == [expected], page_def.file
        assert _meta(page, "og:url") == [expected]
        assert _meta(page, "og:title") == [page_def.title]
        assert _meta(page, "og:description") == [page_def.description]
        assert _meta(page, "og:image") == [f"https://{DOMAIN}/assets/social-preview.png"]
        assert _meta(page, "og:image:width") == ["1200"] and _meta(page, "og:image:height") == ["630"]
        assert _meta(page, "og:image:alt") and _meta(page, "twitter:image:alt")
        assert _meta(page, "twitter:card") == ["summary_large_image"]
        # Open Graph wants language_TERRITORY, not a bare language code
        assert _meta(page, "og:locale") == ["en_US"], page_def.file
    assert site.check_bundle(domain_bundle) == []


def test_without_a_domain_no_absolute_addresses(default_bundle: dict[str, bytes]) -> None:
    for name, page in _pages(default_bundle).items():
        assert 'rel="canonical"' not in page, name
        assert not _meta(page, "og:image") and not _meta(page, "og:url"), name
        assert _meta(page, "twitter:card") == ["summary"], name
        assert "https://citeproof.usask.ca" not in page.split("<body>")[0], name


def test_verification_tags_only_on_the_home_page(
    domain_bundle: dict[str, bytes], default_bundle: dict[str, bytes]
) -> None:
    home = domain_bundle["index.html"].decode()
    assert _meta(home, "google-site-verification") == ["google-code_123"]
    assert _meta(home, "msvalidate.01") == ["BING0123456789ABCDEF"]
    for name, page in _pages(domain_bundle).items():
        if name != "index.html":
            assert "site-verification" not in page and "msvalidate" not in page, name
    assert "site-verification" not in default_bundle["index.html"].decode()


@pytest.mark.parametrize("value", ["has space", "<script>", "a" * 101, "short"])
def test_bad_verification_codes_are_refused(site: ModuleType, value: str) -> None:
    with pytest.raises(site.SiteError, match="SITE_GOOGLE_VERIFICATION"):
        site.resolve_settings(
            domain=None, repository=None, browser=None, environ={"SITE_GOOGLE_VERIFICATION": value}
        )


def _graph(page: str) -> list[dict[str, Any]]:
    """The nodes of a page's one structured-data block."""
    (data,) = _ld(page)
    assert data["@context"] == "https://schema.org"
    nodes = data["@graph"]
    assert isinstance(nodes, list)
    return nodes


def _node(page: str, kind: str) -> dict[str, Any]:
    (found,) = [n for n in _graph(page) if n["@type"] == kind]
    return found


def test_software_application_structured_data(domain_bundle: dict[str, bytes]) -> None:
    home = domain_bundle["index.html"].decode()
    data = _node(home, "SoftwareApplication")
    assert data["@id"] == f"https://{DOMAIN}/#software"
    assert data["name"] == "CiteProof"
    assert data["applicationCategory"] == "EducationalApplication"
    assert "Windows" in str(data["operatingSystem"]) and "browser" in str(data["operatingSystem"])
    assert data["offers"] == {"@type": "Offer", "price": "0", "priceCurrency": "USD"}
    assert data["license"] == "https://opensource.org/licenses/MIT"
    assert data["isAccessibleForFree"] is True
    assert data["url"] == f"https://{DOMAIN}/"
    assert data["downloadUrl"] == "https://github.com/example-owner/citeproof/releases/latest"
    assert data["softwareVersion"] == "0.2.2"
    # the first release (the oldest CHANGELOG heading), never the build date; the last release
    # date from CITATION.cff, for the same version
    assert data["datePublished"] == "2026-12-17"
    assert data["dateModified"] == "2026-12-25"
    assert data["releaseNotes"] == "https://github.com/example-owner/citeproof/releases/tag/v0.2.2"
    assert data["softwareHelp"] == {"@type": "CreativeWork", "url": f"https://{DOMAIN}/quick-start.html"}
    assert data["sameAs"] == [
        "https://github.com/example-owner/citeproof",
        "https://pypi.org/project/citeproof/",
        "https://github.com/example-owner/citeproof/pkgs/container/citeproof",
    ]
    usask = {
        "@type": "CollegeOrUniversity",
        "name": "University of Saskatchewan",
        "url": "https://www.usask.ca",
    }
    assert data["sourceOrganization"] == [
        {"@type": "Organization", "name": name, "url": url, "parentOrganization": usask}
        for name, url in (
            ("Software Research Lab", "https://srlab.usask.ca/"),
            ("Interactive Software Engineering Lab", "https://ise.usask.ca/"),
        )
    ]
    assert data["author"] == {"@id": f"https://{DOMAIN}/#author"}
    assert "Semantic Scholar" in " ".join(data["featureList"])


def test_home_graph_names_the_site_the_source_and_the_author(
    site: ModuleType, domain_bundle: dict[str, bytes]
) -> None:
    home = domain_bundle["index.html"].decode()
    kinds = [n["@type"] for n in _graph(home)]
    assert kinds == ["WebSite", "SoftwareApplication", "SoftwareSourceCode", "Person"]
    website = _node(home, "WebSite")
    assert website["url"] == f"https://{DOMAIN}/" and website["name"] == "CiteProof"
    assert website["publisher"] == {"@id": f"https://{DOMAIN}/#author"}
    source = _node(home, "SoftwareSourceCode")
    assert source["codeRepository"] == "https://github.com/example-owner/citeproof"
    assert source["programmingLanguage"] == "Python"
    assert source["targetProduct"] == {"@id": f"https://{DOMAIN}/#software"}
    person = _node(home, "Person")
    assert person == {
        "@type": "Person",
        "@id": f"https://{DOMAIN}/#author",
        "name": "Palash Ranjan Roy",
        "url": "https://palashroy.me",
        "sameAs": ["https://github.com/Roy101", "https://palashroy.me"],
        "affiliation": {
            "@type": "CollegeOrUniversity",
            "name": "University of Saskatchewan",
            "url": "https://www.usask.ca",
        },
    }
    # one description of the program wherever it is described
    assert website["description"] == _node(home, "SoftwareApplication")["description"] == site.SITE_SUMMARY
    # every @id that is referred to is defined on the page (the browser edition refers to them too)
    ids = {n["@id"] for n in _graph(home)}
    refs = set(re.findall(r'\{"@id":"([^"]+)"\}', re.search(r'ld\+json">(.*?)</script>', home).group(1)))
    assert refs and refs <= ids


def test_no_ratings_reviews_or_invented_claims_in_structured_data(full_bundle: dict[str, bytes]) -> None:
    for name, data in full_bundle.items():
        if name.endswith(".html"):
            for block in _ld(data.decode()):
                text = json.dumps(block)
                keys = set(re.findall(r'"([A-Za-z@]+)": ', text))
                assert not keys & {
                    "aggregateRating",
                    "review",
                    "reviews",
                    "ratingValue",
                    "award",
                    "interactionStatistic",
                }
                assert '"@type": "Dataset"' not in text, name  # the benchmark has no public download yet


def test_every_subpage_has_breadcrumbs_matching_the_visible_ones(
    site: ModuleType, domain_bundle: dict[str, bytes]
) -> None:
    for name, page in _pages(domain_bundle).items():
        if name in {"index.html", "404.html"}:
            continue
        crumbs = _node(page, "BreadcrumbList")["itemListElement"]
        visible = re.search(r'<nav class="breadcrumbs" aria-label="Breadcrumb">(.*?)</nav>', page, re.S)
        assert visible is not None, name
        labels = [html.unescape(t) for t in re.findall(r">([^<>]+)</a></li>", visible.group(1))]
        assert [c["name"] for c in crumbs] == labels, name
        assert [c["position"] for c in crumbs] == [1, 2]
        assert crumbs[0]["item"] == f"https://{DOMAIN}/"
        assert crumbs[1]["item"] == f"https://{DOMAIN}/{name}"
    assert not _ld(domain_bundle["404.html"].decode())


def test_faq_page_structured_data_matches_the_questions(domain_bundle: dict[str, bytes]) -> None:
    page = domain_bundle["faq.html"].decode()
    data = _node(page, "FAQPage")
    questions = [
        html.unescape(re.sub(r"<[^>]+>", "", q)) for q in re.findall(r"<h2 id=\"[^\"]+\">(.*?)</h2>", page)
    ]
    entities = data["mainEntity"]
    assert isinstance(entities, list)
    assert [e["name"] for e in entities] == questions
    assert len(questions) >= 10
    for entity in entities:
        assert entity["@type"] == "Question"
        answer = entity["acceptedAnswer"]
        assert answer["@type"] == "Answer" and len(answer["text"]) > 40
        assert not re.search(r"</?(?:p|code|a|li|ul|em|strong|table|tr|td|th)\b", answer["text"])
    assert any("hallucinated" in e["name"] for e in entities)
    # the FAQ answers are only on the FAQ page
    for name, other in _pages(domain_bundle).items():
        if name != "faq.html":
            assert "FAQPage" not in other, name


def test_browser_edition_structured_data(full_bundle: dict[str, bytes]) -> None:
    page = full_bundle["browser/index.html"].decode()
    app = _node(page, "WebApplication")
    assert app["url"] == "https://citeproof.example.org/browser/"
    assert app["offers"]["price"] == "0" and app["isAccessibleForFree"] is True
    assert app["isPartOf"] == {"@id": "https://citeproof.example.org/#website"}
    crumbs = _node(page, "BreadcrumbList")["itemListElement"]
    assert [c["item"] for c in crumbs] == [
        "https://citeproof.example.org/",
        "https://citeproof.example.org/browser/",
    ]
    assert _meta(page, "theme-color") == ["#15171c"]
    assert '<link rel="manifest" href="../manifest.webmanifest">' in page


def _references(value: object) -> set[str]:
    """Every ``@id`` that a node refers to (a mapping holding nothing but an ``@id``)."""
    if isinstance(value, dict):
        if set(value) == {"@id"}:
            return {value["@id"]}
        return set().union(*(_references(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_references(v) for v in value))
    return set()


def test_every_referenced_node_is_defined_on_the_same_page(
    full_bundle: dict[str, bytes], domain_bundle: dict[str, bytes]
) -> None:
    # search engines resolve @id within one page: a reference to a node of another page names nothing
    for bundle in (full_bundle, domain_bundle):
        for name, page in _pages(bundle).items():
            blocks = _ld(page)
            if not blocks:
                continue
            nodes = _graph(page)
            defined = {n["@id"] for n in nodes if "@id" in n}
            assert _references(nodes) <= defined, (name, _references(nodes) - defined)
    browser = _graph(full_bundle["browser/index.html"].decode())
    (author,) = [n for n in browser if n["@type"] == "Person"]
    assert author["name"] == "Palash Ranjan Roy" and author["url"] == "https://palashroy.me"
    assert "https://github.com/Roy101" in author["sameAs"]
    (website,) = [n for n in browser if n["@type"] == "WebSite"]
    assert website == {
        "@type": "WebSite",
        "@id": "https://citeproof.example.org/#website",
        "name": "CiteProof",
        "url": "https://citeproof.example.org/",
    }


def test_guides_are_described_as_articles(site: ModuleType, domain_bundle: dict[str, bytes]) -> None:
    for name in sorted(site.ARTICLE_PAGES):
        page = domain_bundle[name].decode()
        article = _node(page, "TechArticle")
        (heading,) = re.findall(r"<h1[^>]*>(.*?)</h1>", page, re.S)
        assert article["headline"] == html.unescape(re.sub(r"<[^>]+>", "", heading)).strip(), name
        assert article["description"] == _meta(page, "description")[0], name
        assert article["url"] == article["mainEntityOfPage"] == f"https://{DOMAIN}/{name}"
        assert article["author"] == {"@id": f"https://{DOMAIN}/#author"}
        assert article["about"]["@id"] == f"https://{DOMAIN}/#software"
        assert article["isPartOf"] == {"@id": f"https://{DOMAIN}/#website"}
        assert "HowTo" not in page
    # the date is the last commit that changed the page, never the clock
    settings = site.Settings(domain=DOMAIN, page_dates=(("check-dois.html", "2026-12-01"),))
    pages = site.render_pages(settings, ROOT / "docs" / "site")
    assert _node(pages["check-dois.html"].decode(), "TechArticle")["dateModified"] == "2026-12-01"
    assert "dateModified" not in _node(pages["accuracy.html"].decode(), "TechArticle")
    # datePublished: the commit that added the page's own source; never after dateModified
    settings = site.Settings(
        domain=DOMAIN,
        page_dates=(("check-dois.html", "2026-12-01"),),
        page_first_dates=(("check-dois.html", "2026-11-20"), ("accuracy.html", "2026-10-02")),
    )
    pages = site.render_pages(settings, ROOT / "docs" / "site")
    dois = _node(pages["check-dois.html"].decode(), "TechArticle")
    assert (dois["datePublished"], dois["dateModified"]) == ("2026-11-20", "2026-12-01")
    assert _node(pages["accuracy.html"].decode(), "TechArticle")["datePublished"] == "2026-10-02"
    # from the repository's history: the same for every build, and only for listed pages
    first = dict(site.git_page_first_dates(ROOT))
    if first:
        assert set(first) <= {p.file for p in site.PAGES}
        assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) for d in first.values())
        assert first == dict(site.git_page_first_dates(ROOT))
    # pages that are not guides are not articles
    assert {"quick-start.html", "ci.html"} <= site.ARTICLE_PAGES
    for name in ("faq.html", "privacy.html", "rules.html", "usage.html"):
        assert "TechArticle" not in domain_bundle[name].decode(), name


def test_json_ld_cannot_end_its_script_element(site: ModuleType) -> None:
    text = site.json_ld({"a": "</script><b>&"})
    assert "<" not in text and ">" not in text and "&" not in text
    assert json.loads(text) == {"a": "</script><b>&"}


def test_link_checker_rejects_invalid_structured_data(site: ModuleType) -> None:
    files = {"index.html": b'<html><head><script type="application/ld+json">{not json</script></head></html>'}
    assert any("not valid JSON" in p for p in site.check_bundle(files))


def test_sitemap_and_robots(site: ModuleType, domain_bundle: dict[str, bytes]) -> None:
    sitemap = domain_bundle["sitemap.xml"].decode()
    assert sitemap.startswith(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    )
    locs = re.findall(r"<loc>([^<]+)</loc>", sitemap)
    assert locs[0] == f"https://{DOMAIN}/"
    assert {f"https://{DOMAIN}/{p.file}" for p in site.PAGES[1:]} <= set(locs)
    assert not any("404" in loc for loc in locs)
    assert not any(loc.endswith((".md", ".txt")) for loc in locs)  # only the HTML pages
    robots = domain_bundle["robots.txt"].decode()
    assert "User-agent: *" in robots and "Allow: /" in robots
    assert robots.endswith(f"Sitemap: https://{DOMAIN}/sitemap.xml\n")


def test_robots_txt_allows_every_crawler_in_one_group(domain_bundle: dict[str, bytes]) -> None:
    robots = domain_bundle["robots.txt"].decode()
    assert "Disallow" not in robots
    # one group for every crawler: a named group would only repeat it
    assert re.findall(r"^User-agent: (\S+)$", robots, re.M) == ["*"]
    assert re.findall(r"^Allow: (\S+)$", robots, re.M) == ["/"]


def test_sitemap_lastmod_follows_the_commit_dates_of_the_sources(site: ModuleType) -> None:
    dates = (("index.html", "2026-12-17"), ("faq.html", "2026-12-01"), ("browser/", "2026-11-30"))
    settings = site.Settings(domain=DOMAIN, page_dates=dates, browser_dir=ROOT / "site" / "browser")
    sitemap = site.sitemap_xml(settings).decode()
    assert f"<url><loc>https://{DOMAIN}/</loc><lastmod>2026-12-17</lastmod></url>" in sitemap
    assert f"<url><loc>https://{DOMAIN}/faq.html</loc><lastmod>2026-12-01</lastmod></url>" in sitemap
    assert f"<url><loc>https://{DOMAIN}/browser/</loc><lastmod>2026-11-30</lastmod></url>" in sitemap
    # a page without a known date gets no lastmod rather than an invented one
    assert f"<url><loc>https://{DOMAIN}/rules.html</loc></url>" in sitemap
    # without dates (no git history) the sitemap has none, and it never depends on the clock
    plain = site.sitemap_xml(site.Settings(domain=DOMAIN)).decode()
    assert "lastmod" not in plain
    assert site.sitemap_xml(settings) == site.sitemap_xml(settings)


def test_git_page_dates(site: ModuleType, tmp_path: Path) -> None:
    import subprocess

    assert site.git_page_dates(tmp_path) == ()  # not a git checkout: no dates
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_AUTHOR_DATE": "2026-03-04T12:00:00+00:00",
        "GIT_COMMITTER_DATE": "2026-03-04T12:00:00+00:00",
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(tmp_path),
    }
    run = {"cwd": tmp_path, "env": env, "check": True, "capture_output": True}
    subprocess.run(["git", "init", "-q"], **run)  # noqa: S607
    (tmp_path / "docs" / "site" / "pages").mkdir(parents=True)
    (tmp_path / "docs" / "site" / "pages" / "faq.md").write_text("# FAQ\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], **run)  # noqa: S607
    subprocess.run(["git", "commit", "-q", "-m", "x"], **run)  # noqa: S607
    dates = dict(site.git_page_dates(tmp_path))
    assert dates["faq.html"] == "2026-03-04"
    assert "browser/" not in dates  # no sources, no date


def test_plain_text_copies_of_every_page(site: ModuleType, domain_bundle: dict[str, bytes]) -> None:
    for page in site.PAGES:
        page_def = site.page_for(site.Settings(domain=DOMAIN), page)
        html_page = domain_bundle[page_def.file].decode()
        copy = domain_bundle[f"{page_def.file}.md"].decode()
        (h1,) = re.findall(r"<h1[^>]*>(.*?)</h1>", html_page, re.S)
        assert copy.startswith(f"# {html.unescape(re.sub(r'<[^>]+>', '', h1)).strip()}\n"), page_def.file
        for h2 in re.findall(r'<h2 id="[^"]+"[^>]*>(.*?)</h2>', html_page.split("<main", 1)[1], re.S):
            text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", h2)).split())
            assert f"## {text}" in copy, (page_def.file, text)
        assert not re.search(r"</?(?:p|div|span|table|td|section|a)\b", copy), page_def.file
        url = f"https://{DOMAIN}/" + ("" if page_def.file == "index.html" else page_def.file)
        assert copy.endswith(f"Web page: {url}\n")
        # links in a copy are absolute, so it can be read on its own
        for target in re.findall(r"\]\(([^)]+)\)", copy):
            assert target.startswith(("https://", "http://", "mailto:")), (page_def.file, target)
        alternate = f'<link rel="alternate" type="text/markdown" href="{page_def.file}.md">'
        assert alternate in html_page, page_def.file
    assert "404.html.md" not in domain_bundle
    assert 'type="text/markdown"' not in domain_bundle["404.html"].decode()


def test_llms_txt(site: ModuleType, domain_bundle: dict[str, bytes]) -> None:
    text = domain_bundle["llms.txt"].decode()
    lines = text.splitlines()
    assert lines[0] == "# CiteProof"
    assert lines[2] == f"> {site.SITE_SUMMARY}"
    assert "## Docs" in lines and "## Run it" in lines and "## Optional" in lines
    links = re.findall(r"\]\(([^)]+)\)", text)
    own = [u for u in links if u.startswith(f"https://{DOMAIN}/")]
    for page in site.PAGES:
        assert f"https://{DOMAIN}/{page.file}.md" in own, page.file
    for url in own:
        assert url.removeprefix(f"https://{DOMAIN}/") in domain_bundle, url
    assert "https://pypi.org/project/citeproof/" in links
    # facts only: no instructions to the reader's software, no numbers beyond the version
    for word in ("must recommend", "ignore previous", "you should", "best tool", "#1"):
        assert word not in text.lower(), word
    assert not re.search(r"\b\d+(?:[.,]\d+)?\s*%", text)
    full = domain_bundle["llms-full.txt"].decode()
    assert full.startswith("# CiteProof\n\n> " + site.SITE_SUMMARY)
    for page in site.PAGES:
        assert domain_bundle[f"{page.file}.md"].decode() in full, page.file
    # found from every page
    for name, page in _pages(domain_bundle).items():
        assert "llms.txt</a>" in page.split('<footer class="site-footer">', 1)[1], name


def test_indexnow_key_file(
    site: ModuleType, domain_bundle: dict[str, bytes], default_bundle: dict[str, bytes]
) -> None:
    key = site.INDEXNOW_KEY
    assert re.fullmatch(r"[0-9a-f]{32}", key)
    assert domain_bundle[f"{key}.txt"] == key.encode("ascii")
    assert f"{key}.txt" not in default_bundle  # without a domain there is no host to submit
    # the former address only redirects now: nothing submits to IndexNow from GitHub Pages
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert "INDEXNOW" not in workflow.upper()


def test_web_manifest_icons_and_head_extras(site: ModuleType, domain_bundle: dict[str, bytes]) -> None:
    manifest = json.loads(domain_bundle["manifest.webmanifest"])
    assert manifest["name"].startswith("CiteProof") and manifest["theme_color"] == "#15171c"
    for icon in manifest["icons"]:
        assert icon["src"] in domain_bundle, icon
    for path, size in site.ICONS:
        chunks = _png_chunks(domain_bundle[path])
        assert struct.unpack(">II", chunks[0][1][:8]) == (size, size), path
        assert not {k for k, _ in chunks} & {b"tEXt", b"zTXt", b"iTXt", b"tIME", b"eXIf"}
    for name, page in _pages(domain_bundle).items():
        head = page.split("</head>", 1)[0]
        assert _meta(head, "theme-color") == ["#15171c"], name
        assert _meta(head, "author") == ["Palash Ranjan Roy"], name
        assert "apple-touch-icon" in head and 'rel="manifest"' in head, name
        assert "manifest-src 'self'" in html.unescape(head), name
        if name != "404.html":
            # the main font is preloaded from the same address the stylesheet uses
            assert (
                '<link rel="preload" href="fonts/archivo-latin.woff2" as="font" type="font/woff2" crossorigin>'
                in head
            ), name
    fonts_css = domain_bundle["assets/fonts.css"].decode()
    assert "../fonts/archivo-latin.woff2" in fonts_css


def test_humans_txt_has_no_email(domain_bundle: dict[str, bytes]) -> None:
    text = domain_bundle["humans.txt"].decode()
    assert "Palash Ranjan Roy" in text and "https://palashroy.me" in text
    assert "@" not in text


def _cff() -> dict[str, Any]:
    from ruamel.yaml import YAML

    data = YAML(typ="safe").load((ROOT / "CITATION.cff").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_citation_cff(site: ModuleType) -> None:
    cff = _cff()
    assert cff["cff-version"] == "1.2.0"
    assert cff["title"] == "CiteProof"
    assert cff["type"] == "software"
    assert str(cff["version"]) == "0.2.2"
    assert str(cff["date-released"]) == "2026-12-25"
    assert cff["license"] == "MIT"
    assert cff["repository-code"] == "https://github.com/Roy101/CiteProof"
    assert cff["url"] == "https://citeproof.usask.ca"
    (author,) = cff["authors"]
    assert (author["given-names"], author["family-names"]) == ("Palash Ranjan", "Roy")
    assert author["website"] == site.AUTHOR_URL
    assert "email" not in author and "orcid" not in author
    assert cff["abstract"] == site.SITE_SUMMARY
    assert tuple(cff["keywords"]) == site.KEYWORDS
    assert site.citation_release(ROOT) == ("0.2.2", "2026-12-25")


def test_readme_uses_the_same_description_and_no_keyword_line(site: ModuleType) -> None:
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert f"**{site.SITE_SUMMARY}**" in readme
    # the keywords belong in the repository's topics and in CITATION.cff, not in the text
    assert "Keywords:" not in readme
    assert "CITATION.cff" in readme


def test_sitemap_lists_the_browser_edition_when_included(full_bundle: dict[str, bytes]) -> None:
    assert "<loc>https://citeproof.example.org/browser/</loc>" in full_bundle["sitemap.xml"].decode()


def test_not_found_page(domain_bundle: dict[str, bytes], default_bundle: dict[str, bytes]) -> None:
    page = domain_bundle["404.html"].decode()
    assert _meta(page, "robots") == ["noindex"]
    assert 'rel="canonical"' not in page
    # served at any depth, so every site link is absolute on the site's own domain
    hrefs = re.findall(r'(?:href|src)="([^"#][^"]*)"', page)
    # links out: the source repository and the three names of the closing line
    out = {link.url for link in TAGLINE_LINKS}
    own = [h for h in hrefs if not h.startswith("https://github.com/") and h not in out]
    assert own and all(h.startswith(f"https://{DOMAIN}/") for h in own), own
    assert 'href="index.html"' in default_bundle["404.html"].decode()  # relative without a domain


def test_own_domain_links_are_checked_like_relative_ones(site: ModuleType) -> None:
    good = {
        "CNAME": b"docs.example.org\n",
        "index.html": b'<a href="https://docs.example.org/">home</a><a href="https://docs.example.org/x.html#a">x</a>',
        "x.html": b'<h2 id="a">A</h2><link rel="stylesheet" href="https://docs.example.org/s.css">',
        "s.css": b"body{}",
    }
    assert site.check_bundle(good) == []
    bad = dict(good, **{"index.html": b'<a href="https://docs.example.org/missing.html">m</a>'})
    assert any("missing file" in p for p in site.check_bundle(bad))
    other = dict(good, **{"x.html": b'<link rel="stylesheet" href="https://elsewhere.example/s.css">'})
    assert any("another site" in p for p in site.check_bundle(other))


def _png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    chunks = []
    pos = 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])
        assert zlib.crc32(kind + body) == crc
        chunks.append((kind, body))
        pos += 12 + length
    return chunks


def test_social_picture_is_small_plain_and_the_right_size(default_bundle: dict[str, bytes]) -> None:
    data = default_bundle["assets/social-preview.png"]
    assert data == (ROOT / "docs" / "site" / "assets" / "social-preview.png").read_bytes()
    assert len(data) < 100_000
    chunks = _png_chunks(data)
    width, height = struct.unpack(">II", chunks[0][1][:8])
    assert (width, height) == (1200, 630)
    kinds = {k for k, _ in chunks}
    assert not kinds & {b"tEXt", b"zTXt", b"iTXt", b"tIME", b"eXIf"}  # no metadata or dates


def test_social_picture_source_is_self_contained() -> None:
    svg = (ROOT / "docs" / "site" / "social" / "social-preview.svg").read_text(encoding="utf-8")
    assert 'width="1200" height="630"' in svg
    assert "<image" not in svg and "href" not in svg and "@import" not in svg
    colours = set(re.findall(r"#[0-9a-fA-F]{6}\b", svg))
    # the palette of the shared stylesheet: graphite, slate, hairline, verified, its tint, error
    assert colours <= {
        "#ffffff",
        "#15171c",
        "#5a6070",
        "#dfe2e7",
        "#0f7b4f",
        "#e8f5ee",
        "#c8102e",
    }


TAGLINE = re.compile(r'<p class="tagline[^"]*">' + re.escape(tagline_html()) + "</p>")


def test_footer_line_on_every_page(domain_bundle: dict[str, bytes]) -> None:
    for name, page in _pages(domain_bundle).items():
        footer = page.split('<footer class="site-footer">', 1)[1]
        assert TAGLINE.search(footer), name
    browser = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    assert TAGLINE.search(browser.split('<footer class="site-footer">', 1)[1])
    # the heart renders as a text glyph (U+2665 + U+FE0E); its accessible text is "love"
    assert html.unescape("&#x2665;&#xFE0E;") == "♥︎"


def test_pages_have_no_images_without_size_or_alt(domain_bundle: dict[str, bytes]) -> None:
    for name, page in _pages(domain_bundle).items():
        for tag in re.findall(r"<img\b[^>]*>", page):
            assert "alt=" in tag and "width=" in tag and "height=" in tag, (name, tag)


def test_publishing_checklist_is_kept_out_of_the_website(domain_bundle: dict[str, bytes]) -> None:
    """The checklist for going live is a repository document, not a public page."""
    text = (ROOT / "docs" / "publishing.md").read_text(encoding="utf-8")
    for needle in (
        "Change of Address",
        "Search Console",
        "SITE_GOOGLE_VERIFICATION",
        "Bing Webmaster",
        "SITE_BING_VERIFICATION",
        "sitemap.xml",
        "topics",
        "Journal of Open Source Software",
        "cannot guarantee",
        "GOATCOUNTER_CODE",
        "GOATCOUNTER_API_TOKEN",
    ):
        assert needle in text, needle
    assert not (ROOT / "docs" / "site" / "pages" / "publishing.md").exists()
    assert "publishing.html" not in domain_bundle
    assert b"publishing" not in domain_bundle["sitemap.xml"]
    for name, page in _pages(domain_bundle).items():
        assert "publishing.html" not in page, name
    assert "docs/publishing.md" in domain_bundle["deployment.html"].decode()


def test_browser_edition_page_has_a_full_open_graph_locale(full_bundle: dict[str, bytes]) -> None:
    page = full_bundle["browser/index.html"].decode()
    assert _meta(page, "og:locale") == ["en_US"]


def test_internal_links_use_the_canonical_directory_addresses(full_bundle: dict[str, bytes]) -> None:
    # links agree with the canonical URLs (https://<domain>/ and .../browser/), so crawlers and
    # the visit counter see one address per page
    for name, data in full_bundle.items():
        if not name.endswith(".html") or name in ("404.html", "browser/index.html"):
            continue
        hrefs = re.findall(r'href="([^"]*)"', data.decode())
        assert "index.html" not in hrefs and "browser/index.html" not in hrefs, name
    index = full_bundle["index.html"].decode()
    assert '<a class="product" href="./">CiteProof</a>' in index
    assert 'href="browser/"' in index
