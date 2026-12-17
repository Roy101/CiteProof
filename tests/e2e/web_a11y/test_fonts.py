"""The web fonts: provenance and licences next to the files, served from the package (never from
another site), part of the wheel, and kept out of the self-contained static report."""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections.abc import Iterator
from html import unescape
from importlib import resources
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.e2e.api_core.helpers import ApiWorld
from tests.e2e.web_core.helpers import page, web_world
from tests.unit.report_html.helpers import render_sample

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "src" / "citeproof" / "web" / "static"
FONTS = STATIC / "fonts"
FONT_FILES = (
    "archivo-latin.woff2",
    "archivo-latin-ext.woff2",
    "jetbrainsmono-latin.woff2",
    "jetbrainsmono-latin-ext.woff2",
)
LICENCES = ("OFL-Archivo.txt", "OFL-JetBrainsMono.txt")
EXTERNAL = re.compile(r"(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}", re.I)


def recorded_hashes() -> dict[str, str]:
    text = (FONTS / "FONTS.md").read_text(encoding="utf-8")
    return {name: digest for digest, name in re.findall(r"^([0-9a-f]{64})  (\S+)$", text, flags=re.M)}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    world: ApiWorld
    with web_world(tmp_path_factory.mktemp("web-fonts")) as world:
        yield world.client


# ----------------------------------------------------------------------------- files
def test_every_font_and_licence_matches_its_recorded_sha256() -> None:
    hashes = recorded_hashes()
    assert set(hashes) == {*FONT_FILES, *LICENCES}
    for name, digest in hashes.items():
        assert hashlib.sha256((FONTS / name).read_bytes()).hexdigest() == digest, name
    for name in FONT_FILES:
        assert (FONTS / name).read_bytes()[:4] == b"wOF2", name
    for name in LICENCES:
        assert "SIL OPEN FONT LICENSE Version 1.1" in (FONTS / name).read_text(encoding="utf-8")
    # nothing in the folder that the provenance file does not describe
    assert {p.name for p in FONTS.iterdir()} == {*FONT_FILES, *LICENCES, "FONTS.md"}


def test_font_faces_point_only_at_the_packaged_files() -> None:
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "css" / "fonts.css").read_text(encoding="utf-8"), flags=re.S)
    urls = re.findall(r"url\(\"([^\"]+)\"\)", css)
    assert sorted(urls) == sorted(f"../fonts/{name}" for name in FONT_FILES)
    assert EXTERNAL.search(css) is None and "@import" not in css
    assert css.count("font-display: swap") == len(FONT_FILES)
    # the shared stylesheets name the families with system fallbacks and load nothing
    for name in ("citeproof.css", "app.css"):
        text = (STATIC / "css" / name).read_text(encoding="utf-8")
        assert "@font-face" not in text and "url(" not in text, name


def test_the_fonts_are_package_data() -> None:
    folder = resources.files("citeproof.web").joinpath("static", "fonts")
    for name in (*FONT_FILES, *LICENCES, "FONTS.md"):
        assert folder.joinpath(name).is_file(), name


def test_the_wheel_contains_the_fonts(tmp_path: Path) -> None:
    builder = pytest.importorskip("hatchling.builders.wheel")
    wheel = builder.WheelBuilder(str(ROOT))
    built = [Path(p) for p in wheel.build(directory=str(tmp_path), versions=["standard"])]
    assert len(built) == 1
    names = set(zipfile.ZipFile(built[0]).namelist())
    for name in (*FONT_FILES, *LICENCES, "FONTS.md"):
        assert f"citeproof/web/static/fonts/{name}" in names, name
    assert "citeproof/web/static/css/fonts.css" in names


# ----------------------------------------------------------------------------- served
def test_the_fonts_are_served_from_the_package(client: TestClient) -> None:
    for name in FONT_FILES:
        response = client.get(f"/static/fonts/{name}")
        assert response.status_code == 200, name
        assert response.content == (FONTS / name).read_bytes()
        assert response.headers["content-type"] in ("font/woff2", "application/font-woff2"), name
    css = client.get("/static/css/fonts.css")
    assert css.status_code == 200 and "@font-face" in css.text


def test_pages_load_nothing_from_another_site(client: TestClient) -> None:
    _text, checker = page(client, "/")
    links = [attrs for tag, attrs in checker.tags if tag == "link"]
    hrefs = [str(a.get("href")) for a in links if a.get("rel") == "stylesheet"]
    assert hrefs == ["/static/css/citeproof.css", "/static/css/fonts.css", "/static/css/app.css"]
    for tag, attrs in checker.tags:
        for attr in ("src", "href"):
            value = str(attrs.get(attr) or "")
            if tag in ("link", "script", "img", "iframe", "source"):
                assert not EXTERNAL.match(value), (tag, value)
    for name in ("citeproof.css", "app.css", "fonts.css"):
        served = client.get(f"/static/css/{name}").text
        assert EXTERNAL.search(re.sub(r"/\*.*?\*/", "", served, flags=re.S)) is None, name


def test_the_static_report_stays_self_contained() -> None:
    html = render_sample().decode("utf-8")
    assert re.search(r"<(?:link|script|img|iframe)\b", html) is None
    assert "@font-face" not in html and "url(" not in html and "@import" not in html
    assert "font-src 'none'" in unescape(html)
    # links to registries are fine; nothing is loaded (no src attribute anywhere)
    assert re.search(r"\ssrc\s*=", html) is None
