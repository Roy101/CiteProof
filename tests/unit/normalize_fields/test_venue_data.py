"""Vendored venue data (acceptance criteria): every vendored file has a source, licence and
SHA-256 in ``SOURCES.toml``, and this test recomputes the hashes. Also checks that the real lists
parse and that the abbreviation index built from them answers known lookups.
"""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

import pytest

from citeproof.core.normalize import venues

VENUES_DIR = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "data" / "venues"
NOT_VENDORED = {"SOURCES.toml", "NOTICE"}
ALLOWED_LICENSES = {"CC0-1.0", "MIT", "US-Government-Work"}
#: JabRef lists generated from third-party sources must not be vendored (docs/research/11 section 4).
EXCLUDED_JABREF = {"aea", "astronomy", "entrez", "medicus", "mathematics", "ubc", "ieee_strings"}


def _manifest() -> tuple[venues.SourceFile, ...]:
    return venues.parse_sources_manifest((VENUES_DIR / "SOURCES.toml").read_text(encoding="utf-8"))


def _vendored_files() -> list[str]:
    return sorted(
        p.relative_to(VENUES_DIR).as_posix()
        for p in VENUES_DIR.rglob("*")
        if p.is_file() and p.name not in NOT_VENDORED and "__pycache__" not in p.parts
    )


def test_every_vendored_file_is_listed_exactly_once() -> None:
    listed = [f.path for f in _manifest()]
    assert len(listed) == len(set(listed))
    assert sorted(listed) == _vendored_files()


@pytest.mark.parametrize("entry", _manifest(), ids=lambda f: f.path)
def test_hash_size_source_and_licence(entry: venues.SourceFile) -> None:
    data = (VENUES_DIR / entry.path).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry.sha256, f"{entry.path}: SHA-256 mismatch"
    assert len(data) == entry.bytes
    assert entry.license in ALLOWED_LICENSES
    assert entry.source and entry.url.startswith("https://")
    assert entry.retrieved[:4].isdigit()
    assert entry.format in venues.SOURCE_FORMATS
    data.decode("utf-8")  # every list is UTF-8


def test_manifest_schema() -> None:
    raw = tomllib.loads((VENUES_DIR / "SOURCES.toml").read_text(encoding="utf-8"))
    assert raw["meta"]["schema"] == 1
    for entry in raw["file"]:
        assert {"path", "format", "source", "url", "license", "retrieved", "bytes", "sha256"} <= set(entry)


def test_jabref_lists_are_contributor_lists_at_a_pinned_commit() -> None:
    jabref = [f for f in _manifest() if f.format == "jabref-csv"]
    assert jabref
    revisions = {f.upstream_revision for f in jabref}
    assert len(revisions) == 1 and next(iter(revisions)) is not None
    for f in jabref:
        name = f.path.removeprefix("jabref/journal_abbreviations_").removesuffix(".csv")
        assert name not in EXCLUDED_JABREF
        assert f.license == "CC0-1.0"
        assert f.upstream_revision is not None and f.upstream_revision in f.url  # pinned to the commit


def test_notice_mentions_every_source() -> None:
    notice = (VENUES_DIR / "NOTICE").read_text(encoding="utf-8")
    for needle in ("JabRef", "CC0", "National Library of Medicine", "LTWA", "aliases.toml"):
        assert needle in notice


@pytest.fixture(scope="module")
def index() -> venues.VenueIndex:
    manifest = _manifest()
    files = {f.path: (VENUES_DIR / f.path).read_text(encoding="utf-8") for f in manifest}
    return venues.VenueIndex.from_files(manifest, files)


@pytest.mark.slow
def test_real_index_lookups(index: venues.VenueIndex) -> None:
    assert len(index.rows) > 50_000
    assert "Phys. Rev. Lett." in index.abbreviations_of("Physical Review Letters")
    assert "N Engl J Med" in index.abbreviations_of("The New England journal of medicine")
    eq = venues.venues_equivalent("N. Engl. J. Med.", "The New England Journal of Medicine", index=index)
    assert eq.equivalent and eq.via == "abbreviation"
    assert "Nature" in index.titles_for_issn("0028-0836")
    assert index.is_known_abbreviation("J. Mach. Learn. Res.")
    eq = venues.venues_equivalent("Phys. Rev. Lett.", "Physical Review Letters", index=index)
    assert eq.equivalent and eq.via == "abbreviation"
    eq = venues.venues_equivalent("NeurIPS", "Advances in Neural Information Processing Systems", index=index)
    assert eq.equivalent and eq.via == "abbreviation"
    assert not venues.venues_equivalent("Nature", "Science", index=index).equivalent


@pytest.mark.slow
def test_real_index_is_deterministic(index: venues.VenueIndex) -> None:
    manifest = _manifest()
    files = {f.path: (VENUES_DIR / f.path).read_text(encoding="utf-8") for f in reversed(manifest)}
    again = venues.VenueIndex.from_files(tuple(reversed(manifest)), files)
    assert again.rows == index.rows
    assert dict(again.by_key) == dict(index.by_key)
