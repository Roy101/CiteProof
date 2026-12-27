"""An OpenAlex work merged from a preprint and its published version is related only to a
registry's record of the *same* published work (``resolve.merged_work_version@1``), and a
preprint record never certifies a citation that does not cite the preprint
(``verdict.merged_versions_preprint@1``).

Each case has a record of another work with the merged work's authors: a sibling paper with a
``near`` title, a dataset or software deposit, a book, a journal extension, a student
abstract. None may be certified in place of the cited work, and none may turn a real reference
into a METADATA_MISMATCH against the other work.
"""

from __future__ import annotations

import pytest

from citeproof.core.matching.resolver import MERGED_WORK_FLAG, resolve
from citeproof.model import Outcome, ProviderRecord, Verdict, VerificationResult, WorkKind
from citeproof.model.enums import IdentifierType
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import Relation
from tests.unit.verdict.builders import CFG, Run, entry, provider_record, view
from tests.unit.verdict.test_merged_versions_confirmation import aliases

AUTHORS = "Maria Keller; Tomas Novak; Ines Ferreira"
ENTRY_AUTHORS = "Keller, Maria and Novak, Tomas and Ferreira, Ines"
FAST = "Fast Algorithms for Sparse Regression"
FASTER = "Faster Algorithms for Sparse Regression"
NIPS = "Advances in Neural Information Processing Systems"
CERTIFIED = (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
MERGED_RULE = "verdict.merged_versions@1"
PREPRINT_RULE = "verdict.merged_versions_preprint@1"


def merged(
    title: str = FAST,
    *,
    year: int = 2019,
    container: str = "Neural Information Processing Systems",
    pages: str | None = None,
    arxiv: str = "1906.01234",
) -> ProviderRecord:
    base = provider_record(
        "openalex",
        "W2970000001",
        title=title,
        authors=AUTHORS,
        year=year,
        kind=WorkKind.OTHER,
        container=container,
        pages=pages,
        flags=(MERGED_WORK_FLAG,),
    )
    rel = Relation(
        type="location", target=Identifier(type=IdentifierType.ARXIV, value=arxiv), evidence=base.evidence
    )
    return base.model_copy(update={"relations": (rel,)})


def dblp(
    key: str,
    title: str = FAST,
    *,
    year: int = 2019,
    container: str = "NeurIPS",
    kind: WorkKind = WorkKind.PROCEEDINGS_ARTICLE,
    pages: str | None = "1-10",
) -> ProviderRecord:
    return provider_record(
        "dblp",
        key,
        title=title,
        authors=AUTHORS,
        year=year,
        kind=kind,
        dblp=key,
        container=container,
        pages=pages,
    )


def run(
    fields: dict[str, str],
    entry_type: str,
    kind: WorkKind,
    searches: tuple[tuple[str, tuple[ProviderRecord, ...]], ...],
) -> VerificationResult:
    r = Run(entry({"author": ENTRY_AUTHORS, **fields}, entry_type=entry_type), kind)
    for provider, records in searches:
        if records:
            r.search(provider, Outcome.FOUND, *records)
        else:
            r.search(provider, Outcome.NOT_FOUND)
    res = resolve(
        view(r.record, r.kind),
        r.record.record_id,
        r.candidates,
        CFG,
        identifier_states=r.identifier_states(),
        venue_index=aliases(),
    )
    return r.decide(resolution=res, venue_index=aliases())


def best_id(v: VerificationResult) -> str | None:
    return None if v.best_match is None else v.best_match.candidate_id


def rules(v: VerificationResult) -> set[str]:
    return {t.rule for t in v.trace}


def neurips(title: str = FAST, year: str = "2019") -> dict[str, str]:
    return {"title": title, "booktitle": NIPS, "year": year}


# -- a sibling paper with a near title -----------------------------------------------------------


@pytest.mark.parametrize("year", [2019, 2020])
def test_a_sibling_paper_in_dblp_does_not_replace_the_cited_work(year: int) -> None:
    """``Fast ...`` (cited, held by the merged work) and ``Faster ...`` (DBLP only) are two
    papers. Before: METADATA_MISMATCH linked to ``Faster ...``, proposing its title and year."""
    v = run(
        neurips(),
        "inproceedings",
        WorkKind.PROCEEDINGS_ARTICLE,
        (
            ("crossref", ()),
            ("openalex", (merged(),)),
            ("dblp", (dblp("conf/nips/KellerNF20", FASTER, year=year),)),
        ),
    )
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in rules(v)
    assert best_id(v) != "dblp:conf/nips/KellerNF20"
    assert not v.field_differences


def test_a_sibling_journal_article_in_crossref_does_not_replace_the_cited_work() -> None:
    sibling = provider_record(
        "crossref",
        "10.5555/jmlr.2020.21.1",
        title=FASTER,
        authors=AUTHORS,
        year=2020,
        kind=WorkKind.JOURNAL_ARTICLE,
        doi="10.5555/jmlr.2020.21.1",
        container="Journal of Machine Learning Research",
        volume="21",
        pages="1-40",
    )
    v = run(
        {"title": FAST, "journal": "Journal of Machine Learning Research", "volume": "20", "year": "2019"},
        "article",
        WorkKind.JOURNAL_ARTICLE,
        (
            ("crossref", (sibling,)),
            ("openalex", (merged(container="Journal of Machine Learning Research"),)),
            ("dblp", ()),
        ),
    )
    assert v.verdict is not Verdict.METADATA_MISMATCH
    assert v.verdict not in CERTIFIED
    assert best_id(v) != "crossref:10.5555/jmlr.2020.21.1"
    assert all(d.field != "doi" for d in v.field_differences)


def test_the_published_record_with_the_exact_title_still_confirms() -> None:
    v = run(
        neurips(),
        "inproceedings",
        WorkKind.PROCEEDINGS_ARTICLE,
        (("crossref", ()), ("openalex", (merged(),)), ("dblp", (dblp("conf/nips/KellerNF19", FAST + "."),))),
    )
    assert v.verdict in CERTIFIED
    assert best_id(v) == "dblp:conf/nips/KellerNF19"


# -- another kind of work, another venue ---------------------------------------------------------


@pytest.mark.parametrize("kind", [WorkKind.SOFTWARE, WorkKind.DATASET])
def test_a_deposit_with_the_title_never_certifies_a_paper_citation(kind: WorkKind) -> None:
    """A Zenodo deposit of the paper's code or data, same title, authors and year."""
    deposit = provider_record(
        "datacite",
        "10.5281/zenodo.3366110",
        title=FAST,
        authors=AUTHORS,
        year=2019,
        kind=kind,
        doi="10.5281/zenodo.3366110",
        container="Zenodo",
    )
    v = run(
        {"title": FAST, "year": "2019"},
        "misc",
        WorkKind.OTHER,
        (("crossref", ()), ("openalex", (merged(),)), ("datacite", (deposit,)), ("dblp", ())),
    )
    assert v.verdict not in CERTIFIED
    assert all(d.field != "doi" for d in v.field_differences)


@pytest.mark.parametrize("year", [2019, 2020])
def test_a_book_with_the_title_never_certifies_a_conference_citation(year: int) -> None:
    book = dblp("books/sp/KellerNF20", year=year, container="Springer", kind=WorkKind.BOOK, pages=None)
    v = run(
        neurips(),
        "inproceedings",
        WorkKind.PROCEEDINGS_ARTICLE,
        (("crossref", ()), ("openalex", (merged(),)), ("dblp", (book,))),
    )
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in rules(v)


@pytest.mark.parametrize(
    "other",
    [
        dblp(
            "journals/tnn/KellerNF20",
            year=2020,
            container="IEEE Trans. Neural Networks Learn. Syst.",
            kind=WorkKind.JOURNAL_ARTICLE,
        ),
        dblp(
            "journals/tnn/KellerNF19",
            container="IEEE Trans. Neural Networks Learn. Syst.",
            kind=WorkKind.JOURNAL_ARTICLE,
        ),
        dblp("conf/icml/KellerNF19", container="ICML"),
    ],
    ids=["journal_next_year", "journal_same_year", "other_conference"],
)
def test_a_record_at_another_venue_is_not_the_merged_works_published_half(other: ProviderRecord) -> None:
    """The entry names no venue: a journal extension or the same title at another conference is
    another version, never certified in place of the merged work."""
    v = run(
        {"title": FAST, "year": "2019"},
        "inproceedings",
        WorkKind.PROCEEDINGS_ARTICLE,
        (("crossref", ()), ("openalex", (merged(),)), ("dblp", (other,))),
    )
    assert v.verdict not in CERTIFIED


def test_a_student_abstract_does_not_replace_the_full_paper() -> None:
    """DBLP holds only the student-abstract record (same title and authors); the merged work's
    venue is the entry's. Before: VERIFIED_WITH_CORRECTIONS, adding the abstract's two pages."""
    aaai = "Proceedings of the AAAI Conference on Artificial Intelligence"
    v = run(
        {"title": FAST, "booktitle": aaai, "year": "2021"},
        "inproceedings",
        WorkKind.PROCEEDINGS_ARTICLE,
        (
            ("crossref", ()),
            ("openalex", (merged(year=2021, container=aaai),)),
            (
                "dblp",
                (
                    dblp(
                        "conf/aaai/KellerNF21a",
                        year=2021,
                        container="AAAI (Student Abstract)",
                        pages="15800-15801",
                    ),
                ),
            ),
        ),
    )
    assert v.verdict not in CERTIFIED
    assert best_id(v) != "dblp:conf/aaai/KellerNF21a"
    assert all(d.field != "pages" for d in v.field_differences)


# -- the preprint's record -----------------------------------------------------------------------

DAN = "Optimal Analysis of Subset-Selection Based L_p Low-Rank Approximation"
DAN_ARXIV = "1910.13618"


def preprint() -> ProviderRecord:
    return provider_record(
        "datacite",
        "10.48550/arxiv." + DAN_ARXIV,
        title=DAN,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv." + DAN_ARXIV,
        arxiv=DAN_ARXIV,
        container="arXiv",
    )


def dan_searches(*dblp_records: ProviderRecord) -> tuple[tuple[str, tuple[ProviderRecord, ...]], ...]:
    oa = merged(DAN, pages="2537-2548", arxiv=DAN_ARXIV)
    return (("crossref", ()), ("openalex", (oa,)), ("datacite", (preprint(),)), ("dblp", dblp_records))


def test_the_preprint_record_never_certifies_a_citation_that_does_not_name_the_preprint() -> None:
    """A NeurIPS citation read without its venue (``misc``, work kind unknown) with a wrong last
    page. The arXiv record has no pages, so it outweighs the merged work whose pages differ;
    certifying it would hide the page error and link another version."""
    v = run({"title": DAN, "year": "2019", "pages": "2537--2551"}, "misc", WorkKind.UNKNOWN, dan_searches())
    assert v.verdict not in CERTIFIED
    assert PREPRINT_RULE in rules(v)


def test_a_citation_of_the_preprint_is_verified_by_the_preprint_record() -> None:
    v = run(
        {"title": DAN, "year": "2019", "journal": "arXiv"},
        "article",
        WorkKind.PREPRINT,
        dan_searches(),
    )
    assert v.verdict in CERTIFIED
    assert best_id(v) == "datacite:10.48550/arxiv." + DAN_ARXIV
    assert PREPRINT_RULE not in rules(v)


def test_a_citation_that_names_no_version_keeps_the_preprint_record() -> None:
    """Authors, title and year only: the entry names no version, and the arXiv record that
    matches it is still its match, as before the merged-work rules."""
    v = run({"title": DAN, "year": "2019"}, "misc", WorkKind.UNKNOWN, dan_searches())
    assert v.verdict in CERTIFIED
    assert best_id(v) == "datacite:10.48550/arxiv." + DAN_ARXIV
    assert PREPRINT_RULE not in rules(v)
