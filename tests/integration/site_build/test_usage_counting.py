"""Visit counting and the Usage page: nothing is counted without GOATCOUNTER_CODE, the pages
say exactly what is true in each configuration, the browser edition's page is adapted only
when counting is on, and the public numbers are either read from their source or shown as
"not available yet"."""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
CODE = "citeproof-test"
HOST = f"https://{CODE}.goatcounter.com"


def _csp(page: str) -> str:
    match = re.search(r'Content-Security-Policy" content="([^"]+)"', page)
    assert match is not None
    return html.unescape(match.group(1))


def _text(data: bytes) -> str:
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", data.decode("utf-8"))))
    return re.sub(r" ([,.:;)])", r"\1", text)


def _browser_dir(tmp: Path) -> Path:
    """The real browser-edition page with a manifest, as the bundle build writes it."""
    folder = tmp / "browser"
    folder.mkdir()
    page = (ROOT / "site" / "browser" / "index.html").read_bytes()
    # the page's own resources, so that the link checker is satisfied
    page_text = page.decode()
    for rel in (
        "app.js",
        "browser.css",
        "css/citeproof.css",
        "css/fonts.css",
        "css/app.css",
        "NOTICE.txt",
        "favicon.svg",
    ):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("/* stub */\n", encoding="utf-8")
    (folder / "index.html").write_bytes(page)
    manifest = {"files": {"app.js": "0" * 64, "index.html": hashlib.sha256(page).hexdigest()}}
    (folder / "bundle.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    assert "usage-statement" in page_text
    return folder


@pytest.fixture(scope="module")
def counting_off(site: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    browser = _browser_dir(tmp_path_factory.mktemp("off"))
    return dict(site.bundle_files(site.Settings(domain="citeproof.palashroy.me", browser_dir=browser)))


@pytest.fixture(scope="module")
def counting_on(site: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    browser = _browser_dir(tmp_path_factory.mktemp("on"))
    settings = site.Settings(domain="citeproof.palashroy.me", browser_dir=browser, goatcounter=CODE)
    return dict(site.bundle_files(settings))


# ----------------------------------------------------------------------------- off
def test_without_the_setting_nothing_counts(site: ModuleType, counting_off: dict[str, bytes]) -> None:
    assert site.check_bundle(counting_off) == []
    assert "assets/count.js" not in counting_off
    for name, data in counting_off.items():
        text = data.decode("utf-8", "replace").lower()
        assert "goatcounter.com/count" not in text, name  # the docs may name the service in prose
        assert not re.search(r"<script[^>]*count\.js", text), name
        if name.endswith(".html") and not name.startswith("browser/"):
            if name == "index.html":
                # only the home page's paste box runs a script of the site's own (no counting)
                assert "script-src &#39;self&#39;;" in text and 'src="assets/handoff.js"' in text
                continue
            assert "script-src" not in text, name  # the pages run no script at all
    # the browser edition is copied unchanged, apart from the link-preview tags a domain adds
    page = (ROOT / "site" / "browser" / "index.html").read_bytes()
    built = counting_off["browser/index.html"].decode()
    added = re.compile(
        r'^(<link rel="(canonical|apple-touch-icon|manifest)" [^\n]*|<meta (property="og:|name="twitter:|name="theme-color")'
        r'[^\n]*|<script type="application/ld\+json">[^\n]*)\n',
        re.M,
    )
    assert added.sub("", built).encode() == page


def test_without_the_setting_the_pages_say_nothing_is_counted(counting_off: dict[str, bytes]) -> None:
    for name, data in counting_off.items():
        if name.endswith(".html") and not name.startswith("browser/"):
            footer = _text(data.split(b'<footer class="site-footer">', 1)[1])
            assert (
                "The command line, desktop app, Docker image and REST API never send usage data" in footer
            ), name
            assert "This website counts nothing and sets no cookies." in footer, name
            assert "No tracking" not in footer and "No analytics" not in footer, name
    privacy = _text(counting_off["privacy.html"])
    assert "This copy of the website counts nothing" in privacy
    assert "GoatCounter" not in privacy
    usage = _text(counting_off["usage.html"])
    assert "This copy of the website counts nothing" in usage
    assert "Online use is not counted by this copy of the website" in usage
    browser = _text(counting_off["browser/index.html"])
    assert "No cookies, no usage counting." in browser


# ----------------------------------------------------------------------------- on
def test_with_the_setting_every_page_loads_the_own_counting_script(
    site: ModuleType, counting_on: dict[str, bytes]
) -> None:
    assert site.check_bundle(counting_on) == []
    script = counting_on["assets/count.js"]
    assert script == (ROOT / "docs" / "site" / "assets" / "count.js").read_bytes()
    tag = f'<script src="assets/count.js" data-endpoint="{HOST}/count" defer></script>'
    for name, data in counting_on.items():
        if name.endswith(".html") and not name.startswith("browser/") and name != "404.html":
            page = data.decode()
            assert page.count(tag) == 1, name
            csp = _csp(page)
            assert "script-src 'self';" in csp, name
            assert f"img-src 'self' {HOST};" in csp, name
            assert "connect-src" not in csp, name
    page404 = counting_on["404.html"].decode()
    assert (
        f'<script src="https://citeproof.palashroy.me/assets/count.js" data-endpoint="{HOST}/count"'
        in page404
    )


def test_with_the_setting_the_pages_say_what_is_counted(counting_on: dict[str, bytes]) -> None:
    footer = _text(counting_on["index.html"].split(b'<footer class="site-footer">', 1)[1])
    assert "The command line, desktop app, Docker image and REST API never send usage data" in footer
    assert (
        "This website counts anonymous visits and finished checks in the browser edition, without cookies"
        in footer
    )
    privacy = _text(counting_on["privacy.html"])
    for needle in (
        "This website counts anonymous visits",
        "GoatCounter",
        "sets no cookie",
        "check-finished",
        "no file name, no reference, no setting, no result and no result hash",
        "Offline checks and replays are not counted",
        "No referrer is sent",
        "Do Not Track",
        "Global Privacy Control",
        "The program sends no usage data",
    ):
        assert needle in privacy, needle
    assert 'id="counting-on-this-website"' in counting_on["privacy.html"].decode()


def test_browser_edition_is_adapted_only_where_needed(
    counting_on: dict[str, bytes], counting_off: dict[str, bytes]
) -> None:
    on = counting_on["browser/index.html"].decode()
    off = counting_off["browser/index.html"].decode()
    csp = _csp(on)
    directives = {d.split()[0]: d.split()[1:] for d in csp.split(";") if d.strip()}
    assert directives["img-src"] == ["'self'", "data:", HOST]
    old = _csp(off)
    old_directives = {d.split()[0]: d.split()[1:] for d in old.split(";") if d.strip()}
    assert {k: v for k, v in directives.items() if k != "img-src"} == {
        k: v for k, v in old_directives.items() if k != "img-src"
    }  # connect-src and script-src unchanged: the page itself still talks only to registries
    assert on.count(f'<script src="../assets/count.js" data-endpoint="{HOST}/count" defer></script>') == 1
    assert "finished online checks" in _text(counting_on["browser/index.html"])
    assert 'href="../privacy.html#counting-on-this-website"' in on
    manifest = json.loads(counting_on["browser/bundle.json"])
    assert manifest["files"]["index.html"] == hashlib.sha256(counting_on["browser/index.html"]).hexdigest()
    assert manifest["files"]["app.js"] == "0" * 64


def test_counting_needs_the_markers_of_the_browser_page(site: ModuleType) -> None:
    files = {"browser/index.html": b"<html><head></head><body></body></html>"}
    with pytest.raises(site.SiteError, match="usage statement"):
        site.patch_browser_for_counting(files, site.Settings(goatcounter=CODE))
    untouched = dict(files)
    site.patch_browser_for_counting(files, site.Settings())
    assert files == untouched


@pytest.mark.parametrize(
    ("value", "expected"), [(None, None), ("", None), (" My-Site ", "my-site"), ("abc1", "abc1")]
)
def test_parse_goatcounter(site: ModuleType, value: str | None, expected: str | None) -> None:
    assert site.parse_goatcounter(value) == expected


@pytest.mark.parametrize("value", ["https://x.goatcounter.com", "a.b", "-x", "x-", "x" * 51, "a b"])
def test_parse_goatcounter_rejects(site: ModuleType, value: str) -> None:
    with pytest.raises(site.SiteError, match="GOATCOUNTER_CODE"):
        site.parse_goatcounter(value)


def test_count_script_respects_privacy_signals() -> None:
    script = (ROOT / "docs" / "site" / "assets" / "count.js").read_text(encoding="utf-8")
    script = re.sub(r"^\s*//.*$", "", script, flags=re.M)  # the code, without its comments
    for needle in (
        "doNotTrack",
        "globalPrivacyControl",
        "webdriver",
        '"no-referrer"',
        "citeproof:check-finished",
    ):
        assert needle in script, needle
    for banned in (
        "cookie",
        "localStorage",
        "sessionStorage",
        "document.referrer",
        "fetch(",
        "XMLHttpRequest",
    ):
        assert banned not in script, banned
    assert re.search(r"goatcounter\\\.com\\/count\$", script)  # only a GoatCounter endpoint is used


# ----------------------------------------------------------------------------- usage numbers
def test_country_table(site: ModuleType) -> None:
    table = site.load_countries(ROOT / "docs" / "site")
    assert len(table) >= 249
    assert {c.continent for c in table.values()} == set(site.CONTINENTS)
    assert table["BD"].continent == "Asia" and table["DE"].continent == "Europe"
    assert table["US"].continent == "North America" and table["BR"].continent == "South America"
    assert table["NG"].continent == "Africa" and table["AU"].continent == "Oceania"
    assert table["GB"].name == "United Kingdom"


def test_usage_json_round_trip_and_validation(site: ModuleType) -> None:
    usage = site.UsageStats(
        as_of="2026-12-16",
        site_visits=10,
        browser_checks=3,
        check_countries=(site.CountryCount("BD", 2), site.CountryCount("DE", 1)),
        visit_countries=None,
        stars=5,
        forks=None,
        release_downloads=0,
        pypi_last_month=7,
    )
    assert site.usage_from_json(site.usage_to_json(usage)) == usage
    bad = site.usage_from_json(
        json.dumps(
            {
                "as_of": "yesterday",
                "stars": -1,
                "forks": True,
                "site_visits": "12",
                "check_countries": [{"code": "x"}],
            }
        )
    )
    assert bad == site.UsageStats()
    with pytest.raises(site.SiteError):
        site.usage_from_json("[")


def _render_usage(site: ModuleType, usage: object, *, goatcounter: str | None = CODE) -> str:
    settings = site.Settings(goatcounter=goatcounter, usage=usage)
    return _text(site.render_pages(settings, ROOT / "docs" / "site")["usage.html"])


def test_usage_page_with_numbers(site: ModuleType) -> None:
    usage = site.UsageStats(
        as_of="2026-12-16",
        site_visits=1843,
        browser_checks=412,
        check_countries=(
            site.CountryCount("BD", 95),
            site.CountryCount("DE", 61),
            site.CountryCount("US", 88),
            site.CountryCount("IN", 40),
        ),
        visit_countries=(site.CountryCount("US", 1),),
        stars=57,
        forks=4,
        release_downloads=None,
        pypi_last_month=310,
    )
    text = _render_usage(site, usage)
    assert "These numbers were read on 16 December 2026 (UTC)" in text
    assert "412 online checks finished in the browser edition, from 4 countries on 3 continents." in text
    assert "1,843 visits to the pages of this website, from 1 country." in text
    assert "A visit is not a user" in text
    assert "Asia Bangladesh (95), India (40) 135" in text
    assert "Downloads of release files (desktop app and Python packages) not available yet" in text
    assert "Stars on GitHub 57" in text
    # visitors are never called users or researchers
    assert "researchers who" not in text and "users" not in text.replace("A visit is not a user", "")


def test_usage_page_without_numbers_never_shows_zero(site: ModuleType) -> None:
    text = _render_usage(site, site.UsageStats())
    assert "No numbers were read when this copy of the website was built." in text
    assert "Finished checks in the browser edition: not available yet." in text
    assert "Visits to this website: not available yet." in text
    assert text.count("not available yet") >= 6
    assert not re.search(r"\b0\b", text.split("Usage numbers", 1)[1].split("How the numbers are made")[0])


def test_usage_page_shows_a_real_zero(site: ModuleType) -> None:
    text = _render_usage(site, site.UsageStats(as_of="2026-01-02", browser_checks=0, check_countries=()))
    assert "0 online checks finished in the browser edition." in text


# ----------------------------------------------------------------------------- reading the sources
class FakeWeb:
    """Answers by URL prefix; records every request (URL and headers)."""

    def __init__(self, answers: Mapping[str, tuple[int, object]]) -> None:
        self.answers = answers
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        self.requests.append((url, dict(headers)))
        for prefix, (status, body) in self.answers.items():
            if url.startswith(prefix):
                return status, json.dumps(body).encode()
        return 404, b""


GC = f"{HOST}/api/v0"
SECRET = "gc-secret-token-value"  # noqa: S105 (a test value)


def _all_sources_up() -> FakeWeb:
    return FakeWeb(
        {
            f"{GC}/stats/hits": (
                200,
                {
                    "hits": [
                        {"path_id": 1, "path": "/index.html", "event": False, "count": 900},
                        {"path_id": 7, "path": "check-finished", "event": True, "count": 41},
                    ],
                    "more": False,
                },
            ),
            f"{GC}/stats/total": (200, {"total": 1000, "total_events": 41, "total_utc": 1000}),
            f"{GC}/stats/locations?start=2026-01-01&end=2026-12-16&limit=300&include_paths=7": (
                200,
                {
                    "stats": [
                        {"id": "BD", "name": "Bangladesh", "count": 30},
                        {"id": "US-CA", "name": "x", "count": 11},
                        {"id": "", "name": "(unknown)", "count": 3},
                    ]
                },
            ),
            f"{GC}/stats/locations?start=2026-01-01&end=2026-12-16&limit=300&exclude_paths=7": (
                200,
                {
                    "stats": [
                        {"id": "DE", "name": "Germany", "count": 500},
                        {"id": "ZZ", "name": "?", "count": 2},
                    ]
                },
            ),
            "https://api.github.com/repos/owner/citeproof/releases?per_page=100&page=1": (
                200,
                [{"assets": [{"download_count": 10}, {"download_count": 5}]}, {"assets": []}],
            ),
            "https://api.github.com/repos/owner/citeproof": (200, {"stargazers_count": 12, "forks_count": 3}),
            "https://pypistats.org/api/packages/citeproof/recent": (200, {"data": {"last_month": 99}}),
        }
    )


def _settings(site: ModuleType) -> object:
    return site.Settings(
        goatcounter=CODE, repository=site.parse_repository("https://github.com/owner/citeproof")
    )


def test_fetch_usage_reads_every_source(site: ModuleType) -> None:
    import datetime as dt

    web = _all_sources_up()
    env = {"GOATCOUNTER_API_TOKEN": SECRET, "GITHUB_TOKEN": "gh-token"}
    usage, notes = site.fetch_usage(_settings(site), env, get=web, today=dt.date(2026, 12, 16))
    assert notes == []
    assert usage == site.UsageStats(
        as_of="2026-12-16",
        site_visits=959,
        browser_checks=41,
        check_countries=(site.CountryCount("BD", 30), site.CountryCount("US", 11)),
        visit_countries=(site.CountryCount("DE", 500),),
        stars=12,
        forks=3,
        release_downloads=15,
        pypi_last_month=99,
    )
    for url, headers in web.requests:
        assert url.startswith("https://")
        if url.startswith(GC):
            assert headers["Authorization"] == f"Bearer {SECRET}"
        else:
            assert SECRET not in json.dumps(headers)  # the counter token goes to GoatCounter only
        if url.startswith("https://api.github.com/"):
            assert headers["Authorization"] == "Bearer gh-token"


def test_fetch_usage_with_failing_sources(site: ModuleType) -> None:
    import datetime as dt

    web = FakeWeb({})  # everything answers 404
    usage, notes = site.fetch_usage(
        _settings(site), {"GOATCOUNTER_API_TOKEN": SECRET}, get=web, today=dt.date(2026, 12, 16)
    )
    assert usage == site.UsageStats(as_of="2026-12-16")
    assert notes and all(SECRET not in n for n in notes)
    assert any("HTTP 404" in n for n in notes)


def test_fetch_usage_without_token_reads_no_visit_numbers(site: ModuleType) -> None:
    web = _all_sources_up()
    usage, notes = site.fetch_usage(_settings(site), {}, get=web)
    assert usage.site_visits is None and usage.browser_checks is None
    assert not any(url.startswith(GC) for url, _ in web.requests)
    assert any("GOATCOUNTER_API_TOKEN is not set" in n for n in notes)
    assert usage.stars == 12


def test_no_event_yet_is_a_real_zero_only_when_the_answer_is_complete(site: ModuleType) -> None:
    answers = {
        f"{GC}/stats/hits": (
            200,
            {"hits": [{"path_id": 1, "path": "/", "event": False, "count": 3}], "more": False},
        )
    }
    part, _ = site.fetch_goatcounter(
        CODE, SECRET, since="2026-01-01", until="2026-02-01", get=FakeWeb(answers), known={}
    )
    assert part["browser_checks"] == 0 and part["check_countries"] == ()
    answers = {f"{GC}/stats/hits": (200, {"hits": [], "more": True})}
    part, _ = site.fetch_goatcounter(
        CODE, SECRET, since="2026-01-01", until="2026-02-01", get=FakeWeb(answers), known={}
    )
    assert "browser_checks" not in part


def test_main_fetches_without_printing_tokens(
    site: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "site"
    saved = tmp_path / "usage.json"
    env = {
        "GOATCOUNTER_CODE": CODE,
        "GOATCOUNTER_API_TOKEN": SECRET,
        "CITEPROOF_REPOSITORY_URL": "https://github.com/owner/citeproof",
        "SITE_FETCH_USAGE": "1",
    }
    web = FakeWeb({"https://pypistats.org/": (503, {})})
    assert site.main(["--out", str(out), "--save-usage", str(saved)], environ=env, get=web) == 0
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err
    assert "PyPI downloads: not available (HTTP 503)" in captured.err
    assert "visit counting: on" in captured.out
    assert (out / "assets" / "count.js").is_file()
    numbers = json.loads(saved.read_text(encoding="utf-8"))
    assert numbers["pypi_last_month"] is None and numbers["as_of"]
    # the saved numbers rebuild the same site without any request
    again = tmp_path / "again"
    offline = FakeWeb({})
    env.pop("SITE_FETCH_USAGE")
    assert site.main(["--out", str(again), "--usage-file", str(saved)], environ=env, get=offline) == 0
    assert offline.requests == []
    assert site.read_bundle(again) == site.read_bundle(out)


def test_main_without_fetching_makes_no_request(site: ModuleType, tmp_path: Path) -> None:
    web = FakeWeb({})
    assert site.main(["--out", str(tmp_path / "s")], environ={}, get=web) == 0
    assert web.requests == []
    assert "not available yet" in (tmp_path / "s" / "usage.html").read_text(encoding="utf-8")


def test_only_https_sources(site: ModuleType) -> None:
    with pytest.raises(site.SiteError, match="https"):
        site._get_json(FakeWeb({}), "http://example.org/", {})
