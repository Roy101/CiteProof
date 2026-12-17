"""Resolver behaviour: clusters, version relations, identifier states, selection and abstention
(VERIFICATION_PROTOCOL.md sections 1.3, 11.2, 12, 13)."""

from __future__ import annotations

from typing import Any

from citeproof.core.matching.constraints import IDENTIFIER_CONFLICT, IdentifierState
from citeproof.core.matching.resolver import (
    VERSION_RELATION_TYPES,
    assign_work_clusters,
    cluster_ids,
    may_stop_search,
    preprint_predicate,
    resolve,
    resolve_record,
    search_phase_needed,
)
from citeproof.model import (
    BibRecord,
    DateParts,
    Identifier,
    IdentifierType,
    MatchDecision,
    ProviderRecord,
    Relation,
    RetrievalMode,
    TriState,
    WorkKind,
)
from tests.support.factories import make_evidence_ref
from tests.unit.matching.builders import CFG, candidate, doi_id, entry, provider_record, rview, view

TITLE = "Graph neural networks for citation verification"
AUTHORS_BIB = "Doe, Jane and Roe, Kim and Poe, Lee"
AUTHORS = "Jane Doe; Kim Roe; Lee Poe"


def base_entry(**extra: str) -> BibRecord:
    return entry({"title": TITLE, "author": AUTHORS_BIB, "year": "2021", **extra})


def rec(provider: str, rid: str, **kw: Any) -> ProviderRecord:
    kw.setdefault("title", TITLE)
    kw.setdefault("authors", AUTHORS)
    kw.setdefault("year", 2021)
    return provider_record(provider, rid, **kw)


def test_clusters_are_transitive_over_identifiers_and_order_independent() -> None:
    e = base_entry()
    a = candidate(e, rec("crossref", "10.1000/x", doi="10.1000/x"))
    b = candidate(e, rec("dblp", "journals/corr/X21", doi="10.1000/x", dblp="journals/corr/X21"))
    c = candidate(e, rec("dblp", "conf/x/X21", dblp="journals/corr/X21"))
    d = candidate(e, rec("openalex", "W1", doi=None))
    ids = cluster_ids([a, b, c, d])
    assert ids == cluster_ids([d, c, b, a])
    assert ids[a.candidate_id] == ids[b.candidate_id] == ids[c.candidate_id] == "dblp:journals/corr/X21"
    assert ids[d.candidate_id] == "cand:openalex:W1"
    clustered = assign_work_clusters([a, d])
    assert [x.work_cluster_id for x in clustered] == ["doi:10.1000/x", "cand:openalex:W1"]


def test_arxiv_doi_and_arxiv_id_are_one_cluster() -> None:
    e = base_entry()
    a = candidate(e, rec("arxiv", "2101.00001", arxiv="2101.00001", kind=WorkKind.PREPRINT))
    b = candidate(
        e,
        rec("datacite", "10.48550/arxiv.2101.00001", doi="10.48550/arxiv.2101.00001", kind=WorkKind.PREPRINT),
    )
    assert set(cluster_ids([a, b]).values()) == {"arxiv:2101.00001"}


def test_relation_evidence_makes_clusters_version_related() -> None:
    e = base_entry(journal="Journal of Tests")
    pre = rec(
        "crossref",
        "10.2000/pre",
        doi="10.2000/pre",
        kind=WorkKind.PREPRINT,
        title="A completely different preprint title",
        relations=(
            Relation(
                type="is-preprint-of",
                target=Identifier(type=IdentifierType.DOI, value="10.1000/pub"),
                evidence=make_evidence_ref(),
            ),
        ),
    )
    pub = rec("crossref", "10.1000/pub", doi="10.1000/pub", container="Journal of Tests")
    res = resolve(view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [candidate(e, pre), candidate(e, pub)], CFG)
    assert res.version_related("doi:10.1000/pub", "doi:10.2000/pre")
    assert "is-preprint-of" in VERSION_RELATION_TYPES
    # is-preprint-of from a non-preprint subject (a figshare supplement) does not count
    supp = pre.model_copy(update={"work_kind": WorkKind.DATASET})
    res2 = resolve(
        view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [candidate(e, supp), candidate(e, pub)], CFG
    )
    assert not res2.version_related("doi:10.1000/pub", "doi:10.2000/pre")


def test_preprint_predicate_requires_year_order() -> None:
    pre = rview(rec("arxiv", "2101.00001", arxiv="2101.00001", kind=WorkKind.PREPRINT, year=2021))
    pub_later = rview(rec("crossref", "10.1000/p", doi="10.1000/p", year=2022))
    pub_earlier = rview(rec("crossref", "10.1000/q", doi="10.1000/q", year=2019))
    assert preprint_predicate(pre, pub_later, CFG) and preprint_predicate(pub_later, pre, CFG)
    assert not preprint_predicate(pre, pub_earlier, CFG)
    assert not preprint_predicate(pub_later, pub_earlier, CFG)  # neither is a preprint


def test_identifier_conflict_breaks_search_candidate_after_validated_id_match() -> None:
    e = base_entry(doi="10.1000/own")
    own = candidate(
        e,
        rec("crossref", "10.1000/own", doi="10.1000/own"),
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        lookup=doi_id("10.1000/own"),
    )
    other = candidate(e, rec("openalex", "W9", doi="10.3000/other"))
    res = resolve(view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [other, own], CFG)
    m_other = next(m for m in res.matches if m.candidate_id == "openalex:W9")
    assert (
        next(c for c in m_other.constraints if c.constraint_id == IDENTIFIER_CONFLICT).result
        is TriState.FALSE
    )
    assert m_other.decision is MatchDecision.NON_MATCH
    assert res.validated_identifier_match and res.best is not None and res.best.id_candidate
    assert not search_phase_needed(res)


def test_unavailable_identifier_makes_conflicting_candidate_abstain() -> None:
    e = base_entry(doi="10.1000/own")
    other = candidate(e, rec("openalex", "W9", doi="10.3000/other"))
    ev = view(e, WorkKind.JOURNAL_ARTICLE)
    res = resolve(ev, e.record_id, [other], CFG)  # no state given: unavailable
    assert res.matches[0].decision is MatchDecision.ABSTAIN
    assert res.best_rule == "best_abstain" and search_phase_needed(res)
    res_absent = resolve(
        ev, e.record_id, [other], CFG, identifier_states={"doi:10.1000/own": IdentifierState.ABSENT}
    )
    assert res_absent.matches[0].decision is MatchDecision.MATCH
    assert dict(res_absent.identifier_states) == {"doi:10.1000/own": IdentifierState.ABSENT}


def test_id_candidate_pointing_elsewhere_is_non_match() -> None:
    e = base_entry(doi="10.1000/own")
    wrong = candidate(
        e,
        rec(
            "crossref",
            "10.1000/own",
            doi="10.1000/own",
            title="Soil chemistry of alpine meadows",
            authors="Max Moe",
            year=1990,
        ),
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        lookup=doi_id("10.1000/own"),
    )
    res = resolve(view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [wrong], CFG)
    m = res.matches[0]
    assert res.assessments[0].resolves_elsewhere
    assert m.decision is MatchDecision.NON_MATCH
    assert dict(res.identifier_states)["doi:10.1000/own"] is IdentifierState.ABSENT


def test_id_candidate_with_garbled_title_is_possible_not_non_match() -> None:
    e = base_entry(doi="10.1000/own")
    garbled = candidate(
        e,
        rec(
            "crossref", "10.1000/own", doi="10.1000/own", title="Graph networks verify citations in practice"
        ),
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        lookup=doi_id("10.1000/own"),
    )
    res = resolve(view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [garbled], CFG)
    assert res.matches[0].decision is MatchDecision.POSSIBLE
    assert res.best_rule == "best_possible"
    assert dict(res.identifier_states)["doi:10.1000/own"] is IdentifierState.UNVALIDATED


def test_best_possible_prefers_id_candidates() -> None:
    e = base_entry(doi="10.1000/own")
    id_possible = candidate(
        e,
        rec(
            "crossref", "10.1000/own", doi="10.1000/own", title="Graph networks verify citations in practice"
        ),
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        lookup=doi_id("10.1000/own"),
    )
    search_possible = candidate(e, rec("dblp", "conf/a/B21", dblp="conf/a/B21", kind=WorkKind.PREPRINT))
    res = resolve(view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [search_possible, id_possible], CFG)
    assert {m.decision for m in res.matches} == {MatchDecision.POSSIBLE}
    assert res.best is not None and res.best.id_candidate


def test_version_adjustment_prefers_the_entry_version_class() -> None:
    e = base_entry()
    pre = rec("arxiv", "2101.00001", arxiv="2101.00001", kind=WorkKind.PREPRINT, container="Journal of Tests")
    other = rec(
        "crossref",
        "10.1000/other",
        doi="10.1000/other",
        kind=WorkKind.OTHER,
        relations=(
            Relation(
                type="has-preprint",
                target=Identifier(type=IdentifierType.ARXIV, value="2101.00001"),
                evidence=make_evidence_ref(),
            ),
        ),
    )
    # a published entry: a record of unknown type (class any) loses to the published record
    unknown = pre.model_copy(update={"work_kind": WorkKind.OTHER})
    published = other.model_copy(update={"work_kind": WorkKind.JOURNAL_ARTICLE})
    res = resolve(
        view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [candidate(e, unknown), candidate(e, published)], CFG
    )
    assert all(m.decision is MatchDecision.MATCH for m in res.matches)
    assert res.best is not None and res.best.result.candidate_id == "crossref:10.1000/other"
    assert res.best_rule == "version_adjusted"  # B0 was the arXiv record (candidate_id order)
    assert not res.ambiguous


def test_entry_without_version_keeps_the_strongest_match() -> None:
    """An entry that names no version (``@misc``, or typeset text with authors, title and year
    only) has no version class to prefer: the strongest MATCH stands. Before, a record of
    unknown type in the same cluster was preferred over the stronger preprint match, and the
    published version's DOI and venue were then proposed for a reference to the preprint."""
    e = base_entry()
    pre = rec("arxiv", "2101.00001", arxiv="2101.00001", kind=WorkKind.PREPRINT, container="Journal of Tests")
    other = rec(
        "crossref",
        "10.1000/other",
        doi="10.1000/other",
        kind=WorkKind.OTHER,
        relations=(
            Relation(
                type="has-preprint",
                target=Identifier(type=IdentifierType.ARXIV, value="2101.00001"),
                evidence=make_evidence_ref(),
            ),
        ),
    )
    res = resolve(view(e, WorkKind.OTHER), e.record_id, [candidate(e, pre), candidate(e, other)], CFG)
    assert res.best is not None and res.best.result.candidate_id == "arxiv:2101.00001"
    assert res.best_rule == "best_match"


def test_candidates_of_other_records_are_ignored_and_duplicates_collapse() -> None:
    e = base_entry()
    e2 = base_entry().model_copy(update={"record_id": e.record_id[:16] + ":7", "ordinal": 7})
    c = candidate(e, rec("crossref", "10.1000/x", doi="10.1000/x"))
    foreign = candidate(e2, rec("crossref", "10.1000/y", doi="10.1000/y"))
    res = resolve(view(e, WorkKind.JOURNAL_ARTICLE), e.record_id, [c, foreign, c], CFG)
    assert [m.candidate_id for m in res.matches] == ["crossref:10.1000/x"]


def test_empty_and_trace() -> None:
    e = base_entry()
    res = resolve_record(e, WorkKind.JOURNAL_ARTICLE, [], CFG)
    assert res.best is None and res.best_rule == "none" and not may_stop_search(res)
    res = resolve_record(
        e, WorkKind.JOURNAL_ARTICLE, [candidate(e, rec("crossref", "10.1000/x", doi="10.1000/x"))], CFG
    )
    m = res.matches[0]
    steps = [t.step for t in m.trace]
    assert steps[0] == "retrieval" and steps[-1] == "decision"
    assert "score" in steps and "sbmv" in steps and steps.count("comparison") == 6
    assert m.trace[-1].rule == "resolve.decision@1" and m.trace[-1].result == "match"
    assert any(t.step == "best" and t.rule == "resolve.best@1" for t in res.trace)
    assert m.upper_threshold == CFG.upper and m.lower_threshold == CFG.lower


def test_record_without_a_year_takes_the_year_of_its_cluster_sibling() -> None:
    """``resolve.cluster_year@1`` (R-dev-001, ``dawson2007mnbe``): a reference to the 2007
    chapter "The electrodermal system" was confirmed by a Crossref chapter of the 2016 edition
    whose deposit has no date; the OpenAlex record of the same DOI gives 2016. The year set of
    the work now holds 2016, so the nine-year gap is seen and the edition is not confirmed."""
    e = entry(
        {
            "title": "The electrodermal system",
            "author": "Dawson, M. and Schell, A. and Filion, D.",
            "year": "2007",
        },
        entry_type="book",
    )
    authors = "M. Dawson; A. Schell; D. Filion"
    crossref = provider_record(
        "crossref",
        "10.1017/9781107415782.010",
        title="The electrodermal system",
        authors=authors,
        year=None,
        kind=WorkKind.BOOK_CHAPTER,
        doi="10.1017/9781107415782.010",
        container="Handbook of Psychophysiology",
    )
    openalex = provider_record(
        "openalex",
        "W4238861725",
        title="The electrodermal system",
        authors=authors,
        year=2016,
        kind=WorkKind.BOOK_CHAPTER,
        doi="10.1017/9781107415782.010",
    )
    res = resolve(view(e, WorkKind.OTHER), e.record_id, [candidate(e, crossref), candidate(e, openalex)], CFG)
    assert {m.decision for m in res.matches} == {MatchDecision.ABSTAIN}
    year = {m.candidate_id: next(c for c in m.comparisons if c.field == "year") for m in res.matches}
    assert year["crossref:10.1017/9781107415782.010"].right == "2016"
    # alone, the undated deposit is still compared without a year (nothing is invented)
    alone = resolve(view(e, WorkKind.OTHER), e.record_id, [candidate(e, crossref)], CFG)
    assert next(c for c in alone.matches[0].comparisons if c.field == "year").right is None
    # a sibling with a year that agrees keeps the match
    agreeing = openalex.model_copy(update={"issued": DateParts(year=2007)})
    ok = resolve(view(e, WorkKind.OTHER), e.record_id, [candidate(e, crossref), candidate(e, agreeing)], CFG)
    assert MatchDecision.ABSTAIN not in {m.decision for m in ok.matches}
