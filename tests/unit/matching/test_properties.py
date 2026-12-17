"""Property tests from the acceptance criteria:

* scoring is symmetric where the comparator is symmetric;
* results are invariant under candidate order;
* the same work from three providers forms one cluster and never produces a spurious ambiguity;
* no OutboundQuery ever contains a field outside DOI, title, surnames and year under the default
  policy (and the identifiers sent all come from the entry).
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.matching.comparators import WorkView, compare_all, entry_view
from citeproof.core.matching.queries import (
    PlanSettings,
    RaAnswer,
    plan_arxiv_followup,
    plan_identifier_phase,
    plan_ra_batches,
    plan_search,
    run_doi_readings,
)
from citeproof.core.matching.resolver import Resolution, resolve
from citeproof.core.normalize.identifiers import arxiv_doi
from citeproof.core.normalize.names import name_keys
from citeproof.core.normalize.pages import parse_pages
from citeproof.core.normalize.titles import TitleSource, normalize_title
from citeproof.core.normalize.venues import normalize_venue
from citeproof.model import (
    BibRecord,
    Candidate,
    Identifier,
    IdentifierType,
    MatchDecision,
    Outcome,
    PrivacyPolicy,
    QueryField,
    WorkKind,
)
from tests.unit.matching.builders import CFG, candidate, entry, persons, provider_record

pytestmark = pytest.mark.property

WORDS = ["deep", "graph", "neural", "learning", "networks", "attention", "citation", "model", "for", "of"]
FAMILIES = ["Doe", "Roe", "Poe", "Müller", "van Beethoven", "O'Neil", "Zhang", "Wang"]
VENUES = ["Journal of Tests", "Advances in Neural Information Processing Systems", "CoRR", "The Lancet"]
KINDS = [
    WorkKind.JOURNAL_ARTICLE,
    WorkKind.PROCEEDINGS_ARTICLE,
    WorkKind.PREPRINT,
    WorkKind.BOOK,
    WorkKind.OTHER,
]

titles = st.lists(st.sampled_from(WORDS), min_size=1, max_size=6).map(" ".join)
author_lists = st.lists(st.sampled_from(FAMILIES), min_size=1, max_size=4, unique=True).map(
    lambda fs: " and ".join(f"{f}, A." for f in fs)
)
years = st.integers(min_value=2010, max_value=2024)


@st.composite
def views(draw: st.DrawFn) -> WorkView:
    title = draw(st.none() | titles)
    authors = draw(st.none() | author_lists)
    ps = tuple(p for p in persons(authors) if not p.is_others) if authors else ()
    venue = draw(st.none() | st.sampled_from(VENUES))
    pages = draw(st.none() | st.sampled_from(["1-10", "5998--6008", "1425-37", "e0123456", "7"]))
    return WorkView(
        work_kind=draw(st.sampled_from(KINDS)),
        title_keys=(normalize_title(title, TitleSource.PLAIN).key,) if title else (),
        authors=ps,
        author_families=tuple(tuple(sorted({k.family for k in name_keys(p).all})) for p in ps),
        authors_truncated=draw(st.booleans()),
        years=tuple(sorted(set(draw(st.lists(years, max_size=2))))),
        venue=normalize_venue(venue, TitleSource.PLAIN) if venue else None,
        pages=parse_pages(pages) if pages else None,
        doi_readings=tuple(
            (d,) for d in draw(st.lists(st.sampled_from(["10.1000/a", "10.1000/b"]), max_size=1))
        ),
        arxiv=draw(st.none() | st.just("2101.00001")),
    )


@given(views(), views())
def test_scoring_is_symmetric(a: WorkView, b: WorkView) -> None:
    ab = compare_all(a, b, CFG)
    ba = compare_all(b, a, CFG)
    assert [(c.field, c.level, c.weight, c.score) for c in ab] == [
        (c.field, c.level, c.weight, c.score) for c in ba
    ]
    assert sum(c.weight for c in ab) == sum(c.weight for c in ba)


# -- candidate order -----------------------------------------------------------------------------


@st.composite
def resolution_case(draw: st.DrawFn) -> tuple[BibRecord, list[Candidate], list[int]]:
    title = draw(titles)
    authors = draw(author_lists)
    year = draw(years)
    rec = entry(
        {"title": title, "author": authors, "year": str(year), "journal": draw(st.sampled_from(VENUES))}
    )
    n = draw(st.integers(min_value=1, max_value=6))
    cands = []
    for i in range(n):
        prov = draw(st.sampled_from(["crossref", "openalex", "dblp", "datacite"]))
        doi = draw(st.sampled_from([None, "10.1000/a", "10.1000/b", f"10.2000/{i}"]))
        prec = provider_record(
            prov,
            f"r{i}",
            title=draw(st.sampled_from([title, title + " extended", draw(titles)])),
            authors="; ".join(
                f"A. {f}" for f in draw(st.lists(st.sampled_from(FAMILIES), min_size=1, max_size=3))
            ),
            year=draw(st.sampled_from([year, year + 1, year - 3])),
            kind=draw(st.sampled_from(KINDS)),
            doi=doi,
            container=draw(st.none() | st.sampled_from(VENUES)),
        )
        cands.append(candidate(rec, prec))
    return rec, cands, draw(st.permutations(range(n)))


def _summary(res: Resolution) -> tuple[object, ...]:
    return (
        res.matches,
        None if res.best is None else res.best.result,
        res.best_rule,
        res.alternatives,
        res.ambiguous,
        res.competitors,
        res.margin,
        res.identifier_states,
        res.version_related_pairs,
        res.trace,
    )


@given(resolution_case())
def test_results_invariant_under_candidate_order(case: tuple[BibRecord, list[Candidate], list[int]]) -> None:
    rec, cands, perm = case
    ev = entry_view(rec, WorkKind.JOURNAL_ARTICLE)
    a = resolve(ev, rec.record_id, cands, CFG)
    b = resolve(ev, rec.record_id, [cands[i] for i in perm], CFG)
    assert _summary(a) == _summary(b)
    keys = [(-m.total_weight, m.candidate_id) for m in a.matches]
    assert keys == sorted(keys)
    alt = [(-m.total_weight, m.candidate_id) for m in a.alternatives]
    assert alt == sorted(alt)


# -- three providers, one work ---------------------------------------------------------------------


@given(titles, author_lists, years, st.booleans(), st.sampled_from(VENUES))
def test_same_work_from_three_providers_is_one_cluster(
    title: str, authors: str, year: int, via_arxiv: bool, venue: str
) -> None:
    rec = entry({"title": title, "author": authors, "year": str(year), "journal": venue})
    display = "; ".join(
        f"{p.given or ''} {' '.join(x for x in (p.von, p.family) if x)}".strip() for p in persons(authors)
    )
    if via_arxiv:
        ids: list[dict[str, str]] = [
            {"arxiv": "2101.00001"},
            {"doi": "10.48550/arxiv.2101.00001"},
            {"doi": "10.48550/arxiv.2101.00001", "dblp": "journals/corr/abs-2101-00001"},
        ]
        kind = WorkKind.PREPRINT
    else:
        ids = [
            {"doi": "10.1000/work"},
            {"doi": "10.1000/work"},
            {"doi": "10.1000/work", "dblp": "journals/t/X21"},
        ]
        kind = WorkKind.JOURNAL_ARTICLE
    cands = [
        candidate(
            rec,
            provider_record(
                prov,
                rid,
                title=title,
                authors=display,
                year=year,
                kind=kind,
                container=venue,
                doi=idk.get("doi"),
                arxiv=idk.get("arxiv"),
                dblp=idk.get("dblp"),
            ),
        )
        for prov, rid, idk in zip(("crossref", "openalex", "dblp"), ("a", "W1", "k"), ids, strict=True)
    ]
    res = resolve(entry_view(rec, kind), rec.record_id, cands, CFG)
    assert len({m.work_cluster_id for m in res.matches}) == 1
    assert all(m.decision is MatchDecision.MATCH for m in res.matches)
    assert not res.ambiguous and res.competitors == ()


# -- the privacy boundary --------------------------------------------------------------------------

PRIVATE_VENUE = "Proceedings of the Secret Manuscript Venue"


@st.composite
def plan_entries(draw: st.DrawFn) -> tuple[BibRecord, WorkKind]:
    fields = {"title": draw(titles)}
    if draw(st.booleans()):
        fields["author"] = draw(author_lists)
    if draw(st.booleans()):
        fields["year"] = str(draw(years))
    if draw(st.booleans()):
        fields["doi"] = draw(
            st.sampled_from(["10.1000/a", "https://doi.org/10.1000/B.", "10.48550/arXiv.2101.00001"])
        )
    if draw(st.booleans()):
        fields["eprint"] = "2101.00002"
        fields["archiveprefix"] = "arXiv"
    fields["booktitle"] = PRIVATE_VENUE
    fields["abstract"] = "This abstract must never leave the machine"
    fields["note"] = "private note"
    return entry(fields), draw(st.sampled_from(list(WorkKind)))


@given(plan_entries(), st.sampled_from(["Crossref", "DataCite", "mEDRA"]))
def test_default_policy_sends_only_identifier_title_surnames_year(
    case: tuple[BibRecord, WorkKind], agency: str
) -> None:
    rec, kind = case
    ev = entry_view(rec, kind)
    settings = PlanSettings()
    planned = [p for batch in plan_ra_batches(run_doi_readings([ev]), settings, 10) for p in batch]
    answers = {d: RaAnswer(d, Outcome.FOUND, agency) for d in ev.dois}
    planned += list(plan_identifier_phase(ev, answers, settings).requests)
    follow = plan_arxiv_followup(ev, Outcome.NOT_FOUND, settings)
    planned += [follow] if follow is not None else []
    planned += list(plan_search(ev, settings))
    entry_ids = {(i.type, i.value) for i in _entry_identifiers(ev)}
    allowed = {QueryField.IDENTIFIER, QueryField.TITLE, QueryField.AUTHOR_SURNAMES, QueryField.YEAR}
    for p in planned:
        if not p.sendable:
            continue
        q = p.query
        assert q is not None
        assert set(q.fields_sent) <= allowed
        assert not settings.privacy.violations(q)
        if q.identifier is not None:
            assert (q.identifier.type, q.identifier.value) in entry_ids
        if q.title is not None:
            assert q.title.casefold() == (ev.title_search or "").casefold()
            assert "secret" not in q.title.casefold() and "abstract" not in q.title.casefold()
            assert len(q.author_surnames) <= 3
            assert all(" " not in s for s in q.author_surnames)


def _entry_identifiers(ev: WorkView) -> list[Identifier]:
    out = [Identifier(type=IdentifierType.DOI, value=d) for d in ev.dois]
    if ev.arxiv:
        out.append(Identifier(type=IdentifierType.ARXIV, value=ev.arxiv))
        derived = arxiv_doi(ev.arxiv)
        if derived:
            out.append(Identifier(type=IdentifierType.DOI, value=derived))
    if ev.dblp:
        out.append(Identifier(type=IdentifierType.DBLP, value=ev.dblp))
    return out


@given(plan_entries())
def test_doi_only_policy_never_sends_other_identifier_types(case: tuple[BibRecord, WorkKind]) -> None:
    rec, kind = case
    ev = entry_view(rec, kind)
    settings = PlanSettings(privacy=PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,)))
    plan = plan_identifier_phase(ev, {d: RaAnswer(d, Outcome.FOUND, "DataCite") for d in ev.dois}, settings)
    follow = plan_arxiv_followup(ev, Outcome.NOT_FOUND, settings)
    for p in [*plan.requests, *([follow] if follow else [])]:
        if p.sendable:
            assert p.query is not None and p.query.identifier is not None
            assert p.query.identifier.type is IdentifierType.DOI
            assert p.step != "identifier.arxiv.datacite"  # the derived DOI inherits 'arxiv'
