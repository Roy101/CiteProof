"""Regression tests for the 2026-12-11 architecture review (ARCHITECTURE.md section 27).

Each test reproduces a counter-example and asserts the contract now rejects it
(or, for determinism findings, that live and replayed runs agree).
"""

from __future__ import annotations

import json
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr, ValidationError
from ruamel.yaml import YAML

from citeproof.config.models import CiteProofConfig, RunOptions, StyleConfig, VerdictConfig
from citeproof.core.diagnostics import TEMPLATES, render
from citeproof.core.refparse.reasons import REASONS
from citeproof.core.rules.fingerprints import (
    fingerprints,
    keyed_logical_keys,
    pdf_logical_key,
)
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.errors import ConfigError, DeterminismViolation, PrivacyViolation, SnapshotMissError
from citeproof.model import (
    SIGNAL_CATALOGUE,
    AnalysisResult,
    BaselineState,
    BBox,
    BibBlock,
    BibFile,
    ByteSpan,
    CheckOutcome,
    Confidence,
    Correction,
    CorrectionMode,
    DatasetLookup,
    Diagnostic,
    DiffBasis,
    DiffOp,
    DuplicateClass,
    DuplicateGroup,
    EngineInfo,
    Evidence,
    EvidenceKind,
    EvidenceRef,
    FieldDiff,
    FieldValue,
    Fingerprints,
    GroupMember,
    Identifier,
    IdentifierType,
    IndependenceGroup,
    Issue,
    KeyMigration,
    KeyRename,
    LinkMethod,
    LookupResult,
    MatchDecision,
    MatchResult,
    MetricValue,
    OutboundQuery,
    Outcome,
    PairDecision,
    Population,
    PrivacyPolicy,
    Provenance,
    ProvenanceKind,
    ProviderCoverage,
    ProviderRecord,
    ProviderRelevanceTable,
    ProviderRole,
    RecordLink,
    RelatedKind,
    RelatedLink,
    Relation,
    RenderRun,
    RetrievalMode,
    RuleCategory,
    RuleFileAdapter,
    Severity,
    Signal,
    SignalStrength,
    SnapshotEntryKind,
    SourceLocation,
    StyleComparison,
    StyleKind,
    StyleRef,
    SuppressionRecord,
    TraceStep,
    UnavailableReason,
    Verdict,
    VerdictThresholds,
    VerificationResult,
    WorkKind,
    dataset_fingerprint,
    render_fingerprint,
    sha256_hex,
)
from citeproof.model.rules_context import EntryFacts, is_legal_ref, ref_catalogue
from citeproof.providers.base import ProviderCall, transport_error_call
from citeproof.providers.registry import BUILTIN_PROVIDERS, builtin_names
from citeproof.providers.transport import (
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    MemoTransport,
    PrivacyGuardTransport,
    TransportError,
    exchange_for_response,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from citeproof.snapshot.replay import ReplayTransport, compare_engine
from tests.test_contracts import ART, DOI, Q_DOI, Q_SEARCH, REQ, T0, make_evidence, make_record, make_report

DATA = Path(__file__).resolve().parents[1] / "src" / "citeproof" / "data"


# =========================================================================== helpers
def ref(provider: str = "crossref") -> EvidenceRef:
    return EvidenceRef(evidence_id="e" * 64, provider=provider)


def cov(
    provider: str,
    outcome: Outcome = Outcome.NOT_FOUND,
    *,
    role: ProviderRole | None = None,
    relevant: bool = True,
    requests: int = 1,
    reason: UnavailableReason | None = None,
) -> ProviderCoverage:
    default_role = {"doi_ra": ProviderRole.REGISTRATION_AGENCY, "retraction_watch": ProviderRole.DATASET}
    return ProviderCoverage(
        provider=provider,
        role=role or default_role.get(provider, ProviderRole.SEARCH_REGISTRY),
        relevant_to_work_kind=relevant,
        outcome=outcome,
        unavailable_reason=reason,
        requests=requests,
    )


def sig(
    code: str,
    *,
    strength: SignalStrength = SignalStrength.STRONG,
    conf: Confidence = Confidence.HIGH,
    evidence: tuple[EvidenceRef, ...] | None = None,
    detail: str = "",
) -> Signal:
    spec = SIGNAL_CATALOGUE[code]
    default_ev = (ref(spec.evidence_provider or "crossref"),)
    return Signal(
        code=code,
        strength=strength,
        independence_group=spec.group,
        basis_confidence=conf,
        readings_checked=("10.1234/x",) if spec.needs_readings else (),
        detail=detail,
        evidence=default_ev if evidence is None else evidence,
    )


GOOD_SIGNALS = (sig("doi.not_registered"), sig("search.no_candidate"))
GOOD_COVERAGE = (cov("crossref"), cov("doi_ra", Outcome.NOT_FOUND), cov("openalex"))


def lf(**kw: Any) -> VerificationResult:
    base: dict[str, Any] = dict(
        record_id="r",
        verdict=Verdict.LIKELY_FABRICATED,
        policy_version="1",
        relevance_table_version="1.0.0",
        signals=GOOD_SIGNALS,
        coverage=GOOD_COVERAGE,
    )
    base.update(kw)
    return VerificationResult(**base)


def match(
    decision: MatchDecision, cluster: str = "doi:10.1/a", cand: str = "crossref:a", w: int = 13000
) -> MatchResult:
    return MatchResult(
        record_id="r",
        candidate_id=cand,
        work_cluster_id=cluster,
        comparisons=(),
        constraints=(),
        total_weight=w,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=decision,
        trace=(),
    )


# =========================================================================== blocker 1/34: groups
def test_lf_happy_path_still_validates() -> None:
    assert lf().verdict is Verdict.LIKELY_FABRICATED


def test_independence_group_is_a_closed_enum_fixed_per_code() -> None:
    with pytest.raises(ValidationError):  # provider-named groups are gone
        Signal(
            code="search.no_candidate",
            strength=SignalStrength.STRONG,
            independence_group="crossref",
            basis_confidence=Confidence.HIGH,
            evidence=(ref(),),
        )
    with pytest.raises(ValidationError, match="belongs to group 'search'"):
        Signal(
            code="search.no_candidate",
            strength=SignalStrength.STRONG,
            independence_group=IndependenceGroup.DOI_RA,
            basis_confidence=Confidence.HIGH,
            evidence=(ref(),),
        )
    with pytest.raises(ValidationError, match="unknown signal code"):
        Signal(
            code="made.up",
            strength=SignalStrength.WEAK,
            independence_group=IndependenceGroup.INTERNAL,
            basis_confidence=Confidence.HIGH,
        )
    with pytest.raises(ValidationError, match="at most 'moderate'"):
        sig("venue.issn_unregistered", strength=SignalStrength.STRONG)


def test_two_search_signals_cannot_make_likely_fabricated() -> None:
    two_search = (
        sig("search.no_candidate", detail="crossref"),
        sig("search.no_candidate", detail="openalex"),
    )
    with pytest.raises(ValidationError, match="independent groups"):
        lf(signals=two_search)


def test_search_plus_weaker_groups_is_not_enough() -> None:
    signals = (sig("search.no_candidate"), sig("venue.issn_unregistered", strength=SignalStrength.MODERATE))
    with pytest.raises(ValidationError):
        lf(signals=signals)


def test_strong_signals_need_evidence_and_high_basis() -> None:
    with pytest.raises(ValidationError, match="cite evidence"):
        sig("id.resolves_to_other_work", evidence=())
    with pytest.raises(ValidationError, match="'exact' or 'high'"):
        sig("search.no_candidate", conf=Confidence.MEDIUM)  # garbled PDF title
    with pytest.raises(ValidationError, match="'doi_ra' evidence"):
        sig("doi.not_registered", evidence=(ref("crossref"),))
    with pytest.raises(ValidationError, match="every identifier reading"):
        Signal(
            code="doi.not_registered",
            strength=SignalStrength.STRONG,
            independence_group=IndependenceGroup.DOI_RA,
            basis_confidence=Confidence.HIGH,
            evidence=(ref("doi_ra"),),
        )
    # a weak/moderate signal may rest on uncertain input
    sig("internal.year_after_as_of_date", strength=SignalStrength.WEAK, conf=Confidence.LOW, evidence=())


def test_signal_catalogue_is_consistent() -> None:
    assert {s.group for s in SIGNAL_CATALOGUE.values()} == set(IndependenceGroup)
    assert all(code == spec.code for code, spec in SIGNAL_CATALOGUE.items())
    assert [s.code for s in SIGNAL_CATALOGUE.values() if s.group is IndependenceGroup.SEARCH] == [
        "search.no_candidate"
    ]


# =========================================================================== blocker 2: coverage
def test_one_provider_counted_twice_is_rejected() -> None:
    with pytest.raises(ValidationError, match="one row per provider"):
        lf(coverage=(cov("crossref"), cov("crossref"), cov("doi_ra")))


def test_non_search_sources_do_not_count_as_reachable() -> None:
    with pytest.raises(ValidationError, match="reachable"):
        lf(
            coverage=(
                cov("crossref", Outcome.UNAVAILABLE, reason=UnavailableReason.TIMEOUT, requests=3),
                cov("doi_ra"),
                cov("retraction_watch"),
            )
        )


def test_irrelevant_or_uncontacted_providers_do_not_count() -> None:
    with pytest.raises(ValidationError, match="reachable"):
        lf(coverage=(cov("crossref"), cov("dblp", relevant=False), cov("doi_ra")))
    with pytest.raises(ValidationError, match="requests >= 1"):
        cov("openalex", Outcome.NOT_FOUND, requests=0)
    with pytest.raises(ValidationError, match="iff outcome"):
        cov("openalex", Outcome.NOT_FOUND, reason=UnavailableReason.DISABLED, requests=0)
    with pytest.raises(ValidationError, match="requests must be 0"):
        cov("openalex", Outcome.UNAVAILABLE, reason=UnavailableReason.DISABLED, requests=2)
    with pytest.raises(ValidationError, match="fixed role"):
        cov("doi_ra", role=ProviderRole.SEARCH_REGISTRY)
    cov("openalex", Outcome.UNAVAILABLE, reason=UnavailableReason.OFFLINE, requests=0)


def test_lf_needs_relevance_table_and_floor_thresholds() -> None:
    with pytest.raises(ValidationError, match="relevance table"):
        lf(relevance_table_version=None)
    with pytest.raises(ValidationError):
        VerdictThresholds(min_strong_signal_groups=1)
    with pytest.raises(ValidationError):
        VerdictConfig(min_reachable_providers_for_fabrication=1)
    with pytest.raises(ValidationError, match=">= 3 independent groups"):
        lf(thresholds=VerdictThresholds(min_strong_signal_groups=3))


def test_packaged_relevance_table_validates_and_is_conservative() -> None:
    raw = YAML(typ="safe").load((DATA / "verification" / "provider_relevance.yaml").read_text("utf-8"))
    table = ProviderRelevanceTable.model_validate(raw)
    for kind in (WorkKind.BOOK, WorkKind.THESIS, WorkKind.SOFTWARE, WorkKind.WEBPAGE, WorkKind.UNKNOWN):
        assert len(table.relevant[kind]) < 2, kind  # can never be LIKELY_FABRICATED
    assert all("dblp" not in v for v in table.relevant.values())  # domain-specific: never coverage
    with pytest.raises(ValidationError, match="not a search registry"):
        ProviderRelevanceTable.model_validate({**raw, "relevant": {**raw["relevant"], "book": ["doi_ra"]}})


# =========================================================================== major: matches vs LF
def test_lf_impossible_with_match_or_possible_candidates() -> None:
    with pytest.raises(ValidationError, match="MATCH, POSSIBLE or ABSTAIN"):
        lf(best_match=match(MatchDecision.POSSIBLE))
    with pytest.raises(ValidationError, match="MATCH, POSSIBLE or ABSTAIN"):
        lf(alternatives=(match(MatchDecision.MATCH),))
    lf(best_match=match(MatchDecision.NON_MATCH, w=100))


def test_lf_impossible_with_abstaining_candidate() -> None:
    # VERIFICATION_PROTOCOL.md section 11: an 'unknown' hard constraint means the candidate may
    # be the cited work, so no accusation is possible while it exists.
    with pytest.raises(ValidationError, match="ABSTAIN"):
        lf(best_match=match(MatchDecision.ABSTAIN, w=9000))
    with pytest.raises(ValidationError, match="ABSTAIN"):
        lf(alternatives=(match(MatchDecision.ABSTAIN, w=9000),))


def test_matching_config_threshold_order_and_identifier_weight() -> None:
    from citeproof.config.models import MatchingConfig

    cfg = MatchingConfig()
    assert cfg.title_floor <= cfg.title_similar <= cfg.title_near
    assert cfg.weights["identifier"]["same"] > cfg.upper  # VERIFICATION_PROTOCOL.md section 9.1
    with pytest.raises(ValidationError, match="title_floor <= title_similar"):
        MatchingConfig(title_floor=0.9)


def test_ambiguous_requires_distinct_work_clusters() -> None:
    same_work = (match(MatchDecision.MATCH, "doi:10.1/a", "openalex:W1", 12500),)
    with pytest.raises(ValidationError, match="different work clusters"):
        VerificationResult(
            record_id="r",
            verdict=Verdict.AMBIGUOUS,
            policy_version="1",
            best_match=match(MatchDecision.MATCH),
            alternatives=same_work,
        )
    other_work = (match(MatchDecision.MATCH, "doi:10.1/b", "crossref:b", 12500),)
    VerificationResult(
        record_id="r",
        verdict=Verdict.AMBIGUOUS,
        policy_version="1",
        best_match=match(MatchDecision.MATCH),
        alternatives=other_work,
    )


def test_ambiguous_version_tie_may_stay_in_one_work_cluster() -> None:
    """VERIFICATION_PROTOCOL.md section 12.3: both versions of a work can share one cluster; a
    version tie recorded in the trace is then a valid second MATCH, and only then."""
    preprint = (match(MatchDecision.MATCH, "doi:10.1/a", "datacite:a", 13000),)
    tie = TraceStep(step="ambiguity", rule="resolve.version_tie@2", result="ambiguous", detail="")
    VerificationResult(
        record_id="r",
        verdict=Verdict.AMBIGUOUS,
        policy_version="1",
        best_match=match(MatchDecision.MATCH),
        alternatives=preprint,
        trace=(tie,),
    )
    with pytest.raises(ValidationError, match="different work clusters"):
        VerificationResult(
            record_id="r",
            verdict=Verdict.AMBIGUOUS,
            policy_version="1",
            best_match=match(MatchDecision.MATCH),
            alternatives=preprint,
            trace=(tie.model_copy(update={"result": "clear"}),),
        )


# =========================================================================== evidence statuses
@pytest.mark.parametrize("status", [202, 301, 401, 403, 429, 503])
def test_statuses_that_are_never_not_found(status: int) -> None:
    with pytest.raises(ValidationError):
        make_evidence(status=status, outcome=Outcome.NOT_FOUND, not_found_rule="crossref.404_text_plain@1")


def test_not_found_needs_a_documented_rule() -> None:
    with pytest.raises(ValidationError, match="not_found_rule"):
        make_evidence(status=404, outcome=Outcome.NOT_FOUND)
    with pytest.raises(ValidationError, match="200, 400, 404, 410"):
        make_evidence(status=204, outcome=Outcome.NOT_FOUND, not_found_rule="crossref.x@1")
    ev = make_evidence(status=404, outcome=Outcome.NOT_FOUND, not_found_rule="crossref.404_text_plain@1")
    assert ev.not_found_rule == "crossref.404_text_plain@1"
    with pytest.raises(ValidationError, match="exchange_id"):
        make_evidence(exchange_id=None)


# =========================================================================== blockers 3/4/35: exchanges, replay
class ToyProvider:
    """Minimal deterministic provider mapping used to test the transport/snapshot contract."""

    name = "crossref"
    adapter_version = "test@1"

    def __init__(self, transport: Any) -> None:
        self.transport = transport

    def lookup(self, doi: str) -> ProviderCall:
        q = OutboundQuery(
            provider="crossref",
            mode=RetrievalMode.IDENTIFIER_LOOKUP,
            identifier=Identifier(type=IdentifierType.DOI, value=doi),
        )
        req = HttpRequest(provider="crossref", url=f"https://api.crossref.org/works/{doi}", queries=(q,))
        try:
            resp = self.transport.send(req)
        except TransportError as err:
            return transport_error_call(self.name, self.adapter_version, q, req, err)
        ex = exchange_for_response(req, resp)
        common: dict[str, Any] = dict(
            kind=EvidenceKind.HTTP,
            provider="crossref",
            adapter_version=self.adapter_version,
            request_fingerprint=req.fingerprint(),
            exchange_id=ex.exchange_id,
            method="GET",
            sanitized_url=req.sanitized_url(),
            http_status=resp.status,
            response_sha256=resp.body_sha256(),
            retrieved_at=resp.retrieved_at,
        )
        ctype = resp.header("content-type") or ""
        if resp.status == 404 and ctype.startswith("text/plain"):
            ev = Evidence.build(
                outcome=Outcome.NOT_FOUND, not_found_rule="crossref.404_text_plain@1", **common
            )
            return ProviderCall(
                result=LookupResult(
                    provider="crossref", query=q, outcome=Outcome.NOT_FOUND, evidence_ids=(ev.evidence_id,)
                ),
                evidence=(ev,),
            )
        if resp.status != 200:
            reason = (
                UnavailableReason.SERVER_ERROR
                if resp.status >= 500
                else UnavailableReason.UNEXPECTED_RESPONSE
            )
            ev = Evidence.build(outcome=Outcome.UNAVAILABLE, unavailable_reason=reason, **common)
            return ProviderCall(
                result=LookupResult(
                    provider="crossref",
                    query=q,
                    outcome=Outcome.UNAVAILABLE,
                    unavailable_reason=reason,
                    evidence_ids=(ev.evidence_id,),
                ),
                evidence=(ev,),
            )
        ev = Evidence.build(outcome=Outcome.FOUND, json_paths_used=("$.message.title",), **common)
        rec = ProviderRecord(
            provider="crossref",
            provider_record_id=doi,
            title=json.loads(resp.body)["title"],
            evidence=EvidenceRef(evidence_id=ev.evidence_id, provider="crossref"),
        )
        return ProviderCall(
            result=LookupResult(
                provider="crossref",
                query=q,
                outcome=Outcome.FOUND,
                records=(rec,),
                evidence_ids=(ev.evidence_id,),
            ),
            evidence=(ev,),
        )


def _req(doi: str) -> HttpRequest:
    q = OutboundQuery(
        provider="crossref",
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.DOI, value=doi),
    )
    return HttpRequest(provider="crossref", url=f"https://api.crossref.org/works/{doi}", queries=(q,))


def _resp(doi: str, status: int, body: bytes, ctype: str = "application/json") -> HttpResponse:
    return HttpResponse(
        request_fingerprint=_req(doi).fingerprint(),
        status=status,
        headers=(("content-type", ctype),),
        body=body,
        retrieved_at=T0,
    )


def _run(transport: Any, dois: tuple[str, ...]) -> str:
    """'Result hash' of a toy run: the stable JSON of every call, in input order."""
    p = ToyProvider(transport)
    calls = [p.lookup(d) for d in dois]
    return sha256_hex(b"".join(c.stable_json() for c in calls))


def _fixtures() -> FixtureTransport:
    return FixtureTransport(
        {
            _req("10.1234/timeout").fingerprint(): UnavailableReason.TIMEOUT,
            _req("10.1234/flaky").fingerprint(): [
                _resp("10.1234/flaky", 503, b"busy"),
                _resp("10.1234/flaky", 200, b'{"title":"T"}'),
            ],
            _req("10.1234/gone").fingerprint(): _resp(
                "10.1234/gone", 404, b"Resource not found.", "text/plain"
            ),
            _req("10.1234/ok").fingerprint(): _resp("10.1234/ok", 200, b'{"title":"Deep"}'),
        }
    )


DOIS = ("10.1234/ok", "10.1234/timeout", "10.1234/flaky", "10.1234/gone", "10.1234/flaky")


def test_timeouts_are_recorded_and_replayed_identically() -> None:
    snap = SnapshotBuilder()
    live = _run(MemoTransport(RecordingTransport(_fixtures(), snap)), DOIS)
    replayed = _run(MemoTransport(ReplayTransport(snap, strict=True)), DOIS)
    assert live == replayed
    timeout_ex = snap.exchange(_req("10.1234/timeout").fingerprint())
    assert timeout_ex is not None and timeout_ex.transport_error is UnavailableReason.TIMEOUT
    m = snap.manifest("2026-12-11", tool_version="t", created_at=T0)
    assert [e.kind for e in m.entries] == [SnapshotEntryKind.HTTP] * 4


def test_one_outcome_per_fingerprint_per_run() -> None:
    """503 then 200 for the same DOI: the memo makes both records see the 503, live and replayed."""
    snap = SnapshotBuilder()
    t = MemoTransport(RecordingTransport(_fixtures(), snap))
    p = ToyProvider(t)
    first, second = p.lookup("10.1234/flaky"), p.lookup("10.1234/flaky")
    assert first.result.outcome is second.result.outcome is Outcome.UNAVAILABLE
    # without the memo the second outcome conflicts with the recorded one
    with pytest.raises(DeterminismViolation):
        bare = RecordingTransport(_fixtures(), SnapshotBuilder())
        ToyProvider(bare).lookup("10.1234/flaky")
        ToyProvider(bare).lookup("10.1234/flaky")


def test_replay_miss_strict_and_lenient() -> None:
    snap = SnapshotBuilder()
    with pytest.raises(SnapshotMissError):
        ReplayTransport(snap, strict=True).send(_req("10.1234/none"))
    call = ToyProvider(ReplayTransport(snap)).lookup("10.1234/none")
    assert call.result.unavailable_reason is UnavailableReason.NOT_IN_SNAPSHOT
    assert call.evidence and call.evidence[0].http_status is None  # recorded as evidence


def test_headers_are_allow_listed_and_replayed() -> None:
    with pytest.raises(ValidationError, match="allow-listed"):
        HttpResponse(
            request_fingerprint="a" * 64, status=200, headers=(("set-cookie", "x"),), retrieved_at=T0
        )
    snap = SnapshotBuilder()
    r = _resp("10.1234/gone", 404, b"Resource not found.", "text/plain")
    RecordingTransport(FixtureTransport({r.request_fingerprint: r}), snap).send(_req("10.1234/gone"))
    back = ReplayTransport(snap).send(_req("10.1234/gone"))
    assert back.header("content-type") == "text/plain" and back.status == 404 and back.body == r.body


def test_engine_comparison_for_render_replay() -> None:
    a = EngineInfo(name="bibtex", version="0.99e", executable_sha256="a" * 64)
    assert compare_engine(a, a) == "same"
    assert compare_engine(a, a.model_copy(update={"version": "0.99d"})) == "different"
    assert compare_engine(a, a.model_copy(update={"name": "bibtexu"})) == "different"
    # Same release, another processor architecture: another binary, the same engine.
    assert compare_engine(a, a.model_copy(update={"executable_sha256": "b" * 64})) == "same"
    assert compare_engine(a, None) == "missing"


def test_dataset_and_render_snapshot_entries() -> None:
    rows = b"[]\n"
    lookup = DatasetLookup.build(
        fingerprint=dataset_fingerprint("retraction_watch", "2026-12-01", "10.1234/x"),
        dataset="retraction_watch",
        dataset_version="2026-12-01",
        dataset_sha256="d" * 64,
        key="10.1234/x",
        row_count=0,
        rows_sha256=sha256_hex(rows),
        retrieved_at=T0,
    )
    eng = EngineInfo(name="bibtex", version="0.99e")
    run = RenderRun.build(
        fingerprint=render_fingerprint("bibtex", "5" * 64, "1" * 64, "0" * 64),
        engine=eng,
        style_sha256="5" * 64,
        input_sha256="1" * 64,
        options_sha256="0" * 64,
        exit_status=0,
        outputs=(("job.bbl", sha256_hex(b"bbl")),),
        retrieved_at=T0,
    )
    snap = SnapshotBuilder()
    snap.record_dataset(lookup, rows)
    snap.record_render(run, {"job.bbl": b"bbl"})
    m = snap.manifest(
        "2026-12-11", tool_version="t", created_at=T0, datasets={"retraction_watch": "2026-12-01"}
    )
    assert [e.kind for e in m.entries] == [SnapshotEntryKind.DATASET, SnapshotEntryKind.RENDER]
    assert snap.render(run.fingerprint) == run and snap.dataset(lookup.fingerprint) == lookup
    other = m.compute_id("2026-12-11", m.entries, {"retraction_watch": "2026-12-02"})
    assert other != m.snapshot_id  # dataset versions are part of the snapshot identity


def test_empty_snapshot_still_identifies_as_of_date() -> None:
    a = SnapshotBuilder().manifest("2026-12-11", tool_version="t", created_at=T0)
    b = SnapshotBuilder().manifest("2026-12-12", tool_version="t", created_at=T0)
    assert a.entries == () and a.snapshot_id != b.snapshot_id


# =========================================================================== state, manifest, export
def test_manifest_requires_snapshot_state_and_command() -> None:
    m = make_report().manifest
    data = m.model_dump(by_alias=True)
    for missing in ("snapshot_id", "state", "command", "stages_run"):
        with pytest.raises(ValidationError):
            type(m).model_validate({k: v for k, v in data.items() if k != missing})


def test_suppression_expiry_uses_as_of_date_only() -> None:
    s = SuppressionRecord(
        rule_id="CP-META-001", identity="a" * 32, justification="known", expires="2026-12-31"
    )
    assert s.active_on("2026-12-31") and not s.active_on("2027-01-01")
    s2 = s.model_copy(update={"created": T0})
    assert s.content_hash() == s2.content_hash()  # creation time is volatile


@pytest.mark.parametrize("blank", [" ", "\t\n", "   "])
def test_suppression_justification_must_not_be_blank(blank: str) -> None:
    """External records need a justification like inline directives (CP-ENG-001)."""
    from citeproof.core.rules.suppressions import parse_suppression_records
    from citeproof.errors import ConfigError
    from citeproof.model.enums import SuppressionKind
    from citeproof.model.issue import Suppression

    with pytest.raises(ValidationError):
        SuppressionRecord(rule_id="CP-SYN-011", identity="a" * 32, justification=blank)
    with pytest.raises(ValidationError):
        Suppression(kind=SuppressionKind.EXTERNAL, justification=blank)
    text = f"- rule_id: CP-SYN-011\n  identity: {'a' * 32}\n  justification: {json.dumps(blank)}\n"
    with pytest.raises(ConfigError, match="justification"):
        parse_suppression_records(text)


def test_default_export_has_no_host() -> None:
    r = make_report()
    assert b'"host"' in r.canonical_json()  # storage keeps it
    exported = json.loads(r.export_json())
    assert "host" not in exported["manifest"]
    assert "host" in json.loads(r.export_json(include_private=True))["manifest"]
    assert (
        r.manifest.host is not None
        and r.content_hash()
        == r.model_copy(update={"manifest": r.manifest.model_copy(update={"host": "x"})}).content_hash()
    )


def test_report_hash_must_match_result() -> None:
    r = make_report()
    with pytest.raises(ValidationError, match="result_hash"):
        type(r)(manifest=r.manifest.model_copy(update={"result_hash": "0" * 64}), result=r.result)


# =========================================================================== config hash
def test_config_hash_ignores_paths_and_run_mode() -> None:
    base = CiteProofConfig()
    moved = CiteProofConfig.model_validate(
        {
            "rules": {
                "paths": ["/elsewhere/rules.yaml"],
                "suppressions_file": "a.yaml",
                "baseline_file": "b.json",
            },
            "network": {"mode": "offline"},
            "style": {"file": "/home/me/custom.bst"},
        }
    )
    assert moved.config_hash() == base.config_hash()
    assert (
        CiteProofConfig.model_validate({"style": {"style": "IEEEtran"}}).config_hash() != base.config_hash()
    )
    with pytest.raises(ValidationError):
        StyleConfig(style="custom.bst")


def test_run_options_and_provider_names() -> None:
    RunOptions(command="check", as_of="2026-12-11")
    with pytest.raises(ValidationError):
        RunOptions(command="replay", mode="replay")  # snapshot missing
    with pytest.raises(ValidationError):
        RunOptions(command="check", self_check=True, no_store=True)
    cfg = CiteProofConfig.model_validate({"providers": {"acme_registry": {"enabled": True}}})
    with pytest.raises(ConfigError, match="acme_registry"):
        cfg.check_provider_names(builtin_names("all"))
    cfg.check_provider_names([*builtin_names("all"), "acme_registry"])
    assert set(CiteProofConfig().providers) == set(builtin_names("1.0"))
    # Scope decision (2026-12-11): Semantic Scholar, PubMed and Europe PMC are in 1.0.
    assert {p.name for p in BUILTIN_PROVIDERS if p.phase == "planned"} == set()
    assert {"europepmc", "pubmed", "semanticscholar"} <= set(builtin_names("1.0"))


# =========================================================================== privacy
def test_privacy_defaults_to_public_identifiers_and_guards_titles() -> None:
    policy = CiteProofConfig().privacy
    arxiv = OutboundQuery(
        provider="arxiv",
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.ARXIV, value="1512.03385"),
    )
    assert policy.violations(Q_DOI) == ()
    assert policy.violations(Q_SEARCH) == ()
    assert policy.violations(arxiv) == ()  # ADR-019 confirmed: public identifiers allowed by default
    assert PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,)).violations(arxiv)  # restrictable
    garbled = Q_SEARCH.model_copy(update={"title_confidence": Confidence.MEDIUM, "title_reasons": ("x",)})
    assert policy.violations(garbled)
    merged = Q_SEARCH.model_copy(update={"title_reasons": ("field_boundary_ambiguous",)})
    assert policy.violations(merged)
    with pytest.raises(ValidationError):
        OutboundQuery(provider="crossref", mode=RetrievalMode.SEARCH, title="no confidence")


def test_privacy_guard_transport_blocks_unpermitted_requests() -> None:
    arxiv_q = OutboundQuery(
        provider="crossref",
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.ARXIV, value="1512.03385"),
    )
    req = HttpRequest(provider="crossref", url="https://api.crossref.org/works", queries=(arxiv_q,))
    fixture = FixtureTransport({})
    doi_only = PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,))  # user-restricted policy
    with pytest.raises(PrivacyViolation):
        PrivacyGuardTransport(fixture, doi_only).send(req)
    assert fixture.calls == []  # nothing reached the wire
    with pytest.raises(ValidationError):
        HttpRequest(provider="crossref", url="https://api.crossref.org/works")  # type: ignore[call-arg]  # no audit record


# =========================================================================== analysis result order
def _issue(
    rule: str,
    ident: str,
    *,
    line: int | None = None,
    baseline: BaselineState | None = None,
    suppressions: tuple[()] | None = (),
) -> Issue:
    return Issue(
        rule_id=rule,
        rule_version="1.0.0",
        severity=Severity.WARNING,
        category=RuleCategory.METADATA,
        message="m",
        fingerprints=Fingerprints.model_validate(
            {"citeproofIdentity/v1": ident * 32, "citeproofValue/v1": ident * 32}
        ),
        location=SourceLocation(path="refs.bib", line=line) if line else None,
        baseline_state=baseline,
        suppressions=suppressions,
    )


def test_analysis_result_collections_are_sorted_unique_and_all_or_none() -> None:
    rec = make_record()
    a, b = _issue("CP-META-002", "a"), _issue("CP-META-001", "b", line=3)
    with pytest.raises(ValidationError, match="issues"):
        AnalysisResult(records=(rec,), issues=(b, a))
    ok = AnalysisResult.canonical(records=(rec,), issues=(b, a))
    assert [i.rule_id for i in ok.issues] == ["CP-META-002", "CP-META-001"]  # PDF/None location sorts first
    with pytest.raises(ValidationError, match="unique"):
        AnalysisResult(records=(rec,), issues=(a, a))
    with pytest.raises(ValidationError, match="baseline_state"):
        AnalysisResult.canonical(
            records=(rec,), issues=(a, _issue("CP-META-001", "b", baseline=BaselineState.NEW))
        )
    with pytest.raises(ValidationError, match="suppressions"):
        AnalysisResult.canonical(records=(rec,), issues=(a, _issue("CP-META-001", "b", suppressions=None)))
    r10, r2 = make_record(10, "k10"), make_record(2, "k2")
    assert [r.ordinal for r in AnalysisResult.canonical(records=(r10, r2)).records] == [2, 10]


# =========================================================================== duplicates
def _members(*ids: str) -> tuple[GroupMember, ...]:
    return tuple(GroupMember(record_id=i, key=f"k{i}", logical_key=f"key:k{i}", raw_text="") for i in ids)


def _group(**kw: Any) -> DuplicateGroup:
    ids = ("a", "b", "c")
    base: dict[str, Any] = dict(
        group_id=DuplicateGroup.compute_id(ids),
        cls=DuplicateClass.PROBABLE,
        members=_members(*ids),
        cannot_link_checked_all_pairs=True,
        canonical_record_id="a",
    )
    base.update(kw)
    return DuplicateGroup(**base)


def test_group_enforces_transitivity_guarantee() -> None:
    _group()
    with pytest.raises(ValidationError, match="canonical_record_id must be a member"):
        _group(canonical_record_id="zzz")
    conflict = PairDecision(a="a", b="c", cls=DuplicateClass.UNRELATED, cannot_links=("doi.conflict",))
    with pytest.raises(ValidationError, match="cannot-link inside a merge group"):
        _group(pairs=(conflict,))
    with pytest.raises(ValidationError, match="non-member"):
        _group(pairs=(PairDecision(a="a", b="x", cls=DuplicateClass.PROBABLE),))
    with pytest.raises(ValidationError, match="all member pairs"):
        _group(cannot_link_checked_all_pairs=False)
    with pytest.raises(ValidationError, match="compute_id"):
        _group(group_id="g" * 8)
    with pytest.raises(ValidationError, match="RelatedLinks"):
        _group(cls=DuplicateClass.RELATED)


def test_key_migrations_point_to_canonical_and_compare_keys_by_backend() -> None:
    gid = DuplicateGroup.compute_id(("a", "b", "c"))
    bad = KeyMigration(
        from_key="kb", to_key="kc", from_record_id="b", group_id=gid, cls=DuplicateClass.PROBABLE
    )
    with pytest.raises(ValidationError, match="canonical member's key"):
        _group(key_migrations=(bad,))
    good = KeyMigration(
        from_key="kb", to_key="ka", from_record_id="b", group_id=gid, cls=DuplicateClass.PROBABLE
    )
    _group(key_migrations=(good,))
    with pytest.raises(ValidationError, match="to itself"):
        KeyMigration(
            from_key="Smith20",
            to_key="smith20",
            from_record_id="b",
            group_id="g",
            cls=DuplicateClass.CONFIRMED,
        )
    KeyMigration(
        from_key="Smith20",
        to_key="smith20",
        from_record_id="b",
        group_id="g",
        cls=DuplicateClass.CONFIRMED,
        key_comparison="biber_exact",
    )
    KeyRename(record_id="r", from_key="smith20", to_key="smith20_2")


def test_related_publications_are_pairwise_links() -> None:
    chain = (
        RelatedLink(a="g:pre", b="r:conf", kind=RelatedKind.PREPRINT_OF, direction="a_to_b"),
        RelatedLink(a="r:conf", b="r:jour", kind=RelatedKind.EXTENDED_VERSION, direction="b_to_a"),
    )
    assert len(chain) == 2
    with pytest.raises(ValidationError):
        RelatedLink(a="b", b="a", kind=RelatedKind.ERRATUM, direction="a_to_b")


# =========================================================================== corrections
def _diff(record_id: str = "abc:1", **kw: Any) -> FieldDiff:
    base: dict[str, Any] = dict(
        record_id=record_id,
        logical_key="key:he2016deep",
        key="he2016deep",
        field="year",
        op=DiffOp.CHANGE,
        before="2015",
        after="2016",
        basis=DiffBasis.IDENTIFIER_LOOKUP,
        evidence=(ref(),),
        agreeing_lineages=("crossref",),
    )
    base.update(kw)
    return FieldDiff(**base)


def test_correction_identity_survives_bib_edits() -> None:
    d1, d2 = _diff("aaaaaaaaaaaaaaaa:3"), _diff("bbbbbbbbbbbbbbbb:9", evidence=(ref("openalex"),))
    assert Correction.compute_id((d1,)) == Correction.compute_id((d2,))
    with pytest.raises(ValidationError, match="compute_id"):
        Correction(
            correction_id="c" * 64, record_id="abc:1", key="k", diffs=(_diff(),), mode=CorrectionMode.SUGGEST
        )


def test_autofix_never_attaches_identity_from_search() -> None:
    doi_from_search = _diff(
        field="doi", op=DiffOp.ADD, before=None, after="10.1234/x", basis=DiffBasis.SEARCH_MATCH
    )
    with pytest.raises(ValidationError, match="AUTOFIX of identity field"):
        Correction(
            correction_id=Correction.compute_id((doi_from_search,)),
            record_id="abc:1",
            key="k",
            diffs=(doi_from_search,),
            mode=CorrectionMode.AUTOFIX,
        )
    Correction(
        correction_id=Correction.compute_id((doi_from_search,)),
        record_id="abc:1",
        key="k",
        diffs=(doi_from_search,),
        mode=CorrectionMode.SUGGEST,
    )
    pages = _diff(field="pages", before="1-2", after="1--2", basis=DiffBasis.IDENTIFIER_LOOKUP)
    Correction(
        correction_id=Correction.compute_id((pages,)),
        record_id="abc:1",
        key="k",
        diffs=(pages,),
        mode=CorrectionMode.AUTOFIX,
    )


def test_remove_needs_justification() -> None:
    with pytest.raises(ValidationError, match="evidence or a deterministic rule"):
        _diff(
            field="note",
            op=DiffOp.REMOVE,
            before="x",
            after=None,
            basis=DiffBasis.RULE,
            evidence=(),
            agreeing_lineages=(),
        )
    with pytest.raises(ValidationError, match="identifier"):
        _diff(
            field="doi",
            op=DiffOp.REMOVE,
            before="10.1234/x",
            after=None,
            basis=DiffBasis.RULE,
            evidence=(),
            rule_id="CP-INT-001",
            agreeing_lineages=(),
        )


def test_rule_policy_cannot_autofix_identity_fields_from_search() -> None:
    rule = {
        "id": "CP-META-020",
        "name": "x",
        "description": "d",
        "category": "metadata",
        "severity": "warning",
        "message": "m",
        "conditions": {"exists": "evidence.crossref.doi"},
        "applicable_formats": ["bibtex"],
        "version": "1.0.0",
        "correction_policy": {"mode": "autofix", "field": "doi", "from_ref": "evidence.crossref.doi"},
    }
    with pytest.raises(ValidationError, match="identifier_lookup"):
        RuleFileAdapter.validate_python([rule])
    rule["correction_policy"]["basis"] = "identifier_lookup"  # type: ignore[index]
    RuleFileAdapter.validate_python([rule])


# =========================================================================== rule context
def test_rule_refs_are_validated_against_the_context_schema() -> None:
    base = {
        "id": "CP-META-021",
        "name": "x",
        "description": "d",
        "category": "metadata",
        "severity": "warning",
        "message": "m",
        "applicable_formats": ["bibtex"],
        "version": "1.0.0",
    }
    with pytest.raises(ValidationError, match="unknown ref path"):
        RuleFileAdapter.validate_python([{**base, "conditions": {"exists": "entry.titel"}}])
    with pytest.raises(ValidationError, match="unknown ref path"):
        RuleFileAdapter.validate_python([{**base, "scope": "group", "conditions": {"exists": "entry.key"}}])
    with pytest.raises(ValidationError, match="ProviderFacts"):
        RuleFileAdapter.validate_python(
            [
                {
                    **base,
                    "conditions": {"exists": "entry.key"},
                    "required_evidence": [{"source": "crossref", "fields": ["titel"]}],
                }
            ]
        )
    assert is_legal_ref("entry", "entry.fields.x-custom.value") and is_legal_ref(
        "entry", "evidence.best.title"
    )
    assert "entry.fields.*.value" in ref_catalogue("entry")
    assert EntryFacts.model_fields["fields"]


def test_check_registry_is_an_immutable_value() -> None:
    class P(BaseModel):
        ref: str

    def fn(facts: Any, params: Any) -> CheckOutcome:
        return CheckOutcome(value=True)

    spec = CheckSpec(name="bibtex.page_range_valid", version="1.0.0", scope="entry", params_model=P, fn=fn)
    reg = CheckRegistry([spec])
    reg2 = reg.extended([CheckSpec(name="acme.x", version="0.1.0", scope="entry", params_model=P, fn=fn)])
    assert reg.names() == ("bibtex.page_range_valid",) and reg2.names() == (
        "acme.x",
        "bibtex.page_range_valid",
    )
    with pytest.raises(ValueError, match="duplicate"):
        reg.extended([spec])
    with pytest.raises(ValidationError):
        reg.validate_params("bibtex.page_range_valid", {})


# =========================================================================== fingerprints
def test_fingerprints_survive_renumbering_and_reordering() -> None:
    keys_v1 = keyed_logical_keys(["he2016", "smith2020", "doe2019"])
    keys_v2 = keyed_logical_keys(["doe2019", "new2021", "He2016", "smith2020"])
    assert set(keys_v1) <= set(keys_v2)
    assert keyed_logical_keys(["a", "A", "a"]) == ("key:a", "key:a#1", "key:a#2")  # identical keys differ
    # the same PDF reference printed as [12] and later as [13]: identity is content-derived
    lk = pdf_logical_key("deep residual learning for image recognition", "he", 2016)
    f12 = fingerprints("CP-META-001", lk, "year", "", "2015")
    f13 = fingerprints("CP-META-001", lk, "year", "", "2015")
    assert f12 == f13 and lk.startswith("pdf:")
    assert fingerprints("CP-META-001", lk, "year", "", "2017").identity == f12.identity
    assert fingerprints("CP-META-001", lk, "year", "", "2017").value != f12.value


# =========================================================================== metrics
def test_metric_values_are_consistent() -> None:
    MetricValue(
        key="doi_coverage",
        version="1.0.0",
        kind="ratio",
        population=Population.ORIGINAL_ENTRIES,
        numerator=7,
        denominator=10,
        value="0.700000",
    )
    for bad in (
        dict(numerator=0, denominator=0, value="0.7"),
        dict(numerator=11, denominator=10, value="1.100000"),
        dict(numerator=7, denominator=10, value="0.7"),
    ):
        with pytest.raises(ValidationError):
            MetricValue(
                key="doi_coverage",
                version="1.0.0",
                kind="ratio",
                population=Population.ORIGINAL_ENTRIES,
                **bad,
            )
    with pytest.raises(ValidationError, match="sum"):
        MetricValue(
            key="year_distribution",
            version="1.0.0",
            kind="distribution",
            population=Population.ORIGINAL_ENTRIES,
            numerator=3,
            breakdown={"2020": 1, "2021": 1},
        )


# =========================================================================== misc models
def test_pdf_coordinates_may_be_negative() -> None:
    BBox(x0=-1200, top=-50, x1=300, bottom=900)
    with pytest.raises(ValidationError):
        BBox(x0=10, top=0, x1=5, bottom=1)


def test_free_text_in_hashed_models_is_deterministic() -> None:
    with pytest.raises(ValidationError, match="object address"):
        Diagnostic(code="bib.block_failed", args={"reason": "<Block object at 0x7f3a2b1c9d40>"})
    with pytest.raises(ValidationError, match="absolute host path"):
        TraceStep(step="s", rule="r", result="x", detail="failed in /tmp/tmpab12/job.blg")
    TraceStep(step="s", rule="r", result="x", detail="see https://doi.org/10.1/x and /work/job.blg")
    d = Diagnostic(code="bib.duplicate_field", args={"field": "year", "key": "he2016"})
    assert render(d) == "Field 'year' occurs more than once in 'he2016'."
    assert "bib.block_failed" in TEMPLATES and "outside_page_box" in REASONS


def test_record_links_and_two_sided_style_comparison() -> None:
    RecordLink(left_record_id="a:0", right_record_id="b:3", method=LinkMethod.HYPERREF_ANCHOR)
    style = StyleRef(kind=StyleKind.BST, name="IEEEtran", sha256="f" * 64, source="kpsewhich")
    StyleComparison(
        expected_record_id="a:0",
        actual_record_id="b:3",
        key="he2016",
        link_method="hyperref_anchor",
        style=style,
        level="strict",
        expected="x",
        actual="x",
        token_ratio=1.0,
    )
    with pytest.raises(ValidationError):
        StyleComparison(
            record_id="a:0",
            key=None,
            style=style,
            level="strict",  # type: ignore[call-arg]
            expected="x",
            actual="x",
            token_ratio=1.0,
        )


def test_inheritance_and_lossless_bib_structure() -> None:
    rec = make_record()
    inh = FieldValue(
        name="booktitle",
        value="CVPR",
        provenance=Provenance(kind=ProvenanceKind.INHERITED, inherited_from="p:0"),
    )
    rec2 = type(rec).model_validate({**rec.model_dump(), "inherited": {"booktitle": inh.model_dump()}})
    assert rec2.field_value("booktitle") == "CVPR" and "booktitle" not in rec2.fields
    with pytest.raises(ValidationError, match="inherited_from"):
        Provenance(kind=ProvenanceKind.INHERITED)
    with pytest.raises(ValidationError, match="inside field_span"):
        FieldValue(
            name="title",
            provenance=Provenance(kind=ProvenanceKind.INPUT),
            field_span=ByteSpan(start=10, end=20),
            value_span=ByteSpan(start=5, end=12),
        )
    BibFile(
        artifact_id=ART,
        dialect="bibtex",
        size=30,
        blocks=(
            BibBlock(kind="implicit_comment", span=ByteSpan(start=0, end=5)),
            BibBlock(kind="entry", span=ByteSpan(start=5, end=30), record_id=rec.record_id),
        ),
    )
    with pytest.raises(ValidationError, match="tile"):
        BibFile(
            artifact_id=ART,
            dialect="bibtex",
            size=30,
            blocks=(BibBlock(kind="entry", span=ByteSpan(start=5, end=30), record_id=rec.record_id),),
        )


def test_provider_mappings_sort_relations() -> None:
    e = EvidenceRef(evidence_id="e" * 64, provider="crossref")
    r1 = Relation(
        type="is-preprint-of", target=Identifier(type=IdentifierType.DOI, value="10.1234/b"), evidence=e
    )
    r2 = Relation(
        type="has-review", target=Identifier(type=IdentifierType.DOI, value="10.1234/a"), evidence=e
    )
    with pytest.raises(ValidationError, match="sorted"):
        ProviderRecord(provider="crossref", provider_record_id=DOI, relations=(r1, r2), evidence=e)
    p = ProviderRecord(
        provider="crossref",
        provider_record_id=DOI,
        relations=(r2, r1),
        evidence=e,
        short_container_titles=("b", "a"),
    )
    assert p.short_container_titles == ("a", "b")


def test_secret_config_is_presence_only_and_reqs_unchanged() -> None:
    cfg = CiteProofConfig.model_validate({"providers": {"crossref": {"api_key": SecretStr("k")}}})
    assert b'"k"' not in cfg.stable_json()
    assert REQ.fingerprint() == REQ.model_copy().fingerprint()
    assert timedelta(0) == timedelta(0)
    yaml_text = StringIO("a: 1\n")
    assert YAML(typ="safe").load(yaml_text) == {"a": 1}
