"""Key maps: validation, key comparison and construction from a duplicate-engine map."""

from __future__ import annotations

import pytest

from citeproof.errors import UsageError
from citeproof.formats.latex.keymigrate import build_key_map, key_map_from_migration_map
from citeproof.model.duplicates import KeyMigration, KeyMigrationMap
from citeproof.model.enums import DuplicateClass


def test_lookup_bibtex_is_case_insensitive() -> None:
    km = build_key_map({"HeZRS16": "he2016deep"}, "bibtex_casefold")
    assert km.lookup("HeZRS16") == "he2016deep"
    assert km.lookup("hezrs16") == "he2016deep"
    assert km.lookup("HEZRS16") == "he2016deep"
    assert km.lookup("HeZRS16x") is None


def test_lookup_biber_is_exact() -> None:
    km = build_key_map({"HeZRS16": "he2016deep"}, "biber_exact")
    assert km.lookup("HeZRS16") == "he2016deep"
    assert km.lookup("hezrs16") is None


def test_identity_pairs_are_dropped() -> None:
    km = build_key_map({"a": "a", "b": "b"})
    assert len(km) == 0
    assert km.lookup("a") is None


def test_pairs_are_sorted_and_lookup_finds_every_key() -> None:
    mapping = {f"k{i:03d}": f"t{i:03d}" for i in range(50)}
    km = build_key_map(dict(reversed(list(mapping.items()))))
    assert [p[0] for p in km.pairs] == sorted(p[0] for p in km.pairs)
    for old, new in mapping.items():
        assert km.lookup(old) == new
    assert km.lookup("k999") is None
    assert km.lookup("") is None


def test_iterable_of_pairs_is_accepted() -> None:
    km = build_key_map([("b", "a"), ("c", "a")])
    assert km.lookup("b") == "a"
    assert km.lookup("c") == "a"


def test_chain_is_refused() -> None:
    with pytest.raises(UsageError, match="not flattened"):
        build_key_map({"a": "b", "b": "c"})


def test_chain_under_casefold_is_refused_but_not_under_exact() -> None:
    with pytest.raises(UsageError, match="not flattened"):
        build_key_map({"a": "B", "b": "c"}, "bibtex_casefold")
    km = build_key_map({"a": "B", "b": "c"}, "biber_exact")
    assert km.lookup("a") == "B"


def test_case_only_rename_is_allowed_under_casefold() -> None:
    km = build_key_map({"HeZRS16": "hezrs16"}, "bibtex_casefold")
    assert km.lookup("HEZRS16") == "hezrs16"


def test_conflicting_targets_are_refused() -> None:
    with pytest.raises(UsageError, match="mapped to both"):
        build_key_map([("a", "x"), ("A", "y")], "bibtex_casefold")
    # exact comparison: two different keys
    km = build_key_map([("a", "x"), ("A", "y")], "biber_exact")
    assert (km.lookup("a"), km.lookup("A")) == ("x", "y")


def test_same_target_twice_is_fine() -> None:
    km = build_key_map([("a", "x"), ("A", "x")], "bibtex_casefold")
    assert km.lookup("a") == "x"


@pytest.mark.parametrize("bad", ["", "*", "a b", "a,b", "a{b", "a}b", "a%b", "#1", "a\\b", "a\nb"])
def test_invalid_keys_are_refused(bad: str) -> None:
    with pytest.raises(UsageError, match="invalid"):
        build_key_map({bad: "ok"})
    with pytest.raises(UsageError, match="invalid"):
        build_key_map({"ok": bad})


def _migration(frm: str, to: str, cmp: str = "bibtex_casefold") -> KeyMigration:
    return KeyMigration.model_validate(
        {
            "from": frm,
            "to": to,
            "from_record_id": f"r-{frm}",
            "group_id": "g",
            "class": DuplicateClass.CONFIRMED,
            "key_comparison": cmp,
        }
    )


def test_from_migration_map_uses_its_comparison() -> None:
    mm = KeyMigrationMap(
        tool_version="1",
        config_hash="h",
        snapshot_id=None,
        key_comparison="biber_exact",
        migrations=(_migration("HeZRS16", "he2016deep", "biber_exact"),),
    )
    km = key_map_from_migration_map(mm)
    assert km.comparison == "biber_exact"
    assert km.lookup("HeZRS16") == "he2016deep"
    assert km.lookup("hezrs16") is None
