"""@string / '#' expansion with pybtex semantics and field decoding ."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.records import (
    BIB_EXPAND,
    PREDEFINED_MACROS,
    decode_bib_field,
    decode_bib_fields,
    expand_raw,
    macro_table,
    normalize_records,
)
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.enums import Confidence
from tests.unit.normalize_records.helpers import normalized, pdf_record, read


@pytest.mark.parametrize(
    ("raw", "macros", "latex"),
    [
        ("{Plain}", {}, "Plain"),
        ('"Quoted {Inner}"', {}, "Quoted {Inner}"),
        ("2020", {}, "2020"),
        ("tpami", {"tpami": "IEEE TPAMI"}, "IEEE TPAMI"),
        ("TPAMI", {"tpami": "IEEE TPAMI"}, "IEEE TPAMI"),
        ('ieee # " on Things"', {"ieee": "IEEE"}, "IEEE on Things"),
        ('{A} # "B" # 3 # m', {"m": "!"}, "AB3!"),
        ("jan", {}, "January"),
        ("dec", {}, "December"),
        ("jan", {"jan": "1"}, "1"),
        ("{multi\n   line \t value}", {}, "multi line value"),
        ("{}", {}, ""),
        (r"{a \{ b}", {}, r"a \{ b"),
    ],
)
def test_expand_raw(raw: str, macros: dict[str, str], latex: str) -> None:
    result = expand_raw(raw, macros)
    assert result.latex == latex
    assert result.undefined == ()
    assert not result.malformed


def test_expand_undefined_and_malformed() -> None:
    result = expand_raw("a # foo # A # {x}", {})
    assert result.latex is None and result.undefined == ("a", "foo")
    bad = expand_raw("{unbalanced", {})
    assert bad.malformed and bad.latex == "{unbalanced"
    assert expand_raw("{x} {y}", {}).malformed
    assert expand_raw("{x} #", {}).malformed


def test_predefined_months_are_full_english_names() -> None:
    assert PREDEFINED_MACROS["jan"] == "January" and PREDEFINED_MACROS["sep"] == "September"
    assert len(PREDEFINED_MACROS) == 12


def test_macro_table_order_and_month_reexpansion() -> None:
    bib = read_bib(
        b'@string{a = "x"}\n@string{b = a # "!"}\n@string{a = "y"}\n@string{m = jan # " 1"}\n'
        b"@string{u = undefinedthing}\n",
        dialect="bibtex",
    ).bib_file
    table = macro_table(bib)
    # the reader expands in file order: b uses the first definition of a
    assert table == {"a": "y", "b": "x!", "m": "January 1"}
    assert macro_table(None) == {}


def test_decode_field_values_and_transforms() -> None:
    recs = normalized(
        '@string{j = "J. Mach. " # {Learn.}}\n'
        '@article{k, title = {The {DNA} of {\\"U}ber}, journal = j, doi = {10.1000/A_b%20c},'
        " url = {https://x.org/a_b%20c}, note = {\\unknownmacro{X} y}}\n"
    )
    k = recs["key:k"]
    assert k.fields["title"].value == "The DNA of Über"
    assert k.fields["journal"].value == "J. Mach. Learn."
    assert k.fields["doi"].value == "10.1000/A_b%20c"
    assert k.fields["url"].value == "https://x.org/a_b%20c"
    assert k.fields["title"].provenance.transforms == (BIB_EXPAND, "latex.decode@1")
    assert k.fields["doi"].provenance.transforms == (BIB_EXPAND, "latex.verbatim@1")
    assert k.fields["title"].uncertainty.confidence is Confidence.EXACT
    note = k.fields["note"]
    assert note.uncertainty.confidence is Confidence.MEDIUM
    assert note.uncertainty.reasons == ("unknown_macro_dropped",)
    # the raw text and spans stay as written (byte-preserving output)
    assert k.fields["journal"].raw == "j" and k.fields["journal"].macro_refs == ("j",)


def test_undefined_macro_value_is_none_with_diagnostic() -> None:
    k = normalized("@article{k, journal = tpami # { X}, publisher = tpami, year = 2020}\n")["key:k"]
    j = k.fields["journal"]
    assert j.value is None and j.raw == "tpami # { X}"
    assert j.uncertainty.confidence is Confidence.UNKNOWN
    assert j.uncertainty.reasons == ("undefined_macro_in_value",)
    # one diagnostic per macro and record
    assert [(d.code, d.args) for d in k.diagnostics] == [("bib.undefined_macro", {"macro": "tpami"})]
    assert k.fields["year"].value == "2020"


def test_duplicate_fields_are_decoded_too() -> None:
    k = normalized("@article{k, title = {First}, title = {Sec{o}nd}}\n")["key:k"]
    assert k.fields["title"].value == "First"
    assert [fv.value for fv in k.duplicate_fields] == ["Second"]
    assert [d.code for d in k.diagnostics] == ["bib.duplicate_field"]


def test_field_without_raw_and_non_bib_records_unchanged() -> None:
    pdf = pdf_record(0, {"title": "T"})
    assert decode_bib_fields(pdf, {}) is pdf
    fv = pdf.fields["title"].model_copy(update={"raw": None})
    assert decode_bib_field(fv, {}) == (fv, ())


def test_decoding_is_idempotent_and_replaces_its_diagnostics() -> None:
    records = read("@article{k, journal = nope}\n")
    once = normalize_records(records)
    twice = normalize_records(once)
    assert once == twice
    assert [d.code for d in twice[0].diagnostics] == ["bib.undefined_macro"]


def test_entries_see_only_the_macro_definitions_before_them() -> None:
    """BibTeX expands a macro when it reads the entry: a later redefinition does not apply, and
    a macro defined only after the entry is undefined for it."""
    recs = normalized(
        '@string{j = "Journal A"}\n@article{early, journal = j, title={T}}\n'
        '@string{j = "Journal B"}\n@article{late, journal = j, title={T}}\n'
        "@article{fwd, journal = q, title={T}}\n@string{q = {Later}}\n"
    )
    assert recs["key:early"].fields["journal"].value == "Journal A"
    assert recs["key:late"].fields["journal"].value == "Journal B"
    fwd = recs["key:fwd"]
    assert fwd.fields["journal"].value is None
    assert "undefined_macro_in_value" in fwd.fields["journal"].uncertainty.reasons
    assert [d.code for d in fwd.diagnostics].count("bib.undefined_macro") == 1


def test_macro_table_before_a_position() -> None:
    bib = read_bib(b'@string{a = "x"}\n@string{a = "y"}\n', dialect="bibtex").bib_file
    assert [m.value for m in bib.macro_history] == ["x", "y"]
    second = bib.macro_history[1].span.start
    assert macro_table(bib, before=0) == {}
    assert macro_table(bib, before=second) == {"a": "x"}
    assert macro_table(bib, before=bib.size) == macro_table(bib) == {"a": "y"}
