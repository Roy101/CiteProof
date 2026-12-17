"""Fixed-weight scoring, SBMV validation (section 10.3) and the hard constraints (section 11.1)."""

from __future__ import annotations

import pytest

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import WorkView, compare_all
from citeproof.core.matching.constraints import (
    AUTHORS_OVERLAP,
    CONSTRAINT_ORDER,
    CORROBORATION,
    IDENTIFIER_CONFLICT,
    KIND_COMPATIBLE,
    SBMV_VALIDATION,
    TITLE_FLOOR,
    VERSION_CLASS,
    YEAR_TOLERANCE,
    Effect,
    EvaluatedConstraint,
    IdentifierState,
    evaluate_constraints,
    kinds_compatible,
    resolves_to_other_work,
    version_class,
    version_classes_compatible,
)
from citeproof.core.matching.scoring import positive_fields, sbmv, total_weight, weight_of
from citeproof.core.normalize.names import name_keys
from citeproof.core.normalize.pages import parse_pages
from citeproof.core.normalize.titles import TitleSource, normalize_title
from citeproof.core.normalize.venues import normalize_venue
from citeproof.model import Confidence, TriState, WorkKind
from tests.unit.matching.builders import CFG, persons

W = WorkKind


def v(
    *,
    title: str | None = None,
    authors: str | None = None,
    years: tuple[int, ...] = (),
    venue: str | None = None,
    volume: str | None = None,
    issue: str | None = None,
    pages: str | None = None,
    kind: WorkKind = W.JOURNAL_ARTICLE,
    dois: tuple[str, ...] = (),
    arxiv: str | None = None,
    title_conf: Confidence = Confidence.EXACT,
    author_conf: Confidence = Confidence.EXACT,
    year_conf: Confidence = Confidence.EXACT,
    flags: tuple[str, ...] = (),
) -> WorkView:
    ps = tuple(p for p in persons(authors) if not p.is_others) if authors else ()
    return WorkView(
        work_kind=kind,
        title_keys=(normalize_title(title, TitleSource.PLAIN).key,) if title else (),
        title_search=title,
        title_confidence=title_conf,
        authors=ps,
        author_families=tuple(tuple(sorted({k.family for k in name_keys(p).all})) for p in ps),
        authors_truncated=bool(authors and "others" in authors),
        authors_confidence=author_conf,
        years=years,
        year_confidence=year_conf,
        venue=normalize_venue(venue, TitleSource.PLAIN) if venue else None,
        volume=volume,
        issue=issue,
        pages=parse_pages(pages) if pages else None,
        doi_readings=tuple((d,) for d in dois),
        arxiv=arxiv,
        flags=flags,
    )


def outcomes(
    entry: WorkView,
    cand: WorkView,
    *,
    id_candidate: bool = False,
    cfg: MatchingConfig = CFG,
    identifier_states: dict[str, IdentifierState] | None = None,
    version_related: bool = False,
) -> tuple[dict[str, EvaluatedConstraint], tuple[str, ...]]:
    comps = compare_all(entry, cand, cfg)
    by = {c.field: c for c in comps}
    sb = None if id_candidate else sbmv(entry, cand, by["title"].score, by["venue"].level, cfg)
    applicable, skipped = evaluate_constraints(
        entry,
        cand,
        comps,
        cfg,
        id_candidate=id_candidate,
        sbmv_result=sb,
        identifier_states=identifier_states,
        version_related=version_related,
    )
    return {c.constraint_id: c for c in applicable}, skipped


# -- scoring --------------------------------------------------------------------------------------


def test_weights_are_the_configured_integers() -> None:
    assert weight_of(CFG, "identifier", "same") == 19858
    assert weight_of(CFG, "title", "missing") == 0
    with pytest.raises(KeyError):
        weight_of(CFG, "title", "bogus")
    custom = MatchingConfig(weights={**CFG.weights, "venue": {"same": 7, "diff": -7}})
    assert weight_of(custom, "venue", "same") == 7


def test_threshold_examples_of_section_10_2() -> None:
    def total(entry: WorkView, cand: WorkView) -> int:
        return total_weight(compare_all(entry, cand, CFG))

    assert total(v(title="X Y", years=(2020,)), v(title="X Y", years=(2020,))) == 14901
    assert total(v(title="X Y", authors="Doe, J."), v(title="X Y", authors="Doe, J. and Roe, K.")) == 13136
    journal = v(venue="Journal of Testing", pages="10-20", years=(2020,))
    assert total(journal, journal) == 21767
    assert total(v(title="X Y"), v(title="X Y")) == 10814


def test_positive_fields() -> None:
    comps = compare_all(v(title="A B", years=(2020,)), v(title="A B", years=(2010,)), CFG)
    assert positive_fields(comps) == ("title",)


def test_sbmv_journal_requires_four_support() -> None:
    entry = v(title="A study", authors="Doe, J.", years=(2020,), venue="J Test", volume="7", pages="10-20")
    full = v(title="A study", authors="Doe, J.", years=(2020,), venue="J Test", volume="7", pages="10-20")
    r = sbmv(entry, full, 1.0, "same", CFG)
    assert r.similarity == 1.0
    assert r.supported == ("title", "first_author", "year", "container", "volume", "first_page")
    assert (r.required, r.available, r.required_effective, r.passed) == (4, 6, 4, True)
    # wrong volume and pages: the unexplained numbers count against the candidate
    other = v(title="A study", authors="Doe, J.", years=(2020,), venue="J Test", volume="8", pages="30-40")
    r2 = sbmv(entry, other, 1.0, "same", CFG)
    assert r2.similarity == pytest.approx(round(4 / 7, 6))
    assert r2.support == 4 and r2.passed


def test_sbmv_year_half_credit_and_availability_cap() -> None:
    entry = v(title="A study", authors="Doe, J.", years=(2020,))
    cand = v(title="A study", authors="Doe, J.", years=(2021,), kind=W.PROCEEDINGS_ARTICLE)
    r = sbmv(entry, cand, 1.0, "missing", CFG)
    assert [f.value for f in r.features] == [1.0, 1.0, 0.5]
    assert r.similarity == pytest.approx(round(2.5 / 3, 6))
    assert r.available == 3 and r.required_effective == 3 and r.passed
    # only title and first author on both sides: R_eff never below 2
    r2 = sbmv(v(title="A", authors="Doe, J."), v(title="A", authors="Doe, J."), 1.0, "missing", CFG)
    assert r2.required_effective == 2 and r2.passed


def test_sbmv_fails_below_accept() -> None:
    entry = v(
        title="A study", authors="Doe, J.", years=(2020,), venue="J", volume="1", issue="2", pages="3-4"
    )
    cand = v(title="A study", authors="Roe, K.", years=(2010,))
    r = sbmv(entry, cand, 1.0, "missing", CFG)
    assert r.similarity < CFG.sbmv_accept and not r.passed


# -- constraints ----------------------------------------------------------------------------------


def test_constraints_listed_in_order_and_skipped_when_inputs_absent() -> None:
    applicable, skipped = outcomes(v(title="A"), v(title="A"))
    assert list(applicable) == [c for c in CONSTRAINT_ORDER if c in applicable]
    assert YEAR_TOLERANCE in skipped and AUTHORS_OVERLAP in skipped and IDENTIFIER_CONFLICT in skipped
    assert CORROBORATION in applicable and VERSION_CLASS in applicable


def test_effects_depend_on_retrieval() -> None:
    e, c = v(title="A b c", years=(2000,)), v(title="Zz yy", years=(2010,))
    search, _ = outcomes(e, c)
    ident, skipped = outcomes(e, c, id_candidate=True)
    assert search[TITLE_FLOOR].effect is Effect.BREAK and ident[TITLE_FLOOR].effect is Effect.CAP
    assert search[YEAR_TOLERANCE].effect is Effect.BREAK and ident[YEAR_TOLERANCE].effect is Effect.CAP
    assert SBMV_VALIDATION in search and SBMV_VALIDATION in skipped and IDENTIFIER_CONFLICT in skipped


def test_title_floor_unknown_on_low_confidence_title() -> None:
    low = v(title="A b c", title_conf=Confidence.MEDIUM)
    out, _ = outcomes(low, v(title="Zz yy"))
    assert out[TITLE_FLOOR].result is TriState.UNKNOWN
    out, _ = outcomes(v(title="A b c"), v(title="Zz yy"))
    assert out[TITLE_FLOOR].result is TriState.FALSE


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (W.JOURNAL_ARTICLE, TriState.FALSE),
        (W.PREPRINT, TriState.FALSE),
        (W.BOOK, TriState.UNKNOWN),
        (W.THESIS, TriState.UNKNOWN),
    ],
)
def test_year_tolerance_by_kind(kind: WorkKind, expected: TriState) -> None:
    out, _ = outcomes(v(title="A", years=(2000,), kind=kind), v(title="A", years=(2005,), kind=kind))
    assert out[YEAR_TOLERANCE].result is expected
    out, _ = outcomes(v(title="A", years=(2000,), kind=kind), v(title="A", years=(2001,), kind=kind))
    assert out[YEAR_TOLERANCE].result is TriState.TRUE


@pytest.mark.parametrize(
    ("a", "b", "ok"),
    [
        (W.JOURNAL_ARTICLE, W.PROCEEDINGS_ARTICLE, True),
        (W.PROCEEDINGS_ARTICLE, W.BOOK_CHAPTER, True),
        (W.JOURNAL_ARTICLE, W.PREPRINT, True),  # handled by version.class@1
        (W.JOURNAL_ARTICLE, W.NOTICE, False),
        (W.NOTICE, W.NOTICE, True),
        (W.BOOK, W.BOOK_CHAPTER, False),
        (W.EDITED_BOOK, W.PROCEEDINGS_ARTICLE, False),
        (W.EDITED_BOOK, W.BOOK_CHAPTER, False),
        (W.DATASET, W.JOURNAL_ARTICLE, False),
        (W.SOFTWARE, W.DATASET, True),
        (W.THESIS, W.BOOK, False),
        (W.THESIS, W.THESIS, True),
        (W.OTHER, W.THESIS, True),
        (W.UNKNOWN, W.DATASET, True),
    ],
)
def test_kind_compatibility_table(a: WorkKind, b: WorkKind, ok: bool) -> None:
    assert kinds_compatible(a, b) is ok
    assert kinds_compatible(b, a) is ok


def test_fragment_is_never_compatible_and_unknown_kind_skips() -> None:
    out, _ = outcomes(v(title="A"), v(title="A", kind=W.OTHER, flags=("fragment_or_container",)))
    assert out[KIND_COMPATIBLE].result is TriState.FALSE
    _, skipped = outcomes(v(title="A", kind=W.UNKNOWN), v(title="A"))
    assert KIND_COMPATIBLE in skipped


def test_version_classes() -> None:
    assert version_class(W.PREPRINT) == "preprint"
    assert version_class(W.UNKNOWN) == "any" and version_class(W.OTHER) == "any"
    assert version_class(W.BOOK) == "published"
    assert version_classes_compatible("any", "preprint")
    assert not version_classes_compatible("published", "preprint")
    out, _ = outcomes(v(title="A"), v(title="A", kind=W.PREPRINT))
    assert out[VERSION_CLASS].result is TriState.FALSE and out[VERSION_CLASS].effect is Effect.CAP


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("A, a and B, b and C, c", "A, a and B, b and D, d", TriState.TRUE),  # 2/3 >= 0.6
        ("A, a and B, b and C, c", "A, a and D, d and E, e", TriState.FALSE),  # 1/3 < 0.6
        ("A, a and B, b", "C, c and D, d", TriState.FALSE),  # short lists: overlap 0
        ("A, a and B, b", "C, c and A, a", TriState.TRUE),
    ],
)
def test_authors_overlap(a: str, b: str, expected: TriState) -> None:
    out, _ = outcomes(v(title="T", authors=a), v(title="T", authors=b))
    assert out[AUTHORS_OVERLAP].result is expected


def test_authors_overlap_unknown_for_low_confidence_or_corporate() -> None:
    out, _ = outcomes(
        v(title="T", authors="A, a and B, b", author_conf=Confidence.LOW),
        v(title="T", authors="C, c and D, d"),
    )
    assert out[AUTHORS_OVERLAP].result is TriState.UNKNOWN
    out, _ = outcomes(v(title="T", authors="{ATLAS Collaboration}"), v(title="T", authors="C, c"))
    assert out[AUTHORS_OVERLAP].result is TriState.UNKNOWN


def test_corroboration() -> None:
    out, _ = outcomes(v(dois=("10.1/a",)), v(dois=("10.1/a",)), id_candidate=True)
    assert out[CORROBORATION].result is TriState.FALSE  # an identifier alone never verifies
    out, _ = outcomes(v(venue="J X", years=(2000,)), v(venue="J X", years=(2000,)))
    assert out[CORROBORATION].result is TriState.FALSE  # year + venue alone
    out, _ = outcomes(v(title="T", years=(2000,)), v(title="T", years=(2000,)))
    assert out[CORROBORATION].result is TriState.TRUE


@pytest.mark.parametrize(
    ("state", "related", "expected"),
    [
        (IdentifierState.VALIDATED, False, TriState.FALSE),
        (IdentifierState.VALIDATED, True, TriState.TRUE),
        (IdentifierState.UNVALIDATED, False, TriState.UNKNOWN),
        (IdentifierState.UNAVAILABLE, False, TriState.UNKNOWN),
        (IdentifierState.ABSENT, False, TriState.TRUE),
    ],
)
def test_identifier_conflict(state: IdentifierState, related: bool, expected: TriState) -> None:
    entry = v(title="T", dois=("10.1/a",))
    cand = v(title="T", dois=("10.1/b",))
    out, _ = outcomes(entry, cand, identifier_states={"doi:10.1/a": state}, version_related=related)
    assert out[IDENTIFIER_CONFLICT].result is expected
    assert out[IDENTIFIER_CONFLICT].effect is Effect.BREAK
    same, _ = outcomes(entry, v(title="T", dois=("10.1/a",)), identifier_states={"doi:10.1/a": state})
    assert same[IDENTIFIER_CONFLICT].result is TriState.TRUE


def test_identifier_conflict_not_applicable_across_types() -> None:
    _, skipped = outcomes(v(title="T", dois=("10.1/a",)), v(title="T", arxiv="2301.00001"))
    assert IDENTIFIER_CONFLICT in skipped


def test_resolves_to_other_work() -> None:
    e = v(title="Deep residual learning for image recognition", authors="He, K.", years=(2016,))
    other = v(title="Identity mappings in deep residual networks", authors="Smith, J.", years=(2016,))
    assert resolves_to_other_work(e, other, CFG)
    same_authors = v(title="Identity mappings in deep residual networks", authors="He, K.", years=(2016,))
    assert not resolves_to_other_work(e, same_authors, CFG)
    far = v(title="Identity mappings in deep residual networks", authors="He, K.", years=(2010,))
    assert resolves_to_other_work(e, far, CFG)
    similar_title = v(title="Deep residual learning for image recognition.", authors="Smith, J.")
    assert not resolves_to_other_work(e, similar_title, CFG)
    low = v(
        title="Deep residual learning for image recognition",
        authors="He, K.",
        years=(2016,),
        title_conf=Confidence.MEDIUM,
    )
    assert not resolves_to_other_work(low, other, CFG)  # never on a low-confidence title
    low_basis = v(
        title="Deep residual learning for image recognition",
        authors="He, K.",
        years=(2016,),
        author_conf=Confidence.LOW,
        year_conf=Confidence.LOW,
    )
    assert not resolves_to_other_work(low_basis, other, CFG)
