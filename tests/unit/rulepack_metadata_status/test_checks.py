"""Direct tests of the ``metadata.*`` and ``status.*`` check functions and their comparators."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.core.normalize.titles import TitleSource
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.checks.metadata import (
    TYPE_COMPATIBILITY,
    families_compatible,
    is_abbreviation_of,
    numbers_equal,
    publishers_equal,
    titles_equal,
    venues_same,
)
from citeproof.model.enums import Confidence, MatchDecision, Outcome, RelatedKind, WorkKind
from citeproof.model.rules_context import CheckOutcome, FieldFacts, ProviderFacts
from tests.unit.rulepack_metadata_status.helpers import best_facts, call, facts

PLAIN = TitleSource.PLAIN
LATEX = TitleSource.LATEX


def fields(**values: str) -> dict[str, FieldFacts]:
    return {k: FieldFacts(value=v, raw="{" + v + "}", delimiter="brace") for k, v in values.items()}


# --------------------------------------------------------------------------- registry
def test_checks_are_registered_with_versions() -> None:
    versions = builtin_registry().versions()
    for name in (
        "metadata.author_count",
        "metadata.author_families_match",
        "metadata.field_differs",
        "metadata.type_compatible",
        "metadata.venue_form_differs",
        "metadata.year_differs",
        "status.superseded_preprint",
    ):
        bumped = {
            "metadata.venue_form_differs": "1.3.0",
            "metadata.field_differs": "1.2.0",
            "status.superseded_preprint": "1.1.0",
        }
        assert versions[name] == bumped.get(name, "1.0.0")
        spec = builtin_registry().get(name)
        assert spec is not None and spec.scope == "entry"


def test_params_are_validated() -> None:
    reg = builtin_registry()
    with pytest.raises(ValidationError):
        reg.validate_params(
            "metadata.field_differs", {"field": "title", "attr": "title", "comparator": "fuzzy"}
        )
    with pytest.raises(ValidationError):
        reg.validate_params(
            "metadata.field_differs", {"field": "title", "attr": "abstract", "comparator": "title"}
        )
    with pytest.raises(ValidationError):
        reg.validate_params("metadata.venue_form_differs", {"fields": []})
    with pytest.raises(ValidationError):
        reg.validate_params("metadata.author_count", {"x": 1})


# --------------------------------------------------------------------------- comparators
@pytest.mark.parametrize(
    ("entry", "source", "record", "same"),
    [
        ("Attention Is All You Need", PLAIN, "Attention is all you need.", True),
        (
            r"{BERT}: Pre-training of Deep Bidirectional Transformers",
            LATEX,
            "BERT: Pre-training of deep bidirectional transformers",
            True,
        ),
        ("Ileal-lymphoid-nodular hyperplasia", PLAIN, "RETRACTED: Ileal-lymphoid-nodular hyperplasia", True),
        ("H2O at interfaces", PLAIN, "H<sub>2</sub>O at interfaces", True),
        ("Naïve Bayes", PLAIN, "Naive Bayes", True),
        ("Attention Is All You Need", PLAIN, "Attention Is Not All You Need", False),
    ],
)
def test_titles_equal(entry: str, source: TitleSource, record: str, same: bool) -> None:
    assert titles_equal(entry, source, record) is same


def test_titles_equal_is_unknown_for_empty_values() -> None:
    assert titles_equal("{}", LATEX, "A title") is None


@pytest.mark.parametrize(
    ("short", "full", "expected"),
    [
        ("j mach learn res", "journal of machine learning research", True),
        ("phys rev lett", "physical review letters", True),
        ("proc natl acad sci", "proceedings of the national academy of sciences", True),
        ("phys rev", "physical review letters", False),
        ("phys rev a", "physical review b", False),
        ("journal of machine learning research", "journal of machine learning research", False),
        ("nat commun", "nature", False),
    ],
)
def test_is_abbreviation_of(short: str, full: str, expected: bool) -> None:
    assert is_abbreviation_of(short, full) is expected


@pytest.mark.parametrize(
    ("entry", "record", "shorts", "expected"),
    [
        ("Journal of Testing Science", "Journal of Testing Science", (), (True, True)),
        ("journal of testing science", "Journal of Testing Science", (), (True, True)),
        ("J. Test. Sci.", "Journal of Testing Science", ("J. Test. Sci.",), (True, False)),
        ("J Mach Learn Res", "Journal of Machine Learning Research", (), (True, False)),
        ("CVPR", "2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)", (), (True, False)),
        ("Nature", "Nature Communications", ("Nat. Commun.",), (False, False)),
        ("Journal of Other Studies", "Journal of Testing Science", (), (False, False)),
    ],
)
def test_venues_same(entry: str, record: str, shorts: tuple[str, ...], expected: tuple[bool, bool]) -> None:
    assert venues_same(entry, PLAIN, record, shorts) == expected


@pytest.mark.parametrize(
    ("entry", "record", "extracted", "expected"),
    [
        # DBLP short names: the same venue, but no display form to propose (benchmark entries
        # were told their booktitle is a different venue from 'ICML' / 'COLT' / 'AISTATS')
        (
            "International Conference on Machine Learning, ICML 2023, 23-29 July 2023, Honolulu, Hawaii, USA",
            "ICML",
            False,
            None,
        ),
        ("COLT 2013 - The 26th Annual Conference on Learning Theory, June 12-14, 2013", "COLT", False, None),
        ("Neural Computation", "NIPS", False, None),
        # an entry acronym of the record's full name is the same venue in another form
        ("ICLR", "International Conference on Learning Representations", False, (True, False)),
        # a venue cut by the extraction of a rendered reference ('Fundam. Informaticae')
        ("Informaticae", "Fundamenta Informaticae", True, None),
        ("Nature", "Nature Communications", True, None),
        ("Nature", "Nature Communications", False, (False, False)),
        # word spacing only
        (
            "Euro surveillance : bulletin Europeen sur les maladies transmissibles = European communicable disease bulletin",
            "Eurosurveillance",
            False,
            None,
        ),
        ("Nature", "Science", False, (False, False)),
    ],
)
def test_venue_difference_is_stated_only_when_certain(
    entry: str, record: str, extracted: bool, expected: tuple[bool, bool] | None
) -> None:
    assert venues_same(entry, PLAIN, record, (), extracted=extracted) == expected


def test_venues_same_is_unknown_for_empty_values() -> None:
    assert venues_same("{}", LATEX, "Nature", ()) is None


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("6", "6", True),
        ("06", "6", True),
        ("3--4", "3-4", True),
        ("3\u20134", "3-4", True),
        ("12A", "12a", True),
        ("7", "6", False),
    ],
)
def test_numbers_equal(a: str, b: str, same: bool) -> None:
    assert numbers_equal(a, b) is same


@pytest.mark.parametrize(
    ("entry", "record", "same"),
    [
        ("Elsevier", "Elsevier BV", True),
        ("Elsevier B.V.", "Elsevier BV", True),
        ("Springer", "Springer Science and Business Media LLC", True),
        ("ACM", "Association for Computing Machinery", True),
        ("IEEE", "Institute of Electrical and Electronics Engineers (IEEE)", True),
        ("John Wiley & Sons, Inc.", "Wiley", True),
        ("Springer", "Elsevier BV", False),
        ("University Press", "Oxford University Press", False),
    ],
)
def test_publishers_equal(entry: str, record: str, same: bool) -> None:
    assert publishers_equal(entry, PLAIN, record) is same


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("van Gogh", "Gogh", True),
        ("van der Waals", "Waals", True),
        ("Müller", "Mueller", True),
        ("Müller", "Muller", True),
        ("O'Neil", "ONeil", True),
        ("Smith", "Smyth", False),
    ],
)
def test_families_compatible(a: str, b: str, same: bool) -> None:
    assert families_compatible(a, b) is same


# --------------------------------------------------------------------------- field_differs
def fd(entry_fields: dict[str, FieldFacts], best: ProviderFacts | None, **params: object) -> CheckOutcome:
    evidence = {"best": best} if best is not None else {}
    return call("metadata.field_differs", facts(fields=entry_fields), evidence, **params)


def test_field_differs_tri_state() -> None:
    params = {"field": "volume", "attr": "volume", "comparator": "number"}
    rec = best_facts(volume="6")
    assert fd(fields(volume="6"), rec, **params).value is False
    out = fd(fields(volume="7"), rec, **params)
    assert out.value is True and out.expected == "6"
    # no comparable record: unknown, never False
    assert fd(fields(volume="7"), None, **params).value is None
    assert fd(fields(volume="7"), best_facts(volume=None), **params).value is None
    possible = best_facts(volume="6", decision=MatchDecision.POSSIBLE)
    assert fd(fields(volume="7"), possible, **params).value is None
    unavailable = ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason="rate_limited")
    assert fd(fields(volume="7"), unavailable, **params).value is None


def test_field_differs_missing_values() -> None:
    rec = best_facts(volume="6")
    counted = {"field": "volume", "attr": "volume", "comparator": "number", "missing_counts": True}
    plain = {"field": "volume", "attr": "volume", "comparator": "number"}
    assert fd({}, rec, **counted).value is True
    assert fd({}, rec, **plain).value is None
    blank = {"volume": FieldFacts(value="", raw="{ }", delimiter="brace")}
    assert fd(blank, rec, **counted).value is True
    # an extracted value with confidence UNKNOWN counts as missing (protocol section 3)
    unsure = {"volume": FieldFacts(value="7", raw="7", confidence=Confidence.UNKNOWN)}
    out = fd(unsure, rec, **counted)
    assert out.value is True and out.expected == "6"
    # an undefined macro cannot be compared
    macro = {"volume": FieldFacts(value=None, raw="volmacro", delimiter="bare")}
    assert fd(macro, rec, **counted).value is None


def test_field_differs_reads_raw_latex_when_no_decoded_value() -> None:
    raw_only = {"title": FieldFacts(value=None, raw=r"{Na{\"\i}ve {B}ayes}", delimiter="brace")}
    params = {"field": "title", "attr": "title", "comparator": "title"}
    assert fd(raw_only, best_facts(title="Naïve Bayes"), **params).value is False


def test_title_with_a_subtitle_the_record_may_carry_separately_is_unknown() -> None:
    params = {"field": "title", "attr": "title", "comparator": "title"}
    entry_fields = fields(title="Deep Learning: A Survey")
    assert fd(entry_fields, best_facts(title="Deep Learning"), **params).value is None
    # the record's own title carries a subtitle: a real difference
    out = fd(entry_fields, best_facts(title="Deep Learning: An Overview"), **params)
    assert out.value is True
    # the entry lacks the record's subtitle: a difference (missing subtitle)
    out = fd(fields(title="Deep Learning"), best_facts(title="Deep Learning: A Survey"), **params)
    assert out.value is True


def test_pages_comparator() -> None:
    params = {"field": "pages", "attr": "pages", "comparator": "pages", "missing_counts": True}
    assert fd(fields(pages="1425--37"), best_facts(pages="1425-1437"), **params).value is False
    assert fd(fields(pages="1--10"), best_facts(pages="1-11"), **params).value is True
    assert fd(fields(pages="e0123456"), best_facts(pages="e0123456"), **params).value is False
    # an article number in eid matches the record's article number
    entry_fields = fields(eid="123")
    assert fd(entry_fields, best_facts(pages="123"), **params).value is False
    entry_fields = fields(pages="1--12", eid="123")
    assert fd(entry_fields, best_facts(pages="123"), **params).value is False
    assert fd(fields(pages="??"), best_facts(pages="1-2"), **params).value is None


def test_venue_and_publisher_comparators_through_the_check() -> None:
    venue = {"field": "journal", "attr": "container_title", "comparator": "venue"}
    rec = best_facts(container_title="Journal of Testing Science", short_container_titles=("J. Test. Sci.",))
    assert fd(fields(journal="J. Test. Sci."), rec, **venue).value is False
    out = fd(fields(journal="Annals of Other Things"), rec, **venue)
    assert out.value is True and out.expected == "Journal of Testing Science"
    pub = {"field": "publisher", "attr": "publisher", "comparator": "publisher"}
    assert fd(fields(publisher="Elsevier"), best_facts(publisher="Elsevier BV"), **pub).value is False


# --------------------------------------------------------------------------- authors
def authors_match(mine: tuple[str, ...], theirs: tuple[str, ...], truncated: bool = False) -> CheckOutcome:
    entry = facts(author_families=mine, author_count=len(mine), authors_truncated=truncated)
    return call("metadata.author_families_match", entry, {"best": best_facts(author_families=theirs)})


def test_author_families_match() -> None:
    assert authors_match(("Smith", "Doe"), ("Smith", "Doe")).value is True
    assert authors_match(("van Gogh", "Müller"), ("Gogh", "Mueller")).value is True
    # truncated list: the missing tail is explained
    assert authors_match(("Smith",), ("Smith", "Doe", "Roe"), truncated=True).value is True
    out = authors_match(("Smith",), ("Smith", "Doe"))
    assert out.value is False
    assert [f.discriminator for f in out.findings] == ["missing:doe"]
    out = authors_match(("Smith", "Doe", "Roe"), ("Smith", "Doe"))
    assert [(f.discriminator, f.message_args["author"]) for f in out.findings] == [("extra:roe", "Roe")]
    out = authors_match(("Doe", "Smith"), ("Smith", "Doe"))
    assert [f.discriminator for f in out.findings] == ["differs:doe:smith", "differs:smith:doe"]
    assert authors_match((), ("Smith",)).value is None
    assert authors_match(("Smith",), ()).value is None


def test_author_count() -> None:
    def count(n: int, rec: tuple[str, ...], truncated: bool = False) -> CheckOutcome:
        entry = facts(author_count=n, authors_truncated=truncated)
        return call("metadata.author_count", entry, {"best": best_facts(author_families=rec)})

    assert count(2, ("A", "B")).value is False
    out = count(3, ("A", "B"))
    assert out.value is True and out.message_args == {"entry_count": "3", "record_count": "2"}
    assert count(1, ("A", "B"), truncated=True).value is False
    assert count(3, ("A", "B"), truncated=True).value is True
    assert count(0, ("A",)).value is None
    assert count(2, ()).value is None


# --------------------------------------------------------------------------- types and venues
@pytest.mark.parametrize(
    ("type_", "kind", "value"),
    [
        ("article", WorkKind.JOURNAL_ARTICLE, True),
        ("Article", WorkKind.JOURNAL_ARTICLE, True),
        ("article", WorkKind.PROCEEDINGS_ARTICLE, False),
        ("inproceedings", WorkKind.PROCEEDINGS_ARTICLE, True),
        ("inproceedings", WorkKind.BOOK_CHAPTER, True),  # LNCS papers are book chapters in Crossref
        ("inproceedings", WorkKind.JOURNAL_ARTICLE, False),
        ("misc", WorkKind.JOURNAL_ARTICLE, False),
        ("misc", WorkKind.PREPRINT, True),
        ("phdthesis", WorkKind.THESIS, True),
        ("book", WorkKind.BOOK_CHAPTER, False),
        ("article", WorkKind.NOTICE, None),  # CP-STAT-007's business
        ("article", WorkKind.OTHER, None),
        ("customtype", WorkKind.JOURNAL_ARTICLE, None),
    ],
)
def test_type_compatible(type_: str, kind: WorkKind, value: bool | None) -> None:
    out = call("metadata.type_compatible", facts(type_), {"best": best_facts(work_kind=kind)})
    assert out.value is value
    assert out.message_args == {"work_kind": kind.value.replace("_", " ")}


def test_type_table_covers_the_standard_entry_types() -> None:
    for t in (
        "article",
        "book",
        "inproceedings",
        "incollection",
        "phdthesis",
        "techreport",
        "misc",
        "online",
    ):
        assert t in TYPE_COMPATIBILITY


def test_venue_form_differs() -> None:
    rec = best_facts(container_title="Journal of Testing Science", short_container_titles=("J. Test. Sci.",))

    def vf(**values: str) -> CheckOutcome:
        return call(
            "metadata.venue_form_differs",
            facts(fields=fields(**values)),
            {"best": rec},
            fields=["journal", "booktitle"],
        )

    out = vf(journal="J. Test. Sci.")
    assert out.value is True
    (sf,) = out.findings
    assert (sf.discriminator, sf.field, sf.expected) == ("journal", "journal", "Journal of Testing Science")
    assert vf(journal="Journal of Testing Science").value is False
    assert vf(journal="Annals of Other Things").value is False  # CP-META-010
    assert vf().value is None  # nothing to compare
    none = call(
        "metadata.venue_form_differs",
        facts(fields=fields(journal="X")),
        {"best": best_facts()},
        fields=["journal"],
    )
    assert none.value is None


# --------------------------------------------------------------------------- status
def sp(**kw: object) -> CheckOutcome:
    return call("status.superseded_preprint", facts("misc", **kw))


def test_superseded_preprint() -> None:
    assert sp().value is None  # not verified, no relation
    assert sp(work_kind=WorkKind.UNKNOWN).value is None
    assert sp(work_kind=WorkKind.JOURNAL_ARTICLE, published_version_doi="10.1/x").value is False
    assert sp(work_kind=WorkKind.PREPRINT).value is False
    out = sp(work_kind=WorkKind.PREPRINT, published_version_doi="10.1/X")
    assert out.value is True
    (f,) = out.findings
    assert (f.discriminator, f.expected, f.message_args) == ("doi:10.1/x", "10.1/X", {"published": "10.1/X"})
    # the bibliography relation needs this entry on the preprint side
    rel = {RelatedKind.PREPRINT_OF: ("pub",)}
    assert sp(work_kind=WorkKind.JOURNAL_ARTICLE, related_keys=rel).value is False
    out = sp(related_keys=rel, related_as_source=(RelatedKind.PREPRINT_OF,))
    assert out.value is True
    assert [f.discriminator for f in out.findings] == ["key:pub"]


def test_venue_form_is_not_proposed_from_a_registry_without_capitals() -> None:
    """OpenAlex reports some venues in lower case; that is no display form to propose."""
    entry = facts(fields=fields(journal="J. Test. Sci."))
    lower = best_facts(
        container_title="journal of testing science", short_container_titles=("J. Test. Sci.",)
    )
    upper = best_facts(
        container_title="Journal of Testing Science", short_container_titles=("J. Test. Sci.",)
    )
    assert call("metadata.venue_form_differs", entry, {"best": lower}, fields=["journal"]).value is None
    assert call("metadata.venue_form_differs", entry, {"best": upper}, fields=["journal"]).value is True
