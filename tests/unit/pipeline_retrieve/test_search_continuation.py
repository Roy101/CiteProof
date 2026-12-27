"""The search phase of the retrieve stage (VERIFICATION_PROTOCOL.md sections 9.2 and 9.4): which
providers are asked, in plan order, when a match may stop the search.

A match whose work only OpenAlex holds, merged from a preprint and its published version
(``verdict.merged_versions@1`` would refuse to certify it), does not stop the search: the
registries of record after it in the plan are asked, Semantic Scholar and plugin providers are
not, until a provider adds candidates after which the stop conditions fail (the search then goes
on as an ordinary search). Every other early stop is unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache

from citeproof.adapters.data import read_text
from citeproof.config.models import CiteProofConfig
from citeproof.core.matching.queries import PlannedRequest, PlanSettings
from citeproof.core.matching.resolver import MERGED_WORK_FLAG
from citeproof.core.normalize.venues import VenueIndex, parse_aliases
from citeproof.model import LookupResult, Outcome, ProviderRecord, UnavailableReason, WorkKind
from citeproof.model.record import BibRecord
from citeproof.pipeline.stages.retrieve import _Entry
from tests.unit.verdict.builders import CFG, Run, entry, provider_record

TITLE = "Spike-Train Level Backpropagation for Training Deep Recurrent Spiking Neural Networks"
AUTHORS = "Wenrui Zhang; Peng Li"


@cache
def aliases() -> VenueIndex:
    return VenueIndex.build(parse_aliases(read_text("venues/aliases.toml"), "aliases.toml"))


def cited() -> BibRecord:
    return entry(
        {
            "author": "Zhang, Wenrui and Li, Peng",
            "title": TITLE,
            "booktitle": "Advances in Neural Information Processing Systems 32",
            "year": "2019",
        },
        entry_type="inproceedings",
    )


def openalex(*, merged: bool = True) -> ProviderRecord:
    return provider_record(
        "openalex",
        "W2967336825",
        title=TITLE,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.OTHER if merged else WorkKind.PROCEEDINGS_ARTICLE,
        container="Neural Information Processing Systems",
        flags=(MERGED_WORK_FLAG,) if merged else (),
    )


def dblp_conf() -> ProviderRecord:
    return provider_record(
        "dblp",
        "conf/nips/ZhangL19",
        title=TITLE,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        dblp="conf/nips/ZhangL19",
        container="NeurIPS",
        pages="7800-7811",
    )


def crossref_paper() -> ProviderRecord:
    return provider_record(
        "crossref",
        "10.5555/3454287.3454988",
        title=TITLE,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        doi="10.5555/3454287.3454988",
        container="Advances in Neural Information Processing Systems 32",
        pages="7800-7811",
    )


#: Semantic Scholar and a plugin search provider, after the work kind's order.
EXTRA_PROVIDERS = ("semanticscholar", "someplugin")


@dataclass
class _Providers:
    settings: PlanSettings


@dataclass
class _StubRun:
    """The parts of the retrieve pass the search phase uses; answers by provider."""

    answers: Mapping[str, LookupResult]
    providers: _Providers = field(
        default_factory=lambda: _Providers(
            PlanSettings.from_config(CiteProofConfig(), extra_search_providers=EXTRA_PROVIDERS)
        )
    )
    matching: object = CFG
    venue_index: VenueIndex = field(default_factory=aliases)
    asked: list[str] = field(default_factory=list)

    def call(self, pr: PlannedRequest) -> LookupResult | None:
        self.asked.append(pr.provider)
        return self.answers[pr.provider]


def _answers(record: BibRecord, **found: tuple[ProviderRecord, ...] | None) -> dict[str, LookupResult]:
    """One search answer per provider: FOUND with the records given, NOT_FOUND for an empty
    tuple, UNAVAILABLE (rate limited) for ``None``; providers not named find nothing."""
    run = Run(record, WorkKind.PROCEEDINGS_ARTICLE)
    out: dict[str, LookupResult] = {}
    for provider in ("crossref", "openalex", "dblp", *EXTRA_PROVIDERS):
        records = found.get(provider, ())
        if records is None:
            run.search(provider, Outcome.UNAVAILABLE, reason=UnavailableReason.RATE_LIMITED)
        elif records:
            run.search(provider, Outcome.FOUND, *records)
        else:
            run.search(provider, Outcome.NOT_FOUND)
        out[provider] = run.lookups[-1]
    return out


def _search(**found: tuple[ProviderRecord, ...] | None) -> tuple[list[str], str | None]:
    record = cited()
    stub = _StubRun(_answers(record, **found))
    state = _Entry(stub, record, {})  # type: ignore[arg-type]
    resolution = state.search_phase(state.resolution())
    best = resolution.best
    return stub.asked, None if best is None else best.result.candidate_id


def test_a_merged_openalex_match_keeps_the_search_open_for_dblp() -> None:
    asked, best = _search(openalex=(openalex(),), dblp=(dblp_conf(),))
    assert asked == ["crossref", "openalex", "dblp"]
    assert best == "dblp:conf/nips/ZhangL19"


def test_semantic_scholar_is_not_asked_to_confirm_a_merged_work() -> None:
    asked, best = _search(openalex=(openalex(),))
    assert asked == ["crossref", "openalex", "dblp"]
    assert best == "openalex:W2967336825"


def test_dblp_rate_limited_ends_the_search_with_the_merged_match() -> None:
    asked, best = _search(openalex=(openalex(),), dblp=None)
    assert asked == ["crossref", "openalex", "dblp"]
    assert best == "openalex:W2967336825"


def test_an_openalex_match_that_is_not_merged_still_stops_the_search() -> None:
    asked, best = _search(openalex=(openalex(merged=False),), dblp=(dblp_conf(),))
    assert asked == ["crossref", "openalex"]
    assert best == "openalex:W2967336825"


def test_a_crossref_match_still_stops_the_search() -> None:
    asked, best = _search(crossref=(crossref_paper(),), openalex=(openalex(),))
    assert asked == ["crossref"]
    assert best == "crossref:10.5555/3454287.3454988"


def test_without_a_match_every_provider_is_asked() -> None:
    asked, best = _search()
    assert asked == ["crossref", "openalex", "dblp", *EXTRA_PROVIDERS]
    assert best is None


def test_a_competing_dblp_match_turns_the_search_into_an_ordinary_one() -> None:
    """DBLP holds the title and authors as a book chapter: not the merged work's published
    half, so a competing MATCH at margin 0 that keeps the search from stopping. The search then
    goes on as an ordinary search, and every remaining provider is asked."""
    chapter = provider_record(
        "dblp",
        "series/x/ZhangL19",
        title=TITLE,
        authors=AUTHORS,
        year=2019,
        kind=WorkKind.BOOK_CHAPTER,
        dblp="series/x/ZhangL19",
        container="NeurIPS",
        pages="7800-7811",
    )
    asked, _ = _search(openalex=(openalex(),), dblp=(chapter,))
    assert asked == ["crossref", "openalex", "dblp", *EXTRA_PROVIDERS]
