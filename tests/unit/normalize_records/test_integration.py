"""End to end over the real ``.bib`` reader : reader -> normalize_records ->
rule-engine facts, determinism and idempotency."""

from __future__ import annotations

from pathlib import Path

from citeproof.core.normalize.records import normalize_records
from citeproof.core.rules.context import entry_facts
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.base import canonical_dumps
from citeproof.model.enums import Confidence, ParentKind, ProvenanceKind
from citeproof.model.record import BibRecord, DateParts

SAMPLE = Path(__file__).with_name("sample.bib").read_bytes()


def _run() -> tuple[BibRecord, ...]:
    result = read_bib(SAMPLE, path="refs/sample.bib")
    assert result.bib_file.dialect == "biblatex"
    return normalize_records(result.records, [result.bib_file])


def test_sample_database() -> None:
    by_key = {r.key: r for r in _run()}
    he = by_key["He2016"]
    assert he.logical_key == "key:he2016"
    assert [p.family for p in he.authors] == ["He", "Zhang", "Ren", "Sun"]
    assert he.identifiers.doi == "10.1109/cvpr.2016.90"
    assert he.issued == DateParts(year=2016, month=6)
    assert he.inherited["booktitle"].value == "Proceedings of the ACM Conference on Computer Vision"
    assert he.inherited["publisher"].value == "ACM"
    assert he.inherited["location"].provenance.inherited_from == by_key["acmpub"].record_id
    assert he.inherited["booktitle"].provenance.inherited_from == by_key["cvpr2016"].record_id
    assert [p.family for p in he.editors] == ["Doe"]
    assert "title" not in he.inherited and str(he.fields["title"].value).startswith("Deep Residual")
    assert he.view_uncertainty == {}
    assert he.diagnostics == ()

    knuth = by_key["Knuth84"]
    assert knuth.parents[0].kind is ParentKind.XREF and knuth.parents[0].record_id is None
    assert sorted(d.code for d in knuth.diagnostics) == ["bib.crossref_missing", "bib.undefined_macro"]
    assert knuth.fields["journal"].value is None
    assert knuth.fields["journal"].uncertainty.confidence is Confidence.UNKNOWN


def test_rule_facts_see_inherited_and_unresolved_parents() -> None:
    by_key = {r.key: r for r in _run()}
    he = entry_facts(by_key["He2016"])
    assert he.fields["booktitle"].inherited is True
    assert he.fields["title"].inherited is False
    assert he.year == 2016 and he.doi == "10.1109/cvpr.2016.90"
    knuth = entry_facts(by_key["Knuth84"])
    assert knuth.unresolved_parents == ("missingkey",)
    assert knuth.fields["journal"].value is None


def test_deterministic_and_idempotent() -> None:
    first = _run()
    second = _run()
    dump = canonical_dumps([r.model_dump(mode="json") for r in first])
    assert dump == canonical_dumps([r.model_dump(mode="json") for r in second])
    assert normalize_records(first, [read_bib(SAMPLE, path="refs/sample.bib").bib_file]) == first


def test_own_fields_keep_spans_and_input_provenance() -> None:
    result = read_bib(SAMPLE, path="refs/sample.bib")
    out = normalize_records(result.records, [result.bib_file])
    for raw, norm in zip(result.records, out, strict=True):
        for name, fv in raw.fields.items():
            n = norm.fields[name]
            assert (n.raw, n.field_span, n.value_span, n.delimiter, n.macro_refs) == (
                fv.raw,
                fv.field_span,
                fv.value_span,
                fv.delimiter,
                fv.macro_refs,
            )
            assert n.provenance.kind is ProvenanceKind.INPUT
            assert n.provenance.location == fv.provenance.location
        assert norm.raw_text == raw.raw_text and norm.entry_close_offset == raw.entry_close_offset
