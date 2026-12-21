"""The website bundle: pages, settings (domain, repository, browser edition), determinism and
the output-folder safety rules."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration


def test_default_bundle_has_every_page_and_asset(site: ModuleType, default_bundle: dict[str, bytes]) -> None:
    for page in (*site.PAGES, site.NOT_FOUND):
        assert page.file in default_bundle, page.file
    for name in (
        "assets/citeproof.css",
        "assets/site.css",
        "assets/fonts.css",
        "fonts/archivo-latin.woff2",
        "fonts/OFL-Archivo.txt",
        "assets/favicon.svg",
        "assets/social-preview.png",
        ".nojekyll",
        ".htaccess",
        "robots.txt",
    ):
        assert name in default_bundle, name
    # without a domain: no CNAME, no sitemap (it needs absolute addresses)
    assert "CNAME" not in default_bundle
    assert "sitemap.xml" not in default_bundle
    assert not any(name.startswith("browser/") for name in default_bundle)


def test_default_bundle_passes_the_link_checker(site: ModuleType, default_bundle: dict[str, bytes]) -> None:
    assert site.check_bundle(default_bundle) == []


def test_full_bundle_passes_the_link_checker(site: ModuleType, full_bundle: dict[str, bytes]) -> None:
    assert site.check_bundle(full_bundle) == []


def test_shared_stylesheet_is_the_web_ui_one(default_bundle: dict[str, bytes]) -> None:
    root = Path(__file__).resolve().parents[3]
    shared = root / "src" / "citeproof" / "web" / "static" / "css" / "citeproof.css"
    assert default_bundle["assets/citeproof.css"] == shared.read_bytes()


def test_build_is_byte_identical(site: ModuleType, default_bundle: dict[str, bytes]) -> None:
    assert site.bundle_files(site.Settings()) == default_bundle


def test_written_bundle_matches_and_rebuilds(site: ModuleType, tmp_path: Path) -> None:
    out = tmp_path / "site"
    first = site.build(site.Settings(), out)
    assert site.read_bundle(out) == first
    second = site.build(site.Settings(), out)  # replacing an earlier build is allowed
    assert site.read_bundle(out) == second == first


def test_domain_writes_cname(full_bundle: dict[str, bytes]) -> None:
    assert full_bundle["CNAME"] == b"citeproof.example.org\n"


def test_domain_changes_only_absolute_addresses(site: ModuleType, default_bundle: dict[str, bytes]) -> None:
    """A domain adds CNAME, the sitemap and absolute addresses in the page heads; the page
    bodies, links between pages and every other file stay the same."""
    with_domain = site.bundle_files(site.Settings(domain="docs.example.net"))
    assert with_domain.pop("CNAME") == b"docs.example.net\n"
    assert "https://docs.example.net/quick-start.html" in with_domain.pop("sitemap.xml").decode()
    assert with_domain.pop("robots.txt").endswith(b"Sitemap: https://docs.example.net/sitemap.xml\n")
    # the IndexNow key names the host, so it is published only with a domain
    assert with_domain.pop(f"{site.INDEXNOW_KEY}.txt") == site.INDEXNOW_KEY.encode()
    assert set(with_domain) == set(default_bundle) - {"robots.txt"}
    for name, data in with_domain.items():
        if name.endswith(".html.md") or name.startswith("llms"):
            # the plain-text copies use absolute addresses when there is a domain
            assert b"https://docs.example.net/" in data, name
        elif not name.endswith(".html"):
            assert data == default_bundle[name], name
        elif name != "404.html":  # the 404 page uses absolute links with a domain
            body = data.decode().split("<body>", 1)[1]
            assert body == default_bundle[name].decode().split("<body>", 1)[1], name


def test_browser_edition_copied_unchanged_and_linked(full_bundle: dict[str, bytes]) -> None:
    assert full_bundle["browser/pkg/core.wasm"] == b"\x00asm\x01\x00\x00\x00"
    assert "browser/app.js" in full_bundle
    index = full_bundle["index.html"].decode()
    assert 'href="browser/"' in index
    # the home page's own paste box is the way in; every other page keeps the bar's chip
    assert "Open in browser" not in index
    assert "Open in browser" in full_bundle["quick-start.html"].decode()
    assert "not part of this build" not in index


def test_missing_browser_edition_is_said_plainly(default_bundle: dict[str, bytes]) -> None:
    index = default_bundle["index.html"].decode()
    assert 'href="browser/' not in index
    assert "The browser edition is not part of this build" in index
    for name, data in default_bundle.items():
        if name.endswith(".html"):
            assert 'href="browser/' not in data.decode(), name


def test_repository_links(full_bundle: dict[str, bytes]) -> None:
    quick = full_bundle["quick-start.html"].decode()
    assert "https://github.com/Example-Owner/CiteProof/releases/latest" in quick
    assert "ghcr.io/example-owner/citeproof" in quick  # image names are lower case
    assert "https://github.com/Example-Owner/CiteProof/releases/latest/download/compose.yaml" in quick
    assert 'href="https://github.com/Example-Owner/CiteProof"' in full_bundle["index.html"].decode()


def test_without_repository_no_repository_links(default_bundle: dict[str, bytes]) -> None:
    for name, data in default_bundle.items():
        if name.endswith(".html"):
            assert 'href="https://github.com/' not in data.decode(), name


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("  ", None),
        ("citeproof.example.org", "citeproof.example.org"),
        ("CiteProof.Example.ORG.", "citeproof.example.org"),
        ("docs.my-site.co.uk", "docs.my-site.co.uk"),
        ("none", None),
        ("NONE", None),
    ],
)
def test_parse_domain_accepts(site: ModuleType, value: str | None, expected: str | None) -> None:
    assert site.parse_domain(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "https://citeproof.example.org",
        "citeproof.example.org/docs",
        "citeproof.example.org:8080",
        "localhost",
        "-bad.example.org",
        "exa mple.org",
        "citeproof.example.org\nevil",
    ],
)
def test_parse_domain_rejects(site: ModuleType, value: str) -> None:
    with pytest.raises(site.SiteError):
        site.parse_domain(value)


def test_parse_repository(site: ModuleType) -> None:
    repo = site.parse_repository("https://github.com/owner/citeproof.git/")
    assert repo.url == "https://github.com/owner/citeproof"
    assert repo.releases == "https://github.com/owner/citeproof/releases/latest"
    assert repo.image == "ghcr.io/owner/citeproof"
    assert site.parse_repository("") is None
    for bad in ("http://github.com/a/b", "https://gitlab.com/a/b", "https://github.com/a", "github.com/a/b"):
        with pytest.raises(site.SiteError):
            site.parse_repository(bad)


def test_settings_precedence(site: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.citeproof.distribution]\nrepository = "https://github.com/from/pyproject"\n', encoding="utf-8"
    )
    env = {"SITE_DOMAIN": "env.example.org", "CITEPROOF_REPOSITORY_URL": "https://github.com/from/env"}
    s = site.resolve_settings(domain=None, repository=None, browser=None, environ=env, root=tmp_path)
    assert s.domain == "env.example.org"
    assert s.repository.url == "https://github.com/from/env"
    s = site.resolve_settings(
        domain="cli.example.org",
        repository="https://github.com/from/cli",
        browser=None,
        environ=env,
        root=tmp_path,
    )
    assert (s.domain, s.repository.url) == ("cli.example.org", "https://github.com/from/cli")
    s = site.resolve_settings(domain=None, repository=None, browser=None, environ={}, root=tmp_path)
    assert s.domain == site.DEFAULT_DOMAIN == "citeproof.palashroy.me"
    assert s.repository.url == "https://github.com/from/pyproject"
    # an empty variable (an unset repository variable in the workflow) keeps the default
    s = site.resolve_settings(
        domain=None, repository=None, browser=None, environ={"SITE_DOMAIN": ""}, root=tmp_path
    )
    assert s.domain == site.DEFAULT_DOMAIN
    # "none", or an empty command-line domain, switches the domain off
    s = site.resolve_settings(domain="", repository=None, browser=None, environ=env, root=tmp_path)
    assert s.domain is None
    s = site.resolve_settings(
        domain=None, repository=None, browser=None, environ={"SITE_DOMAIN": "none"}, root=tmp_path
    )
    assert s.domain is None


def test_browser_folder_needs_index(site: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(site.SiteError, match=r"index\.html"):
        site.resolve_settings(domain=None, repository=None, browser=str(tmp_path), environ={}, root=tmp_path)


def test_browser_edition_loading_from_a_cdn_fails_the_build(site: ModuleType, tmp_path: Path) -> None:
    browser = tmp_path / "browser"
    browser.mkdir()
    (browser / "index.html").write_text(
        '<html><head><script src="https://cdn.jsdelivr.net/pyodide/pyodide.js"></script></head></html>',
        encoding="utf-8",
    )
    with pytest.raises(site.SiteError, match="another site"):
        site.build(site.Settings(browser_dir=browser), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_refuses_to_replace_a_foreign_folder(site: ModuleType, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "thesis.tex").write_text("keep me", encoding="utf-8")
    with pytest.raises(site.SiteError, match="refusing"):
        site.build(site.Settings(), out)
    assert (out / "thesis.tex").read_text(encoding="utf-8") == "keep me"


def test_main_builds_and_checks(site: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "site"
    assert site.main(["--out", str(out), "--domain", "citeproof.example.org"], environ={}) == 0
    assert (out / "CNAME").read_text(encoding="ascii") == "citeproof.example.org\n"
    assert site.main(["--out", str(out), "--check-only"], environ={}) == 0
    (out / "faq.html").unlink()
    assert site.main(["--out", str(out), "--check-only"], environ={}) == 1
    assert "missing file" in capsys.readouterr().err


def test_main_reports_bad_settings(
    site: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert site.main(["--out", str(tmp_path / "x")], environ={"SITE_DOMAIN": "https://bad/"}) == 2
    assert "SITE_DOMAIN" in capsys.readouterr().err
