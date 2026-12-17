"""Structured views and view_uncertainty : "absent in source" and "could not
parse" are distinguishable."""

from __future__ import annotations

from citeproof.core.normalize.records import build_views, normalize_records
from citeproof.model.enums import Confidence
from citeproof.model.fields import Uncertainty
from citeproof.model.identifiers import IdentifierSet
from citeproof.model.person import Person
from citeproof.model.record import DateParts
from tests.unit.normalize_records.helpers import extracted_field, normalized, pdf_record


def test_absent_views_have_no_uncertainty() -> None:
    k = normalized("@misc{k, title = {Only a title}}\n")["key:k"]
    assert k.authors == () and k.editors == () and k.issued is None
    assert k.identifiers.is_empty()
    assert k.view_uncertainty == {}


def test_empty_fields_count_as_absent() -> None:
    k = normalized("@misc{k, author = {}, year = { }, doi = {}}\n")["key:k"]
    assert k.authors == () and k.issued is None and k.identifiers.is_empty()
    assert k.view_uncertainty == {}


def test_unparseable_views_are_unknown() -> None:
    k = normalized("@misc{k, author = {{}}, year = {n.d.}, doi = {not a doi}, isbn = {978-0-306-40615-6}}\n")[
        "key:k"
    ]
    assert k.authors == ()
    assert k.view_uncertainty["authors"] == Uncertainty(
        confidence=Confidence.UNKNOWN, reasons=("name_unparseable",)
    )
    assert k.issued is None
    assert k.view_uncertainty["issued"].confidence is Confidence.UNKNOWN
    assert k.view_uncertainty["issued"].reasons == ("year_not_numeric",)
    assert k.identifiers.is_empty()
    assert k.view_uncertainty["identifiers"].confidence is Confidence.UNKNOWN
    assert "identifier_unparseable" in k.view_uncertainty["identifiers"].reasons


def test_undefined_macros_make_views_unknown() -> None:
    k = normalized("@misc{k, author = authors, year = yr, doi = d}\n")["key:k"]
    for view in ("authors", "issued", "identifiers"):
        assert k.view_uncertainty[view].confidence is Confidence.UNKNOWN, view
        assert "undefined_macro_in_value" in k.view_uncertainty[view].reasons, view


def test_names_with_pybtex_semantics() -> None:
    k = normalized(
        "@string{others_ = {and others}}\n"
        "@book{k, author = {van Beethoven, Ludwig and Knuth, Jr., Donald E. and {ATLAS Collaboration}"
        ' and M{\\"u}ller, J.} # { and others}, editor = {Doe, Jane and John Smith}}\n'
    )["key:k"]
    assert [(p.von, p.family, p.suffix, p.given) for p in k.authors[:2]] == [
        ("van", "Beethoven", None, "Ludwig"),
        (None, "Knuth", "Jr.", "Donald E."),
    ]
    assert k.authors[2].literal == "ATLAS Collaboration"
    assert k.authors[3].family == "Müller"
    assert k.authors[4] == Person(raw="others", is_others=True)
    assert k.view_uncertainty["authors"] == Uncertainty(
        confidence=Confidence.HIGH, reasons=("author_list_truncated",)
    )
    assert [p.family for p in k.editors] == ["Doe", "Smith"]
    assert "editors" not in k.view_uncertainty


def test_identifiers_view() -> None:
    k = normalized(
        "@article{k, doi = {https://doi.org/10.1145/ABC.123.}, eprint = {2301.01234v2}, archiveprefix = {arXiv},"
        " isbn = {0-306-40615-2}, issn = {0028-0836}, pmid = {123}}\n"
    )["key:k"]
    assert k.identifiers == IdentifierSet(
        doi="10.1145/abc.123",
        arxiv="2301.01234",
        arxiv_version=2,
        isbn=("9780306406157",),
        issn=("0028-0836",),
        pmid="123",
    )
    assert "identifiers" not in k.view_uncertainty


def test_partially_invalid_identifiers_are_medium() -> None:
    k = normalized("@article{k, doi = {10.1000/ok}, isbn = {978-0-306-40615-0}}\n")["key:k"]
    assert k.identifiers.doi == "10.1000/ok" and k.identifiers.isbn == ()
    assert k.view_uncertainty["identifiers"] == Uncertainty(
        confidence=Confidence.MEDIUM, reasons=("identifier_unparseable",)
    )


def test_crossref_inherited_doi_is_not_the_childs_identifier() -> None:
    recs = normalized(
        "@inproceedings{c, crossref = {p}}\n"
        "@proceedings{p, doi = {10.1000/volume}, url = {https://doi.org/10.1000/vol2}, isbn = {9780306406157}}\n"
    )
    c = recs["key:c"]
    assert c.inherited["doi"].value == "10.1000/volume"  # inherited as biber does
    assert c.identifiers.doi is None  # but it identifies the proceedings
    assert c.identifiers.isbn == ("9780306406157",)  # container identifiers apply
    assert recs["key:p"].identifiers.doi == "10.1000/volume"


def test_xdata_identifiers_do_count() -> None:
    recs = normalized("@xdata{x, doi = {10.1000/shared}}\n@article{a, xdata = {x}}\n")
    assert recs["key:a"].identifiers.doi == "10.1000/shared"


def test_issued_view() -> None:
    recs = normalized(
        "@article{a, year = 2019, month = jun, day = {7}}\n"
        "@article{b, date = {2020-03/2021-01}}\n"
        "@article{c, year = {2019a}}\n"
        "@article{d, year = {2019}, month = {2}, day = {31}}\n"
    )
    assert recs["key:a"].issued == DateParts(year=2019, month=6, day=7)
    assert "issued" not in recs["key:a"].view_uncertainty
    b = recs["key:b"]
    assert b.issued == DateParts(year=2020, month=3)
    assert b.view_uncertainty["issued"].confidence is Confidence.MEDIUM
    assert [a.reading for a in b.view_uncertainty["issued"].alternatives] == ["2021"]
    c = recs["key:c"]
    assert c.issued == DateParts(year=2019)
    assert c.view_uncertainty["issued"] == Uncertainty(
        confidence=Confidence.HIGH, reasons=("year_suffix_letter",)
    )
    d = recs["key:d"]
    assert d.issued == DateParts(year=2019, month=2)
    assert d.view_uncertainty["issued"].confidence is Confidence.MEDIUM


def test_pdf_field_uncertainty_flows_into_views() -> None:
    rec = pdf_record(0, {"title": "A title", "author": "Smith, J. and Doe, A.", "year": "2020"})
    fields = dict(rec.fields)
    fields["author"] = extracted_field(
        "author", "Smith, J. and Doe, A.", Confidence.LOW, ("author_grammar_ambiguous",)
    )
    rec = rec.model_copy(update={"fields": fields})
    out = normalize_records([rec])[0]
    assert [p.family for p in out.authors] == ["Smith", "Doe"]
    assert out.view_uncertainty["authors"] == Uncertainty(
        confidence=Confidence.LOW, reasons=("author_grammar_ambiguous",)
    )
    assert out.issued == DateParts(year=2020)
    # fields of extracted records are decoded by their extractor and kept
    assert out.fields == rec.fields


def test_pdf_doi_readings_become_alternatives() -> None:
    rec = pdf_record(0, {"title": "T"})
    fields = dict(rec.fields)
    fields["doi"] = extracted_field(
        "doi", "10.1000/abc- def", Confidence.MEDIUM, ("dehyphenation_ambiguous",)
    )
    out = normalize_records([rec.model_copy(update={"fields": fields})])[0]
    unc = out.view_uncertainty["identifiers"]
    assert out.identifiers.doi == "10.1000/abc-def"
    assert unc.confidence is Confidence.MEDIUM
    assert "doi_reading_alternatives" in unc.reasons
    assert [a.reading for a in unc.alternatives] == ["10.1000/abcdef"]


def test_extractor_views_are_kept_when_fields_are_absent() -> None:
    rec = pdf_record(0, {"title": "T"}).model_copy(
        update={
            "authors": (Person(raw="J. Smith", given="J.", family="Smith"),),
            "issued": DateParts(year=2001),
            "identifiers": IdentifierSet(doi="10.1000/x"),
            "view_uncertainty": {
                "authors": Uncertainty(confidence=Confidence.LOW, reasons=("author_grammar_ambiguous",)),
                "entry_type": Uncertainty(confidence=Confidence.LOW, reasons=("competing_parse",)),
            },
        }
    )
    views = build_views(rec)
    assert (
        views.authors == rec.authors and views.issued == rec.issued and views.identifiers == rec.identifiers
    )
    assert views.view_uncertainty == rec.view_uncertainty
