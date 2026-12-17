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

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
DOMAIN = "citeproof.palashroy.me"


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
        assert "https://citeproof.palashroy.me" not in page.split("<body>")[0], name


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


def test_software_application_structured_data(domain_bundle: dict[str, bytes]) -> None:
    (data,) = _ld(domain_bundle["index.html"].decode())
    assert data["@context"] == "https://schema.org"
    assert data["@type"] == "SoftwareApplication"
    assert data["name"] == "CiteProof"
    assert data["applicationCategory"] == "EducationalApplication"
    assert "Windows" in str(data["operatingSystem"]) and "browser" in str(data["operatingSystem"])
    assert data["offers"] == {"@type": "Offer", "price": "0", "priceCurrency": "USD"}
    assert data["license"] == "https://opensource.org/licenses/MIT"
    assert data["isAccessibleForFree"] is True
    assert data["url"] == f"https://{DOMAIN}/"
    assert data["downloadUrl"] == "https://github.com/example-owner/citeproof/releases/latest"


def test_faq_page_structured_data_matches_the_questions(domain_bundle: dict[str, bytes]) -> None:
    page = domain_bundle["faq.html"].decode()
    (data,) = _ld(page)
    assert data["@type"] == "FAQPage"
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
    # only the home page and the FAQ carry structured data
    for name, other in _pages(domain_bundle).items():
        if name not in {"index.html", "faq.html"}:
            assert not _ld(other), name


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
    assert "lastmod" not in sitemap  # no build dates
    robots = domain_bundle["robots.txt"].decode()
    assert "User-agent: *" in robots and "Allow: /" in robots
    assert robots.endswith(f"Sitemap: https://{DOMAIN}/sitemap.xml\n")


def test_sitemap_lists_the_browser_edition_when_included(full_bundle: dict[str, bytes]) -> None:
    assert "<loc>https://citeproof.example.org/browser/</loc>" in full_bundle["sitemap.xml"].decode()


def test_not_found_page(domain_bundle: dict[str, bytes], default_bundle: dict[str, bytes]) -> None:
    page = domain_bundle["404.html"].decode()
    assert _meta(page, "robots") == ["noindex"]
    assert 'rel="canonical"' not in page
    # served at any depth, so every site link is absolute on the site's own domain
    hrefs = re.findall(r'(?:href|src)="([^"#][^"]*)"', page)
    own = [h for h in hrefs if not h.startswith("https://github.com/")]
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


TAGLINE = re.compile(
    r'<p class="tagline[^"]*">Made with <span aria-hidden="true">&#x2665;&#xFE0E;</span>'
    r'<span class="visually-hidden">love</span> for researchers around the world</p>'
)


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
    """The owner's to-do list for going live is a repository document, not a public page."""
    text = (ROOT / "docs" / "publishing.md").read_text(encoding="utf-8")
    for needle in (
        "CNAME",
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
