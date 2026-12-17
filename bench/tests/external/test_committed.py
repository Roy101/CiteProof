"""The committed suite X files are consistent with each other and with EVALUATION.md.

The source CSV is not committed (only its converted form), so these tests recompute what
can be recomputed from the committed files: the baseline from the gold labels and flags,
the manifest hashes, the counts and the round trip of every ``.bbl`` item."""

from __future__ import annotations

import json
from pathlib import Path

from citeproof_bench.external.badalova_mayr import (
    BASELINE_FILE,
    CONVERTER,
    GOLD_FILE,
    MANIFEST_FILE,
    NOTICE_FILE,
    baseline,
    baseline_differences,
    load_gold,
    sha256_hex,
)
from citeproof_bench.external.cli import DEFAULT_OUT
from citeproof_bench.external.pins import BADALOVA_MAYR_PINS

from citeproof.formats.bbl.thebibliography import parse_thebibliography

DATA = Path(__file__).resolve().parents[2] / "data" / "external" / "badalova-mayr"
PIN = BADALOVA_MAYR_PINS[0]


def test_default_output_folder_is_the_committed_one() -> None:
    assert DEFAULT_OUT == DATA


def test_folder_holds_exactly_the_converted_files() -> None:
    names = sorted(p.name for p in DATA.iterdir())
    assert names == sorted(
        ["P1.bbl", "P2.bbl", "P3.bbl", GOLD_FILE, BASELINE_FILE, NOTICE_FILE, MANIFEST_FILE]
    )


def test_manifest_hashes_match() -> None:
    manifest = json.loads((DATA / MANIFEST_FILE).read_bytes())
    assert manifest["converter"] == CONVERTER
    assert manifest["source"]["record_id"] == PIN.record_id
    assert manifest["source"]["version"] == PIN.version
    assert manifest["source"]["licence_id"] == PIN.licence_id
    assert manifest["source"]["files"] == [
        {"name": f.name, "size": f.size, "sha256": f.sha256} for f in PIN.files
    ]
    for entry in manifest["outputs"]:
        data = (DATA / entry["name"]).read_bytes()
        assert len(data) == entry["size"]
        assert sha256_hex(data) == entry["sha256"], entry["name"]


def test_gold_counts_and_labels() -> None:
    gold = load_gold((DATA / GOLD_FILE).read_bytes())
    assert len(gold) == 104
    assert len({g.key for g in gold}) == 104
    for doc in PIN.documents:
        mine = [g for g in gold if g.document_id == doc.document_id]
        assert len(mine) == doc.references
        assert sum(g.authors_label == "verified" for g in mine) == doc.verified
        assert sum(g.authors_label == "problematic" for g in mine) == doc.problematic
        assert [g.reference_number for g in mine] == sorted(g.reference_number for g in mine)
    assert all(g.provenance.source_sha256 == PIN.files[0].sha256 for g in gold)
    assert all(g.split == "test" and g.suite == "X" for g in gold)


def test_baseline_from_committed_gold_equals_evaluation_table() -> None:
    gold = load_gold((DATA / GOLD_FILE).read_bytes())
    computed = baseline((not g.in_gen, g.tool_flags) for g in gold)
    assert baseline_differences(computed, PIN) == []
    stored = json.loads((DATA / BASELINE_FILE).read_bytes())
    assert stored["tools"] == [r.model_dump(mode="json") for r in computed]
    assert (stored["verified"], stored["problematic"]) == (68, 36)


def test_every_bbl_item_round_trips_to_the_gold_string() -> None:
    gold = {g.key: g for g in load_gold((DATA / GOLD_FILE).read_bytes())}
    keys: list[str] = []
    for doc in PIN.documents:
        parsed = parse_thebibliography((DATA / f"{doc.document_id}.bbl").read_text(encoding="utf-8"))
        assert parsed.found and not parsed.problems
        assert parsed.widest_label == str(doc.references)
        for item in parsed.items:
            keys.append(item.key)
            assert item.balanced and not item.unknown_macros, item.key
            assert " ".join(item.text.split()) == " ".join(gold[item.key].reference.split()), item.key
    assert keys == list(gold)
