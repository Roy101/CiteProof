"""``resolve.merged_work_version@1``: an OpenAlex work merged from a preprint and its published
version (``openalex.preprint_doi_moved``) and a registry's published record of the same work
are version-related, so the registry record is not a competing work (section 1.3).

The OpenAlex record is mapped as the adapter maps W2626778328: work kind ``other``, no own
identifier, the arXiv id only as a ``location`` relation. DBLP's NeurIPS record names no arXiv
id (its ``ee`` is the proceedings page), as in ``conf/nips/VaswaniSPUJGKP17``.
"""

from __future__ import annotations

from functools import cache

import pytest

from citeproof.adapters.data import read_text
from citeproof.core.matching.resolver import (
    MERGED_WORK_FLAG,
    cluster_ids,
    merged_work_predicate,
    resolve,
)
from citeproof.core.normalize.venues import VenueIndex, parse_aliases
from citeproof.model import MatchDecision, ProviderRecord, WorkKind
from citeproof.model.enums import IdentifierType
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import Relation
from tests.unit.matching.builders import CFG, candidate, entry, provider_record, rview, view

TITLE = "Spike-Train Level Backpropagation for Training Deep Recurrent Spiking Neural Networks"
AUTHORS = "Wenrui Zhang; Peng Li"
ARXIV = "1908.06378"


@cache
def aliases() -> VenueIndex:
    return VenueIndex.build(parse_aliases(read_text("venues/aliases.toml"), "aliases.toml"))


def merged(
    *, title: str = TITLE, authors: str = AUTHORS, year: int = 2019, flagged: bool = True
) -> ProviderRecord:
    base = provider_record(
        "openalex",
        "W2967336825",
        title=title,
        authors=authors,
        year=year,
        kind=WorkKind.OTHER,
        container="Neural Information Processing Systems",
        flags=(MERGED_WORK_FLAG,) if flagged else (),
    )
    rel = Relation(
        type="location", target=Identifier(type=IdentifierType.ARXIV, value=ARXIV), evidence=base.evidence
    )
    return base.model_copy(update={"relations": (rel,)})


def conf(
    *,
    provider: str = "dblp",
    title: str = TITLE,
    authors: str = AUTHORS,
    year: int = 2019,
    kind: WorkKind = WorkKind.PROCEEDINGS_ARTICLE,
    container: str = "NeurIPS",
) -> ProviderRecord:
    return provider_record(
        provider,
        "conf/nips/ZhangL19",
        title=title,
        authors=authors,
        year=year,
        kind=kind,
        dblp="conf/nips/ZhangL19" if provider == "dblp" else None,
        container=container,
        pages="7800-7811",
    )


def corr() -> ProviderRecord:
    return provider_record(
        "dblp",
        "journals/corr/abs-1908-06378",
        title=TITLE,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.PREPRINT,
        dblp="journals/corr/abs-1908-06378",
        arxiv=ARXIV,
        container="CoRR",
    )


def holds(a: ProviderRecord, b: ProviderRecord) -> bool:
    rec = entry({"title": TITLE, "author": "Zhang, Wenrui and Li, Peng", "year": "2019"})
    ca, cb = candidate(rec, a), candidate(rec, b)
    return merged_work_predicate(ca, rview(a), cb, rview(b), CFG, aliases())


def test_the_published_record_of_the_merged_work_is_related() -> None:
    assert holds(merged(), conf())


def test_case_and_punctuation_differences_keep_the_title_exact() -> None:
    assert holds(merged(title=TITLE + "."), conf(title=TITLE.replace("Spike-Train", "Spike-train")))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Fast Algorithms for Sparse Regression", "Faster Algorithms for Sparse Regression"),
        (
            "Learning to Rank with Partially Observed Feedback",
            "Learning to Rank with Partially Observed Feedback II",
        ),
        ("Robust Estimation of Sparse Models, Part I", "Robust Estimation of Sparse Models, Part II"),
    ],
)
def test_a_near_title_of_a_sibling_paper_is_not_related(first: str, second: str) -> None:
    """A ``near`` title holds for two papers by the same authors a year apart."""
    assert not holds(merged(title=first), conf(title=second, year=2020))
    assert not holds(merged(title=second), conf(title=first, year=2020))


@pytest.mark.parametrize(
    "kind", [WorkKind.DATASET, WorkKind.SOFTWARE, WorkKind.BOOK, WorkKind.REPORT, WorkKind.BOOK_CHAPTER]
)
def test_only_an_article_can_be_the_published_half(kind: WorkKind) -> None:
    """A deposit, book or report with the merged work's title and authors is another work."""
    assert not holds(merged(), conf(kind=kind))


def test_a_journal_article_can_be_the_published_half() -> None:
    assert holds(
        merged(),
        conf(kind=WorkKind.JOURNAL_ARTICLE, container="Advances in Neural Information Processing Systems"),
    )


@pytest.mark.parametrize("container", ["IEEE Transactions on Neural Networks and Learning Systems", "ICML"])
def test_a_record_at_another_venue_is_not_related(container: str) -> None:
    """A journal extension, or the same title at another conference, is another version."""
    assert not holds(merged(), conf(container=container))
    assert not holds(merged(), conf(container=container, kind=WorkKind.JOURNAL_ARTICLE))


@pytest.mark.parametrize("provider", ["europepmc", "someplugin"])
def test_only_a_registry_of_record_qualifies(provider: str) -> None:
    assert not holds(merged(), conf(provider=provider))


@pytest.mark.parametrize(("year", "related"), [(2019, True), (2020, True), (2021, False)])
def test_years_at_most_one_apart(year: int, related: bool) -> None:
    assert holds(merged(), conf(year=year)) is related


def test_other_authors_are_not_related() -> None:
    assert not holds(merged(), conf(authors="Alice Smith; Bob Jones"))


def test_the_first_author_alone_is_not_enough() -> None:
    assert not holds(merged(), conf(authors="Wenrui Zhang; Huiqi Chen"))


def test_people_who_share_only_a_given_name_are_not_one_person() -> None:
    """ "Peng Li" and "Peng Chen" had the same family sequence under
    ``authors.family_sequence@1``, through their equal swapped-order keys (the given name
    ``Peng``)."""
    assert not holds(merged(), conf(authors="Wenrui Zhang; Peng Chen"))


def test_names_in_family_first_order_still_agree() -> None:
    assert holds(merged(authors="Zhang Wenrui; Li Peng"), conf())


def test_another_title_is_not_related() -> None:
    assert not holds(merged(), conf(title="Temporal Spike Sequence Learning via Backpropagation"))


def test_without_the_merged_flag_nothing_is_related() -> None:
    assert not holds(merged(flagged=False), conf())


def test_a_preprint_record_never_qualifies() -> None:
    """A DBLP CoRR record is the preprint half: only the preprint predicate may relate it."""
    assert not holds(merged(), corr())


def test_an_aggregator_record_never_qualifies() -> None:
    assert not holds(merged(), conf(provider="semanticscholar"))


def test_the_flag_on_a_registry_record_does_not_count() -> None:
    flagged = conf().model_copy(update={"flags": (MERGED_WORK_FLAG,)})
    assert not holds(flagged, conf(kind=WorkKind.JOURNAL_ARTICLE, container="NeurIPS"))


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_the_relation_removes_the_false_competitor_in_either_order(order: tuple[int, int]) -> None:
    """Before: the merged work and DBLP's record were two unrelated MATCHes at margin 0
    (AMBIGUOUS). The relation is symmetric and independent of candidate order."""
    rec = entry(
        {
            "title": TITLE,
            "author": "Zhang, Wenrui and Li, Peng",
            "booktitle": "Advances in Neural Information Processing Systems 32",
            "year": "2019",
        },
        entry_type="inproceedings",
    )
    records = (merged(), conf())
    cands = [candidate(rec, records[i]) for i in order]
    res = resolve(view(rec, WorkKind.PROCEEDINGS_ARTICLE), rec.record_id, cands, CFG, venue_index=aliases())
    clusters = cluster_ids(cands)
    oa, db = clusters["openalex:W2967336825"], clusters["dblp:conf/nips/ZhangL19"]
    assert oa != db
    assert res.version_related(oa, db)
    assert not res.ambiguous
    assert res.best is not None and res.best.result.candidate_id == "dblp:conf/nips/ZhangL19"
    assert res.best.result.decision is MatchDecision.MATCH
