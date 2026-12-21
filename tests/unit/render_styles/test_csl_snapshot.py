"""The vendored CSL snapshot: pinned commits, per-file SHA-256 manifest, licence and NOTICE,
renamed-styles aliases and locale pinning. Altered, missing or unlisted files are refused.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tomllib
from pathlib import Path

import pytest

from citeproof.adapters import data as packaged
from citeproof.render.base import StyleUnavailable
from citeproof.render.styles import (
    CSL_DIR,
    STYLE_FAMILIES,
    CslDataError,
    CslSnapshot,
    StyleResolver,
    default_snapshot,
)

DATA_DIR = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "data"
CSL = DATA_DIR / CSL_DIR
NOT_LISTED = {"SOURCES.toml", "NOTICE"}
STYLES_COMMIT = "26a1c55f49ab01e215f6cd1aff7ad756ba7f4209"
LOCALES_COMMIT = "1d8cae8dcf374f0afc637d4b2085ccba99efde97"
#: docs/research/00 section 4: the CSL styles CiteProof ships.
EXPECTED_STYLES = {
    "apa",
    "association-for-computing-machinery",
    "chicago-author-date",
    "chicago-notes-bibliography",
    "chicago-shortened-notes-bibliography",
    "elsevier-harvard",
    "elsevier-vancouver",
    "elsevier-with-titles",
    "harvard-cite-them-right",
    "ieee",
    "nlm-citation-sequence",
    "springer-basic-brackets",
    "springer-lecture-notes-in-computer-science",
}


def _manifest() -> dict[str, object]:
    return tomllib.loads((CSL / "SOURCES.toml").read_text(encoding="utf-8"))


def _files_on_disk() -> list[str]:
    return sorted(
        p.relative_to(CSL).as_posix()
        for p in CSL.rglob("*")
        if p.is_file()
        and p.name not in NOT_LISTED
        and "__pycache__" not in p.parts
        and not p.name.startswith(".")
    )


def _entries() -> list[dict[str, object]]:
    files = _manifest()["file"]
    assert isinstance(files, list)
    return files


# -- the manifest ---------------------------------------------------------------------------------


def test_manifest_pins_full_commits() -> None:
    meta = _manifest()["meta"]
    assert isinstance(meta, dict)
    assert meta["schema"] == 1
    assert meta["styles_commit"] == STYLES_COMMIT
    assert meta["locales_commit"] == LOCALES_COMMIT
    assert meta["license"] == "CC-BY-SA-3.0"
    assert (CSL / str(meta["license_file"])).is_file()


def test_every_vendored_file_is_listed_exactly_once() -> None:
    listed = [str(e["path"]) for e in _entries()]
    assert len(listed) == len(set(listed))
    assert sorted(listed) == _files_on_disk()


@pytest.mark.parametrize("entry", _entries(), ids=lambda e: str(e["path"]))
def test_recomputed_sha256_matches_manifest(entry: dict[str, object]) -> None:
    data = (CSL / str(entry["path"])).read_bytes()
    assert len(data) == entry["bytes"]
    assert hashlib.sha256(data).hexdigest() == entry["sha256"]


@pytest.mark.parametrize("entry", _entries(), ids=lambda e: str(e["path"]))
def test_every_entry_records_origin_and_licence(entry: dict[str, object]) -> None:
    assert entry["license"] == "CC-BY-SA-3.0"
    url = str(entry["url"])
    assert url.startswith("https://")
    if entry["kind"] in ("style", "renamed-styles"):
        assert entry["upstream_revision"] == STYLES_COMMIT
        assert f"/styles/{STYLES_COMMIT}/" in url
        assert url.endswith("/" + Path(str(entry["path"])).name)
    elif entry["kind"] in ("locale", "locales-index"):
        assert entry["upstream_revision"] == LOCALES_COMMIT
        assert f"/locales/{LOCALES_COMMIT}/" in url
    else:
        assert entry["kind"] == "license"


def test_vendored_styles_are_the_documented_set() -> None:
    assert set(default_snapshot().style_ids()) == EXPECTED_STYLES


def test_snapshot_verify_passes_on_packaged_data() -> None:
    default_snapshot().verify()


def test_snapshot_reads_through_packaged_data_api() -> None:
    snap = default_snapshot()
    assert snap.manifest() == {str(e["path"]): (str(e["sha256"]), int(str(e["bytes"]))) for e in _entries()}
    assert packaged.list_files(CSL_DIR)  # the CSL tree is part of the packaged data hash
    assert "csl" in packaged.data_hashes()


# -- licence and attribution (ADR-018) ------------------------------------------------------------


def test_notice_names_source_commit_licence_and_csl_project() -> None:
    notice = (CSL / "NOTICE").read_text(encoding="utf-8")
    assert STYLES_COMMIT in notice and LOCALES_COMMIT in notice
    assert "https://citationstyles.org/" in notice
    assert "CC BY-SA 3.0" in notice
    assert "LICENSE-CC-BY-SA-3.0.txt" in notice


def test_licence_text_is_cc_by_sa_3_unported() -> None:
    text = (CSL / "LICENSE-CC-BY-SA-3.0.txt").read_text(encoding="ascii")
    assert "Attribution-ShareAlike 3.0 Unported" in text


@pytest.mark.parametrize("style_id", sorted(EXPECTED_STYLES))
def test_vendored_styles_are_unmodified_cc_by_sa_with_matching_ids(style_id: str) -> None:
    raw = (CSL / "styles" / f"{style_id}.csl").read_text(encoding="utf-8")
    assert 'license="http://creativecommons.org/licenses/by-sa/3.0/"' in raw
    assert f"<id>http://www.zotero.org/styles/{style_id}</id>" in raw
    assert "<author>" in raw  # contributor listings are kept


def test_styles_listing_has_titles() -> None:
    listing = default_snapshot().styles()
    assert [s.style_id for s in listing] == sorted(EXPECTED_STYLES)
    titles = {s.style_id: s.title for s in listing}
    assert titles["nlm-citation-sequence"].startswith("NLM/Vancouver")
    assert titles["ieee"].startswith("IEEE")


def test_family_csl_styles_are_all_vendored() -> None:
    vendored = set(default_snapshot().style_ids())
    for fam in STYLE_FAMILIES:
        assert set(fam.csl) <= vendored, fam.name


# -- renamed styles and locales -------------------------------------------------------------------


def test_renamed_styles_is_the_upstream_file() -> None:
    renamed = json.loads((CSL / "renamed-styles.json").read_text(encoding="utf-8"))
    assert renamed["vancouver"] == "nlm-citation-sequence"
    assert renamed["chicago-note-bibliography"] == "chicago-shortened-notes-bibliography"
    assert default_snapshot().renamed() == renamed


def test_locales_cover_every_primary_dialect() -> None:
    snap = default_snapshot()
    tags = set(snap.locale_tags())
    assert {"en-US", "en-GB", "de-DE", "fr-FR"} <= tags
    assert set(snap.primary_dialects().values()) <= tags


@pytest.mark.parametrize(
    ("requested", "tag"),
    [
        ("en-US", "en-US"),
        ("en-GB", "en-GB"),
        ("en", "en-US"),
        ("de", "de-DE"),
        ("de-LU", "de-DE"),
        ("pt-BR", "pt-BR"),
        ("sr", "sr-Latn-RS"),
    ],
)
def test_locale_pinning_and_primary_dialect_fallback(requested: str, tag: str) -> None:
    loc = default_snapshot().locale(requested)
    assert loc is not None
    assert loc.tag == tag and loc.requested == requested
    assert loc.file_name == f"locales-{tag}.xml"
    assert loc.sha256 == hashlib.sha256((CSL / "locales" / loc.file_name).read_bytes()).hexdigest()
    assert loc.source == f"csl-locales@{LOCALES_COMMIT}"


@pytest.mark.parametrize("requested", ["xx", "xx-YY", "EN-us", "en_US", "", "../etc", "en-US-x-private"])
def test_unknown_or_malformed_locales_are_not_resolved(requested: str) -> None:
    assert default_snapshot().locale(requested) is None


# -- tampering ------------------------------------------------------------------------------------


@pytest.fixture
def data_copy(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    shutil.copytree(CSL, root / CSL_DIR)
    return root


def test_snapshot_from_a_copy_behaves_like_the_packaged_one(data_copy: Path) -> None:
    snap = CslSnapshot(data_copy)
    snap.verify()
    assert snap.style_ids() == default_snapshot().style_ids()


def test_altered_style_is_refused_and_unavailable(data_copy: Path) -> None:
    target = data_copy / CSL_DIR / "styles" / "ieee.csl"
    target.write_bytes(target.read_bytes().replace(b"IEEE", b"IEEF", 1))
    snap = CslSnapshot(data_copy)
    with pytest.raises(CslDataError, match="pinned sha256"):
        snap.read("styles/ieee.csl")
    with pytest.raises(CslDataError):
        snap.verify()
    result = StyleResolver(snapshot=snap).resolve("csl:ieee")
    assert isinstance(result, StyleUnavailable)
    assert result.reason == "vendored CSL style 'ieee' does not match its pinned sha256"
    assert result.to_result().status.value == "unavailable"


def test_altered_locale_makes_the_style_unavailable(data_copy: Path) -> None:
    target = data_copy / CSL_DIR / "locales" / "locales-en-US.xml"
    target.write_bytes(target.read_bytes() + b"\n")
    result = StyleResolver(snapshot=CslSnapshot(data_copy)).resolve("csl:apa")
    assert isinstance(result, StyleUnavailable)
    assert "does not match its pinned sha256" in result.reason


def test_missing_listed_file_is_refused(data_copy: Path) -> None:
    (data_copy / CSL_DIR / "styles" / "apa.csl").unlink()
    snap = CslSnapshot(data_copy)
    with pytest.raises(CslDataError, match="missing"):
        snap.read("styles/apa.csl")


def test_unlisted_file_is_refused(data_copy: Path) -> None:
    (data_copy / CSL_DIR / "styles" / "extra.csl").write_bytes(b"<style/>")
    with pytest.raises(CslDataError, match="unlisted"):
        CslSnapshot(data_copy).verify()
    with pytest.raises(CslDataError, match="not listed"):
        CslSnapshot(data_copy).read("styles/extra.csl")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("schema = 1", "schema = 2", "schema"),
        (f'styles_commit = "{STYLES_COMMIT}"', 'styles_commit = "main"', "styles_commit"),
        (f'locales_commit = "{LOCALES_COMMIT}"', 'locales_commit = "abc"', "locales_commit"),
    ],
)
def test_malformed_manifest_meta_is_refused(data_copy: Path, old: str, new: str, message: str) -> None:
    path = data_copy / CSL_DIR / "SOURCES.toml"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    with pytest.raises(CslDataError, match=message):
        CslSnapshot(data_copy)


def test_duplicate_or_invalid_manifest_entries_are_refused(data_copy: Path) -> None:
    path = data_copy / CSL_DIR / "SOURCES.toml"
    original = path.read_text(encoding="utf-8")
    first = original.index("\n[[file]]\n") + 1
    block = original[first : original.index("\n[[file]]\n", first) + 1]
    path.write_text(original + "\n" + block, encoding="utf-8")
    with pytest.raises(CslDataError, match="twice"):
        CslSnapshot(data_copy)
    path.write_text(original.replace('sha256 = "', 'sha256 = "x', 1), encoding="utf-8")
    with pytest.raises(CslDataError, match="sha256"):
        CslSnapshot(data_copy)
    path.write_text(original.replace("bytes = ", "bytes = -", 1), encoding="utf-8")
    with pytest.raises(CslDataError, match="byte count"):
        CslSnapshot(data_copy)
