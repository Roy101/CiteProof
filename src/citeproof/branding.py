"""The closing line ("tagline") of every CiteProof surface: one source for all of them.

The command line (``--version``, the root ``--help`` and the end of a check's summary), the web
app and the static HTML report (``base.html.j2``), the documentation site, its ``llms.txt`` and
the browser edition all print :data:`TAGLINE_TEXT`; ``tests/integration/test_surface_parity.py``
fails when one of them differs. The line is presentation only: it is never part of a hashed
field or of the JSON, CSV or SARIF exports.
"""

from __future__ import annotations

import html
import sys
from typing import Final, NamedTuple, TextIO

__all__ = [
    "ACCURACY_LINE",
    "CHECK_BUTTON",
    "CONTAINER_IMAGE",
    "DESKTOP_TARGETS",
    "DOCS_URL",
    "FULL_CHECK_ADD",
    "FULL_CHECK_HINT",
    "HEART",
    "HEART_ASCII",
    "HOME_DESCRIPTION",
    "HOME_H1",
    "HOME_HEADLINE",
    "HOME_INTRO",
    "HOME_LEAD",
    "HOME_REGISTRIES",
    "HOME_TITLE",
    "IDENTITY",
    "LIST_INPUT",
    "LOCAL_ADDRESS",
    "PACKAGE_URL",
    "PARTLY_READ",
    "PASTE_FULL_STYLES",
    "PASTE_HINT",
    "PASTE_LABEL",
    "PASTE_SCOPE",
    "PASTE_STYLES",
    "REPOSITORY_URL",
    "SERVER_BAR",
    "SITE_BAR",
    "SITE_FOOTER",
    "SUMMARY",
    "TAGLINE_ASCII",
    "TAGLINE_LINKS",
    "TAGLINE_TERMINAL",
    "TAGLINE_TEXT",
    "TaglineLink",
    "tagline_html",
    "terminal_tagline",
]


#: The one-sentence description of CiteProof, word for word the same in the README, the
#: package metadata (pyproject.toml), CITATION.cff, the container labels, the REST API's
#: OpenAPI description and the documentation site (structured data and llms.txt).
SUMMARY: Final = (
    "CiteProof is a free, open-source, rule-based reference checker that verifies BibTeX, LaTeX "
    "and PDF references and pasted reference lists against scholarly registries and flags likely "
    "fabricated, wrong or retracted citations."
)

#: The label of the paste box, the same in the web app, the browser edition and the guides.
PASTE_LABEL: Final = "Paste your reference list"

#: The styles named beside the paste box and in the help of the command line and the REST API.
PASTE_STYLES: Final = "APA, MLA, IEEE, Harvard, Vancouver, Chicago and others"
#: The help line under the paste box, the same in the web app, the browser edition and on the
#: home page of the website (each adds the size limit after it).
PASTE_HINT: Final = f"Any style: {PASTE_STYLES}. One reference per line or paragraph."
#: What a pasted list (or a .txt, .docx or .odt list) gets in this version, in the same words on
#: every surface: the paste screens, the home page, the guides, the command line and the README.
#: The styles checked in full are those left out of ``core.refparse.reasons.DOI_ONLY_STYLES``.
PASTE_FULL_STYLES: Final = (
    "A list read as Harvard, Chicago author-date, MLA or Chicago notes-bibliography is checked "
    "in full, with or without a DOI."
)
PASTE_SCOPE: Final = (
    f"{PASTE_FULL_STYLES} A list read as any other style is checked by DOI only in this version."
)
#: What a "partly read" reference (only its DOI read reliably) gets, in the same words everywhere.
PARTLY_READ: Final = (
    "A partly read reference (only its DOI read reliably) is looked up by that DOI and never "
    "changed: compare by hand."
)
#: The words every surface uses for the reference-list input, after the paper's own files.
LIST_INPUT: Final = "a reference list in any style, pasted or as a .txt, .docx or .odt file"


#: The public source repository: its releases, issue tracker and ``CITATION.cff``. The same
#: address as ``[tool.citeproof.distribution] repository`` in ``pyproject.toml``.
REPOSITORY_URL: Final = "https://github.com/Roy101/CiteProof"
#: The public home of CiteProof: the checking server for everyone, with the guides, the
#: accuracy page and the browser edition beside it (``[tool.citeproof.distribution]
#: homepage`` in ``pyproject.toml``). No trailing slash: links append ``/<page>``.
DOCS_URL: Final = "https://citeproof.usask.ca"
#: The ``<title>`` and meta description of the public home page, the same on the checking
#: server's start page and in a static build of the website.
HOME_TITLE: Final = "Free reference and citation checker for BibTeX | CiteProof"
HOME_DESCRIPTION: Final = (
    "Free checker for BibTeX, LaTeX, PDF and pasted reference lists: flags fake citations, "
    "wrong DOIs and retractions. Rule-based, no AI."
)
#: The ``h1`` of the checking server's start page for a first visit (with the home intro): what
#: the page does, in the words people search for. A visitor with checks sees "New check".
HOME_H1: Final = "Check your references: BibTeX, LaTeX, PDF or a pasted list"
#: The registries the home lead names, in its order. Each is a built-in provider
#: (``src/citeproof/providers``); a test keeps the two in step.
HOME_REGISTRIES: Final = ("Crossref", "DBLP", "OpenAlex", "PubMed", "arXiv")
#: The one line under :data:`HOME_H1`, above the form, so it comes first on a phone.
HOME_LEAD: Final = (
    f"Checks references against {', '.join(HOME_REGISTRIES[:-1])}, {HOME_REGISTRIES[-1]} and "
    "other registries, and flags likely fabricated, wrong or retracted citations. "
    "Free and open source (MIT). No AI."
)
#: The measured result shown on the home page, word for word from the accuracy page (a test
#: checks every number against ``docs/site/pages/accuracy.md``).
ACCURACY_LINE: Final = (
    "On a held-out test of 1,112 references in 53 bibliographies (.bib, LaTeX and PDF input), "
    "108 of 108 fabrication flags "
    "were right and 0 of 944 real references were accused. A flag is a reason to look closely, "
    "not proof."
)
#: Who makes CiteProof and where: the first sentence of the About page and of ``llms.txt``.
IDENTITY: Final = (
    "CiteProof is an open-source reference checker for researchers, made by Palash Roy at the "
    "Software Research Lab and the Interactive Software Engineering Lab of the University of "
    "Saskatchewan."
)
#: The bold line beside the style picker of every paste box: what a pasted list in a DOI-only
#: style gets, and what to add for a full check.
FULL_CHECK_ADD: Final = "For a full check, add the .bib file, the LaTeX source or the PDF."
FULL_CHECK_HINT: Final = (
    f"IEEE, ACM, APA, Vancouver and other styles are checked by DOI only. {FULL_CHECK_ADD}"
)
#: The question and the sentence that open the public home page (both editions of it).
HOME_HEADLINE: Final = "Are your references real?"
HOME_INTRO: Final = (
    "CiteProof checks every scholarly reference in your paper against Crossref, OpenAlex, DBLP, "
    "DataCite, PubMed and arXiv, with fixed rules and no AI."
)
#: The bar at the top of the website and, on a server that serves the website, of the checker:
#: ``(label, page)`` in order, with the primary button "Check references" (the checker, ``/``)
#: and "Source code" on the right. :data:`SERVER_BAR` adds the server's About page. A test checks
#: that the website and the checker show the same labels in the same order.
SITE_BAR: Final[tuple[tuple[str, str], ...]] = (
    ("Guides", "guides.html"),
    ("Quick start", "quick-start.html"),
    ("Accuracy", "accuracy.html"),
    ("FAQ", "faq.html"),
)
SERVER_BAR: Final[tuple[tuple[str, str], ...]] = (*SITE_BAR, ("About", "about"))
#: The footer's links to the guides and project pages, ``(label, page)`` in order: the same on
#: the website's pages and on the checker's pages of a server that serves the website (a test
#: checks that scripts/build_site.py lists the same).
SITE_FOOTER: Final[tuple[tuple[str, str], ...]] = (
    ("Reference lists", "reference-lists.html"),
    ("Guides", "guides.html"),
    ("Fake citations", "fake-references.html"),
    ("DOIs", "check-dois.html"),
    ("Retracted papers", "retracted-references.html"),
    ("LaTeX and PDF", "latex-pdf-references.html"),
    ("Duplicates", "bibtex-duplicates.html"),
    ("Privacy", "privacy.html"),
    ("Use in CI", "ci.html"),
    ("Rules", "rules.html"),
    ("Metrics", "metrics.html"),
    ("Usage", "usage.html"),
    ("Deployment", "deployment.html"),
)
#: The label of the bar's primary button, which opens the checker.
CHECK_BUTTON: Final = "Check references"
#: The Python package on PyPI.
PACKAGE_URL: Final = "https://pypi.org/project/citeproof/"
#: The container image on the GitHub Container Registry (the repository name in lower case).
CONTAINER_IMAGE: Final = "ghcr.io/roy101/citeproof"
#: Where ``citeproof serve`` and the Docker image answer on your own computer by default (the
#: default port of ``citeproof serve``).
LOCAL_ADDRESS: Final = "http://127.0.0.1:8000/"
#: The standalone desktop programs attached to every release, as ``(target, label, archive
#: extension)``: the file is ``citeproof-<version>-<target>.<extension>``. The targets are those
#: of the release workflow's build matrix (``.github/workflows/release.yml``).
DESKTOP_TARGETS: Final[tuple[tuple[str, str, str], ...]] = (
    ("windows-x64", "Windows (x64)", "zip"),
    ("macos-arm64", "macOS (Apple silicon)", "zip"),
    ("macos-x86_64", "macOS (Intel)", "zip"),
    ("linux-x64", "Linux (x64)", "tar.gz"),
)


class TaglineLink(NamedTuple):
    """A name in the tagline and the page it links to on the HTML surfaces."""

    name: str
    url: str


#: The heart of the line (U+2665 BLACK HEART SUIT).
HEART: Final = "\u2665"
#: The heart where it cannot be printed (a terminal whose encoding has no U+2665).
HEART_ASCII: Final = "<3"
#: U+FE0E VARIATION SELECTOR-15: asks for the text glyph of the heart, never an emoji.
_TEXT_PRESENTATION: Final = "\ufe0e"

#: The tagline, word for word on every surface.
TAGLINE_TEXT: Final = (
    f"Made with {HEART} for researchers around the world by Palash Roy at the "
    "Software Research Lab and the Interactive Software Engineering Lab"
)
#: :data:`TAGLINE_TEXT` with ``<3`` for the heart (plain ASCII).
TAGLINE_ASCII: Final = TAGLINE_TEXT.replace(HEART, HEART_ASCII)
#: :data:`TAGLINE_TEXT` as a terminal prints it: the heart followed by U+FE0E (a text glyph).
TAGLINE_TERMINAL: Final = TAGLINE_TEXT.replace(HEART, HEART + _TEXT_PRESENTATION)

#: The names that are links on the HTML surfaces, in the order they appear in the line.
TAGLINE_LINKS: Final[tuple[TaglineLink, ...]] = (
    TaglineLink("Palash Roy", "https://palashroy.me/"),
    TaglineLink("Software Research Lab", "https://srlab.usask.ca/"),
    TaglineLink("Interactive Software Engineering Lab", "https://ise.usask.ca/"),
)


def tagline_html() -> str:
    """The inner HTML of the footer's ``<p class="tagline">``, built from :data:`TAGLINE_TEXT`.

    The heart is ``aria-hidden`` and followed by a visually hidden "love", so a screen reader
    says "Made with love for researchers ..."; each name of :data:`TAGLINE_LINKS` is a plain
    link with ``rel="noopener"``.
    """
    before, after = TAGLINE_TEXT.split(HEART, 1)
    out = [
        html.escape(before),
        '<span aria-hidden="true">&#x2665;&#xFE0E;</span><span class="visually-hidden">love</span>',
    ]
    rest = after
    for link in TAGLINE_LINKS:
        head, rest = rest.split(link.name, 1)
        out.append(html.escape(head))
        out.append(f'<a href="{html.escape(link.url)}" rel="noopener">{html.escape(link.name)}</a>')
    out.append(html.escape(rest))
    return "".join(out)


def terminal_tagline(stream: TextIO | None = None) -> str:
    """:data:`TAGLINE_TERMINAL`, or :data:`TAGLINE_ASCII` when ``stream`` (default: standard
    output) cannot encode the heart."""
    target = stream if stream is not None else sys.stdout
    encoding = getattr(target, "encoding", None) or "ascii"
    try:
        TAGLINE_TERMINAL.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return TAGLINE_ASCII
    return TAGLINE_TERMINAL
