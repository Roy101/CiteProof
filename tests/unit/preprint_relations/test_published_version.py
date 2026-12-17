"""Preprint-of relations, from the registries' own answers to ``entry.published_version_doi``.

A matched preprint record names its published version through registry evidence:

* DataCite ``IsVersionOf`` (and ``IsPreprintOf``) on a preprint record: arXiv registers the
  journal DOI an author supplies this way. On any other record ``IsVersionOf`` only names
  another version (a Zenodo version names its concept DOI), never a publication.
* arXiv ``<arxiv:doi>`` and, without it, a DOI written in ``<arxiv:journal_ref>``.

The records here are mapped by the real providers from recorded or synthetic bodies.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.core.matching.resolver import VERSION_RELATION_TYPES
from citeproof.core.rules.context import entry_facts
from citeproof.model.enums import (
    IdentifierType,
    MatchDecision,
    Outcome,
    ProviderRole,
    RetrievalMode,
    Verdict,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.matching import Candidate, MatchResult
from citeproof.model.provider import OutboundQuery, ProviderRecord
from citeproof.model.verdict import ProviderCoverage, VerificationResult
from citeproof.providers.arxiv import DOI_RELATION, JOURNAL_REF_RELATION, ArxivProvider
from citeproof.providers.base import ProviderContext
from citeproof.providers.datacite import DataCiteProvider
from citeproof.providers.transport import FIXTURE_TIME, FixtureTransport, HttpResponse
from tests.support.factories import make_bib_record
from tests.support.http_fixtures import load_case

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http"
CTX = ProviderContext(tool_version="0.1.0")
ARXIV_ID = Identifier(type=IdentifierType.ARXIV, value="1706.03762")

_FEED = """<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns="http://www.w3.org/2005/Atom">
  <opensearch:totalResults>1</opensearch:totalResults>
  <entry><id>http://arxiv.org/abs/1706.03762v7</id><title>Attention Is All You Need</title>
  <published>2017-06-12T17:57:34Z</published><author><name>Ashish Vaswani</name></author>{extra}</entry>
</feed>"""


def _arxiv_record(extra: str) -> ProviderRecord:
    req = ArxivProvider(FixtureTransport({}), CTX).lookup_request(ARXIV_ID)
    assert req is not None
    resp = HttpResponse(
        request_fingerprint=req.fingerprint(),
        status=200,
        headers=(("content-type", "application/atom+xml; charset=utf-8"),),
        body=_FEED.format(extra=extra).encode(),
        retrieved_at=FIXTURE_TIME,
    )
    call = ArxivProvider(FixtureTransport({req.fingerprint(): resp}), CTX).lookup_by_id(ARXIV_ID)
    (record,) = call.result.records
    return record


def _datacite_record(case_name: str) -> ProviderRecord:
    case = load_case(FIXTURES / "datacite" / case_name)
    identifier = case.queries[0].identifier
    assert identifier is not None
    call = DataCiteProvider(case.transport(), CTX).lookup_by_id(identifier)
    assert call.result.outcome is Outcome.FOUND
    (record,) = call.result.records
    return record


def _published_version_doi(record: ProviderRecord) -> str | None:
    entry = make_bib_record(0, "preprint", fields={"title": record.title or "x"})
    ident = record.identifiers.doi or record.identifiers.arxiv
    id_type = IdentifierType.DOI if record.identifiers.doi else IdentifierType.ARXIV
    assert ident is not None
    candidate = Candidate(
        candidate_id=f"{record.provider}:{record.provider_record_id}",
        record_id=entry.record_id,
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        query=OutboundQuery(
            provider=record.provider,
            mode=RetrievalMode.IDENTIFIER_LOOKUP,
            identifier=Identifier(type=id_type, value=ident),
        ),
        provider_record=record,
        rank=0,
        work_cluster_id=f"cand:{record.provider}",
    )
    best = MatchResult(
        record_id=entry.record_id,
        candidate_id=candidate.candidate_id,
        work_cluster_id=f"cand:{record.provider}",
        comparisons=(),
        constraints=(),
        total_weight=15000,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(),
    )
    verification = VerificationResult(
        record_id=entry.record_id,
        verdict=Verdict.VERIFIED,
        policy_version="1",
        best_match=best,
        coverage=(
            ProviderCoverage(
                provider=record.provider,
                role=ProviderRole.ID_REGISTRY if record.provider == "arxiv" else ProviderRole.SEARCH_REGISTRY,
                relevant_to_work_kind=True,
                outcome=Outcome.FOUND,
                requests=1,
            ),
        ),
    )
    return entry_facts(entry, verification=verification, candidates=(candidate,)).published_version_doi


# --------------------------------------------------------------------------------- DataCite


def test_datacite_is_version_of_on_an_arxiv_record_names_the_published_version() -> None:
    record = _datacite_record("found_arxiv_id")  # 10.48550/arxiv.hep-th/9711200, recorded live
    assert record.work_kind is WorkKind.PREPRINT
    assert [(r.type, r.target.value) for r in record.relations] == [
        ("IsVersionOf", "10.1023/a:1026654312961")
    ]
    assert _published_version_doi(record) == "10.1023/a:1026654312961"


def test_datacite_is_version_of_on_a_zenodo_version_is_not_a_publication() -> None:
    record = _datacite_record("found_zenodo_version")
    assert record.work_kind is not WorkKind.PREPRINT
    assert [r.type for r in record.relations] == ["IsVersionOf"]
    assert _published_version_doi(record) is None


@pytest.mark.parametrize("rel_type", ["IsPreprintOf", "is-preprint-of"])
def test_explicit_preprint_of_counts_on_any_record(rel_type: str) -> None:
    record = _datacite_record("found_zenodo_version")
    rel = record.relations[0].model_copy(
        update={"type": rel_type, "target": Identifier(type=IdentifierType.DOI, value="10.5555/journal.2")}
    )
    assert _published_version_doi(record.model_copy(update={"relations": (rel,)})) == "10.5555/journal.2"


# --------------------------------------------------------------------------------- arXiv


def test_arxiv_doi_names_the_published_version() -> None:
    record = _arxiv_record("<arxiv:doi>10.5555/journal.1</arxiv:doi>")
    assert [r.type for r in record.relations] == [DOI_RELATION]
    assert _published_version_doi(record) == "10.5555/journal.1"


def test_arxiv_journal_ref_doi_names_the_published_version() -> None:
    record = _arxiv_record(
        "<arxiv:journal_ref>J. Foo 3 (2018) 1-9, doi:10.5555/Journal.3</arxiv:journal_ref>"
    )
    assert [r.type for r in record.relations] == [JOURNAL_REF_RELATION]
    assert _published_version_doi(record) == "10.5555/journal.3"


def test_arxiv_record_without_a_link_names_nothing() -> None:
    record = _arxiv_record("<arxiv:journal_ref>J. Foo 3 (2018) 1-9</arxiv:journal_ref>")
    assert record.relations == ()
    assert _published_version_doi(record) is None


def test_every_preprint_of_relation_is_also_a_version_relation_for_matching() -> None:
    # the resolver treats the same links as version relations (VERIFICATION_PROTOCOL.md 1.3)
    assert {"IsVersionOf", "IsPreprintOf", DOI_RELATION, JOURNAL_REF_RELATION} <= VERSION_RELATION_TYPES
