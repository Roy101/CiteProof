"""``verdict.merged_versions@1`` and its confirmation by a registry of record: an OpenAlex work
merged from an arXiv preprint and its NeurIPS paper (no DOI of its own) is certified only through
DBLP's record of the cited version, and that record must itself match the entry.

Each case is minimised from a benchmark reference that 0.2.2 left UNVERIFIED (or that the
search continuation alone made AMBIGUOUS). The OpenAlex record is mapped as the adapter maps a
merged work: kind ``other``, no own identifier, the arXiv id as a ``location`` relation.
"""

from __future__ import annotations

from functools import cache

import pytest

from citeproof.adapters.data import read_text
from citeproof.core.matching.resolver import MERGED_WORK_FLAG, Resolution, resolve
from citeproof.core.normalize.venues import VenueIndex, parse_aliases
from citeproof.core.verdict.policy import merged_versions_unconfirmed
from citeproof.model import Outcome, ProviderRecord, UnavailableReason, Verdict, VerificationResult, WorkKind
from citeproof.model.enums import IdentifierType
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import Relation
from tests.unit.verdict.builders import CFG, Run, entry, provider_record, view

TITLE = "Spike-Train Level Backpropagation for Training Deep Recurrent Spiking Neural Networks"
ARXIV = "1908.06378"
AUTHORS = "Wenrui Zhang; Peng Li"
NIPS19 = "Advances in Neural Information Processing Systems 32"
MERGED_RULE = "verdict.merged_versions@1"
CERTIFIED = (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)


@cache
def aliases() -> VenueIndex:
    return VenueIndex.build(parse_aliases(read_text("venues/aliases.toml"), "aliases.toml"))


def openalex() -> ProviderRecord:
    base = provider_record(
        "openalex",
        "W2967336825",
        title=TITLE,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.OTHER,
        container="Neural Information Processing Systems",
        flags=(MERGED_WORK_FLAG,),
    )
    rel = Relation(
        type="location", target=Identifier(type=IdentifierType.ARXIV, value=ARXIV), evidence=base.evidence
    )
    return base.model_copy(update={"relations": (rel,)})


def conf(*, authors: str = AUTHORS, key: str = "conf/nips/ZhangL19") -> ProviderRecord:
    """DBLP's proceedings record: no arXiv id (its ``ee`` is the proceedings page)."""
    return provider_record(
        "dblp",
        key,
        title=TITLE,
        authors=authors,
        year=2019,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp=key,
        container="NeurIPS",
        pages="7800-7811",
    )


def journal() -> ProviderRecord:
    return provider_record(
        "dblp",
        "journals/tnn/ZhangL21",
        title=TITLE,
        authors=AUTHORS,
        year=2021,
        kind=WorkKind.JOURNAL_ARTICLE,
        dblp="journals/tnn/ZhangL21",
        container="IEEE Trans. Neural Networks Learn. Syst.",
        volume="32",
        pages="1-12",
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
        doi="10.48550/arxiv." + ARXIV,
        container="CoRR",
    )


def cited(
    *,
    author: str = "Zhang, Wenrui and Li, Peng",
    year: str = "2019",
    venue: tuple[str, str] = ("booktitle", NIPS19),
    entry_type: str = "inproceedings",
) -> dict[str, str]:
    return {"author": author, "title": TITLE, venue[0]: venue[1], "year": year, "_type": entry_type}


def _run(fields: dict[str, str], kind: WorkKind, dblp: tuple[ProviderRecord, ...] | None) -> Run:
    entry_type = fields.pop("_type")
    run = Run(entry(fields, entry_type=entry_type), kind)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.FOUND, openalex())
    if dblp is None:
        run.search("dblp", Outcome.UNAVAILABLE, reason=UnavailableReason.RATE_LIMITED)
    elif dblp:
        run.search("dblp", Outcome.FOUND, *dblp)
    else:
        run.search("dblp", Outcome.NOT_FOUND)
    return run


def resolved(run: Run) -> Resolution:
    return resolve(
        view(run.record, run.kind),
        run.record.record_id,
        run.candidates,
        CFG,
        identifier_states=run.identifier_states(),
        venue_index=aliases(),
    )


def decide(
    fields: dict[str, str],
    dblp: tuple[ProviderRecord, ...] | None,
    kind: WorkKind = WorkKind.PROCEEDINGS_ARTICLE,
) -> VerificationResult:
    run = _run(fields, kind, dblp)
    return run.decide(resolution=resolved(run), venue_index=aliases())


def best_id(v: VerificationResult) -> str | None:
    return None if v.best_match is None else v.best_match.candidate_id


def rules(v: VerificationResult) -> set[str]:
    return {t.rule for t in v.trace}


# -- confirmed ----------------------------------------------------------------------------------


@pytest.mark.parametrize("dblp", [(conf(),), (conf(), corr())], ids=["conf", "conf+corr"])
def test_dblp_proceedings_record_confirms_the_cited_version(dblp: tuple[ProviderRecord, ...]) -> None:
    """Before: AMBIGUOUS at margin 0 (the merged work and DBLP's record were two unrelated
    MATCHes), or UNVERIFIED when the search stopped after OpenAlex."""
    v = decide(cited(), dblp)
    assert v.verdict in CERTIFIED
    assert best_id(v) == "dblp:conf/nips/ZhangL19"
    assert MERGED_RULE not in rules(v)
    assert all(d.field != "author" for d in v.field_differences)


def test_the_conference_version_is_chosen_when_dblp_also_has_the_journal_extension() -> None:
    v = decide(cited(), (conf(), journal(), corr()))
    assert v.verdict in CERTIFIED
    assert best_id(v) == "dblp:conf/nips/ZhangL19"


def test_a_citation_of_the_journal_extension_is_verified_by_the_journal_record() -> None:
    fields = cited(
        venue=("journal", "IEEE Transactions on Neural Networks and Learning Systems"),
        year="2021",
        entry_type="article",
    )
    fields["volume"] = "32"
    v = decide(fields, (conf(), journal(), corr()), WorkKind.JOURNAL_ARTICLE)
    assert v.verdict in CERTIFIED
    assert best_id(v) == "dblp:journals/tnn/ZhangL21"


# -- not confirmed ------------------------------------------------------------------------------


def test_only_the_corr_record_never_certifies_a_published_citation() -> None:
    v = decide(cited(), (corr(),))
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in rules(v)


def test_a_citation_of_the_preprint_is_not_certified_through_the_proceedings_record() -> None:
    v = decide(
        cited(venue=("journal", "arXiv preprint arXiv:1908.06378"), entry_type="article"),
        (conf(), corr()),
        WorkKind.PREPRINT,
    )
    assert v.verdict not in CERTIFIED
    assert best_id(v) != "dblp:conf/nips/ZhangL19"


def test_a_dblp_record_of_other_people_does_not_lift_the_rule() -> None:
    v = decide(cited(), (conf(authors="Alice Smith; Bob Jones", key="conf/nips/SmithJ19"),))
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in rules(v)


def test_a_dblp_record_three_years_away_does_not_confirm() -> None:
    v = decide(cited(year="2022"), (conf(), corr()))
    assert v.verdict not in CERTIFIED


def test_dblp_not_found_leaves_the_merged_work_unverified() -> None:
    v = decide(cited(), ())
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in rules(v)


def test_dblp_rate_limited_is_unverified_never_fabricated() -> None:
    v = decide(cited(), None)
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in rules(v)


@pytest.mark.parametrize(
    "author",
    [
        # the title of the work with the co-authors of another paper by the same first author
        "Zhang, Miao and Li, Huiqi and Pan, Shirui and Chang, Xiaojun and Ge, Zongyuan and Su, Steven W.",
        # a wrong first author family (identity error)
        "Zhao, Wenrui and Li, Peng",
        # other people entirely
        "Hartmann, Petra and Lindqvist, Oskar",
    ],
    ids=["co-authors_of_another_paper", "wrong_first_author", "other_people"],
)
def test_wrong_authors_under_the_merged_title_are_never_certified(author: str) -> None:
    v = decide(cited(author=author), (conf(), corr()))
    assert v.verdict not in (*CERTIFIED, Verdict.LIKELY_FABRICATED)


# -- the shared predicate -----------------------------------------------------------------------


def test_the_predicate_names_the_merged_work_until_a_registry_record_is_adopted() -> None:
    alone = _run(cited(), WorkKind.PROCEEDINGS_ARTICLE, ())
    res = resolved(alone)
    assert res.best is not None
    by_id = {c.candidate_id: c for c in alone.candidates}
    found = merged_versions_unconfirmed(view(alone.record, alone.kind), res.best, res, by_id)
    assert found is not None
    assert found[0] == MERGED_RULE and found[1].startswith("openalex:W2967336825")

    confirmed = _run(cited(), WorkKind.PROCEEDINGS_ARTICLE, (conf(),))
    res = resolved(confirmed)
    assert res.best is not None
    by_id = {c.candidate_id: c for c in confirmed.candidates}
    assert merged_versions_unconfirmed(view(confirmed.record, confirmed.kind), res.best, res, by_id) is None
