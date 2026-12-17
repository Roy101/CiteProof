"""Span writer tests: round-trip identity, CHANGE/REMOVE/ADD, stale and overlapping edits."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from citeproof.formats.bibtex.reader import BibReadResult, read_bib
from citeproof.formats.bibtex.writer import (
    SpanEdit,
    StaleEditError,
    add_field,
    apply_edits,
    apply_field_diffs,
    brace_value,
    change_entry_type,
    change_field,
    edits_for_diff,
    format_comment,
    format_entry,
    remove_field,
)
from citeproof.model.correction import FieldDiff
from citeproof.model.enums import DiffBasis, DiffOp
from citeproof.model.record import BibRecord
from tests.unit.formats_bibtex.corpus import BIB_FIXTURES, fixture_bytes


def _rec(res: BibReadResult, key: str) -> BibRecord:
    return next(r for r in res.records if r.key == key)


def _reparse_ok(out: bytes) -> BibReadResult:
    res = read_bib(out)
    assert not [b for b in res.bib_file.blocks if b.kind == "failed"], out.decode("utf-8", "replace")
    return res


@pytest.mark.parametrize("path", BIB_FIXTURES, ids=lambda p: p.name)
def test_empty_edit_set_is_byte_identical(path: Path) -> None:
    data = path.read_bytes()
    assert apply_edits(data, []) == data
    res = read_bib(data)
    assert apply_field_diffs(data, {r.record_id: r for r in res.records}, [], res.encoding) == data


def test_apply_edits_basics_and_overlap() -> None:
    data = b"0123456789"
    assert apply_edits(data, [SpanEdit(2, 4, b"ab"), SpanEdit(6, 6, b"X")]) == b"01ab45X6789"
    # two insertions at the same offset keep their given order; a boundary insertion is allowed
    assert (
        apply_edits(data, [SpanEdit(5, 5, b"A"), SpanEdit(5, 5, b"B"), SpanEdit(5, 7, b"")]) == b"01234AB789"
    )
    assert apply_edits(data, [SpanEdit(3, 5, b"-"), SpanEdit(5, 5, b"+")]) == b"012-+56789"
    with pytest.raises(ValueError, match="overlaps"):
        apply_edits(data, [SpanEdit(2, 5, b""), SpanEdit(4, 6, b"")])
    with pytest.raises(ValueError, match="overlaps"):
        apply_edits(data, [SpanEdit(2, 5, b""), SpanEdit(3, 3, b"x")])
    with pytest.raises(ValueError, match="outside"):
        apply_edits(data, [SpanEdit(8, 11, b"")])
    with pytest.raises(ValueError, match="invalid edit span"):
        SpanEdit(5, 4, b"")


def test_change_field_keeps_every_other_byte() -> None:
    data = fixture_bytes("macros_concat.bib")
    res = read_bib(data)
    he = _rec(res, "He2016")
    edits = change_field(data, he.fields["year"], "{2017}")
    out = apply_edits(data, edits)
    span = he.fields["year"].value_span
    assert span is not None
    assert out == data[: span.start] + b"{2017}" + data[span.end :]
    again = _reparse_ok(out)
    assert _rec(again, "He2016").fields["year"].raw == "{2017}"
    # the duplicate title, macros and the other entry are untouched
    assert _rec(again, "He2016").duplicate_fields[0].raw == "{Deep residual learning}"
    assert again.bib_file.macros == res.bib_file.macros


def test_change_field_validates_values_and_staleness() -> None:
    data = fixture_bytes("macros_concat.bib")
    field = _rec(read_bib(data), "He2016").fields["year"]
    with pytest.raises(ValueError, match="well-formed"):
        change_field(data, field, "{2017")
    with pytest.raises(ValueError, match="well-formed"):
        change_field(data, field, "{a}\n@misc{x}")
    shifted = b" " + data
    with pytest.raises(StaleEditError):
        change_field(shifted, field, "{2017}")


def test_change_in_latin1_file_uses_its_encoding() -> None:
    data = fixture_bytes("latin1.bib")
    res = read_bib(data)
    rec = res.records[0]
    out = apply_edits(data, change_field(data, rec.fields["title"], "{Über Vollständigkeit}", res.encoding))
    assert "{Über Vollständigkeit}".encode("latin-1") in out
    with pytest.raises(ValueError, match="encoding"):
        change_field(data, rec.fields["title"], "{中}", res.encoding)


@pytest.mark.parametrize(
    ("src", "field", "expected"),
    [
        (
            b"@article{k,\n  title = {A},\n  year = {2020},\n  note = {n}\n}\n",
            "year",
            b"@article{k,\n  title = {A},\n  note = {n}\n}\n",
        ),
        (
            b"@article{k,\n  title = {A},\n  year = {2020}\n}\n",
            "year",
            b"@article{k,\n  title = {A}\n}\n",
        ),
        (
            b"@article{k,\r\n  title = {A},\r\n  year = {2020},\r\n}\r\n",
            "title",
            b"@article{k,\r\n  year = {2020},\r\n}\r\n",
        ),
        (b"@misc{k, title={A}, year=2020}", "title", b"@misc{k, year=2020}"),
        (b"@misc{k, title={A}, year=2020}", "year", b"@misc{k, title={A}}"),
        (b"@misc{k, title={A}}", "title", b"@misc{k}"),
        (b'@misc(k, a = "x", b = {y})', "a", b"@misc(k, b = {y})"),
    ],
)
def test_remove_field(src: bytes, field: str, expected: bytes) -> None:
    res = read_bib(src)
    out = apply_edits(src, remove_field(src, res.records[0].fields[field]))
    assert out == expected
    again = _reparse_ok(out)
    assert field not in again.records[0].fields


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        (
            b"@article{k,\n  title = {A},\n  year = {2020}\n}\n",
            b"@article{k,\n  title = {A},\n  year = {2020},\n  doi = {10.1/x}\n}\n",
        ),
        (
            b"@article{k,\n  title = {A},\n  year = {2020},\n}\n",
            b"@article{k,\n  title = {A},\n  year = {2020},\n  doi = {10.1/x},\n}\n",
        ),
        (
            b"@article{k,\r\n    title   =   {A},\r\n    year    =   {2020}\r\n}\r\n",
            b"@article{k,\r\n    title   =   {A},\r\n    year    =   {2020},\r\n    doi     =   {10.1/x}\r\n}\r\n",
        ),
        (b"@misc{k, title={A}}", b"@misc{k, title={A}, doi={10.1/x}}"),
        (b"@misc{k, title={A},}", b"@misc{k, title={A}, doi={10.1/x},}"),
        (b"@misc{k}", b"@misc{k, doi = {10.1/x}}"),
        (b"@misc(k, title={A})", b"@misc(k, title={A}, doi={10.1/x})"),
        (
            b"@article{k,\n  title = {A},\n  year = {2020}}\n",
            b"@article{k,\n  title = {A},\n  year = {2020},\n  doi = {10.1/x}\n}\n",
        ),
    ],
)
def test_add_field(src: bytes, expected: bytes) -> None:
    res = read_bib(src)
    out = apply_edits(src, add_field(src, res.records[0], "doi", "{10.1/x}"))
    assert out == expected
    again = _reparse_ok(out)
    assert again.records[0].fields["doi"].raw == "{10.1/x}"
    assert again.records[0].fields.keys() == {*res.records[0].fields, "doi"}


def test_add_field_rejects_existing_or_invalid() -> None:
    src = b"@misc{k, title={A}}"
    rec = read_bib(src).records[0]
    with pytest.raises(ValueError, match="already exists"):
        add_field(src, rec, "Title", "{B}")
    with pytest.raises(ValueError, match="invalid field name"):
        add_field(src, rec, "bad name", "{B}")
    with pytest.raises(ValueError, match="well-formed"):
        add_field(src, rec, "note", "{B")
    with pytest.raises(StaleEditError):
        add_field(b"X" + src, rec, "note", "{B}")


def test_change_entry_type() -> None:
    src = b"@Misc{k, title={A}}"
    rec = read_bib(src).records[0]
    out = apply_edits(src, change_entry_type(src, rec, "article"))
    assert out == b"@article{k, title={A}}"
    with pytest.raises(ValueError, match="invalid entry type"):
        change_entry_type(src, rec, "not-a-type")
    with pytest.raises(StaleEditError):
        change_entry_type(b"@Book{k, title={A}}", rec, "article")


def _diff(rec: BibRecord, field: str, op: DiffOp, before: str | None, after: str | None) -> FieldDiff:
    return FieldDiff(
        record_id=rec.record_id,
        logical_key=f"key:{str(rec.key).casefold()}",
        key=rec.key,
        field=field,
        op=op,
        before=before,
        after=after,
        basis=DiffBasis.RULE,
        rule_id="CP-SYN-008",
    )


def test_apply_field_diffs_end_to_end() -> None:
    data = fixture_bytes("crlf.bib")
    res = read_bib(data)
    c1, c2 = res.records
    diffs = [
        _diff(c1, "year", DiffOp.CHANGE, "{2020}", "{2021}"),
        _diff(c1, "pages", DiffOp.ADD, None, "{1--10}"),
        _diff(c2, "title", DiffOp.REMOVE, "{Second}", None),
        _diff(c2, "@type", DiffOp.CHANGE, "book", "misc"),
    ]
    out = apply_field_diffs(data, {r.record_id: r for r in res.records}, diffs, res.encoding)
    again = _reparse_ok(out)
    n1, n2 = again.records
    assert n1.fields["year"].raw == "{2021}" and n1.fields["pages"].raw == "{1--10}"
    assert n1.fields["journal"].raw == "j" and n1.fields["title"].raw == "{Line endings}"
    assert n2.fields == {} and n2.entry_type == "misc"
    assert b"\n" not in out.replace(b"\r\n", b"")  # line endings stay CRLF
    assert again.bib_file.macros[0].raw == "{Journal}"
    assert out.startswith(b"% CRLF file\r\n@string{j = {Journal}}\r\n")


def test_diffs_refuse_stale_or_conflicting_input() -> None:
    data = fixture_bytes("crlf.bib")
    res = read_bib(data)
    c1 = res.records[0]
    by_id = {r.record_id: r for r in res.records}
    with pytest.raises(StaleEditError):
        edits_for_diff(data, c1, _diff(c1, "year", DiffOp.CHANGE, "{1999}", "{2021}"))
    with pytest.raises(StaleEditError):
        edits_for_diff(data, c1, _diff(c1, "volume", DiffOp.REMOVE, "{1}", None))
    with pytest.raises(StaleEditError):
        edits_for_diff(data, c1, _diff(c1, "@type", DiffOp.CHANGE, "book", "misc"))
    with pytest.raises(ValueError, match="targets"):
        edits_for_diff(data, res.records[1], _diff(c1, "year", DiffOp.CHANGE, "{2020}", "{2021}"))
    conflicting = [
        _diff(c1, "year", DiffOp.CHANGE, "{2020}", "{2021}"),
        _diff(c1, "year", DiffOp.CHANGE, "{2020}", "{2022}"),
    ]
    with pytest.raises(ValueError, match="overlaps"):
        apply_field_diffs(data, by_id, conflicting)
    with pytest.raises(ValueError, match="unknown target"):
        apply_field_diffs(data, {}, conflicting[:1])


def test_inherited_value_correction_targets_the_parent() -> None:
    data = fixture_bytes("crossref_xdata.bib")
    res = read_bib(data)
    child = _rec(res, "he2016deep")
    parent = _rec(res, "cvpr2016")
    diff = FieldDiff(
        record_id=child.record_id,
        target_record_id=parent.record_id,
        logical_key="key:cvpr2016",
        key="cvpr2016",
        field="date",
        op=DiffOp.CHANGE,
        before="{2016-06}",
        after="{2016-06-27}",
        basis=DiffBasis.RULE,
        rule_id="CP-SYN-011",
    )
    out = apply_field_diffs(data, {r.record_id: r for r in res.records}, [diff])
    again = _reparse_ok(out)
    assert _rec(again, "cvpr2016").fields["date"].raw == "{2016-06-27}"
    assert _rec(again, "he2016deep").raw_text == child.raw_text  # child bytes untouched


def test_format_entry_and_comment_reparse() -> None:
    entry = format_entry(
        "article",
        "smith2020",
        [("title", brace_value("The {DNA} of things")), ("year", "2020"), ("journal", "jacm")],
    )
    assert (
        entry
        == "@article{smith2020,\n  title = {The {DNA} of things},\n  year = 2020,\n  journal = jacm,\n}\n"
    )
    comment = format_comment("x-citeproof-confidence: low (field_boundary_ambiguous)")
    out = (comment + "\n" + entry).encode()
    res = _reparse_ok(out)
    assert [b.kind for b in res.bib_file.blocks if b.kind != "implicit_comment"] == ["comment", "entry"]
    assert res.records[0].fields["title"].raw == "{The {DNA} of things}"
    bad_calls: list[Callable[[], object]] = [
        lambda: format_entry("bad-type", "k", []),
        lambda: format_entry("misc", "a key", []),
        lambda: format_entry("misc", "k", [("title", "{x}"), ("Title", "{y}")]),
        lambda: format_entry("misc", "k", [("title", "{x")]),
        lambda: format_comment("unbalanced {"),
        lambda: format_comment("line\n@misc{x}"),
        lambda: brace_value("}{"),
    ]
    for bad in bad_calls:
        with pytest.raises(ValueError):
            bad()


def test_diffs_refuse_a_duplicated_field() -> None:
    """Removing or changing one copy of a duplicated field would leave the other in force."""
    from citeproof.formats.bibtex.writer import DuplicateFieldError

    data = b"@misc{a, title={A}, title={B}, year={2020}}\n"
    rec = read_bib(data).records[0]
    with pytest.raises(DuplicateFieldError, match="2 'title' fields"):
        edits_for_diff(data, rec, _diff(rec, "title", DiffOp.REMOVE, "{A}", None))
    with pytest.raises(DuplicateFieldError):
        edits_for_diff(data, rec, _diff(rec, "title", DiffOp.CHANGE, "{A}", "{C}"))
    out = apply_edits(data, edits_for_diff(data, rec, _diff(rec, "year", DiffOp.CHANGE, "{2020}", "{2021}")))
    assert out == b"@misc{a, title={A}, title={B}, year={2021}}\n"


def test_edits_on_entries_recovered_by_the_reader() -> None:
    """``@ type{`` and an '@' line inside a braced value are entries, and stay editable."""
    data = b"@ misc{a, title={T}}\n@misc{l, note = {x\n@misc{fake, }\n}, year=1}\n"
    first, second = read_bib(data).records
    edits = change_entry_type(data, first, "article") + add_field(data, first, "year", "2000")
    out = apply_edits(data, edits + remove_field(data, second.fields["year"]))
    assert out == b"@ article{a, title={T}, year=2000}\n@misc{l, note = {x\n@misc{fake, }\n}}\n"
    assert [r.key for r in _reparse_ok(out).records] == ["a", "l"]
