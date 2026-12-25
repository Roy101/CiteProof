"""The program sends no usage data anywhere. The command line, desktop app, Docker image,
web interface and REST API contain no counting script, no analytics service and no request
to any host but the registries and the datasets the user fetches; neither does a
browser-edition bundle built on its own. A public server counts its own visits only when its
operator starts it with ``citeproof serve --usage-dir``: it counts the requests it answers
itself, as daily totals on its own disk (``citeproof.pipeline.usage``), and those modules
import no HTTP client and contact nothing. Third-party visit counting exists only in the
website build (``scripts/build_site.py``, ``docs/site``, for a static copy) and in the one
data-free event the browser edition's page announces."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]

#: Words that only counting code would contain.
COUNTING = re.compile(
    r"goatcounter|count\.js|check-finished|sendBeacon|google-analytics|googletagmanager|plausible\.io|"
    r"matomo|umami|posthog|segment\.io|mixpanel|sentry",
    re.IGNORECASE,
)

#: Everything that makes up the program and its packages.
PROGRAM: tuple[str, ...] = (
    "src",
    "packaging",
    "docker",
    "Dockerfile",
    "compose.yaml",
    "compose.sandbox.yaml",
    "deploy",
    "hatch_build.py",
    "pyproject.toml",
)


def _files(rel: str) -> list[Path]:
    path = ROOT / rel
    if path.is_file():
        return [path]
    if not path.is_dir():
        return []
    return [
        p
        for p in sorted(path.rglob("*"))
        if p.is_file()
        and "__pycache__" not in p.parts
        and p.suffix not in {".pyc", ".png", ".ico", ".icns", ".woff2"}
    ]


def _hits(paths: list[Path]) -> list[str]:
    hits = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        # word lists and venue lists are bibliographic data, not code
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(("src/citeproof/data/wordlists/", "src/citeproof/data/venues/")):
            continue
        for match in COUNTING.finditer(text):
            hits.append(f"{rel}: {match.group(0)}")
    return hits


def test_program_has_no_counting_code() -> None:
    paths = [p for rel in PROGRAM for p in _files(rel)]
    assert len(paths) > 100
    assert _hits(paths) == []


def test_other_scripts_have_no_counting_code() -> None:
    scripts = [p for p in _files("scripts") if p.name != "build_site.py"]
    assert _hits(scripts) == []


def test_browser_edition_only_announces_a_data_free_event() -> None:
    folder = ROOT / "site" / "browser"
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "goatcounter" not in text.lower(), path.name
        for banned in ("sendBeacon", "new Image(", "navigator.doNotTrack"):
            assert banned not in text, (path.name, banned)
    app = (folder / "app.js").read_text(encoding="utf-8")
    # exactly one event, with no detail, and only for online checks
    assert app.count('dispatchEvent(new CustomEvent("citeproof:check-finished"))') == 1
    assert "detail" not in app.split("function announceFinishedCheck", 1)[1].split("\n}\n", 1)[0]
    assert 'if (state.runMode !== "online") return;' in app
    worker = (folder / "worker.js").read_text(encoding="utf-8")
    assert "check-finished" not in worker


def test_web_interface_and_report_have_no_counting_code() -> None:
    web = _files("src/citeproof/web") + _files("src/citeproof/report")
    assert web
    assert _hits(web) == []


def test_a_browser_bundle_built_on_its_own_counts_nothing() -> None:
    value = os.environ.get("CITEPROOF_BROWSER_BUNDLE")
    if not value or not (Path(value) / "bundle.json").is_file():
        reason = "set CITEPROOF_BROWSER_BUNDLE to a folder built by scripts/build_browser_bundle.py"
        if os.environ.get("CITEPROOF_REQUIRE_ENGINES") == "1":
            pytest.fail(f"browser bundle required (CITEPROOF_REQUIRE_ENGINES=1): {reason}", pytrace=False)
        pytest.skip(reason)
    bundle = Path(value)
    assert not (bundle / "count.js").exists() and not (bundle / "assets" / "count.js").exists()
    for name in ("index.html", "app.js", "worker.js"):
        text = (bundle / name).read_text(encoding="utf-8")
        assert "goatcounter" not in text.lower(), name
        assert "count.js" not in text, name


#: Hosts the program may contact: the registries it verifies against and the two public
#: datasets that ``citeproof data fetch`` downloads when the user asks for them.
REQUEST_HOSTS: frozenset[str] = frozenset(
    {
        "api.crossref.org",
        "api.datacite.org",
        "api.openalex.org",
        "api.semanticscholar.org",
        "dblp.org",
        "doi.org",
        "eutils.ncbi.nlm.nih.gov",
        "export.arxiv.org",
        "www.ebi.ac.uk",
        "gitlab.com",  # Retraction Watch dataset
        "www.issn.org",  # ISSN LTWA dataset
        "download.db-ip.com",  # IP-to-country dataset (citeproof data fetch ip-country only)
    }
)

#: Hosts that only appear in documentation links, licences, XML or JSON namespaces, the
#: image build (TeX Live mirror) and examples; nothing in the program sends a request there.
REFERENCE_HOSTS: frozenset[str] = frozenset(
    {
        "a9.com",
        "arxiv.org",
        "citeproof.palashroy.me",  # the former address (the redirect layout of build_site.py)
        "docs.oasis-open.org",
        "dx.doi.org",
        "fonts.gstatic.com",
        "github.com",
        "help.openalex.org",
        "info.arxiv.org",
        "json-schema.org",
        "mirror.ctan.org",
        "openalex.org",
        "purl.org",
        "schemas.openxmlformats.org",  # the WordprocessingML namespace of .docx files
        "raw.githubusercontent.com",
        "scripts.sil.org",
        "sourceforge.net",
        "support.datacite.org",
        "www.crossref.org",
        "www.doi.org",
        "www.ncbi.nlm.nih.gov",
        "www.oasis-open.org",
        "www.semanticscholar.org",
        "www.w3.org",
        "x.org",  # an example in a docstring
        # the three names of the closing line (citeproof/branding.py): links in a footer, never
        # requested by the program
        "palashroy.me",
        "srlab.usask.ca",
        "ise.usask.ca",
        "pypi.org",  # the package page linked from the About page, never requested
        "schema.org",  # the @context of the About page's structured data, never requested
        # the attribution of the country database on the Usage page (links, never requested)
        "db-ip.com",
        "creativecommons.org",
        # the title searches of "What to do" on a reference page: links the user opens, never
        # requested by the program (dblp.org is a registry above)
        "search.crossref.org",
        # local addresses and placeholders
        "127.0.0.1",
        "localhost",
        "host",
        "citeproof.example.org",  # an example server name in the docs
        "citeproof.usask.ca",  # the hosted server named in deploy/ (no request goes there)
    }
)

_URL_HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")


def _url_hosts(paths: list[Path]) -> dict[str, list[str]]:
    hosts: dict[str, list[str]] = {}
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        # bibliographic data and vendored CSL styles, not code
        if rel.startswith(
            ("src/citeproof/data/wordlists/", "src/citeproof/data/venues/", "src/citeproof/data/csl/")
        ):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        # regular expressions write the dots of a host as "\\."
        for match in _URL_HOST.finditer(text.replace("\\.", ".")):
            host = match.group(1).rstrip(".").lower()
            hosts.setdefault(host, []).append(rel)
    return hosts


def test_every_address_in_the_program_is_a_registry_dataset_or_reference() -> None:
    # an allowlist, so that a request to any other host (a usage ping, an update check) fails
    # here even when it does not use a known analytics vendor's name
    paths = [p for rel in PROGRAM for p in _files(rel)]
    hosts = _url_hosts(paths)
    assert "api.crossref.org" in hosts and "127.0.0.1" in hosts
    unknown = {h: sorted(set(f)) for h, f in hosts.items() if h not in REQUEST_HOSTS | REFERENCE_HOSTS}
    assert unknown == {}


def test_the_address_allowlist_catches_an_unknown_host() -> None:
    planted = (ROOT / "src" / "citeproof" / "adapters" / "clock.py").read_text(encoding="utf-8")
    planted += '\nPING = "https://stats.example.org/hit?app=cp"\n'
    found = {m.group(1).lower() for m in _URL_HOST.finditer(planted)}
    assert found - (REQUEST_HOSTS | REFERENCE_HOSTS) == {"stats.example.org"}


def test_the_providers_contact_only_the_listed_registry_hosts() -> None:
    from citeproof.cli.data import DATASETS
    from citeproof.providers import (
        arxiv,
        crossref,
        datacite,
        dblp,
        doi_ra,
        europepmc,
        openalex,
        pubmed,
        semanticscholar,
    )

    urls = [
        arxiv.API_URL,
        crossref.API_BASE,
        datacite.API_BASE,
        dblp.BASE_URL,
        doi_ra.BASE_URL,
        europepmc.SEARCH_URL,
        openalex.API_BASE,
        pubmed.ESUMMARY_URL,
        semanticscholar.API_BASE,
        *(d.url for d in DATASETS.values()),
    ]
    for url in urls:
        match = _URL_HOST.match(url)
        assert match is not None and match.group(1) in REQUEST_HOSTS, url


#: The modules of the server's own usage counting.
USAGE_MODULES: tuple[str, ...] = (
    "src/citeproof/pipeline/usage.py",
    "src/citeproof/pipeline/countries.py",
    "src/citeproof/adapters/usage_store.py",
    "src/citeproof/adapters/ip_country.py",
    "src/citeproof/api/usage_middleware.py",
    "src/citeproof/api/routes/usage.py",
    "src/citeproof/cli/usage.py",
)

_NETWORK_IMPORTS = re.compile(
    r"^\s*(?:import|from)\s+(?:httpx|requests|urllib|http\.client|socket|aiohttp|ssl|citeproof\.adapters\.http)\b",
    re.MULTILINE,
)


def test_the_servers_own_counting_imports_no_network_code() -> None:
    for rel in USAGE_MODULES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert _NETWORK_IMPORTS.search(text) is None, rel
        assert _url_hosts([ROOT / rel]).keys() <= REFERENCE_HOSTS, rel
    # the only request about the country database is the fetch the operator runs
    from citeproof.cli.data import DATASETS

    assert DATASETS["ip-country"].url.startswith("https://download.db-ip.com/")
