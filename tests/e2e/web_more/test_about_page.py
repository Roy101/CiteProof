"""The About page (``/about``): what CiteProof does, how to use it, what the server keeps and
where to get CiteProof, readable without a session; and the links to it (navigation, footer,
the first-visit steps on the start page).

The values on the page that depend on the version or the server come from the code: the
download links from ``citeproof.__version__`` and the asset names of the release workflow, the
reference-list scope from ``citeproof.branding``, the session lifetime and the limits from the
server's settings. The fixed facts of the page (registries, Python version, licence) are
checked against their sources in the repository.
"""

from __future__ import annotations

import html
import re
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import citeproof
from citeproof import branding
from citeproof.api.app import CONTENT_SECURITY_POLICY, ApiSettings
from citeproof.config.models import InputConfig
from citeproof.model.enums import Verdict
from citeproof.pipeline.service_impl import HostedLimits
from citeproof.pipeline.tenancy import MAX_PENDING_RUNS, PRIVATE_COOKIE
from citeproof.providers.registry import BUILTIN_PROVIDERS
from citeproof.report.html_report import NOT_CHECKED_WITH_UNREADABLE, VERDICT_MEANING, VERDICT_ORDER
from citeproof.report.labels import VERDICT_LABEL
from citeproof.web import views
from citeproof.web.about import RELEASES_URL, release_links, release_version
from citeproof.web.filters import filesize
from tests.e2e.api_core.helpers import ApiWorld, isolated_environment, open_world
from tests.e2e.web_core.helpers import BIB_BYTES, page, run_id_of, start_check, web_world
from tests.e2e.web_more.test_admin_pages_layout import _EXTERNAL_FETCH, primaries

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[3]
RELEASE_WORKFLOW = ROOT / ".github/workflows/release.yml"


def _flat(text: str) -> str:
    """The words of a page, without its tags."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _release_targets() -> list[str]:
    """The targets of the release workflow's desktop build matrix."""
    return re.findall(r"^\s*- target: (\S+)\s*$", RELEASE_WORKFLOW.read_text(encoding="utf-8"), re.M)


@contextmanager
def hosted_world(tmp_path: Path, *, hours: int = 2) -> Iterator[ApiWorld]:
    """A hosted server as deployed: private sessions on a public name, with hosted limits."""
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(
            workspace=tmp_path / "workspace",
            private_sessions=True,
            session_hours=hours,
            allowed_hosts=("citeproof.usask.ca",),
            hosted=HostedLimits(min_free_bytes=0),
        )
        world = open_world(tmp_path, settings=settings)
        try:
            yield world
        finally:
            world.close()


# ----------------------------------------------------------------------------- the release files
def test_the_download_links_name_the_files_of_this_version() -> None:
    version = citeproof.__version__
    links = release_links(version)
    if release_version(version) is None:
        assert links.desktop == () and links.page == RELEASES_URL
        return
    base = f"https://github.com/Roy101/CiteProof/releases/download/v{version}/"
    names = [d.name for d in links.desktop]
    # one file per target of the release workflow, named as packaging/pyinstaller/build.py names it
    assert sorted(t for t, _label, _ext in branding.DESKTOP_TARGETS) == sorted(_release_targets())
    for target in _release_targets():
        ext = "tar.gz" if target.startswith("linux-") else "zip"
        assert f"citeproof-{version}-{target}.{ext}" in names
    assert all(d.url == base + d.name for d in links.desktop)
    assert links.wheel is not None and links.wheel.url == base + f"citeproof-{version}-py3-none-any.whl"
    assert links.sdist is not None and links.sdist.url == base + f"citeproof-{version}.tar.gz"
    assert links.checksums is not None and links.checksums.url == base + "SHA256SUMS"
    assert links.page == f"https://github.com/Roy101/CiteProof/releases/tag/v{version}"


def test_release_and_development_versions() -> None:
    assert release_version("1.2.0") == "1.2.0" and release_version("1.2.0.post1") == "1.2.0.post1"
    for dev in ("0.3.0.dev0", "1.0rc1", "1.0a2"):
        assert release_version(dev) is None
        assert release_links(dev).desktop == () and release_links(dev).wheel is None
    files = release_links("9.8.7")
    assert [d.name for d in files.desktop] == [
        "citeproof-9.8.7-windows-x64.zip",
        "citeproof-9.8.7-macos-arm64.zip",
        "citeproof-9.8.7-macos-x86_64.zip",
        "citeproof-9.8.7-linux-x64.tar.gz",
    ]


def test_the_addresses_are_those_of_the_distribution_settings() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dist = data["tool"]["citeproof"]["distribution"]
    assert dist["repository"] == branding.REPOSITORY_URL
    assert dist["homepage"] == branding.DOCS_URL
    assert dist["documentation"] == f"{branding.DOCS_URL}/quick-start.html"
    owner, name = branding.REPOSITORY_URL.removeprefix("https://github.com/").split("/")
    assert f"ghcr.io/{owner.lower()}/{name.lower()}" == branding.CONTAINER_IMAGE
    # the address of a local server is that of the default port of "citeproof serve"
    from citeproof.cli.serve import DEFAULT_PORT

    assert f"http://127.0.0.1:{DEFAULT_PORT}/" == branding.LOCAL_ADDRESS
    # the documentation site lists the same desktop programs
    site = (ROOT / "scripts/build_site.py").read_text(encoding="utf-8")
    for target, label, ext in branding.DESKTOP_TARGETS:
        assert f'("{target}", "{label}", "{ext}")' in site


def test_the_fixed_facts_match_their_sources() -> None:
    template = (ROOT / "src/citeproof/web/templates/pages/about.html.j2").read_text(encoding="utf-8")
    # the registries named are built-in providers
    named = {
        "Crossref": "crossref",
        "DataCite": "datacite",
        "OpenAlex": "openalex",
        "dblp": "dblp",
        "Semantic Scholar": "semanticscholar",
        "arXiv": "arxiv",
        "PubMed": "pubmed",
        "Europe PMC": "europepmc",
        "doi.org": "doi_ra",
        "Retraction Watch": "retraction_watch",
    }
    builtin = {p.name for p in BUILTIN_PROVIDERS}
    for label, name in named.items():
        assert label in template and name in builtin, label
    # the Python version and the licence
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["requires-python"] == ">=3.12" and "Needs Python 3.12 or later." in template
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert "<dt>Licence</dt><dd>MIT." in template


# ----------------------------------------------------------------------------- the page, one user
def test_about_page_on_this_computer(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        response = world.client.get("/about")
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        text, _ = page(world.client, "/about")
        flat = _flat(text)
        assert "<h1>About CiteProof</h1>" in text and f'<p class="lead">{branding.IDENTITY}</p>' in text
        # who makes it and where, before anything else
        assert flat.index(branding.IDENTITY) < flat.index("What it does")
        assert "<title>About CiteProof - CiteProof</title>" in text
        # the navigation marks it; a second <nav> has its own label
        assert '<li><a href="/about" aria-current="page">About</a></li>' in text
        assert '<nav class="about-contents" aria-label="On this page">' in text
        # what a pasted list gets, word for word from the one source
        assert branding.PASTE_SCOPE in flat and branding.PASTE_HINT in flat
        assert views.paste_limit_text(InputConfig()) in flat
        # every verdict with its label and meaning, in the order of the reports; "Not checked"
        # with the meaning that covers a reference of a list that could not be read
        meaning = {**VERDICT_MEANING, Verdict.NOT_CHECKED: NOT_CHECKED_WITH_UNREADABLE}
        positions = [flat.index(f"{VERDICT_LABEL[v]} {meaning[v]}") for v in VERDICT_ORDER]
        assert positions == sorted(positions)
        assert "No registry answered." not in flat
        # identifiers that are looked up: ISBN never is (no provider routes it)
        assert "ISBN" not in flat
        # this computer: no sessions, no hosted limits
        assert "Your data on this computer" in flat and "On this computer." in flat
        assert "Limits on this server" not in flat and "/workspace/delete" not in text
        # where to get CiteProof, for this version
        links = release_links(citeproof.__version__)
        for d in links.desktop:
            assert f'<a href="{d.url}">{d.name}</a>' in text
        assert "pipx install citeproof" in flat
        image = branding.CONTAINER_IMAGE
        if links.version:
            image += f":{links.version}"  # the image of this very version
        assert f"-v citeproof-data:/data {image}</code>" in text
        assert "sha256sum --check --ignore-missing SHA256SUMS" in flat or not links.version
        assert f'href="{branding.DOCS_URL}/browser/"' in text
        assert f'href="{branding.DOCS_URL}/accuracy.html"' in text
        assert f'href="{branding.REPOSITORY_URL}/issues"' in text
        assert f'href="{branding.REPOSITORY_URL}/blob/main/CITATION.cff"' in text
        assert f"CiteProof {citeproof.__version__}" in flat
        # nothing is fetched from another host
        assert _EXTERNAL_FETCH.search(text) is None
        assert "<script" not in text.replace('<script src="/static/js/', "")


def test_a_development_version_links_to_the_releases_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(views, "__version__", "9.9.0.dev0")
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/about")
        assert "/releases/download/" not in text
        assert f'<a href="{RELEASES_URL}">the releases page</a>' in text


def test_an_offline_server_says_it_sends_nothing(tmp_path: Path) -> None:
    with web_world(tmp_path, settings=ApiSettings(workspace=tmp_path / "workspace", offline=True)) as world:
        flat = _flat(page(world.client, "/about")[0])
        assert "Nothing: this server never contacts a registry." in flat
        assert "This server is offline" in flat


def test_every_page_links_to_about_downloads_source_and_documentation(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        for path in ("/", "/rules", "/about", "/no-such-page"):
            response = world.client.get(path)
            footer = response.text.split('<footer class="site-footer">', 1)[1]
            assert '<li><a href="/about">About</a></li>' in footer, path
            assert '<li><a href="/about#download">Download</a></li>' in footer, path
            assert f'<li><a href="{branding.REPOSITORY_URL}">Source on GitHub</a></li>' in footer, path
            assert f'<li><a href="{branding.DOCS_URL}/quick-start.html">Documentation</a></li>' in footer, (
                path
            )
            # the tagline is unchanged, once
            assert footer.count('<p class="tagline">') == 1
            assert branding.tagline_html() in footer
        nav = world.client.get("/").text.split('<nav class="topnav" aria-label="Site">', 1)[1]
        nav = nav.split("</nav>", 1)[0]
        assert nav.index('href="/settings"') < nav.index('<a href="/about">About</a>')


def test_the_start_page_shows_the_steps_on_a_first_visit_only(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/")
        assert '<ol class="how-steps" aria-label="How to use CiteProof">' in text
        steps = text.split('<ol class="how-steps"', 1)[1].split("</ol>", 1)[0]
        assert steps.count("<li>") == 3 and "/about" not in steps  # three steps, the link after
        assert '<p class="help how-more"><a href="/about">How CiteProof works</a></p>' in text
        assert primaries(text) == 1
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        text, _ = page(world.client, "/")
        assert "how-steps" not in text
        assert "Paste a reference list or add the paper's files, then start the check." in text
        assert primaries(text) == 1


# ----------------------------------------------------------------------------- shared servers
@pytest.mark.parametrize("hours", [2, 5])
def test_a_hosted_visitor_reads_it_without_a_session(tmp_path: Path, hours: int) -> None:
    with hosted_world(tmp_path, hours=hours) as world:
        visitor = TestClient(world.client.app, base_url="https://citeproof.usask.ca")
        response = visitor.get("/about", follow_redirects=False)
        assert response.status_code == 200
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        # reading it starts no private session
        assert not any(PRIVATE_COOKIE in c for c in response.headers.get_list("set-cookie"))
        flat = _flat(response.text)
        assert "Your data on this server" in flat
        assert f"about {hours} hours after its last visit" in flat
        limits = HostedLimits()
        assert f"{MAX_PENDING_RUNS} per browser, {limits.max_per_address} per network address" in flat
        assert f"{int(limits.run_seconds // 60)} minutes" in flat
        assert f"Checks kept per session {limits.max_projects}" in flat
        assert f"Storage per session {filesize(limits.max_workspace_bytes)}" in flat
        # the top bar names the kind of server before the session exists too
        assert "Private session" in response.text and "Shared server" not in response.text
        settings: ApiSettings = world.client.app.state.settings  # type: ignore[attr-defined]
        assert f"{filesize(settings.max_upload_bytes)} in total per check" in flat
        # no workspace yet: the delete step is described, not linked
        assert '<a href="/workspace/delete">' not in response.text
        assert "Once you have opened New check" in flat
        assert _EXTERNAL_FETCH.search(response.text) is None


def test_a_hosted_visitor_with_a_session_gets_the_delete_link(tmp_path: Path) -> None:
    with hosted_world(tmp_path) as world:
        visitor = TestClient(world.client.app, base_url="https://citeproof.usask.ca")
        assert visitor.get("/").status_code == 200  # starts the private session
        text = visitor.get("/about").text
        assert '<a href="/workspace/delete">Delete my checks now</a>, also at the foot' in text
        assert "Private session" in text


def test_a_token_server_opens_the_about_page_only(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", token=SecretStr("s3cret-token"))
    with web_world(tmp_path, settings=settings) as world:
        about = world.client.get("/about", follow_redirects=False)
        assert about.status_code == 200
        assert "shares one workspace" in _flat(about.text)
        # an anonymous visitor is not signed in: no "Sign out"
        assert 'action="/logout"' not in about.text
        for path in ("/", "/about/x", "/aboutx"):
            gated = world.client.get(path, follow_redirects=False)
            assert gated.status_code == 303 and gated.headers["location"].startswith("/login"), path
