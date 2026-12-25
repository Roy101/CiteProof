"""The values of the About page (``/about``) that are computed rather than written.

The page names the files of this very version: the desktop programs, the wheel, the source
archive and ``SHA256SUMS`` that the release workflow (``.github/workflows/release.yml``)
attaches to the GitHub release ``v<version>``. A development or pre-release version
(``0.3.0.dev0``, ``1.0rc1``) has no release of its own, so the page then links to the list of
releases only, exactly as the documentation site does (``scripts/build_site.py``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from citeproof.branding import DESKTOP_TARGETS, DOCS_URL, REPOSITORY_URL

__all__ = [
    "CITATION_AUTHOR",
    "CITATION_YEAR",
    "RELEASES_URL",
    "Download",
    "ReleaseLinks",
    "citation_bibtex",
    "release_links",
    "release_version",
]

#: The author and the release year of ``CITATION.cff`` (its ``authors`` and ``date-released``),
#: which the installed program does not ship; a test keeps them equal to the file.
CITATION_AUTHOR: Final = ("Roy", "Palash Ranjan")
CITATION_YEAR: Final = 2026


def citation_bibtex(version: str) -> str:
    """The ``@software`` BibTeX entry of the About page's "How to cite", from the metadata of
    ``CITATION.cff``: title, author, version, year and address."""
    family, given = CITATION_AUTHOR
    return (
        f"@software{{{family.lower()}_citeproof_{CITATION_YEAR},\n"
        f"  author  = {{{family}, {given}}},\n"
        "  title   = {CiteProof},\n"
        f"  version = {{{version}}},\n"
        f"  year    = {{{CITATION_YEAR}}},\n"
        f"  url     = {{{DOCS_URL}}},\n"
        "  license = {MIT}\n"
        "}"
    )


#: Every published release, newest first.
RELEASES_URL: Final = f"{REPOSITORY_URL}/releases"

_RELEASE_RE: Final = re.compile(r"^\d+(?:\.\d+)*(?:\.post\d+)?$")


def release_version(version: str) -> str | None:
    """``version`` when it names a final release (``1.2.0``), else ``None``."""
    return version if _RELEASE_RE.match(version) else None


@dataclass(frozen=True)
class Download:
    """One file of a release: who it is for, its file name and its address."""

    label: str
    name: str
    url: str


@dataclass(frozen=True)
class ReleaseLinks:
    """The files of the release of one version (empty when the version is not a release)."""

    version: str | None
    page: str
    desktop: tuple[Download, ...] = ()
    wheel: Download | None = None
    sdist: Download | None = None
    checksums: Download | None = None


def release_links(version: str) -> ReleaseLinks:
    """The release files of ``version`` as the release workflow names them."""
    release = release_version(version)
    if release is None:
        return ReleaseLinks(version=None, page=RELEASES_URL)
    base = f"{RELEASES_URL}/download/v{release}"

    def file(label: str, name: str) -> Download:
        return Download(label, name, f"{base}/{name}")

    return ReleaseLinks(
        version=release,
        page=f"{RELEASES_URL}/tag/v{release}",
        desktop=tuple(
            file(label, f"citeproof-{release}-{target}.{ext}") for target, label, ext in DESKTOP_TARGETS
        ),
        wheel=file("Python wheel", f"citeproof-{release}-py3-none-any.whl"),
        sdist=file("Source archive", f"citeproof-{release}.tar.gz"),
        checksums=file("Checksums", "SHA256SUMS"),
    )
