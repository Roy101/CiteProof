"""Key migration map, identical-key renames and .bib-internal key references."""

from __future__ import annotations

import pytest

from citeproof.core.duplicates.migration import (
    MigrationCycleError,
    build_map,
    flatten,
    internal_references,
    key_renames,
)
from citeproof.model.duplicates import KeyComparison, KeyMigration
from citeproof.model.enums import DuplicateClass
from tests.unit.duplicates.helpers import records, run


def _m(src: str, dst: str, group: str = "g1", cls: DuplicateClass = DuplicateClass.CONFIRMED) -> KeyMigration:
    return KeyMigration.model_validate(
        {"from": src, "to": dst, "from_record_id": f"r-{src}", "group_id": group, "class": cls}
    )


def test_chains_are_flattened() -> None:
    flat = flatten([_m("A", "B", "g1"), _m("B", "C", "g2", DuplicateClass.PROBABLE)])
    assert [(m.from_key, m.to_key, m.group_id, m.cls) for m in flat] == [
        ("A", "C", "g2", DuplicateClass.PROBABLE),
        ("B", "C", "g2", DuplicateClass.PROBABLE),
    ]


def test_cycles_are_an_error() -> None:
    with pytest.raises(MigrationCycleError):
        flatten([_m("A", "B"), _m("B", "A")])
    with pytest.raises(MigrationCycleError):
        flatten([_m("A", "B"), _m("B", "C"), _m("C", "A")])


def test_a_key_cannot_migrate_to_two_targets() -> None:
    with pytest.raises(ValueError, match="two different"):
        flatten([_m("A", "B"), _m("a", "C")])


def test_map_is_sorted_and_validated() -> None:
    mmap = build_map(
        [_m("zed", "Alpha"), _m("Beta", "Alpha")],
        tool_version="t",
        config_hash="0" * 64,
        snapshot_id=None,
        mode="bibtex_casefold",
    )
    assert mmap is not None
    assert [m.from_key for m in mmap.migrations] == ["Beta", "zed"]
    assert (
        build_map([], tool_version="t", config_hash="0" * 64, snapshot_id=None, mode="bibtex_casefold")
        is None
    )


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("bibtex_casefold", []), ("biber_exact", [("HeZRS16", "hezrs16")])],
)
def test_key_comparison_follows_the_backend(mode: KeyComparison, expected: list[tuple[str, str]]) -> None:
    text = """
@article{hezrs16, title = {Deep Residual Learning}, author = {He, Kaiming}, year = {2016}, doi = {10.1109/x.1},
  journal = {CVPR}, pages = {1--2}}
@article{HeZRS16, title = {Deep Residual Learning}, author = {He, Kaiming}, year = {2016}, doi = {10.1109/x.1}}
"""
    result, _ = run(text, mode=mode)
    moves = result.migration_map.migrations if result.migration_map else ()
    assert [(m.from_key, m.to_key) for m in moves] == expected
    assert all(m.key_comparison == mode for m in moves)


def test_renames_pick_an_unused_suffix() -> None:
    recs = records(
        """
@misc{k, title = {One}}
@misc{k, title = {Two}}
@misc{K, title = {Three}}
@misc{k_2, title = {Four}}
"""
    )
    renames = key_renames(recs, {}, "bibtex_casefold")
    assert [(r.from_key, r.to_key) for r in renames] == [("k", "k_3"), ("K", "K_4")]
    exact = key_renames(recs, {}, "biber_exact")
    assert [(r.from_key, r.to_key) for r in exact] == [("k", "k_3")]


def test_same_publication_keeps_its_key() -> None:
    recs = records("@misc{k, title = {One}}\n@misc{k, title = {One}}\n")
    pair = (recs[0].record_id, recs[1].record_id)
    assert key_renames(recs, {pair: True}, "bibtex_casefold") == ()
    assert len(key_renames(recs, {pair: False}, "bibtex_casefold")) == 1


def test_internal_references_are_rewritten() -> None:
    recs = records(
        """
@inproceedings{child, title = {Part}, crossref = {OldProc}}
@article{set1, entryset = {x}, related = {a, OldProc ,b}, ids = {OldProc}}
@misc{plain, note = {OldProc}}
"""
    )
    mmap = build_map(
        [_m("OldProc", "NewProc")],
        tool_version="t",
        config_hash="0" * 64,
        snapshot_id=None,
        mode="bibtex_casefold",
    )
    refs = internal_references(recs, mmap)
    assert [(r.key, r.field, r.before, r.after) for r in refs] == [
        ("child", "crossref", "OldProc", "NewProc"),
        ("set1", "ids", "OldProc", "NewProc"),
        ("set1", "related", "a, OldProc ,b", "a, NewProc ,b"),
    ]
    assert internal_references(recs, None) == ()


def test_ambiguous_keys_are_left_out_of_the_map() -> None:
    """Key ``a`` is held by a group member and by an unrelated record: no migration from it."""
    text = """
@article{a, title = {Sparse Attention for Long Documents}, author = {Doe, Jane}, year = {2021}, doi = {10.1000/q}}
@article{b, title = {Sparse Attention for Long Documents}, author = {Doe, Jane}, year = {2021}, doi = {10.1000/q},
  journal = {TACL}, pages = {1--9}, volume = {3}}
@misc{a, title = {Completely Different Work on Soil Chemistry}, author = {Roe, Richard}, year = {1990}}
"""
    result, _ = run(text)
    assert len(result.groups) == 1
    assert result.migration_map is None
    assert [r.from_key for r in result.renames] == ["a"]
