"""Unit tests of the ``identifiers.*`` and ``common.*`` check functions and the shared value
helpers of ``core.rules.checks.common``."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.core.rules.checks.common import (
    Piece,
    data_model,
    describe_chars,
    field_text,
    is_blank,
    split_value,
)
from citeproof.core.rules.checks.identifiers import doi_repair
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.rules_context import FieldFacts
from tests.unit.rulepack_syntax_integrity.helpers import bib_fields, call, ctx, facts, registry


# --------------------------------------------------------------------------- doi_syntax
@pytest.mark.parametrize(
    ("raw", "value", "expected"),
    [
        ("{10.1109/CVPR.2016.90}", False, None),
        ("{https://doi.org/10.1109/CVPR.2016.90}", False, None),  # resolver prefix is removed
        ("{doi:10.1109/CVPR.2016.90.}", False, None),  # label and trailing punctuation
        ("{10.1016/s0140-6736(97)11096-0}", False, None),
        ("{10.1000}", True, None),
        ("{10.12/abc}", True, None),  # registrant too short
        ("{10.1000/abc def}", True, None),  # internal whitespace: no guess
        ("{<10.1000/abc>}", True, "10.1000/abc"),
        ("{(doi: 10.1000/ABC)}", True, "10.1000/abc"),
        ("{see 10.1000/abc}", True, None),  # free text around it: no guess
        ("{10.1000/a and 10.1000/b}", True, None),
        ("{}", False, None),  # empty: CP-SYN-015
    ],
)
def test_doi_syntax(raw: str, value: bool, expected: str | None) -> None:
    out = call("identifiers.doi_syntax", facts(fields=bib_fields(doi=raw)))
    assert out.value is value
    assert out.expected == expected


def test_doi_syntax_unknown_without_doi_or_with_macro() -> None:
    assert call("identifiers.doi_syntax", facts()).value is None
    assert call("identifiers.doi_syntax", facts(fields=bib_fields(doi="mydoi"))).value is None


def test_doi_repair_only_for_single_unambiguous_token() -> None:
    assert doi_repair("https://dx.doi.org/<10.1000/x>") == "10.1000/x"
    assert doi_repair("10.1000/x 10.1000/x") is None
    assert doi_repair("nothing") is None


# --------------------------------------------------------------------------- doi_in_url
def test_doi_in_url() -> None:
    fields = bib_fields(url="{https://doi.org/10.1109/CVPR.2016.90}")
    out = call("identifiers.doi_in_url", facts(fields=fields))
    assert (out.value, out.expected) == (True, "10.1109/cvpr.2016.90")
    note = bib_fields(note="{Available at \\url{http://dx.doi.org/10.1000%2Fabc}.}")
    out = call("identifiers.doi_in_url", facts(fields=note))
    assert (out.value, out.expected) == (True, "10.1000/abc")


def test_doi_in_url_negative_cases() -> None:
    with_doi = bib_fields(doi="{10.1000/abc}", url="{https://doi.org/10.1000/abc}")
    assert call("identifiers.doi_in_url", facts(fields=with_doi)).value is False
    eprint = bib_fields(eprint="{10.1000/abc}", eprinttype="{doi}", url="{https://doi.org/10.1000/abc}")
    assert call("identifiers.doi_in_url", facts(fields=eprint)).value is False
    plain = bib_fields(url="{https://example.org/paper.pdf}", note="{doi:10.1000/abc}")
    assert call("identifiers.doi_in_url", facts(fields=plain)).value is False  # only resolver URLs
    assert call("identifiers.doi_in_url", facts(fields=bib_fields(url="urlmacro"))).value is None


def test_doi_in_url_several_dois_give_no_expected_value() -> None:
    fields = bib_fields(url="{https://doi.org/10.1000/a}", note="{https://doi.org/10.1000/b}")
    out = call("identifiers.doi_in_url", facts(fields=fields))
    assert (out.value, out.expected) == (True, None)


# --------------------------------------------------------------------------- checksum
def test_checksum() -> None:
    fields = bib_fields(isbn="{978-3-16-148410-1; 0-306-40615-2}", issn="{0028-0835}")
    out = call("identifiers.checksum", facts(fields=fields), kinds=["isbn", "issn"])
    assert out.value is True
    assert [
        (f.discriminator, f.message_args["kind"], f.message_args["identifier"]) for f in out.findings
    ] == [
        ("isbn:9783161484101", "ISBN", "978-3-16-148410-1"),
        ("issn:00280835", "ISSN", "0028-0835"),
    ]


def test_checksum_valid_malformed_and_unchecked_kinds() -> None:
    good = bib_fields(isbn="{ISBN 978-3-16-148410-0}", issn="{0028-0836}")
    assert call("identifiers.checksum", facts(fields=good), kinds=["isbn", "issn"]).value is False
    odd = bib_fields(isbn="{12345}")  # not an ISBN at all: no check digit to fail
    assert call("identifiers.checksum", facts(fields=odd), kinds=["isbn"]).value is False
    bad_issn = bib_fields(issn="{0028-0835}")
    assert call("identifiers.checksum", facts(fields=bad_issn), kinds=["isbn"]).value is False
    assert (
        call("identifiers.checksum", facts(fields=bib_fields(isbn="isbnmacro")), kinds=["isbn"]).value is None
    )
    with pytest.raises(ValidationError):
        registry().validate_params("identifiers.checksum", {"kinds": ["doi"]})


# --------------------------------------------------------------------------- arxiv_syntax
@pytest.mark.parametrize(
    ("fields", "bad"),
    [
        ({"eprint": "{1706.03762}", "archiveprefix": "{arXiv}"}, []),
        ({"eprint": "{1706.03762v5}", "eprinttype": "{arxiv}"}, []),
        ({"eprint": "{hep-th/9901001}", "archiveprefix": "{arXiv}"}, []),
        ({"eprint": "{1234.5678}", "archiveprefix": "{arXiv}"}, ["eprint:1234.5678"]),
        ({"eprint": "{1501.0001}", "archiveprefix": "{arXiv}"}, ["eprint:1501.0001"]),  # 5 digits from 1501
        ({"eprint": "{arXiv:17.03762}"}, ["eprint:arXiv:17.03762"]),
        ({"eprint": "{12345678}", "eprinttype": "{pubmed}"}, []),  # not an arXiv eprint
        ({"arxiv": "{1706.3762}"}, ["arxiv:1706.3762"]),
    ],
)
def test_arxiv_syntax(fields: dict[str, str], bad: list[str]) -> None:
    out = call("identifiers.arxiv_syntax", facts(fields=bib_fields(**fields)))
    assert out.value is bool(bad)
    assert [f.discriminator for f in out.findings] == bad


def test_arxiv_syntax_unknown_and_absent() -> None:
    assert call("identifiers.arxiv_syntax", facts()).value is False
    macro = bib_fields(arxiv="arxivmacro")
    assert call("identifiers.arxiv_syntax", facts(fields=macro)).value is None


# --------------------------------------------------------------------------- common checks
def test_year_valid_uses_as_of_year_never_the_clock() -> None:
    assert call("common.year_valid", facts(year=2027), ctx(as_of_year=2026)).value is True
    assert call("common.year_valid", facts(year=2028), ctx(as_of_year=2026)).value is False
    assert call("common.year_valid", facts(year=2028), ctx(as_of_year=2026), max_ahead=2).value is True
    assert call("common.year_valid", facts(year=1400)).value is False
    assert call("common.year_valid", facts()).value is None


def test_missing_fields() -> None:
    entry = facts(fields=bib_fields(title="{T}", note="{ }", journal="jmacro"))
    out = call("common.missing_fields", entry, fields=["title", "note", "doi"])
    assert out.value is True and [f.discriminator for f in out.findings] == ["doi", "note"]
    assert call("common.missing_fields", entry, fields=["title"]).value is False
    assert call("common.missing_fields", entry, fields=["journal"]).value is False  # a macro is a value
    malformed = facts(fields={"note": FieldFacts(raw="{a", delimiter="brace")})
    assert call("common.missing_fields", malformed, fields=["note"]).value is None


def test_length_out_of_bounds() -> None:
    entry = facts(
        fields={"title": FieldFacts(raw="{A  short   title}", value="A  short   title", delimiter="brace")}
    )
    out = call("common.length_out_of_bounds", entry, field="title", min_length=5, max_length=10)
    assert out.value is True and out.message_args == {"length": "13"}
    assert call("common.length_out_of_bounds", entry, field="title", max_length=13).value is False
    assert call("common.length_out_of_bounds", entry, field="note", max_length=3).value is None
    with pytest.raises(ValidationError):
        registry().validate_params(
            "common.length_out_of_bounds", {"field": "title", "min_length": 5, "max_length": 2}
        )


# --------------------------------------------------------------------------- helpers
@pytest.mark.parametrize(
    ("raw", "pieces"),
    [
        ("{a {b} c}", (Piece("brace", "a {b} c"),)),
        ('"a {"} b"', (Piece("quote", 'a {"} b'),)),
        ('jan # "~1" # {x}', (Piece("bare", "jan"), Piece("quote", "~1"), Piece("brace", "x"))),
        ("  2020  ", (Piece("bare", "2020"),)),
        ("{a", None),
        ('"a', None),
        ("{a} #", None),
        ("{a} {b}", None),
        ("", None),
        ('"a } b"', None),
    ],
)
def test_split_value(raw: str, pieces: tuple[Piece, ...] | None) -> None:
    assert split_value(raw) == pieces


def test_field_text_and_is_blank() -> None:
    assert field_text(FieldFacts(raw="{a}", value="A", delimiter="brace")) == "A"
    assert field_text(FieldFacts(raw='{a} # "b"', delimiter="concat")) == "ab"
    assert field_text(FieldFacts(raw="m # {b}", delimiter="concat")) is None
    assert field_text(FieldFacts(raw="pdf text")) == "pdf text"
    assert field_text(None) is None
    assert is_blank(FieldFacts(raw="{a", delimiter="brace")) is None
    assert is_blank(FieldFacts(value=" ")) is True
    assert is_blank(FieldFacts()) is None


def test_data_model_and_describe_chars() -> None:
    e = facts()
    assert data_model(e, ctx(backend="biber")) == "biblatex"
    assert data_model(e, ctx(backend="bibtex")) == "bibtex"
    assert data_model(e, ctx(backend="unknown")) == "bibtex"
    blx = facts(source_format=RecordSourceFormat.BIBLATEX_ENTRY)
    assert data_model(blx, ctx(backend="unknown")) == "biblatex"
    assert data_model(blx, ctx(backend="biber"), "bibtex") == "bibtex"
    assert describe_chars("a\ta,\u200b") == "a, U+0009, ,, U+200B"
