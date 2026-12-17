"""Build the CiteProof website: the documentation pages plus the browser edition, as one static
bundle that works unchanged on GitHub Pages, on a custom domain and on any static web host.

Usage::

    python scripts/build_site.py [--out DIR] [--domain HOST] [--repository URL]
                                 [--browser DIR] [--goatcounter CODE]
                                 [--fetch-usage | --usage-file FILE] [--check-only]
    python scripts/build_site.py --social-image

Settings (a command-line option wins over the environment variable):

``--domain`` / ``SITE_DOMAIN``
    The domain the site is served from; by default ``citeproof.palashroy.me``. A ``CNAME``
    file holding it is written at the root of the bundle, and it makes the absolute addresses
    that search engines and link previews need: canonical links, Open Graph tags,
    ``sitemap.xml`` and the ``Sitemap`` line of ``robots.txt``. ``none`` builds a site without
    a domain (for ``<user>.github.io/<repository>/``): no ``CNAME``, no absolute addresses.
    Links between pages are always relative.
``--repository`` / ``CITEPROOF_REPOSITORY_URL``
    Optional public repository address (``https://github.com/<owner>/<repo>``). It adds the
    links to the source code, the Releases page (desktop downloads) and the container image.
    Falls back to ``[tool.citeproof.distribution] repository`` in ``pyproject.toml``.
``--browser`` / ``SITE_BROWSER_DIR``
    Optional folder holding the built browser edition (it must contain ``index.html``). It is
    copied into ``browser/``, unchanged unless visit counting is switched on. Without it the
    pages say that this build does not include the browser edition.
``--goatcounter`` / ``GOATCOUNTER_CODE``
    Optional GoatCounter site code. Only when it is set does the website count anonymous
    visits (and finished online checks of the browser edition) with a small script of its own
    (``assets/count.js``), without cookies. When it is absent, the bundle holds no counting
    script and makes no counting request, and the pages say so.
``--google-verification`` / ``SITE_GOOGLE_VERIFICATION`` and ``--bing-verification`` /
``SITE_BING_VERIFICATION``
    Optional verification codes of Google Search Console and Bing Webmaster Tools, written as
    ``<meta>`` tags on the home page.
``--fetch-usage`` / ``SITE_FETCH_USAGE=1``
    Read the public usage numbers while building: GoatCounter totals (with the API token in
    ``GOATCOUNTER_API_TOKEN``), GitHub repository statistics (``GITHUB_TOKEN``, optional) and
    PyPI downloads (pypistats.org). A source that cannot be read is shown as "not available
    yet"; tokens are never printed. ``--usage-file`` reads the same numbers from a JSON file
    instead (``--save-usage`` writes one), which keeps a build reproducible.

The pages come from ``docs/site``: Markdown sources (rendered with Jinja2 first, then with a
pinned Markdown library), page templates, and the site stylesheet. The rule reference and the
metric catalogue are generated from the packaged rule and metric definitions, and the
provider table from the providers' declared capabilities, so the site cannot drift from the
program. The build is deterministic: the same sources, settings and usage numbers give the
same bytes.

After writing, the bundle is checked: every internal link and fragment must resolve, nothing
may be loaded from another site (only ordinary hyperlinks may point elsewhere, and the
counting request when counting is switched on), the structured data must be valid JSON, and
no URL may start with ``/`` (that would break the bundle below ``<user>.github.io/<repo>/``).

``--social-image`` redraws ``docs/site/assets/social-preview.png`` (the link-preview picture)
from its SVG source ``docs/site/social/social-preview.svg`` with a headless Chrome or Chromium,
in the packaged fonts, and stores it without metadata, so the same source and tools give the
same file.
"""

from __future__ import annotations

import argparse
import base64
import csv
import dataclasses
import datetime as dt
import functools
import hashlib
import html
import http.client
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final

import jinja2
from markdown_it import MarkdownIt
from markdown_it.token import Token

import citeproof
from citeproof.adapters.clock import FakeClock, SystemClock
from citeproof.adapters.http.cache import OfflineTerminal
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import CorrectionMode, RuleCategory, RunMode, Severity
from citeproof.model.metrics import MetricDefinition
from citeproof.model.rules import Rule
from citeproof.pipeline.admin import rule_catalogue
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.pipeline.stages.stats import load_metric_definitions
from citeproof.pipeline.wiring import NullDatasetIndex, ReplayInput, provider_classes, provider_context
from citeproof.providers.base import ProviderCapabilities
from citeproof.report.html_report import SEVERITY_LABEL, FindingRow, FindingsFold, build_view
from citeproof.snapshot.bundle import read_bundle as read_snapshot

REPO: Final = Path(__file__).resolve().parent.parent
SOURCE: Final = Path("docs", "site")
SHARED_CSS: Final = Path("src", "citeproof", "web", "static", "css", "citeproof.css")
#: The ``@font-face`` rules of the web interface, served as ``assets/fonts.css``; their
#: ``url("../fonts/...")`` addresses resolve to the ``fonts/`` folder of the site.
FONTS_CSS: Final = Path("src", "citeproof", "web", "static", "css", "fonts.css")
#: The packaged fonts (woff2), their SIL OFL texts and their provenance (FONTS.md).
FONTS_DIR: Final = Path("src", "citeproof", "web", "static", "fonts")
DEFAULT_OUT: Final = Path("build", "site")

#: The canonical home of the website. ``--domain none`` builds a site without one.
DEFAULT_DOMAIN: Final = "citeproof.palashroy.me"
NO_DOMAIN: Final = "none"

#: The package name on PyPI, for the download numbers.
PYPI_PACKAGE: Final = "citeproof"

#: First day of the usage numbers (the day visit counting could first have been switched on).
USAGE_SINCE: Final = "2026-01-01"

#: The fixed name of the one event the browser edition announces (see site/browser/app.js).
CHECK_EVENT: Final = "check-finished"

#: The counting script, shipped only when counting is switched on.
COUNT_SCRIPT: Final = "assets/count.js"

#: The link-preview picture (Open Graph, Twitter cards) and its source.
SOCIAL_IMAGE: Final = "assets/social-preview.png"
SOCIAL_IMAGE_SOURCE: Final = Path("social", "social-preview.svg")
SOCIAL_IMAGE_SIZE: Final = (1200, 630)
SOCIAL_IMAGE_ALT: Final = (
    "CiteProof, a free reference checker for BibTeX, LaTeX and PDF, with three example results: "
    "verified, corrected and needs review."
)

#: Country codes with their name and continent, for the Usage page.
COUNTRY_TABLE: Final = Path("data", "countries.csv")
CONTINENTS: Final = ("Africa", "Antarctica", "Asia", "Europe", "North America", "Oceania", "South America")


@dataclasses.dataclass(frozen=True, slots=True)
class Page:
    """One page: its file in the bundle, its source in ``docs/site``, the navigation label
    (``None``: not in the navigation), the ``<title>`` and the meta description."""

    file: str
    source: str
    label: str | None
    title: str
    description: str


#: Pages, in navigation order. Titles and descriptions are what search results show, so each
#: is unique, says plainly what the page holds, and fits in a search result (titles of at most
#: 60 characters, descriptions of at most 155; a test checks both).
PAGES: Final[tuple[Page, ...]] = (
    Page(
        "index.html",
        "index.html.j2",
        "Home",
        "Free reference and citation checker for BibTeX | CiteProof",
        "Free, open-source reference checker for BibTeX, LaTeX and PDF. Verifies citations "
        "against Crossref, OpenAlex, arXiv and more. Rule-based, no AI, private.",
    ),
    Page(
        "quick-start.html",
        "quick-start.md",
        "Quick start",
        "Quick start: browser, desktop, Docker or Python | CiteProof",
        "Check a bibliography in minutes: in the browser with nothing to install, with the "
        "desktop app for Windows, macOS and Linux, with Docker, or with pipx.",
    ),
    Page(
        "ci.html",
        "ci.md",
        "Use in CI",
        "Check references in CI with SARIF | CiteProof",
        "Run the BibTeX checker in continuous integration: SARIF results in GitHub code "
        "scanning, failing builds on new errors, and a baseline of accepted findings.",
    ),
    Page(
        "rules.html",
        "rules.html.j2",
        "Rules",
        "Rule reference: every check CiteProof runs",
        "Every rule CiteProof applies: BibTeX syntax, metadata accuracy, duplicates, citation "
        "consistency, style and retractions, with the evidence each needs.",
    ),
    Page(
        "metrics.html",
        "metrics.html.j2",
        "Metrics",
        "Bibliography statistics: the metric catalogue | CiteProof",
        "The statistics every CiteProof report computes about a bibliography, from verified "
        "share to DOI coverage, each with its exact formula and population.",
    ),
    Page(
        "privacy.html",
        "privacy.md",
        "Privacy",
        "Privacy: what the reference checker sends | CiteProof",
        "What leaves your computer when CiteProof checks references: a DOI, or a title with "
        "author surnames and a year, sent to a registry. Never your manuscript.",
    ),
    Page(
        "faq.html",
        "faq.md",
        "FAQ",
        "FAQ: fake or hallucinated citations, verdicts | CiteProof",
        "Detecting fake or hallucinated citations, why an unverified reference is not called "
        "fabricated, registry outages, rule-based checks without AI, privacy.",
    ),
    Page(
        "usage.html",
        "usage.html.j2",
        "Usage",
        "Usage: checks, visits, stars and downloads | CiteProof",
        "How much CiteProof is used: finished checks in the browser edition by country, "
        "website visits, GitHub stars and downloads, with the date of the numbers.",
    ),
    Page(
        "deployment.html",
        "deployment.md",
        "Deployment",
        "Hosting the website and browser edition | CiteProof",
        "Build and host the CiteProof website and browser edition: GitHub Pages, a custom "
        "domain with a CNAME record, WebAssembly types on other static hosts.",
    ),
)

#: The Usage page of a build that counts nothing: it shows only the GitHub and PyPI numbers,
#: so its title and description promise only those.
USAGE_WITHOUT_COUNTING: Final = Page(
    "usage.html",
    "usage.html.j2",
    "Usage",
    "Usage: GitHub stars and downloads | CiteProof",
    "Public usage figures for CiteProof: GitHub stars and forks, release downloads and PyPI "
    "downloads, with the date of the numbers and how they are measured.",
)

#: The page served for a missing address (GitHub Pages serves 404.html at any depth).
NOT_FOUND: Final = Page(
    "404.html",
    "404.html.j2",
    None,
    "Page not found | CiteProof",
    "This page does not exist on the CiteProof website.",
)

#: The small line above the heading of each page, naming the kind of page.
KICKERS: Final[Mapping[str, str]] = {
    "quick-start.html": "Documentation",
    "ci.html": "Documentation",
    "deployment.html": "Documentation",
    "privacy.html": "Policy",
    "faq.html": "Questions",
    "rules.html": "Reference",
    "metrics.html": "Reference",
    "usage.html": "Project",
    "404.html": "Error 404",
}

#: The example on the home page: the ``verify_bib`` golden scenario of the test suite, whose
#: 40 entries reach every verdict. Its replay is checked byte for byte by the tests, and the
#: build checks it again (see :func:`example_run`).
EXAMPLE_DIR: Final = Path("tests", "golden", "verify_bib")
EXAMPLE_BIB: Final = "refs.bib"

#: Section titles of the rule reference, one per rule category, in reference order.
CATEGORY_TITLES: Final[Mapping[RuleCategory, str]] = {
    RuleCategory.SYNTAX: "BibTeX syntax",
    RuleCategory.INTEGRITY: "Reference integrity",
    RuleCategory.METADATA: "Metadata accuracy",
    RuleCategory.DUPLICATES: "Duplicate publications",
    RuleCategory.CONSISTENCY: "Citation consistency",
    RuleCategory.STYLE: "Citation style compliance",
    RuleCategory.STATUS: "Publication status",
    RuleCategory.COVERAGE: "Manuscript citation coverage",
    RuleCategory.EXTRACTION: "Extraction uncertainty",
    RuleCategory.ENGINE: "Tool diagnostics",
}

#: Host names each built-in provider contacts, for the privacy page. A test checks each host
#: against the provider's own module, so this table cannot silently go stale.
PROVIDER_HOSTS: Final[Mapping[str, tuple[str, ...]]] = {
    "arxiv": ("export.arxiv.org",),
    "crossref": ("api.crossref.org",),
    "datacite": ("api.datacite.org",),
    "dblp": ("dblp.org",),
    "doi_ra": ("doi.org",),
    "europepmc": ("www.ebi.ac.uk",),
    "openalex": ("api.openalex.org",),
    "pubmed": ("eutils.ncbi.nlm.nih.gov",),
    "retraction_watch": (),
    "semanticscholar": ("api.semanticscholar.org",),
}

#: Display names of the built-in providers.
PROVIDER_TITLES: Final[Mapping[str, str]] = {
    "arxiv": "arXiv",
    "crossref": "Crossref",
    "datacite": "DataCite",
    "dblp": "DBLP",
    "doi_ra": "doi.org",
    "europepmc": "Europe PMC",
    "openalex": "OpenAlex",
    "pubmed": "PubMed",
    "retraction_watch": "Retraction Watch",
    "semanticscholar": "Semantic Scholar",
}

_FIELD_TEXT: Final = {
    "title": "title",
    "author_surnames": "up to 10 author surnames",
    "year": "year",
}
_ROLE_TEXT: Final = {
    "search_registry": "registry with search",
    "id_registry": "identifier registry",
    "registration_agency": "DOI registration agency",
    "dataset": "local dataset",
}
_KEY_TEXT: Final = {
    "none": "no",
    "optional": "optional",
    "effectively_required": "recommended",
    "required": "required",
}
_SEVERITY_TONE: Final = {
    Severity.ERROR: "tone-error",
    Severity.WARNING: "tone-warning",
    Severity.INFO: "tone-info",
    Severity.OFF: "tone-neutral",
}
_DOMAIN_RE: Final = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_GITHUB_RE: Final = re.compile(r"^https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})$")
_SLUG_DROP: Final = re.compile(r"[^\w\- ]+", re.UNICODE)


class SiteError(Exception):
    """The site cannot be built with the given settings or sources."""


# ----------------------------------------------------------------------------- settings
@dataclasses.dataclass(frozen=True, slots=True)
class Repository:
    """The public repository and the addresses derived from it."""

    url: str
    owner: str
    name: str

    @property
    def releases(self) -> str:
        return f"{self.url}/releases/latest"

    @property
    def issues(self) -> str:
        return f"{self.url}/issues"

    @property
    def image(self) -> str:
        """The container image on the GitHub Container Registry (names are lower case)."""
        return f"ghcr.io/{self.owner.lower()}/{self.name.lower()}"

    @property
    def compose_file(self) -> str:
        # The copy attached to each release runs the published image; the one in the source
        # tree builds the image from a checkout.
        return f"{self.url}/releases/latest/download/compose.yaml"


#: (target, label, archive extension) of the desktop programs attached to each release; the
#: names are those of packaging/pyinstaller/README.md
DESKTOP_TARGETS: Final = (
    ("windows-x64", "Windows (x64)", "zip"),
    ("macos-arm64", "macOS (Apple silicon)", "zip"),
    ("macos-x86_64", "macOS (Intel)", "zip"),
    ("linux-x64", "Linux (x64)", "tar.gz"),
)


def desktop_downloads(repository: Repository | None, version: str | None) -> tuple[tuple[str, str], ...]:
    """(label, address) of each desktop program of release ``version`` and of its SHA256SUMS,
    or nothing when there is no repository or the version is not a published release."""
    if repository is None or version is None:
        return ()
    base = f"{repository.url}/releases/download/v{version}"
    files = tuple(
        (f"{label}, .{ext}", f"{base}/citeproof-{version}-{target}.{ext}")
        for target, label, ext in DESKTOP_TARGETS
    )
    return (*files, ("SHA256SUMS", f"{base}/SHA256SUMS"))


@dataclasses.dataclass(frozen=True, slots=True)
class CountryCount:
    """Visitors from one country (ISO 3166-1 alpha-2 code) as GoatCounter reports them."""

    code: str
    count: int


@dataclasses.dataclass(frozen=True, slots=True)
class UsageStats:
    """Public usage numbers. ``None`` means the source could not be read (or was not asked):
    the page then says "not available yet" and never shows a made-up number."""

    as_of: str | None = None
    site_visits: int | None = None
    browser_checks: int | None = None
    check_countries: tuple[CountryCount, ...] | None = None
    visit_countries: tuple[CountryCount, ...] | None = None
    stars: int | None = None
    forks: int | None = None
    release_downloads: int | None = None
    pypi_last_month: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Settings:
    """Everything that may differ between two builds of the same sources."""

    domain: str | None = None
    repository: Repository | None = None
    browser_dir: Path | None = None
    goatcounter: str | None = None
    google_verification: str | None = None
    bing_verification: str | None = None
    usage: UsageStats = UsageStats()

    @property
    def origin(self) -> str | None:
        """``https://<domain>`` (no trailing slash), or ``None`` without a domain."""
        return f"https://{self.domain}" if self.domain else None

    @property
    def count_endpoint(self) -> str | None:
        """GoatCounter's counting address, or ``None`` when nothing is counted."""
        return f"https://{self.goatcounter}.goatcounter.com/count" if self.goatcounter else None


_GOATCOUNTER_RE: Final = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
_VERIFICATION_RE: Final = re.compile(r"^[A-Za-z0-9_-]{8,100}$")


def parse_domain(value: str | None) -> str | None:
    """A bare host name (no scheme, port or path), lower-cased; empty means no domain."""
    text = (value or "").strip().lower().rstrip(".")
    if not text or text == NO_DOMAIN:
        return None
    if not _DOMAIN_RE.match(text):
        raise SiteError(
            f"SITE_DOMAIN must be a host name such as citeproof.example.org, without https:// "
            f"or a path; got {value!r}"
        )
    return text


def parse_goatcounter(value: str | None) -> str | None:
    """A GoatCounter site code (the ``<code>`` of ``<code>.goatcounter.com``); empty: none."""
    text = (value or "").strip().lower()
    if not text:
        return None
    if not _GOATCOUNTER_RE.match(text):
        raise SiteError(
            "GOATCOUNTER_CODE must be the site code of <code>.goatcounter.com (letters, digits and hyphens)"
        )
    return text


def parse_verification(name: str, value: str | None) -> str | None:
    """A search-engine verification code (the ``content`` of its meta tag); empty: none."""
    text = (value or "").strip()
    if not text:
        return None
    if not _VERIFICATION_RE.match(text):
        raise SiteError(f"{name} must be the code of the verification meta tag (letters, digits, - and _)")
    return text


def parse_repository(value: str | None) -> Repository | None:
    """``https://github.com/<owner>/<repo>`` (a trailing ``/`` or ``.git`` is dropped)."""
    text = (value or "").strip().rstrip("/")
    if text.endswith(".git"):
        text = text[: -len(".git")]
    if not text:
        return None
    match = _GITHUB_RE.match(text)
    if match is None:
        raise SiteError(f"the repository must look like https://github.com/<owner>/<repo>; got {value!r}")
    return Repository(url=text, owner=match.group(1), name=match.group(2))


def configured_repository(root: Path) -> str:
    """``[tool.citeproof.distribution] repository`` from ``pyproject.toml`` ("" when unset)."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return ""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    dist = data.get("tool", {}).get("citeproof", {}).get("distribution", {})
    value = dist.get("repository", "")
    return value if isinstance(value, str) else ""


def resolve_settings(
    *,
    domain: str | None,
    repository: str | None,
    browser: str | None,
    environ: Mapping[str, str],
    root: Path = REPO,
    goatcounter: str | None = None,
    google_verification: str | None = None,
    bing_verification: str | None = None,
    usage: UsageStats | None = None,
) -> Settings:
    """Command-line values win over the environment, which wins over ``pyproject.toml``.

    The domain defaults to :data:`DEFAULT_DOMAIN` when neither gives one (an empty
    environment variable counts as not given); ``none``, or an empty command-line value,
    builds without a domain."""
    if domain is not None:
        dom = parse_domain(domain)
    else:
        dom = parse_domain(environ.get("SITE_DOMAIN") or DEFAULT_DOMAIN)
    repo_text = repository if repository is not None else environ.get("CITEPROOF_REPOSITORY_URL")
    if not repo_text:
        repo_text = configured_repository(root)
    browser_text = browser if browser is not None else environ.get("SITE_BROWSER_DIR")
    browser_dir: Path | None = None
    if browser_text:
        browser_dir = Path(browser_text).resolve()
        if not (browser_dir / "index.html").is_file():
            raise SiteError(f"the browser edition folder has no index.html: {browser_dir}")

    def pick(cli: str | None, env: str) -> str | None:
        return cli if cli is not None else environ.get(env)

    return Settings(
        domain=dom,
        repository=parse_repository(repo_text),
        browser_dir=browser_dir,
        goatcounter=parse_goatcounter(pick(goatcounter, "GOATCOUNTER_CODE")),
        google_verification=parse_verification(
            "SITE_GOOGLE_VERIFICATION", pick(google_verification, "SITE_GOOGLE_VERIFICATION")
        ),
        bing_verification=parse_verification(
            "SITE_BING_VERIFICATION", pick(bing_verification, "SITE_BING_VERIFICATION")
        ),
        usage=usage if usage is not None else UsageStats(),
    )


# ----------------------------------------------------------------------------- data
@dataclasses.dataclass(frozen=True, slots=True)
class RuleRow:
    rule: Rule
    tone: str
    evidence: tuple[str, ...]
    correction: str
    formats: str


@dataclasses.dataclass(frozen=True, slots=True)
class RuleSection:
    category: str
    title: str
    rows: tuple[RuleRow, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class ProviderRow:
    name: str
    title: str
    role: str
    identifiers: str
    search: str
    hosts: tuple[str, ...]
    key: str
    licence: str
    terms_url: str


def evidence_text(rule: Rule) -> tuple[str, ...]:
    """One line per ``required_evidence`` item."""
    out = []
    for item in rule.required_evidence:
        if item.source == "any":
            who = "any registry" if item.min_sources == 1 else f"{item.min_sources} independent sources"
        else:
            who = PROVIDER_TITLES.get(item.source, item.source)
        out.append(f"{who}: {', '.join(item.fields)}" if item.fields else who)
    return tuple(out)


def correction_text(rule: Rule) -> str:
    """The correction policy in words."""
    policy = rule.correction_policy
    if policy.mode is CorrectionMode.NONE:
        return "report only"
    words = "automatic fix" if policy.mode is CorrectionMode.AUTOFIX else "suggested fix"
    parts = [words]
    if policy.field:
        parts.append(f"of {policy.field}")
    if policy.from_ref:
        parts.append(f"from {policy.from_ref}")
    text = " ".join(parts)
    notes = []
    if policy.requires_agreement > 1:
        notes.append(f"{policy.requires_agreement} independent sources must agree")
    if policy.basis == "identifier_lookup":
        notes.append("only from a lookup of an identifier already in the entry")
    if policy.mode is CorrectionMode.SUGGEST:
        notes.append("needs your approval")
    return text + (f" ({'; '.join(notes)})" if notes else "")


def rule_sections() -> tuple[RuleSection, ...]:
    """Every built-in rule, grouped by category in the order of :data:`CATEGORY_TITLES`."""
    catalogue = rule_catalogue(CiteProofConfig(), project_root=str(REPO))
    by_category: dict[RuleCategory, list[RuleRow]] = {c: [] for c in CATEGORY_TITLES}
    for entry in catalogue.rules:
        if not entry.builtin:
            continue
        rule = entry.rule
        by_category[rule.category].append(
            RuleRow(
                rule=rule,
                tone=_SEVERITY_TONE[rule.severity],
                evidence=evidence_text(rule),
                correction=correction_text(rule),
                formats=", ".join(str(f) for f in rule.applicable_formats),
            )
        )
    return tuple(
        RuleSection(category=c.value, title=CATEGORY_TITLES[c], rows=tuple(sorted(rows, key=_rule_order)))
        for c, rows in by_category.items()
        if rows
    )


def _rule_order(row: RuleRow) -> tuple[str, int]:
    prefix, _, number = row.rule.id.rpartition("-")
    return (prefix, int(number) if number.isdigit() else 0)


def metric_definitions() -> tuple[MetricDefinition, ...]:
    return tuple(sorted(load_metric_definitions(), key=lambda m: m.key))


def provider_capabilities() -> dict[str, ProviderCapabilities]:
    """Declared capabilities of every built-in provider; nothing is sent (offline transport)."""
    config = CiteProofConfig()
    out: dict[str, ProviderCapabilities] = {}
    for name, cls in provider_classes().items():
        context = provider_context(config, name)
        if hasattr(cls, "dataset"):
            instance = cls(NullDatasetIndex(), context)
        else:
            instance = cls(OfflineTerminal(clock=SystemClock()), context)
        out[name] = instance.capabilities()
    return out


def provider_rows() -> tuple[ProviderRow, ...]:
    rows = []
    for name, caps in sorted(provider_capabilities().items()):
        if name not in PROVIDER_HOSTS or name not in PROVIDER_TITLES:
            raise SiteError(f"provider {name!r} has no entry in PROVIDER_HOSTS / PROVIDER_TITLES")
        rows.append(
            ProviderRow(
                name=name,
                title=PROVIDER_TITLES[name],
                role=_ROLE_TEXT.get(caps.role.value, caps.role.value),
                identifiers=", ".join(t.value for t in caps.lookup_id_types),
                search=", ".join(_FIELD_TEXT.get(f.value, f.value) for f in caps.search_fields),
                hosts=PROVIDER_HOSTS[name],
                key=_KEY_TEXT.get(caps.key_requirement, caps.key_requirement),
                licence=caps.data_license,
                terms_url=caps.terms_url,
            )
        )
    return tuple(rows)


# ----------------------------------------------------------------------------- usage numbers
@dataclasses.dataclass(frozen=True, slots=True)
class Country:
    code: str
    name: str
    continent: str


def load_countries(source: Path) -> dict[str, Country]:
    """The committed ISO 3166 table: code -> name and continent."""
    lines = [
        line
        for line in (source / COUNTRY_TABLE).read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    out: dict[str, Country] = {}
    for row in csv.DictReader(lines):
        code, name, continent = row["code"], row["name"], row["continent"]
        if not re.fullmatch(r"[A-Z]{2}", code) or continent not in CONTINENTS or code in out:
            raise SiteError(f"{COUNTRY_TABLE.as_posix()}: bad row {row!r}")
        out[code] = Country(code=code, name=name, continent=continent)
    return out


def _count(value: object) -> int | None:
    """A non-negative integer from JSON, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _countries_from_json(value: object) -> tuple[CountryCount, ...] | None:
    if not isinstance(value, list):
        return None
    out: list[CountryCount] = []
    for item in value:
        if not isinstance(item, dict):
            return None
        code, count = item.get("code"), _count(item.get("count"))
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z]{2}", code) or count is None:
            return None
        out.append(CountryCount(code=code, count=count))
    return tuple(sorted(out, key=lambda c: c.code))


def usage_to_json(usage: UsageStats) -> str:
    """The usage numbers as canonical JSON (sorted keys), for ``--save-usage``."""

    def countries(value: tuple[CountryCount, ...] | None) -> list[dict[str, Any]] | None:
        return None if value is None else [{"code": c.code, "count": c.count} for c in value]

    data = {
        "as_of": usage.as_of,
        "site_visits": usage.site_visits,
        "browser_checks": usage.browser_checks,
        "check_countries": countries(usage.check_countries),
        "visit_countries": countries(usage.visit_countries),
        "stars": usage.stars,
        "forks": usage.forks,
        "release_downloads": usage.release_downloads,
        "pypi_last_month": usage.pypi_last_month,
    }
    return json.dumps(data, sort_keys=True, indent=1) + "\n"


def usage_from_json(text: str) -> UsageStats:
    """Usage numbers written by :func:`usage_to_json`; a malformed value becomes ``None``."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SiteError(f"the usage file is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise SiteError("the usage file must hold a JSON object")
    as_of = data.get("as_of")
    if not (isinstance(as_of, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of)):
        as_of = None
    return UsageStats(
        as_of=as_of,
        site_visits=_count(data.get("site_visits")),
        browser_checks=_count(data.get("browser_checks")),
        check_countries=_countries_from_json(data.get("check_countries")),
        visit_countries=_countries_from_json(data.get("visit_countries")),
        stars=_count(data.get("stars")),
        forks=_count(data.get("forks")),
        release_downloads=_count(data.get("release_downloads")),
        pypi_last_month=_count(data.get("pypi_last_month")),
    )


#: ``get(url, headers) -> (HTTP status, body)``; status 0 when nothing came back.
HttpGet = Callable[[str, Mapping[str, str]], tuple[int, bytes]]

_MAX_BODY: Final = 5_000_000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect. urllib would otherwise repeat the request, with all of its
    headers (an ``Authorization`` token included), at whatever address the redirect names,
    on another host and even over plain http. A redirected usage source is reported as
    not available instead."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _open(request: urllib.request.Request, *, timeout: float = 20) -> tuple[int, bytes]:
    """Send ``request`` without following redirects. Errors become a status, never an
    exception (whose text could hold a request header): an HTTP error gives its status
    (a refused redirect gives the 3xx status), anything else gives 0."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status), response.read(_MAX_BODY)
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError):
        # http.client.HTTPException covers malformed answers (IncompleteRead, LineTooLong,
        # BadStatusLine), which are not OSErrors
        return 0, b""


def urllib_get(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
    """A plain HTTPS GET with a 20-second timeout that never follows a redirect. Errors
    become a status, never an exception."""
    if not url.startswith("https://"):
        raise SiteError("usage sources are read over https only")
    # the scheme is checked above
    request = urllib.request.Request(url, headers={"User-Agent": "citeproof-site-build", **headers})  # noqa: S310
    return _open(request)


def _get_json(get: HttpGet, url: str, headers: Mapping[str, str]) -> tuple[int, Any]:
    if not url.startswith("https://"):
        raise SiteError("usage sources are read over https only")
    status, body = get(url, headers)
    if status != 200:
        return status, None
    try:
        return status, json.loads(body)
    except ValueError:
        return status, None


def _goatcounter_countries(data: Any, known: Mapping[str, Country]) -> tuple[CountryCount, ...] | None:
    """``/api/v0/stats/locations`` answer -> counts per known country (regions folded into
    their country; unknown locations left out)."""
    if not isinstance(data, dict) or not isinstance(data.get("stats"), list):
        return None
    totals: dict[str, int] = {}
    for item in data["stats"]:
        if not isinstance(item, dict):
            return None
        ident, count = item.get("id"), _count(item.get("count"))
        if not isinstance(ident, str) or count is None:
            return None
        code = ident[:2].upper()
        if code in known and count > 0:
            totals[code] = totals.get(code, 0) + count
    return tuple(CountryCount(code=c, count=n) for c, n in sorted(totals.items()))


def fetch_goatcounter(
    code: str, token: str, *, since: str, until: str, get: HttpGet, known: Mapping[str, Country]
) -> tuple[dict[str, Any], list[str]]:
    """Visits, finished checks and their countries from the GoatCounter API (v0)."""
    base = f"https://{code}.goatcounter.com/api/v0"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    span = urllib.parse.urlencode({"start": since, "end": until})
    out: dict[str, Any] = {}
    notes: list[str] = []
    status, hits = _get_json(get, f"{base}/stats/hits?{span}&limit=100", headers)
    event_id: int | None = None
    if isinstance(hits, dict) and isinstance(hits.get("hits"), list):
        for item in hits["hits"]:
            if isinstance(item, dict) and item.get("path") == CHECK_EVENT and item.get("event") is True:
                event_id = _count(item.get("path_id"))
                out["browser_checks"] = _count(item.get("count"))
        if event_id is None and hits.get("more") is not True:
            out["browser_checks"] = 0  # the answer is complete and holds no finished check
            out["check_countries"] = ()
    else:
        notes.append(f"GoatCounter hits: not available (HTTP {status})")
    status, total = _get_json(get, f"{base}/stats/total?{span}", headers)
    if isinstance(total, dict) and _count(total.get("total")) is not None:
        visits = int(total["total"]) - (_count(total.get("total_events")) or 0)
        out["site_visits"] = visits if visits >= 0 else None
    else:
        notes.append(f"GoatCounter total: not available (HTTP {status})")
    if event_id is not None:
        status, data = _get_json(
            get, f"{base}/stats/locations?{span}&limit=300&include_paths={event_id}", headers
        )
        out["check_countries"] = _goatcounter_countries(data, known)
        if out["check_countries"] is None:
            notes.append(f"GoatCounter locations of checks: not available (HTTP {status})")
    excl = f"&exclude_paths={event_id}" if event_id is not None else ""
    status, data = _get_json(get, f"{base}/stats/locations?{span}&limit=300{excl}", headers)
    out["visit_countries"] = _goatcounter_countries(data, known)
    if out["visit_countries"] is None:
        notes.append(f"GoatCounter locations of visits: not available (HTTP {status})")
    return out, notes


def fetch_github(
    repository: Repository, token: str | None, *, get: HttpGet
) -> tuple[dict[str, Any], list[str]]:
    """Stars, forks and release downloads from the GitHub REST API."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    api = f"https://api.github.com/repos/{repository.owner}/{repository.name}"
    out: dict[str, Any] = {}
    notes: list[str] = []
    status, repo = _get_json(get, api, headers)
    if isinstance(repo, dict):
        out["stars"] = _count(repo.get("stargazers_count"))
        out["forks"] = _count(repo.get("forks_count"))
    else:
        notes.append(f"GitHub repository: not available (HTTP {status})")
    downloads = 0
    for page in range(1, 11):
        status, releases = _get_json(get, f"{api}/releases?per_page=100&page={page}", headers)
        if not isinstance(releases, list):
            notes.append(f"GitHub releases: not available (HTTP {status})")
            return out, notes
        for release in releases:
            assets = release.get("assets") if isinstance(release, dict) else None
            for asset in assets if isinstance(assets, list) else ():
                count = _count(asset.get("download_count")) if isinstance(asset, dict) else None
                if count is None:
                    notes.append("GitHub releases: unexpected answer")
                    return out, notes
                downloads += count
        if len(releases) < 100:
            out["release_downloads"] = downloads
            return out, notes
    notes.append("GitHub releases: more than 1000 releases, not counted")
    return out, notes


def fetch_pypi(package: str, *, get: HttpGet) -> tuple[dict[str, Any], list[str]]:
    """Downloads in the last 30 days from pypistats.org (mirrors excluded by the service)."""
    status, data = _get_json(get, f"https://pypistats.org/api/packages/{package}/recent", {})
    inner = data.get("data") if isinstance(data, dict) else None
    count = _count(inner.get("last_month")) if isinstance(inner, dict) else None
    if count is None:
        return {}, [f"PyPI downloads: not available (HTTP {status})"]
    return {"pypi_last_month": count}, []


def fetch_usage(
    settings: Settings,
    environ: Mapping[str, str],
    *,
    get: HttpGet = urllib_get,
    today: dt.date | None = None,
    root: Path = REPO,
) -> tuple[UsageStats, list[str]]:
    """Read every usage source that is configured. Returns the numbers and one note per
    source that could not be read (the notes never hold a token)."""
    day = today or dt.datetime.now(dt.UTC).date()
    values: dict[str, Any] = {}
    notes: list[str] = []
    token = environ.get("GOATCOUNTER_API_TOKEN", "").strip()
    if settings.goatcounter and token:
        known = load_countries(root / SOURCE)
        part, more = fetch_goatcounter(
            settings.goatcounter, token, since=USAGE_SINCE, until=day.isoformat(), get=get, known=known
        )
        values.update(part)
        notes += more
    elif settings.goatcounter:
        notes.append("GoatCounter: GOATCOUNTER_API_TOKEN is not set; visit numbers not read")
    if settings.repository is not None:
        part, more = fetch_github(
            settings.repository, environ.get("GITHUB_TOKEN", "").strip() or None, get=get
        )
        values.update(part)
        notes += more
    part, more = fetch_pypi(PYPI_PACKAGE, get=get)
    values.update(part)
    notes += more
    return dataclasses.replace(UsageStats(), as_of=day.isoformat(), **values), notes


@dataclasses.dataclass(frozen=True, slots=True)
class ContinentRow:
    continent: str
    countries: tuple[tuple[str, int], ...]  # (name, visitors), most first

    @property
    def total(self) -> int:
        return sum(n for _, n in self.countries)


def continent_rows(counts: Sequence[CountryCount], known: Mapping[str, Country]) -> tuple[ContinentRow, ...]:
    """Countries grouped by continent: continents by visitors (most first, then by name),
    countries likewise."""
    groups: dict[str, list[tuple[str, int]]] = {}
    for item in counts:
        country = known.get(item.code)
        if country is None or item.count <= 0:
            continue
        groups.setdefault(country.continent, []).append((country.name, item.count))
    rows = [
        ContinentRow(continent=c, countries=tuple(sorted(v, key=lambda x: (-x[1], x[0]))))
        for c, v in groups.items()
    ]
    return tuple(sorted(rows, key=lambda r: (-r.total, r.continent)))


def format_count(value: int) -> str:
    """``12345`` -> ``12,345``."""
    return f"{value:,}"


_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def format_day(iso: str) -> str:
    """``2026-12-16`` -> ``16 December 2026``."""
    day = dt.date.fromisoformat(iso)
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def usage_context(settings: Settings, source: Path) -> dict[str, Any]:
    """What the Usage page shows; every number is either from a source or ``None``."""
    known = load_countries(source)
    usage = settings.usage
    checks = continent_rows(usage.check_countries or (), known) if usage.check_countries is not None else None
    visits = continent_rows(usage.visit_countries or (), known) if usage.visit_countries is not None else None
    return {
        "usage": usage,
        "usage_day": format_day(usage.as_of) if usage.as_of else None,
        "check_continents": checks,
        "visit_continents": visits,
        "check_country_count": sum(len(r.countries) for r in checks or ()),
        "visit_country_count": sum(len(r.countries) for r in visits or ()),
        "fmt": format_count,
    }


# ----------------------------------------------------------------------------- Markdown
def slugify(text: str) -> str:
    """GitHub-style heading anchor: lower case, punctuation dropped, spaces to hyphens."""
    slug = _SLUG_DROP.sub("", text.strip().lower()).replace(" ", "-")
    return re.sub(r"-{2,}", "-", slug).strip("-") or "section"


def _markdown() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": True, "typographer": False}).enable("table")


@dataclasses.dataclass(frozen=True, slots=True)
class RenderedMarkdown:
    """A rendered Markdown page. ``title`` is the text of its ``#`` heading and ``anchor`` that
    heading's id; ``intro`` holds the paragraphs that directly follow the heading (shown as the
    lead in the page head); ``body`` is everything else, without the heading and the intro."""

    title: str
    body: str
    toc: tuple[tuple[str, str], ...]
    intro: str = ""
    anchor: str = ""


def _inline_text(token: Token) -> str:
    return "".join(child.content for child in token.children or () if child.type in {"text", "code_inline"})


def _intro_end(tokens: Sequence[Token], start: int) -> int:
    """Index after the run of paragraphs that begins at ``start`` (``start`` if there is none)."""
    end = start
    while end < len(tokens) and tokens[end].type == "paragraph_open":
        while tokens[end].type != "paragraph_close":
            end += 1
        end += 1
    return end


_H2 = re.compile(r'(?=<h2 id="([^"]+)">)')
_H3 = re.compile(r'(?=<h3 id="([^"]+)">)')


def _split(html: str, pattern: re.Pattern[str]) -> tuple[str, list[tuple[str, str]]]:
    """The text before the first match, then (heading id, text from that heading on) pairs."""
    pieces = pattern.split(html)  # a lookahead with one group: lead, id, piece, id, piece, ...
    return pieces[0], [(pieces[i], pieces[i + 1].strip()) for i in range(1, len(pieces), 2)]


def _sections(body: str) -> str:
    """Every second-level heading opens a section, as in the app; within a section, each
    third-level heading and what follows it is a part, and the parts are set side by side on
    a wide window (``div.parts`` of ``section.part``)."""
    lead, sections = _split(body, _H2)
    out = [lead]
    for anchor, text in sections:
        head, parts = _split(text, _H3)
        if parts:
            inner = "".join(
                f'<section class="part" aria-labelledby="{a}">\n{h}\n</section>\n' for a, h in parts
            )
            text = f'{head.strip()}\n<div class="parts">\n{inner}</div>'
        out.append(f'<section class="section" aria-labelledby="{anchor}">\n{text}\n</section>\n')
    return "".join(out)


def render_markdown(text: str) -> RenderedMarkdown:
    """Markdown to HTML with heading anchors; the ``#`` heading is the page title."""
    md = _markdown()
    tokens = md.parse(text)
    used: dict[str, int] = {}
    title = ""
    anchor_h1 = ""
    head: tuple[int, int] | None = None
    toc: list[tuple[str, str]] = []
    for i, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        label = _inline_text(tokens[i + 1])
        slug = slugify(label)
        count = used.get(slug, 0)
        used[slug] = count + 1
        anchor = slug if count == 0 else f"{slug}-{count + 1}"
        token.attrSet("id", anchor)
        if token.tag == "h1" and not title:
            title = label
            anchor_h1 = anchor
            head = (i, i + 3)  # heading_open, inline, heading_close
        elif token.tag == "h2":
            toc.append((anchor, label))
    if not title or head is None:
        raise SiteError("every Markdown page starts with a '# Title' heading")
    start, after = head
    end = _intro_end(tokens, after)
    for token in tokens[after:end]:
        if token.type == "paragraph_open":
            token.attrSet("class", "lead")
    intro = md.renderer.render(tokens[after:end], md.options, {})
    body = md.renderer.render(tokens[:start] + tokens[end:], md.options, {})
    # the alignment of table columns becomes a class: the pages allow no inline styles
    body = body.replace(' style="text-align:right"', ' class="num"')
    body = body.replace(' style="text-align:center"', ' class="center"')
    body = body.replace(' style="text-align:left"', "")
    # only the tables Markdown made (a bare <table>) get the scrolling wrapper: a table written
    # as HTML in the page brings its own, and must not have its closing tag wrapped twice
    body = re.sub(r"<table>.*?</table>", r'<div class="table-wrap">\g<0></div>', body, flags=re.S)
    body = _sections(body)
    return RenderedMarkdown(title=title, body=body, toc=tuple(toc), intro=intro, anchor=anchor_h1)


# ----------------------------------------------------------------------------- example run
@dataclasses.dataclass(frozen=True, slots=True)
class ExampleFinding:
    tone: str
    label: str
    code: str
    explanation: str
    count: int
    keys: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class ExampleFindings:
    """One findings table of the example: the rows with something found and the folded line."""

    caption: str
    rows: tuple[ExampleFinding, ...]
    none_labels: tuple[str, ...]
    held_text: str
    unchecked_text: str


@dataclasses.dataclass(frozen=True, slots=True)
class ExampleRun:
    """The run overview of the example check, as plain values for the home page template.
    Every figure and sentence is taken from the report view of a real replay; none is typed."""

    board_title: str
    #: (kind, label, count, note) of each board row with a count, most serious first
    board: tuple[tuple[str, str, int, str | None], ...]
    headline_key: str
    headline_tone: str
    headline_rest: str
    publications: int
    records: int
    record_sources: tuple[tuple[str, int], ...]
    #: (count, word) per severity, e.g. (18, "errors")
    issues: tuple[tuple[int, str], ...]
    suppressed: int
    findings: tuple[ExampleFindings, ...]
    action: str | None
    result_hash: str
    as_of: str
    source: str
    #: (citation key, line of its entry in the example's .bib file), for links to the source
    key_lines: tuple[tuple[str, int], ...] = ()


_BIB_ENTRY: Final = re.compile(r"^\s*@\w+\s*\{\s*([^,\s]+)\s*,")


def _entry_lines(text: str) -> tuple[tuple[str, int], ...]:
    """(key, 1-based line) of each entry of a .bib text, in file order."""
    found: list[tuple[str, int]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = _BIB_ENTRY.match(line)
        if match:
            found.append((match.group(1), number))
    return tuple(found)


def _scenario_constant(text: str, name: str) -> str:
    match = re.search(rf"^{name} = (.+)$", text, re.MULTILINE)
    if match is None:
        raise SiteError(f"{EXAMPLE_DIR}/scenario.py no longer defines {name}")
    return match.group(1).strip()


def _example_findings(caption: str, fold: FindingsFold) -> ExampleFindings:
    shown: Sequence[FindingRow] = fold.shown
    return ExampleFindings(
        caption=caption,
        rows=tuple(
            ExampleFinding(
                tone=row.tone,
                label=row.label,
                code=row.code,
                explanation=row.explanation,
                count=row.count,
                keys=tuple(item.label for item in row.items),
            )
            for row in shown
        ),
        none_labels=tuple(fold.none_labels),
        held_text=fold.held_text,
        unchecked_text=fold.unchecked_text,
    )


@functools.lru_cache(maxsize=4)
def example_run(root: Path) -> ExampleRun:
    """Replay the committed evidence snapshot of the ``verify_bib`` golden scenario, exactly
    as ``tests/golden/verify_bib/scenario.py`` does (no network code path exists in a replay),
    check that the result is byte for byte the committed one, and return the run overview of
    its report. Cached per source tree: the replay takes a few seconds."""
    golden = root / EXAMPLE_DIR
    snapshot = golden / "snapshot.cpsnap"
    expected = golden / "expected" / "result.json"
    scenario = golden / "scenario.py"
    for path in (golden / EXAMPLE_BIB, snapshot, expected, scenario):
        if not path.is_file():
            raise SiteError(f"the example on the home page needs {path.relative_to(root)}")
    # the same date and start time as the scenario (its AS_OF and START constants)
    as_of = "2026-12-11"
    start = dt.datetime(2026, 12, 11, 9, 0, tzinfo=dt.UTC)
    constants = scenario.read_text(encoding="utf-8")
    if (
        _scenario_constant(constants, "AS_OF") != f'"{as_of}"'
        or _scenario_constant(constants, "START") != "datetime(2026, 12, 11, 9, 0, tzinfo=UTC)"
    ):
        raise SiteError(f"the date of {EXAMPLE_DIR}/scenario.py changed; update example_run")
    bundle = read_snapshot(snapshot)
    options = RunOptions(
        command="verify",
        mode=RunMode.REPLAY,
        snapshot=bundle.manifest.snapshot_id,
        as_of=as_of,
        dry_run=True,
        strict_replay=True,
    )
    clock = FakeClock(start)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(golden),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    outcome = run_pipeline((EXAMPLE_BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
    if outcome.result.canonical_json() != expected.read_bytes():
        raise SiteError(f"the example run no longer matches {EXAMPLE_DIR.as_posix()}/expected/result.json")
    view = build_view(outcome.report)
    headline = view.headline
    issues = tuple(
        (n, SEVERITY_LABEL.get(sev, sev.value).lower() + ("s" if n != 1 and sev is not Severity.INFO else ""))
        for sev, n in zip(view.severities, view.severity_totals, strict=True)
    )
    return ExampleRun(
        board_title=view.board_title,
        board=tuple((r.kind, r.label, r.count, r.note) for r in view.board if r.count),
        headline_key=headline.key if headline else "",
        headline_tone=headline.tone if headline else "",
        headline_rest=headline.rest if headline else "",
        publications=len(view.publications),
        records=len(view.records),
        record_sources=tuple(view.record_sources),
        issues=issues,
        suppressed=view.suppressed_total,
        findings=(
            _example_findings("Findings that matter most", view.fold(view.key_findings)),
            _example_findings("Other findings", view.fold(view.other_findings)),
        ),
        action=view.primary.action if view.primary else None,
        result_hash=outcome.result_hash,
        as_of=str(outcome.manifest.as_of_date),
        source=f"{EXAMPLE_DIR.as_posix()}/{EXAMPLE_BIB}",
        key_lines=_entry_lines((golden / EXAMPLE_BIB).read_text(encoding="utf-8")),
    )


# ----------------------------------------------------------------------------- rendering
def _environment(source: Path) -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(source)),
        autoescape=jinja2.select_autoescape(enabled_extensions=("html", "html.j2"), default=False),
        undefined=jinja2.StrictUndefined,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    return env


def content_security_policy(settings: Settings) -> str:
    """The Content-Security-Policy of every documentation page: nothing is loaded from another
    site. Without counting the pages run no script at all; with counting they run only the
    site's own ``assets/count.js``, which may send its image request to GoatCounter."""
    parts = ["default-src 'none'"]
    if settings.count_endpoint:
        parts.append("script-src 'self'")
    parts.append("style-src 'self'")
    parts.append("font-src 'self'")
    img = "img-src 'self'"
    if settings.goatcounter:
        img += f" https://{settings.goatcounter}.goatcounter.com"
    parts += [img, "base-uri 'none'", "form-action 'none'", "object-src 'none'"]
    return "; ".join(parts)


def page_url(settings: Settings, file: str) -> str | None:
    """The absolute address of a page (``https://<domain>/`` for the home page)."""
    if settings.origin is None:
        return None
    return f"{settings.origin}/" if file == "index.html" else f"{settings.origin}/{file}"


_RELEASE_RE: Final = re.compile(r"^\d+(?:\.\d+)*(?:\.post\d+)?$")


def release_version(version: str) -> str | None:
    """``version`` when it names a final release (``1.2.0``), else ``None``: the public site
    does not show development or pre-release versions such as ``0.1.0.dev0`` or ``1.0rc1``."""
    return version if _RELEASE_RE.match(version) else None


def json_ld(data: Mapping[str, Any]) -> str:
    """Structured data for a ``<script type="application/ld+json">`` block: canonical JSON in
    which ``<`` is escaped, so the text can never end the script element."""
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def software_application(settings: Settings, description: str) -> dict[str, Any]:
    """schema.org ``SoftwareApplication`` for the home page."""
    data: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": "CiteProof",
        "description": description,
        "applicationCategory": "EducationalApplication",
        "applicationSubCategory": "Reference and citation checker",
        "operatingSystem": "Windows, macOS, Linux, web browser",
        "license": "https://opensource.org/licenses/MIT",
        "isAccessibleForFree": True,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
        "featureList": [
            "Checks BibTeX, LaTeX (.tex, .aux, .bcf, .bbl) and PDF reference lists",
            "Verifies references against Crossref, DataCite, OpenAlex, DBLP, arXiv, Semantic "
            "Scholar, PubMed, Europe PMC and doi.org",
            "Flags retracted works and possibly fabricated references",
            "Finds duplicate entries and unused or missing citations",
            "Proposes BibTeX corrections backed by registry records",
            "Rule-based and deterministic, with no AI or machine learning",
        ],
    }
    version = release_version(citeproof.__version__)
    if version is not None:
        data["softwareVersion"] = version
    if settings.origin:
        data["url"] = f"{settings.origin}/"
        data["image"] = f"{settings.origin}/{SOCIAL_IMAGE}"
    if settings.repository is not None:
        data["downloadUrl"] = settings.repository.releases
        data["sameAs"] = [settings.repository.url]
    return data


_FAQ_BLOCKS: Final = frozenset({"p", "li", "pre", "h3", "h4", "ul", "ol", "blockquote"})


class _FaqParser(HTMLParser):
    """Question (second-level heading) and answer (the plain text up to the next one) pairs.

    A table in an answer becomes one sentence per body row (``first cell: other cells.``);
    its header row is left out, so the plain-text answer does not run cells together."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str]] = []
        self._question: list[str] | None = None
        self._answer: list[str] = []
        self._in_heading = False
        self._row: list[str] | None = None
        self._row_is_body = False
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "h2":
            self._flush()
            self._question, self._answer, self._in_heading = [], [], True
        elif tag == "tr":
            self._row, self._row_is_body = [], False
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []
            self._row_is_body = self._row_is_body or tag == "td"
        elif tag in _FAQ_BLOCKS:
            self._answer.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "h2":
            self._in_heading = False
        elif tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            cells = [c for c in self._row if c]
            if self._row_is_body and cells:
                head, rest = cells[0], [c.rstrip(".") for c in cells[1:]]
                sentence = f"{head}: {', '.join(rest)}." if rest else f"{head.rstrip('.')}."
                self._answer.append(f" {sentence} ")
            self._row = None
        elif tag in _FAQ_BLOCKS:
            self._answer.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_heading and self._question is not None:
            self._question.append(data)
        elif self._cell is not None:
            self._cell.append(data)
        elif self._question is not None and self._row is None:
            self._answer.append(data)

    def _flush(self) -> None:
        if self._question is not None:
            question = " ".join("".join(self._question).split())
            answer = " ".join("".join(self._answer).split())
            if question and answer:
                self.items.append((question, answer))
        self._question = None

    def close(self) -> None:
        super().close()
        self._flush()


def faq_items(body: str) -> tuple[tuple[str, str], ...]:
    """The questions and answers of the rendered FAQ page."""
    parser = _FaqParser()
    parser.feed(body)
    parser.close()
    return tuple(parser.items)


def faq_page(items: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """schema.org ``FAQPage`` for the FAQ."""
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in items
        ],
    }


def _context(settings: Settings) -> dict[str, Any]:
    verification: list[tuple[str, str]] = []
    if settings.google_verification:
        verification.append(("google-site-verification", settings.google_verification))
    if settings.bing_verification:
        verification.append(("msvalidate.01", settings.bing_verification))
    return {
        "version": release_version(citeproof.__version__),
        "repository": settings.repository,
        "desktop_downloads": desktop_downloads(settings.repository, release_version(citeproof.__version__)),
        "domain": settings.domain,
        "origin": settings.origin,
        "has_browser": settings.browser_dir is not None,
        "browser_href": "browser/",
        "csp": content_security_policy(settings),
        "pages": tuple((p.file, p.label) for p in PAGES if p.label is not None),
        "counting": settings.count_endpoint is not None,
        "count_endpoint": settings.count_endpoint,
        "count_script": COUNT_SCRIPT,
        "social_image": f"{settings.origin}/{SOCIAL_IMAGE}" if settings.origin else None,
        "social_image_alt": SOCIAL_IMAGE_ALT,
        "social_image_size": SOCIAL_IMAGE_SIZE,
        "site_verification": tuple(verification),
        "root": "",
        "asset_root": "",
        "noindex": False,
        "structured_data": None,
        "inline_css": None,
    }


def _page_context(base: Mapping[str, Any], settings: Settings, page: Page) -> dict[str, Any]:
    context = dict(base)
    context.update(
        current=page.file,
        page_title=page.title,
        head_title=page.title,
        description=page.description,
        canonical=page_url(settings, page.file),
        kicker=KICKERS.get(page.file, ""),
    )
    if page.file != "index.html":
        context["site_verification"] = ()
    return context


def page_for(settings: Settings, page: Page) -> Page:
    """The page as this build renders it: without counting, the Usage page's title and
    description promise only the numbers it can show."""
    if page.file == USAGE_WITHOUT_COUNTING.file and settings.count_endpoint is None:
        return USAGE_WITHOUT_COUNTING
    return page


def render_pages(settings: Settings, source: Path, root: Path | None = None) -> dict[str, bytes]:
    """Every page of the site, keyed by its file name in the bundle. ``root`` is the source
    tree (by default the folder two levels above ``source``)."""
    env = _environment(source)
    base = _context(settings)
    base["providers"] = provider_rows()
    out: dict[str, bytes] = {}
    for listed in PAGES:
        page = page_for(settings, listed)
        context = _page_context(base, settings, page)
        src = page.source
        if src.endswith(".md"):
            markdown = env.get_template(f"pages/{src}").render(**context)
            rendered = render_markdown(markdown)
            context.update(
                page_title=rendered.title,
                body=rendered.body,
                toc=rendered.toc,
                intro=rendered.intro,
                anchor=rendered.anchor,
            )
            if page.file == "faq.html":
                context["structured_data"] = json_ld(faq_page(faq_items(rendered.body)))
            text = env.get_template("templates/page.html.j2").render(**context)
        else:
            if src == "rules.html.j2":
                sections = rule_sections()
                context.update(sections=sections, rule_count=sum(len(s.rows) for s in sections))
            elif src == "metrics.html.j2":
                context.update(metrics=metric_definitions())
            elif src == "usage.html.j2":
                context.update(usage_context(settings, source))
            elif src == "index.html.j2":
                context["structured_data"] = json_ld(software_application(settings, page.description))
                context["example"] = example_run((root or source.parent.parent).resolve())
            text = env.get_template(f"templates/{src}").render(**context)
        out[page.file] = _tidy(text).encode("utf-8")
    out[NOT_FOUND.file] = render_not_found(settings, env, base, root or source.parent.parent)
    return out


def not_found_root(settings: Settings) -> str:
    """The prefix of every link on the page for a missing address. GitHub Pages serves that
    page at any depth (for ``/a/b/missing`` too), so its links must not be relative: with a
    domain they start with ``https://<domain>/``; without one, with the GitHub Pages address
    of the repository (``https://<owner>.github.io/<repository>/``). Only a build with neither
    falls back to relative links, which work for missing addresses at the top level."""
    if settings.origin:
        return f"{settings.origin}/"
    repo = settings.repository
    if repo is None:
        return ""
    host = f"{repo.owner.lower()}.github.io"
    return f"https://{host}/" if repo.name.lower() == host else f"https://{host}/{repo.name}/"


def inline_stylesheets(root: Path) -> str:
    """The site's two stylesheets as one block of text for a ``<style>`` element, already in
    the form the page tidying leaves unchanged (so that its CSP hash stays valid)."""
    text = (
        (root / SHARED_CSS).read_text(encoding="utf-8")
        + "\n"
        + (root / SOURCE / "assets" / "site.css").read_text(encoding="utf-8")
    )
    if "</" in text:
        raise SiteError("a stylesheet contains '</', which cannot be inlined in a <style> element")
    return _tidy(text).strip("\n")


def style_hash(css: str) -> str:
    """The CSP source of the ``<style>`` element that holds ``css`` on lines of its own."""
    digest = hashlib.sha256(("\n" + css + "\n").encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def render_not_found(
    settings: Settings, env: jinja2.Environment, base: Mapping[str, Any], root: Path
) -> bytes:
    """The page for a missing address. It carries its stylesheets inline (allowed by their
    hash in its CSP), so it is styled on every origin (a preview, the github.io address before
    the domain is live) and at every depth, and its links start with :func:`not_found_root`."""
    css = inline_stylesheets(root)
    csp = content_security_policy(settings).replace("style-src 'self'", f"style-src {style_hash(css)}")
    context = _page_context(base, settings, NOT_FOUND)
    context.update(
        root=not_found_root(settings),
        # what the page loads stays on the site's own domain (a github.io address is another
        # site for the page's policy); without a domain the icon and the counting script are
        # relative, which only affects them at deeper addresses
        asset_root=f"{settings.origin}/" if settings.origin else "",
        noindex=True,
        canonical=None,
        inline_css=css,
        csp=csp,
    )
    text = env.get_template(f"templates/{NOT_FOUND.source}").render(**context)
    return _tidy(text).encode("utf-8")


def _tidy(text: str) -> str:
    """Strip trailing spaces and collapse runs of blank lines (stable, smaller pages)."""
    lines = [line.rstrip() for line in text.splitlines()]
    tidy: list[str] = []
    for line in lines:
        if not line and tidy and not tidy[-1]:
            continue
        tidy.append(line)
    return "\n".join(tidy).strip("\n") + "\n"


def robots_txt(settings: Settings) -> bytes:
    """Every page may be indexed; the sitemap is named when the site has a domain."""
    lines = ["# CiteProof website: every page may be indexed.", "User-agent: *", "Allow: /"]
    if settings.origin:
        lines.append(f"Sitemap: {settings.origin}/sitemap.xml")
    return ("\n".join(lines) + "\n").encode("ascii")


def sitemap_xml(settings: Settings) -> bytes | None:
    """The sitemap (absolute addresses, so only with a domain); no dates, which would only
    say when the site was last built."""
    if settings.origin is None:
        return None
    urls = [page_url(settings, p.file) for p in PAGES]
    if settings.browser_dir is not None:
        urls.append(f"{settings.origin}/browser/")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    lines += [f"<url><loc>{html.escape(u or '')}</loc></url>" for u in urls]
    lines.append("</urlset>")
    return ("\n".join(lines) + "\n").encode("utf-8")


def static_files(settings: Settings, source: Path, root: Path) -> dict[str, bytes]:
    """Stylesheets, fonts (with their licences), icon, social picture, the counting script
    (only when counting is switched on), robots.txt, sitemap.xml and the host files (CNAME,
    .nojekyll, .htaccess)."""
    out: dict[str, bytes] = {
        "assets/citeproof.css": (root / SHARED_CSS).read_bytes(),
        "assets/fonts.css": (root / FONTS_CSS).read_bytes(),
    }
    for path in sorted((root / FONTS_DIR).iterdir()):
        if path.is_file() and path.suffix in {".woff2", ".txt", ".md"}:
            out[f"fonts/{path.name}"] = path.read_bytes()
    for path in sorted((source / "assets").rglob("*")):
        if path.is_file():
            rel = f"assets/{path.relative_to(source / 'assets').as_posix()}"
            if rel == COUNT_SCRIPT and settings.count_endpoint is None:
                continue
            out[rel] = path.read_bytes()
    for path in sorted((source / "host").iterdir()):
        if path.is_file():
            out[path.name] = path.read_bytes()
    if settings.domain:
        out["CNAME"] = (settings.domain + "\n").encode("ascii")
    out["robots.txt"] = robots_txt(settings)
    sitemap = sitemap_xml(settings)
    if sitemap is not None:
        out["sitemap.xml"] = sitemap
    return out


def _browser_files(settings: Settings) -> dict[str, bytes]:
    if settings.browser_dir is None:
        return {}
    out: dict[str, bytes] = {}
    for path in sorted(settings.browser_dir.rglob("*")):
        if path.is_symlink():
            raise SiteError(f"the browser edition contains a symbolic link: {path}")
        if path.is_file():
            out[f"browser/{path.relative_to(settings.browser_dir).as_posix()}"] = path.read_bytes()
    return out


_BROWSER_CSP: Final = re.compile(r'(<meta http-equiv="Content-Security-Policy" content=")([^"]*)(">)')
_BROWSER_STATEMENT: Final = re.compile(r'(<span class="muted" id="usage-statement">)([^<]*)(</span>)')
_BROWSER_APP: Final = '<script type="module" src="app.js"></script>'

#: What the browser edition's footer says when the website counts visits.
BROWSER_COUNTING_STATEMENT: Final = (
    "Deterministic, rule-based checks. No cookies. This website counts anonymous visits and "
    'finished online checks: <a href="../privacy.html#counting-on-this-website">what is counted</a>.'
)


def patch_browser_for_counting(files: dict[str, bytes], settings: Settings) -> None:
    """With counting switched on, let the browser edition's page load the site's counting
    script and send its image request, and say so in its footer. The manifest
    (``bundle.json``) is updated to the new page. Without counting nothing is changed."""
    if settings.count_endpoint is None or "browser/index.html" not in files:
        return
    page = files["browser/index.html"].decode("utf-8")
    csp = _BROWSER_CSP.search(page)
    statement = _BROWSER_STATEMENT.search(page)
    if csp is None or statement is None or page.count(_BROWSER_APP) != 1:
        raise SiteError(
            "the browser edition page lacks its Content-Security-Policy, its usage statement or "
            "its app.js script; it cannot be built with visit counting"
        )
    host = f"https://{settings.goatcounter}.goatcounter.com"
    directives = [d.strip() for d in csp.group(2).split(";") if d.strip()]
    if not any(d.split()[0] == "img-src" for d in directives):
        directives.append("img-src 'self'")
    directives = [f"{d} {host}" if d.split()[0] == "img-src" else d for d in directives]
    page = page[: csp.start(2)] + "; ".join(directives) + page[csp.end(2) :]
    page = _BROWSER_STATEMENT.sub(
        lambda m: m.group(1) + BROWSER_COUNTING_STATEMENT + m.group(3), page, count=1
    )
    script = f'<script src="../{COUNT_SCRIPT}" data-endpoint="{settings.count_endpoint}" defer></script>'
    page = page.replace(_BROWSER_APP, f"{script}\n{_BROWSER_APP}", 1)
    _replace_page(files, page)


_HEAD_END: Final = "</head>"
_TITLE_RE: Final = re.compile(r"<title>([^<]*)</title>")
_DESCRIPTION_RE: Final = re.compile(r'<meta name="description" content="([^"]*)">')


def _replace_page(files: dict[str, bytes], page: str) -> None:
    """Store the browser edition's new page and update its digest in ``bundle.json``."""
    old_digest = hashlib.sha256(files["browser/index.html"]).hexdigest()
    files["browser/index.html"] = page.encode("utf-8")
    manifest = files.get("browser/bundle.json")
    if manifest is not None:
        new_digest = hashlib.sha256(files["browser/index.html"]).hexdigest()
        files["browser/bundle.json"] = manifest.replace(old_digest.encode(), new_digest.encode())


def add_browser_metadata(files: dict[str, bytes], settings: Settings) -> None:
    """With a domain, give the browser edition's page what search engines and link previews
    need, like every documentation page: a canonical link and the Open Graph and Twitter
    tags, with the page's own title and description and the site's preview picture. Without
    a domain (no absolute addresses) nothing is changed."""
    if settings.origin is None or "browser/index.html" not in files:
        return
    page = files["browser/index.html"].decode("utf-8")
    title = _TITLE_RE.search(page)
    if page.count(_HEAD_END) != 1 or title is None:
        raise SiteError("the browser edition page lacks its <title> or its </head>")
    description = _DESCRIPTION_RE.search(page)
    url = f"{settings.origin}/browser/"
    image = f"{settings.origin}/{SOCIAL_IMAGE}"
    esc = html.escape
    tags = [
        f'<link rel="canonical" href="{esc(url)}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="CiteProof">',
        '<meta property="og:locale" content="en_US">',
        f'<meta property="og:title" content="{title.group(1)}">',
    ]
    if description is not None:
        tags.append(f'<meta property="og:description" content="{description.group(1)}">')
    tags += [
        f'<meta property="og:url" content="{esc(url)}">',
        f'<meta property="og:image" content="{esc(image)}">',
        '<meta property="og:image:type" content="image/png">',
        f'<meta property="og:image:width" content="{SOCIAL_IMAGE_SIZE[0]}">',
        f'<meta property="og:image:height" content="{SOCIAL_IMAGE_SIZE[1]}">',
        f'<meta property="og:image:alt" content="{esc(SOCIAL_IMAGE_ALT)}">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{title.group(1)}">',
    ]
    if description is not None:
        tags.append(f'<meta name="twitter:description" content="{description.group(1)}">')
    tags += [
        f'<meta name="twitter:image" content="{esc(image)}">',
        f'<meta name="twitter:image:alt" content="{esc(SOCIAL_IMAGE_ALT)}">',
    ]
    page = page.replace(_HEAD_END, "\n".join(tags) + "\n" + _HEAD_END, 1)
    _replace_page(files, page)


def bundle_files(settings: Settings, *, root: Path = REPO) -> dict[str, bytes]:
    """The complete bundle as ``{relative path: bytes}`` (sorted keys, no I/O on the output)."""
    source = root / SOURCE
    files: dict[str, bytes] = {}
    files.update(static_files(settings, source, root))
    files.update(render_pages(settings, source, root))
    browser = _browser_files(settings)
    clash = sorted(set(browser) & set(files))
    if clash:
        raise SiteError(f"browser edition files clash with site files: {clash}")
    patch_browser_for_counting(browser, settings)
    add_browser_metadata(browser, settings)
    files.update(browser)
    return dict(sorted(files.items()))


def _looks_like_previous_build(out: Path) -> bool:
    return (out / "index.html").is_file() and (out / "assets" / "site.css").is_file()


def write_bundle(files: Mapping[str, bytes], out: Path) -> None:
    """Replace ``out`` with the bundle. A non-empty folder that is not an earlier build of
    the site is never deleted."""
    if out.exists():
        if not out.is_dir():
            raise SiteError(f"the output path is not a folder: {out}")
        if any(out.iterdir()):
            if not _looks_like_previous_build(out):
                raise SiteError(f"refusing to replace a folder that is not an earlier site build: {out}")
            shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = out / Path(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


# ----------------------------------------------------------------------------- social image
#: Browsers that can draw the social picture, tried in this order.
SOCIAL_IMAGE_BROWSERS: Final = ("google-chrome", "chromium", "chromium-browser")

#: The page that holds the SVG source while it is drawn: the packaged fonts under their CSS
#: family names, the SVG inline, no margins.
_SOCIAL_PAGE: Final = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
@font-face {{ font-family: "Archivo"; font-weight: 100 900; src: url("archivo-latin.woff2"); }}
@font-face {{ font-family: "JetBrains Mono"; font-weight: 400 700; src: url("jetbrainsmono-latin.woff2"); }}
html, body {{ margin: 0; padding: 0; overflow: hidden; background: #ffffff; }}
svg {{ display: block; font-variant-ligatures: none; }}
</style></head><body>{svg}</body></html>
"""


def make_social_image(root: Path = REPO, *, browser: str | None = None) -> Path:
    """Draw ``assets/social-preview.png`` from its SVG source with a headless Chrome or
    Chromium, in the packaged Archivo and JetBrains Mono fonts (an SVG renderer that reads
    system fonts only would fall back to other faces), and store it as an indexed-colour PNG
    without metadata (no dates, no software names)."""
    from PIL import Image  # only this maintenance command needs Pillow

    tool = browser or next((t for t in map(shutil.which, SOCIAL_IMAGE_BROWSERS) if t), None)
    if tool is None:
        raise SiteError("drawing the social picture needs Chrome or Chromium on the PATH")
    source = root / SOURCE / SOCIAL_IMAGE_SOURCE
    target = root / SOURCE / SOCIAL_IMAGE
    width, height = SOCIAL_IMAGE_SIZE
    svg = source.read_text(encoding="utf-8")
    svg = svg[svg.index("<svg") :]
    with tempfile.TemporaryDirectory() as tmp:
        for font in sorted((root / FONTS_DIR).glob("*.woff2")):
            shutil.copyfile(font, Path(tmp) / font.name)
        page = Path(tmp) / "social.html"
        page.write_text(_SOCIAL_PAGE.format(svg=svg), encoding="utf-8")
        raw = Path(tmp) / "raw.png"
        subprocess.run(  # noqa: S603 (fixed arguments)
            [
                tool,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-first-run",
                "--hide-scrollbars",
                "--force-device-scale-factor=1",
                "--font-render-hinting=none",
                f"--user-data-dir={Path(tmp) / 'profile'}",
                f"--window-size={width},{height}",
                f"--screenshot={raw}",
                page.as_uri(),
            ],
            check=True,
            capture_output=True,
            timeout=120,
            # a clean environment: no desktop session settings, no user preferences
            env={"HOME": tmp, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"},
        )
        with Image.open(raw) as img:
            rgb = img.convert("RGB")
    if rgb.size != SOCIAL_IMAGE_SIZE:
        raise SiteError(f"the social picture is {rgb.size}, expected {SOCIAL_IMAGE_SIZE}")
    indexed = rgb.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    buffer = io.BytesIO()
    indexed.save(buffer, format="PNG", optimize=True)
    target.write_bytes(buffer.getvalue())
    return target


# ----------------------------------------------------------------------------- link checker
#: Attributes that LOAD a resource (must stay inside the bundle) and attributes that are
#: plain navigation (may point anywhere).
_LOADING: Final = {
    ("script", "src"),
    ("img", "src"),
    ("img", "srcset"),
    ("source", "src"),
    ("source", "srcset"),
    ("iframe", "src"),
    ("embed", "src"),
    ("object", "data"),
    ("audio", "src"),
    ("video", "src"),
    ("video", "poster"),
    ("track", "src"),
    ("input", "src"),
    ("link", "href"),
}
_NAVIGATION: Final = {("a", "href"), ("area", "href"), ("form", "action")}
_CSS_URL: Final = re.compile(r"""url\(\s*(['"]?)([^'")]*)\1\s*\)""")
_CSS_IMPORT: Final = re.compile(r"""@import\s+(['"])([^'"]*)\1""")


@dataclasses.dataclass(frozen=True, slots=True)
class _Ref:
    tag: str
    attr: str
    url: str


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[_Ref] = []
        self.ids: set[str] = set()
        self.inline_styles = 0
        self.inline_scripts = 0
        self.json_ld: list[str] = []
        self._in_script = False
        self._in_json_ld = False
        self._in_style = False
        self.style_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: (v or "") for k, v in attrs}
        for key in ("id", "name"):
            if key in values and (key == "id" or tag == "a"):
                self.ids.add(values[key])
        if "style" in values:
            self.inline_styles += 1
        if tag == "script":
            # structured data is not run by the browser: it is checked as JSON instead
            self._in_json_ld = values.get("type", "").lower() == "application/ld+json"
            self._in_script = "src" not in values and not self._in_json_ld
            if self._in_json_ld:
                self.json_ld.append("")
        if tag == "style":
            self._in_style = True
        if tag == "meta" and values.get("http-equiv", "").lower() == "refresh":
            _, _, target = values.get("content", "").partition("url=")
            if target:
                self.refs.append(_Ref(tag, "http-equiv", target.strip()))
        if tag == "link" and values.get("rel", "").lower() in {"canonical", "alternate"}:
            # an address of this page, not a resource the page loads
            if values.get("href"):
                self.refs.append(_Ref("a", "href", values["href"]))
            return
        for attr, value in values.items():
            if (tag, attr) in _LOADING or (tag, attr) in _NAVIGATION:
                urls = (
                    [part.strip().split(" ")[0] for part in value.split(",")] if attr == "srcset" else [value]
                )
                self.refs.extend(_Ref(tag, attr, u) for u in urls if u)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = False
            self._in_json_ld = False
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self.json_ld[-1] += data
        if self._in_script and data.strip():
            self.inline_scripts += 1
        if self._in_style:
            self.style_text.append(data)


def _is_external(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return bool(parsed.scheme) or url.startswith("//")


def _resolve(page: str, url: str) -> tuple[str, str]:
    """The bundle path and fragment a relative URL on ``page`` points to."""
    parsed = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parsed.path)
    if not path:
        return page, parsed.fragment
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(page), path))
    if path.endswith("/"):
        joined = posixpath.normpath(posixpath.join(joined, "index.html"))
    return joined, parsed.fragment


def _own_path(url: str, own_origin: str | None) -> str | None:
    """``https://<domain>/x.html#a`` -> ``x.html#a`` for the site's own domain, else ``None``."""
    if own_origin is None:
        return None
    prefix = own_origin.rstrip("/") + "/"
    if url == own_origin or url.startswith(prefix):
        rest = url[len(prefix) :] if url.startswith(prefix) else ""
        return rest if rest and not rest.startswith(("#", "?")) else "index.html" + rest
    return None


def _check_url(
    where: str,
    ref: _Ref,
    files: Mapping[str, bytes],
    ids: Mapping[str, set[str]],
    problems: list[str],
    own_origin: str | None = None,
) -> None:
    url = ref.url
    own = _own_path(url, own_origin)
    if own is not None:
        # an absolute address on the site's own domain: it must exist in the bundle
        target, fragment = _resolve("", own)
        if target not in files:
            problems.append(f"{where}: <{ref.tag} {ref.attr}> points to a missing file: {url}")
        elif fragment and target in ids and fragment not in ids[target]:
            problems.append(f"{where}: <{ref.tag} {ref.attr}> points to a missing anchor: {url}")
        return
    lower = url.lower()
    if lower.startswith(("javascript:", "data:", "vbscript:")):
        problems.append(f"{where}: <{ref.tag} {ref.attr}> uses a {lower.split(':')[0]}: URL")
        return
    if _is_external(url):
        loading = (ref.tag, ref.attr) in _LOADING or ref.tag == "meta"
        if loading:
            problems.append(f"{where}: <{ref.tag} {ref.attr}> loads a resource from another site: {url}")
        elif not lower.startswith(("https://", "http://", "mailto:")):
            problems.append(f"{where}: <{ref.tag} {ref.attr}> has an unsupported URL scheme: {url}")
        return
    if url.startswith("/"):
        problems.append(f"{where}: <{ref.tag} {ref.attr}> is root-relative ({url}); use a relative URL")
        return
    target, fragment = _resolve(where, url)
    if target.startswith("../") or target == "..":
        problems.append(f"{where}: <{ref.tag} {ref.attr}> points outside the bundle: {url}")
        return
    if target not in files:
        problems.append(f"{where}: <{ref.tag} {ref.attr}> points to a missing file: {url}")
        return
    if fragment and target in ids and fragment not in ids[target]:
        problems.append(f"{where}: <{ref.tag} {ref.attr}> points to a missing anchor: {url}")


def _check_css(
    where: str, text: str, files: Mapping[str, bytes], problems: list[str], own_origin: str | None = None
) -> None:
    urls = [m.group(2) for m in _CSS_URL.finditer(text)] + [m.group(2) for m in _CSS_IMPORT.finditer(text)]
    for url in urls:
        if not url or url.startswith("#") or url.lower().startswith("data:"):
            continue
        if _own_path(url, own_origin) is not None:
            continue
        if _is_external(url):
            problems.append(f"{where}: stylesheet loads a resource from another site: {url}")
        elif url.startswith("/"):
            problems.append(f"{where}: stylesheet URL is root-relative: {url}")
        else:
            target, _ = _resolve(where, url)
            if target not in files:
                problems.append(f"{where}: stylesheet points to a missing file: {url}")


def check_bundle(
    files: Mapping[str, bytes],
    *,
    skip_prefixes: Sequence[str] = (),
    foreign_prefixes: Sequence[str] = ("browser/",),
    own_origin: str | None = None,
) -> list[str]:
    """Problems in a bundle: broken internal links or anchors, resources loaded from another
    site, root-relative URLs, inline scripts or styles in the site's own pages, structured
    data that is not valid JSON.

    Files below ``skip_prefixes`` are link targets only; their own HTML and CSS are not
    inspected. Pages below ``foreign_prefixes`` (the browser edition, which has its own
    build and policy) get the link checks but not the inline-script and inline-style checks.
    ``own_origin`` (``https://<domain>``) is the site's own address: absolute URLs below it
    are checked like relative ones. By default it is read from the bundle's ``CNAME``.
    """
    if own_origin is None and "CNAME" in files:
        own_origin = "https://" + files["CNAME"].decode("ascii", "replace").strip()
    parsed: dict[str, _PageParser] = {}
    for rel, data in files.items():
        if rel.endswith(".html") and not rel.startswith(tuple(skip_prefixes)):
            parser = _PageParser()
            parser.feed(data.decode("utf-8"))
            parser.close()
            parsed[rel] = parser
    ids = {rel: p.ids for rel, p in parsed.items()}
    problems: list[str] = []
    for rel, parser in sorted(parsed.items()):
        own = not rel.startswith(tuple(foreign_prefixes))
        if own and parser.inline_scripts:
            problems.append(f"{rel}: contains an inline script")
        if own and parser.inline_styles:
            problems.append(f"{rel}: contains a style attribute")
        for block in parser.json_ld:
            try:
                json.loads(block)
            except ValueError:
                problems.append(f"{rel}: structured data (application/ld+json) is not valid JSON")
        for ref in parser.refs:
            _check_url(rel, ref, files, ids, problems, own_origin)
        if parser.style_text:
            _check_css(rel, "".join(parser.style_text), files, problems, own_origin)
    for rel, data in sorted(files.items()):
        if rel.endswith(".css") and not rel.startswith(tuple(skip_prefixes)):
            _check_css(rel, data.decode("utf-8"), files, problems, own_origin)
    return problems


def read_bundle(out: Path) -> dict[str, bytes]:
    """A built bundle as ``{relative path: bytes}``."""
    return {
        path.relative_to(out).as_posix(): path.read_bytes()
        for path in sorted(out.rglob("*"))
        if path.is_file()
    }


# ----------------------------------------------------------------------------- entry point
def build(settings: Settings, out: Path, *, root: Path = REPO) -> dict[str, bytes]:
    """Render, check and write the bundle; raises :class:`SiteError` on any problem."""
    files = bundle_files(settings, root=root)
    problems = check_bundle(files, own_origin=settings.origin)
    if problems:
        raise SiteError("the site has problems:\n  " + "\n  ".join(problems))
    write_bundle(files, out)
    return files


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the CiteProof website (static bundle).")
    parser.add_argument("--out", default=None, help=f"output folder (default: {DEFAULT_OUT.as_posix()})")
    parser.add_argument(
        "--domain",
        default=None,
        help=f"domain of the site (env: SITE_DOMAIN; default: {DEFAULT_DOMAIN}; 'none': no domain)",
    )
    parser.add_argument(
        "--repository", default=None, help="https://github.com/<owner>/<repo> (env: CITEPROOF_REPOSITORY_URL)"
    )
    parser.add_argument(
        "--browser", default=None, help="built browser edition folder to include (env: SITE_BROWSER_DIR)"
    )
    parser.add_argument(
        "--goatcounter",
        default=None,
        help="GoatCounter site code; switches anonymous visit counting on (env: GOATCOUNTER_CODE)",
    )
    parser.add_argument(
        "--google-verification",
        default=None,
        help="Google Search Console code (env: SITE_GOOGLE_VERIFICATION)",
    )
    parser.add_argument(
        "--bing-verification", default=None, help="Bing Webmaster Tools code (env: SITE_BING_VERIFICATION)"
    )
    usage = parser.add_mutually_exclusive_group()
    usage.add_argument(
        "--fetch-usage",
        action="store_true",
        default=None,
        help="read the public usage numbers from GoatCounter, GitHub and PyPI (env: SITE_FETCH_USAGE=1)",
    )
    usage.add_argument("--usage-file", default=None, help="read the usage numbers from a JSON file")
    parser.add_argument("--save-usage", default=None, help="also write the usage numbers to a JSON file")
    parser.add_argument(
        "--check-only", action="store_true", help="check an existing bundle in --out and write nothing"
    )
    parser.add_argument(
        "--social-image", action="store_true", help=f"redraw {SOCIAL_IMAGE} from its SVG source and exit"
    )
    return parser.parse_args(argv)


def _usage(args: argparse.Namespace, settings: Settings, env: Mapping[str, str], get: HttpGet) -> UsageStats:
    if args.usage_file:
        try:
            text = Path(args.usage_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise SiteError(f"cannot read the usage file: {exc.strerror}") from None
        return usage_from_json(text)
    fetch = args.fetch_usage if args.fetch_usage is not None else env.get("SITE_FETCH_USAGE", "") == "1"
    if not fetch:
        return UsageStats()
    usage, notes = fetch_usage(settings, env, get=get)
    for note in notes:
        print(f"build_site: {note}", file=sys.stderr)
    return usage


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    get: HttpGet = urllib_get,
) -> int:
    args = _parse_args(argv)
    env = os.environ if environ is None else environ
    out = Path(args.out) if args.out else REPO / DEFAULT_OUT
    try:
        if args.social_image:
            print(f"wrote {make_social_image()}")
            return 0
        if args.check_only:
            problems = check_bundle(read_bundle(out))
            for line in problems:
                print(line, file=sys.stderr)
            print(f"checked {out}: {len(problems)} problem(s)")
            return 1 if problems else 0
        settings = resolve_settings(
            domain=args.domain,
            repository=args.repository,
            browser=args.browser,
            environ=env,
            goatcounter=args.goatcounter,
            google_verification=args.google_verification,
            bing_verification=args.bing_verification,
        )
        settings = dataclasses.replace(settings, usage=_usage(args, settings, env, get))
        if args.save_usage:
            Path(args.save_usage).write_text(usage_to_json(settings.usage), encoding="utf-8")
        files = build(settings, out)
    except SiteError as exc:
        print(f"build_site: {exc}", file=sys.stderr)
        return 2
    pages = sum(1 for name in files if name.endswith(".html") and not name.startswith("browser/"))
    print(
        f"wrote {len(files)} files ({pages} pages) to {out}; "
        f"domain: {settings.domain or 'none'}; "
        f"browser edition: {'included' if settings.browser_dir else 'not included'}; "
        f"visit counting: {'on' if settings.goatcounter else 'off'}"
    )
    return 0


__all__ = (
    "CATEGORY_TITLES",
    "DEFAULT_DOMAIN",
    "NOT_FOUND",
    "PAGES",
    "PROVIDER_HOSTS",
    "PROVIDER_TITLES",
    "Page",
    "Settings",
    "SiteError",
    "UsageStats",
    "build",
    "bundle_files",
    "check_bundle",
    "fetch_usage",
    "main",
    "parse_domain",
    "parse_goatcounter",
    "parse_repository",
    "read_bundle",
    "render_markdown",
    "resolve_settings",
    "slugify",
    "usage_from_json",
    "usage_to_json",
)

if __name__ == "__main__":
    raise SystemExit(main())
