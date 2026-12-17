"""Phase I routes of every allowed non-DOI identifier (VERIFICATION_PROTOCOL.md section 9.1 steps
4 and 5, ADR-019): PMID -> pubmed, PMCID -> europepmc, OpenAlex id -> openalex, S2 paper id and
CorpusId -> semanticscholar, DBLP key -> dblp, plus Europe PMC for biomedical works. Each route
is active under the default privacy policy and blocked when the user removes its type."""

from __future__ import annotations

import pytest

from citeproof.core.matching.comparators import entry_view, record_view, view_identifiers
from citeproof.core.matching.queries import (
    IDENTIFIER_ROUTES,
    Phase,
    PlanSettings,
    biomedical,
    plan_identifier_phase,
)
from citeproof.core.matching.resolver import is_id_candidate, resolve
from citeproof.model import (
    Identifier,
    IdentifierSet,
    IdentifierType,
    PrivacyPolicy,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from tests.unit.matching.builders import CFG, candidate, entry, provider_record

SETTINGS = PlanSettings()
S2_ID = "204e3073870fae3d05bcbc2f6a8e263d9b72e776"

#: (entry field, value as written, identifier type, normalized value, provider, plan step)
ROUTES = [
    ("pmid", "29999991", IdentifierType.PMID, "29999991", "pubmed", "identifier.pmid"),
    ("pmcid", "PMC3159421", IdentifierType.PMCID, "PMC3159421", "europepmc", "identifier.pmcid"),
    (
        "openalex",
        "https://openalex.org/W2963403868",
        IdentifierType.OPENALEX,
        "W2963403868",
        "openalex",
        "identifier.openalex",
    ),
    ("s2", S2_ID, IdentifierType.S2, S2_ID, "semanticscholar", "identifier.s2"),
    (
        "s2_corpus",
        "CorpusId:13756489",
        IdentifierType.S2_CORPUS,
        "13756489",
        "semanticscholar",
        "identifier.s2_corpus",
    ),
    (
        "dblp",
        "conf/nips/VaswaniSPUJGKP17",
        IdentifierType.DBLP,
        "conf/nips/VaswaniSPUJGKP17",
        "dblp",
        "identifier.dblp",
    ),
]
IDS = [r[0] for r in ROUTES]


def _view(field: str, value: str) -> object:
    return entry_view(entry({"title": "Attention is all you need", field: value}), WorkKind.JOURNAL_ARTICLE)


def test_route_table_covers_every_non_doi_identifier_of_a_work_view() -> None:
    routed = {t for t, _, _ in IDENTIFIER_ROUTES}
    held = set(IdentifierType) - {
        IdentifierType.DOI,
        IdentifierType.ARXIV,
        IdentifierType.ISBN,
        IdentifierType.ISSN,
    }
    assert routed == held
    # ADR-019 confirmed: every identifier type is allowed by default
    assert set(PrivacyPolicy().allowed_identifier_types) == set(IdentifierType)


@pytest.mark.parametrize(("field", "raw", "id_type", "value", "provider", "step"), ROUTES, ids=IDS)
def test_each_identifier_is_routed_to_its_registry_by_default(
    field: str, raw: str, id_type: IdentifierType, value: str, provider: str, step: str
) -> None:
    ev = entry_view(entry({"title": "T", field: raw}), WorkKind.JOURNAL_ARTICLE)
    assert ev.identifier(id_type) == value
    plan = plan_identifier_phase(ev, {}, SETTINGS)
    routed = [p for p in plan.requests if p.step == step]
    assert len(routed) == 1
    req = routed[0]
    assert req.provider == provider and req.phase is Phase.IDENTIFIER and req.sendable
    assert req.query is not None and req.query.identifier == Identifier(type=id_type, value=value)
    assert req.query.mode is RetrievalMode.IDENTIFIER_LOOKUP
    assert plan.unsupported == ()


@pytest.mark.parametrize(("field", "raw", "id_type", "value", "provider", "step"), ROUTES, ids=IDS)
def test_a_user_restricted_policy_blocks_each_route(
    field: str, raw: str, id_type: IdentifierType, value: str, provider: str, step: str
) -> None:
    ev = entry_view(entry({"title": "T", field: raw}), WorkKind.JOURNAL_ARTICLE)
    allowed = tuple(t for t in IdentifierType if t is not id_type)
    restricted = PlanSettings(privacy=PrivacyPolicy(allowed_identifier_types=allowed))
    plan = plan_identifier_phase(ev, {}, restricted)
    blocked = [p for p in plan.requests if p.query is not None and p.query.identifier is not None]
    assert blocked and all(p.query.identifier.type is id_type for p in blocked)  # type: ignore[union-attr]
    for p in blocked:
        assert p.blocked is UnavailableReason.PRIVACY_BLOCKED and not p.sendable
        assert any(id_type.value in v for v in p.violations)


@pytest.mark.parametrize(("field", "raw", "id_type", "value", "provider", "step"), ROUTES, ids=IDS)
def test_a_disabled_route_provider_is_reported_not_sent(
    field: str, raw: str, id_type: IdentifierType, value: str, provider: str, step: str
) -> None:
    ev = entry_view(entry({"title": "T", field: raw}), WorkKind.JOURNAL_ARTICLE)
    settings = PlanSettings(enabled=tuple(p for p in SETTINGS.enabled if p != provider))
    req = next(p for p in plan_identifier_phase(ev, {}, settings).requests if p.step == step)
    assert req.blocked is UnavailableReason.DISABLED and req.violations == ()


def test_europepmc_is_consulted_once_for_a_biomedical_work() -> None:
    pmid_only = entry_view(entry({"title": "T", "pmid": "9500320"}), WorkKind.JOURNAL_ARTICLE)
    assert biomedical(pmid_only)
    steps = [(p.provider, p.step) for p in plan_identifier_phase(pmid_only, {}, SETTINGS).requests]
    assert steps == [("pubmed", "identifier.pmid"), ("europepmc", "identifier.pmid.europepmc")]

    both = entry_view(
        entry({"title": "T", "pmid": "9500320", "pmcid": "PMC3159421"}), WorkKind.JOURNAL_ARTICLE
    )
    steps = [(p.provider, p.step) for p in plan_identifier_phase(both, {}, SETTINGS).requests]
    assert steps == [("pubmed", "identifier.pmid"), ("europepmc", "identifier.pmcid")]

    pmcid_only = entry_view(entry({"title": "T", "pmcid": "pmc3159421"}), WorkKind.JOURNAL_ARTICLE)
    assert biomedical(pmcid_only)
    assert [p.provider for p in plan_identifier_phase(pmcid_only, {}, SETTINGS).requests] == ["europepmc"]

    other = entry_view(entry({"title": "T", "openalex": "W2963403868"}), WorkKind.JOURNAL_ARTICLE)
    assert not biomedical(other)
    assert "europepmc" not in [p.provider for p in plan_identifier_phase(other, {}, SETTINGS).requests]


def test_europepmc_by_pmid_needs_pmid_allowed() -> None:
    ev = entry_view(entry({"title": "T", "pmid": "9500320"}), WorkKind.JOURNAL_ARTICLE)
    no_pmid = PlanSettings(
        privacy=PrivacyPolicy(
            allowed_identifier_types=tuple(t for t in IdentifierType if t is not IdentifierType.PMID)
        )
    )
    reqs = plan_identifier_phase(ev, {}, no_pmid).requests
    assert [p.provider for p in reqs] == ["pubmed", "europepmc"]
    assert all(p.blocked is UnavailableReason.PRIVACY_BLOCKED for p in reqs)


def test_routes_follow_plan_order() -> None:
    ev = entry_view(
        entry(
            {
                "title": "T",
                "dblp": "conf/nips/VaswaniSPUJGKP17",
                "pmid": "9500320",
                "pmcid": "PMC3159421",
                "openalex": "W2963403868",
                "s2": S2_ID,
                "s2_corpus": "13756489",
            }
        ),
        WorkKind.JOURNAL_ARTICLE,
    )
    steps = [p.step for p in plan_identifier_phase(ev, {}, SETTINGS).requests]
    assert steps == [
        "identifier.dblp",
        "identifier.pmid",
        "identifier.pmcid",
        "identifier.openalex",
        "identifier.s2",
        "identifier.s2_corpus",
    ]


def test_work_view_keeps_lookup_identifiers_out_of_clusters() -> None:
    ev = entry_view(
        entry(
            {"title": "T", "pmcid": "PMC3159421", "openalex": "W2963403868", "s2": S2_ID, "s2_corpus": "7"}
        ),
        WorkKind.JOURNAL_ARTICLE,
    )
    assert ev.cluster_keys == ()
    assert ev.lookup_keys == (
        "openalex:W2963403868",
        "pmcid:PMC3159421",
        f"s2:{S2_ID}",
        "s2_corpus:7",
    )
    assert [i.type for i in view_identifiers(ev)] == [
        IdentifierType.OPENALEX,
        IdentifierType.PMCID,
        IdentifierType.S2,
        IdentifierType.S2_CORPUS,
    ]
    assert ev.identifier(IdentifierType.DOI) is None and ev.identifier(IdentifierType.ISBN) is None
    rec = provider_record("openalex", "W2963403868", title="T").model_copy(
        update={"identifiers": IdentifierSet(openalex="W2963403868", pmcid="PMC3159421", s2_corpus="7")}
    )
    rv = record_view(rec)
    assert rv.openalex == "W2963403868" and rv.pmcid == "PMC3159421" and rv.s2_corpus == "7"
    assert rv.cluster_keys == () and "openalex:W2963403868" in rv.lookup_keys


@pytest.mark.parametrize(
    ("field", "raw", "id_type", "value", "provider"),
    [(r[0], r[1], r[2], r[3], r[4]) for r in ROUTES],
    ids=IDS,
)
def test_a_lookup_of_the_entrys_own_identifier_is_an_id_candidate(
    field: str, raw: str, id_type: IdentifierType, value: str, provider: str
) -> None:
    rec = entry(
        {
            "title": "Attention is all you need",
            "author": "Vaswani, Ashish and Shazeer, Noam",
            "year": "2017",
            field: raw,
        }
    )
    ev = entry_view(rec, WorkKind.PROCEEDINGS_ARTICLE)
    prec = provider_record(
        provider,
        f"{provider}-1",
        title="Attention is all you need",
        authors="Ashish Vaswani; Noam Shazeer",
        year=2017,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
    )
    ident = Identifier(type=id_type, value=value)
    own = candidate(rec, prec, retrieval=RetrievalMode.IDENTIFIER_LOOKUP, lookup=ident)
    assert is_id_candidate(ev, own)
    related = candidate(rec, prec, retrieval=RetrievalMode.RELATION, lookup=ident)
    assert not is_id_candidate(ev, related)
    res = resolve(ev, rec.record_id, (own,), CFG)
    assert res.assessments[0].id_candidate
