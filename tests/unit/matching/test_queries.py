"""Query planning and the privacy boundary (VERIFICATION_PROTOCOL.md section 9, ARCHITECTURE.md
section 14)."""

from __future__ import annotations

import pytest

from citeproof.config.models import CiteProofConfig, ProviderConfig
from citeproof.core.matching.comparators import WorkView, entry_view
from citeproof.core.matching.queries import (
    SEARCH_ORDER,
    Phase,
    PlanSettings,
    RaAnswer,
    chunk_identifiers,
    plan_arxiv_followup,
    plan_doi_routes,
    plan_identifier_phase,
    plan_ra_batches,
    plan_relation_lookup,
    plan_search,
    run_doi_readings,
    search_order,
    search_surnames,
    search_title_usable,
)
from citeproof.model import (
    Confidence,
    Identifier,
    IdentifierType,
    Outcome,
    PrivacyPolicy,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.fields import Uncertainty
from tests.unit.matching.builders import entry

SETTINGS = PlanSettings()


def neurips() -> WorkView:
    return entry_view(
        entry(
            {
                "title": "Attention is All you Need",
                "author": "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob",
                "booktitle": "Advances in Neural Information Processing Systems",
                "year": "2017",
                "pages": "5998--6008",
            },
            entry_type="inproceedings",
        ),
        WorkKind.PROCEEDINGS_ARTICLE,
    )


def test_search_order_and_fields_sent() -> None:
    plan = plan_search(neurips(), SETTINGS)
    assert [p.provider for p in plan] == ["crossref", "openalex", "dblp"]
    assert all(p.sendable and p.phase is Phase.SEARCH for p in plan)
    cr, oa, dblp = (p.query for p in plan)
    assert cr is not None and oa is not None and dblp is not None
    # Crossref: title + surnames (3) + year (section 18.1: "Attention is All you Need Vaswani Shazeer Parmar 2017")
    assert cr.title == "Attention is All you Need"
    assert cr.author_surnames == ("vaswani", "shazeer", "parmar")
    assert cr.year == 2017
    assert cr.fields_sent == (QueryField.TITLE, QueryField.AUTHOR_SURNAMES, QueryField.YEAR)
    assert oa.fields_sent == (QueryField.TITLE,)
    assert dblp.author_surnames == ("vaswani",) and dblp.year is None
    assert all(q.mode is RetrievalMode.SEARCH and q.identifier is None for q in (cr, oa, dblp))


@pytest.mark.parametrize(
    ("kind", "order"),
    [
        (WorkKind.PREPRINT, ["datacite", "openalex", "crossref", "dblp"]),
        (WorkKind.DATASET, ["datacite", "openalex"]),
        (WorkKind.THESIS, ["openalex", "crossref", "datacite"]),
        (WorkKind.UNKNOWN, ["crossref", "openalex", "datacite", "dblp"]),
    ],
)
def test_search_order_per_work_kind(kind: WorkKind, order: list[str]) -> None:
    assert list(search_order(kind, SETTINGS)) == order
    assert set(SEARCH_ORDER) == set(WorkKind)


def test_extra_search_providers_are_appended() -> None:
    settings = PlanSettings(
        enabled=(*SETTINGS.enabled, "semanticscholar"), extra_search_providers=("semanticscholar",)
    )
    plan = plan_search(neurips(), settings)
    assert [p.provider for p in plan][-1] == "semanticscholar"
    last = plan[-1].query
    assert last is not None and last.fields_sent == (QueryField.TITLE,)


def test_openalex_boolean_words_are_lowercased() -> None:
    ev = entry_view(entry({"title": "Search AND Rescue OR NOT ANDROID"}), WorkKind.JOURNAL_ARTICLE)
    oa = next(p for p in plan_search(ev, SETTINGS) if p.provider == "openalex")
    assert oa.query is not None and oa.query.title == "Search and Rescue or not ANDROID"
    cr = next(p for p in plan_search(ev, SETTINGS) if p.provider == "crossref")
    assert cr.query is not None and cr.query.title == "Search AND Rescue OR NOT ANDROID"


def test_low_confidence_or_blocked_title_is_never_sent() -> None:
    rec = entry(
        {"title": "Merged body text perhaps", "year": "2020"},
        field_uncertainty={
            "title": Uncertainty(confidence=Confidence.MEDIUM, reasons=("dehyphenation_ambiguous",))
        },
    )
    plan = plan_search(entry_view(rec, WorkKind.JOURNAL_ARTICLE), SETTINGS)
    assert all(p.blocked is UnavailableReason.PRIVACY_BLOCKED and not p.sendable for p in plan)
    assert all("title confidence" in p.violations[0] for p in plan)
    rec2 = entry(
        {"title": "A title"},
        field_uncertainty={
            "title": Uncertainty(confidence=Confidence.HIGH, reasons=("field_boundary_ambiguous",))
        },
    )
    plan2 = plan_search(entry_view(rec2, WorkKind.JOURNAL_ARTICLE), SETTINGS)
    assert all(p.blocked is UnavailableReason.PRIVACY_BLOCKED for p in plan2)
    assert not search_title_usable(entry_view(rec2, WorkKind.JOURNAL_ARTICLE), PrivacyPolicy())


def test_no_title_and_searches_disabled() -> None:
    ev = entry_view(entry({"author": "Doe, J.", "year": "2020"}), WorkKind.JOURNAL_ARTICLE)
    plan = plan_search(ev, SETTINGS)
    assert all(p.query is None and p.blocked is UnavailableReason.PRIVACY_BLOCKED for p in plan)
    no_search = PlanSettings(privacy=PrivacyPolicy(allow_search=False))
    plan2 = plan_search(neurips(), no_search)
    assert all(p.blocked is UnavailableReason.PRIVACY_BLOCKED for p in plan2)


def test_disabled_provider() -> None:
    settings = PlanSettings(enabled=("crossref", "dblp", "doi_ra"))
    plan = plan_search(neurips(), settings)
    assert [(p.provider, p.blocked) for p in plan] == [
        ("crossref", None),
        ("openalex", UnavailableReason.DISABLED),
        ("dblp", None),
    ]


def test_settings_from_config() -> None:
    cfg = CiteProofConfig(
        providers={**CiteProofConfig().providers, "openalex": ProviderConfig(enabled=False)},
        privacy=PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,)),
    )
    s = PlanSettings.from_config(cfg)
    assert "openalex" not in s.enabled and "crossref" in s.enabled
    assert s.privacy.allowed_identifier_types == (IdentifierType.DOI,)
    assert list(s.enabled) == sorted(s.enabled)


def test_surnames_are_folded_single_tokens() -> None:
    ev = entry_view(
        entry(
            {
                "title": "T",
                "author": "van Beethoven, Ludwig and O'Neil, Cathy and {ATLAS Collaboration} and Müller, H. and Roe, K.",
            }
        ),
        WorkKind.JOURNAL_ARTICLE,
    )
    assert search_surnames(ev) == ("vanbeethoven", "oneil", "muller")


# -- identifiers ----------------------------------------------------------------------------------


def test_ra_batches_sorted_deduplicated_chunked() -> None:
    a = entry_view(entry({"title": "A", "doi": "10.2000/B"}), WorkKind.JOURNAL_ARTICLE)
    b = entry_view(entry({"title": "B", "doi": "10.1000/a"}), WorkKind.JOURNAL_ARTICLE)
    c = entry_view(entry({"title": "C", "doi": "10.2000/b"}), WorkKind.JOURNAL_ARTICLE)
    readings = run_doi_readings([a, b, c])
    assert readings == ("10.1000/a", "10.2000/b")
    batches = plan_ra_batches(["10.3000/c", *readings], SETTINGS, max_batch=2)
    assert [
        [p.query.identifier.value for p in batch if p.query and p.query.identifier] for batch in batches
    ] == [
        ["10.1000/a", "10.2000/b"],
        ["10.3000/c"],
    ]
    assert all(p.provider == "doi_ra" and p.step == "identifier.doi.ra" for batch in batches for p in batch)
    with pytest.raises(ValueError):
        chunk_identifiers([], 0)


def test_chunking_is_order_independent() -> None:
    ids = [Identifier(type=IdentifierType.DOI, value=f"10.1000/{i}") for i in (5, 1, 3, 1, 2)]
    assert chunk_identifiers(ids, 2) == chunk_identifiers(reversed(ids), 2)
    assert sum(len(c) for c in chunk_identifiers(ids, 2)) == 4


@pytest.mark.parametrize(
    ("agency", "providers"),
    [("Crossref", ["crossref", "openalex"]), ("DataCite", ["datacite", "openalex"]), ("mEDRA", ["openalex"])],
)
def test_doi_routing(agency: str, providers: list[str]) -> None:
    plan = plan_doi_routes(RaAnswer("10.1000/x", Outcome.FOUND, agency), SETTINGS)
    assert [p.provider for p in plan] == providers
    assert all(p.query is not None and p.query.mode is RetrievalMode.IDENTIFIER_LOOKUP for p in plan)
    assert plan_doi_routes(RaAnswer("10.1000/x", Outcome.NOT_FOUND), SETTINGS) == ()


def test_identifier_phase_plan() -> None:
    ev = entry_view(
        entry(
            {
                "title": "T",
                "doi": "10.1109/CVPR.2016.90",
                "eprint": "1603.05027",
                "archiveprefix": "arXiv",
                "url": "https://dblp.org/rec/conf/cvpr/HeZRS16",
            }
        ),
        WorkKind.PROCEEDINGS_ARTICLE,
    )
    plan = plan_identifier_phase(
        ev, {"10.1109/cvpr.2016.90": RaAnswer("10.1109/cvpr.2016.90", Outcome.FOUND, "Crossref")}, SETTINGS
    )
    steps = [(p.provider, p.step) for p in plan.requests]
    assert steps[:3] == [
        ("crossref", "identifier.doi.registry"),
        ("openalex", "identifier.doi.openalex"),
        ("datacite", "identifier.arxiv.datacite"),
    ]
    q = plan.requests[2].query
    assert q is not None and q.identifier is not None and q.identifier.value == "10.48550/arxiv.1603.05027"


def test_identifier_phase_unrouted_not_registered_and_unsupported() -> None:
    rec = entry({"title": "T", "doi": "10.9999/doesnotexist.xyz"})
    rec = rec.model_copy(update={"identifiers": rec.identifiers.model_copy(update={"pmid": "9500320"})})
    ev = entry_view(rec, WorkKind.JOURNAL_ARTICLE)
    plan = plan_identifier_phase(
        ev, {"10.9999/doesnotexist.xyz": RaAnswer("10.9999/doesnotexist.xyz", Outcome.NOT_FOUND)}, SETTINGS
    )
    assert plan.not_registered == ("10.9999/doesnotexist.xyz",)
    # the PMID is routed to PubMed, and Europe PMC is consulted for the biomedical work
    assert [(p.provider, p.step) for p in plan.requests] == [
        ("pubmed", "identifier.pmid"),
        ("europepmc", "identifier.pmid.europepmc"),
    ]
    assert plan.unsupported == ()
    unrouted = plan_identifier_phase(ev, {}, SETTINGS)
    assert unrouted.unrouted == ("10.9999/doesnotexist.xyz",)
    no_nlm = PlanSettings(enabled=tuple(p for p in SETTINGS.enabled if p not in ("pubmed", "europepmc")))
    disabled = plan_identifier_phase(ev, {}, no_nlm)
    assert [(p.provider, p.blocked) for p in disabled.requests] == [
        ("pubmed", UnavailableReason.DISABLED),
        ("europepmc", UnavailableReason.DISABLED),
    ]


def test_agency_without_registry_is_flagged() -> None:
    ev = entry_view(entry({"title": "T", "doi": "10.1234/abc"}), WorkKind.JOURNAL_ARTICLE)
    plan = plan_identifier_phase(
        ev, {"10.1234/abc": RaAnswer("10.1234/abc", Outcome.FOUND, "JaLC")}, SETTINGS
    )
    assert [p.provider for p in plan.requests] == ["openalex"]
    assert plan.registered_without_registry == ("10.1234/abc",)


def test_arxiv_doi_in_entry_needs_no_separate_arxiv_lookup() -> None:
    ev = entry_view(
        entry(
            {
                "title": "T",
                "doi": "10.48550/arXiv.1706.03762",
                "eprint": "1706.03762",
                "archiveprefix": "arXiv",
            }
        ),
        WorkKind.PREPRINT,
    )
    plan = plan_identifier_phase(
        ev,
        {"10.48550/arxiv.1706.03762": RaAnswer("10.48550/arxiv.1706.03762", Outcome.FOUND, "DataCite")},
        SETTINGS,
    )
    assert [p.step for p in plan.requests] == ["identifier.doi.registry", "identifier.doi.openalex"]
    assert [p.provider for p in plan.requests] == ["datacite", "openalex"]


def test_arxiv_privacy_and_followup() -> None:
    ev = entry_view(
        entry({"title": "T", "eprint": "1603.05027", "archiveprefix": "arXiv"}), WorkKind.PREPRINT
    )
    doi_only = PlanSettings(privacy=PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,)))
    plan = plan_identifier_phase(ev, {}, doi_only)
    assert plan.requests[0].blocked is UnavailableReason.PRIVACY_BLOCKED  # derived DOI inherits 'arxiv'
    follow = plan_arxiv_followup(ev, Outcome.NOT_FOUND, SETTINGS)
    assert follow is not None and follow.provider == "arxiv" and follow.sendable
    assert follow.query is not None and follow.query.identifier == Identifier(
        type=IdentifierType.ARXIV, value="1603.05027"
    )
    assert plan_arxiv_followup(ev, Outcome.FOUND, SETTINGS) is None
    assert plan_arxiv_followup(ev, Outcome.UNAVAILABLE, SETTINGS) is None
    blocked = plan_arxiv_followup(ev, Outcome.NOT_FOUND, doi_only)
    assert blocked is not None and blocked.blocked is UnavailableReason.PRIVACY_BLOCKED


def test_relation_lookup() -> None:
    no_doi = neurips()
    p = plan_relation_lookup(no_doi, "10.1109/tpami.2016.2577031", ["openalex"], SETTINGS)
    assert p is not None and p.provider == "doi_ra" and p.phase is Phase.RELATION
    assert p.query is not None and p.query.mode is RetrievalMode.RELATION
    assert plan_relation_lookup(no_doi, "10.1000/x", ["crossref", "openalex"], SETTINGS) is None
    assert plan_relation_lookup(no_doi, None, ["openalex"], SETTINGS) is None
    with_doi = entry_view(entry({"title": "T", "doi": "10.1000/a"}), WorkKind.JOURNAL_ARTICLE)
    assert plan_relation_lookup(with_doi, "10.1000/x", ["dblp"], SETTINGS) is None
    routed = plan_doi_routes(
        RaAnswer("10.1000/x", Outcome.FOUND, "Crossref"), SETTINGS, mode=RetrievalMode.RELATION
    )
    assert [r.step for r in routed] == ["relation.doi.registry", "relation.doi.openalex"]
    assert all(r.query is not None and r.query.mode is RetrievalMode.RELATION for r in routed)
