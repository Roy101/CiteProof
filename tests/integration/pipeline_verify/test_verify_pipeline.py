"""The verify slice end to end: online over recorded answers, replay, offline, privacy, stores."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.cache import CachingTransport, OfflineTerminal
from citeproof.adapters.http.ratelimit import RateLimitedTransport, RunBudgetTransport
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import PROJECT_STORE_SCHEMA, USER_STORE_SCHEMA, open_database
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.errors import DeterminismViolation, InputError, PrivacyViolation, UsageError
from citeproof.model.enums import (
    IdentifierType,
    Outcome,
    RetrievalMode,
    RunMode,
    UnavailableReason,
    Verdict,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.pipeline import orchestrator
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages import verdict as verdict_stage
from citeproof.pipeline.wiring import ReplayInput, build_wiring
from citeproof.providers.transport import (
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    MemoTransport,
    PrivacyGuardTransport,
)
from citeproof.snapshot.bundle import SnapshotBundle
from citeproof.snapshot.recorder import RecordingTransport
from citeproof.snapshot.replay import ReplayTransport
from tests.golden.verify_bib.scenario import (
    AS_OF,
    BIB,
    EXPECTED,
    GOLDEN_DIR,
    START,
    as_recorded,
    fixture_transport,
    load_bundle,
    run_online,
    run_replay,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]


class SpyTransport:
    """Passes requests on and keeps them, so tests can audit what would have left the machine."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        response: HttpResponse = self.inner.send(request)
        return response


@pytest.fixture(autouse=True)
def _recorded_version() -> Any:
    """Online runs here answer from a recording: they send its version's requests."""
    with as_recorded():
        yield


@pytest.fixture(scope="module")
def bundle() -> SnapshotBundle:
    return load_bundle()


@pytest.fixture(scope="module")
def replayed(bundle: SnapshotBundle) -> RunOutcome:
    return run_replay(bundle)


@pytest.fixture(scope="module")
def online(bundle: SnapshotBundle) -> tuple[RunOutcome, FixtureTransport]:
    network = fixture_transport(bundle)
    return run_online(network), network


def _verdicts(outcome: RunOutcome) -> dict[str, Verdict]:
    keys = {r.record_id: str(r.key) for r in outcome.result.records}
    return {keys[v.record_id]: v.verdict for v in outcome.result.verifications}


def _layers(transport: Any) -> list[str]:
    names = []
    t = transport
    while t is not None:
        names.append(type(t).__name__)
        t = getattr(t, "_inner", None)
    return names


# ----------------------------------------------------------------------------- online vs replay


def test_online_over_recorded_answers_equals_replay(
    online: tuple[RunOutcome, FixtureTransport], replayed: RunOutcome, bundle: SnapshotBundle
) -> None:
    out, network = online
    assert out.result_hash == replayed.result_hash
    assert out.result.canonical_json() == EXPECTED.read_bytes()
    # The online run recorded exactly the committed snapshot (ids exclude volatile fields).
    assert out.snapshot.snapshot_id == bundle.manifest.snapshot_id
    assert out.manifest.snapshot_id == out.snapshot.snapshot_id
    # Every request was answered from the recording. Each was sent once (memoized), except that
    # the retry layer re-sends a request whose recorded answer is retryable (429, 5xx).
    recorded = {e.request_fingerprint for e in bundle.exchanges.values()}
    assert set(network.calls) == recorded
    retryable = {
        e.request_fingerprint
        for e in bundle.exchanges.values()
        if e.transport_error is not None or (e.status is not None and (e.status == 429 or e.status >= 500))
    }
    once = [fp for fp in network.calls if fp not in retryable]
    assert len(once) == len(set(once))


def test_manifest_fields(online: tuple[RunOutcome, FixtureTransport]) -> None:
    m = online[0].manifest
    cfg = CiteProofConfig()
    assert m.command == "verify"
    assert m.mode is RunMode.ONLINE
    assert m.as_of_date == AS_OF
    assert m.config_hash == cfg.config_hash()
    assert m.stages_run == orchestrator.plan_stages("verify")
    assert [a.path for a in m.inputs] == [BIB]
    assert m.providers_enabled == tuple(sorted(n for n, p in cfg.providers.items() if p.enabled))
    assert m.versions.citeproof
    assert m.result_hash == online[0].result.content_hash()


def test_coverage_rows_come_from_enabled_providers(online: tuple[RunOutcome, FixtureTransport]) -> None:
    out = online[0]
    enabled = sorted(n for n, p in CiteProofConfig().providers.items() if p.enabled)
    for v in out.result.verifications:
        rows = [c.provider for c in v.coverage]
        assert rows == sorted(set(rows))
        assert set(rows) <= set(enabled)
        # Only entries with nothing to send (no identifier, no searchable title) have no rows.
        assert rows or v.verdict is Verdict.NOT_CHECKED


def test_self_check_passes_on_a_deterministic_run(bundle: SnapshotBundle) -> None:
    out = run_online(fixture_transport(bundle), self_check=True)
    assert out.result.canonical_json() == EXPECTED.read_bytes()


def test_self_check_detects_a_replay_that_differs(
    bundle: SnapshotBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_run = verdict_stage.run

    def drifting(ctx: Any, inp: Any) -> Any:
        out = real_run(ctx, inp)
        if ctx.options.mode is RunMode.REPLAY:
            return verdict_stage.VerdictOut(verifications=out.verifications[1:])
        return out

    monkeypatch.setattr(verdict_stage, "run", drifting)
    with pytest.raises(DeterminismViolation) as info:
        run_online(fixture_transport(bundle), self_check=True)
    assert info.value.exit_code == 70


def test_replay_answers_only_from_the_snapshot(bundle: SnapshotBundle) -> None:
    cfg = CiteProofConfig()
    options = RunOptions(command="verify", mode=RunMode.REPLAY, snapshot="x", strict_replay=True, as_of=AS_OF)
    wiring = build_wiring(
        cfg,
        options,
        clock=FakeClock(START),
        sleeper=FakeClock(START),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    try:
        for provider in wiring.providers.http.values():
            assert _layers(provider.transport) == [
                MemoTransport.__name__,
                PrivacyGuardTransport.__name__,
                ReplayTransport.__name__,
            ]
        assert wiring.snapshot_manifest(AS_OF) == bundle.manifest
    finally:
        wiring.close()


def test_online_and_offline_stacks() -> None:
    cfg = CiteProofConfig()
    clock = FakeClock(START)
    conn = open_database(":memory:", USER_STORE_SCHEMA)
    try:
        on = build_wiring(
            cfg,
            RunOptions(command="verify", mode=RunMode.ONLINE),
            clock=clock,
            sleeper=clock,
            user_conn=conn,
            network=FixtureTransport({}),
        )
        off = build_wiring(
            cfg,
            RunOptions(command="verify", mode=RunMode.OFFLINE),
            clock=clock,
            sleeper=clock,
            user_conn=conn,
        )
        try:
            for provider in on.providers.http.values():
                assert _layers(provider.transport) == [
                    MemoTransport.__name__,
                    PrivacyGuardTransport.__name__,
                    RecordingTransport.__name__,
                    RunBudgetTransport.__name__,
                    CachingTransport.__name__,
                    RetryingTransport.__name__,
                    RateLimitedTransport.__name__,
                    FixtureTransport.__name__,
                ]
            for provider in off.providers.http.values():
                assert _layers(provider.transport) == [
                    MemoTransport.__name__,
                    PrivacyGuardTransport.__name__,
                    RecordingTransport.__name__,
                    CachingTransport.__name__,
                    OfflineTerminal.__name__,
                ]
        finally:
            on.close()
            off.close()
    finally:
        conn.close()


# ----------------------------------------------------------------------------- offline


def _offline(root: Path = GOLDEN_DIR, user_conn: Any = None) -> RunOutcome:
    clock = FakeClock(START)
    options = RunOptions(command="verify", mode=RunMode.OFFLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(root), user_conn=user_conn)
    return run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)


def test_offline_with_an_empty_cache_never_claims_fabrication() -> None:
    conn = open_database(":memory:", USER_STORE_SCHEMA)
    try:
        out = _offline(user_conn=conn)
    finally:
        conn.close()
    verdicts = _verdicts(out)
    assert len(verdicts) == 40
    assert set(verdicts.values()) <= {Verdict.NOT_CHECKED, Verdict.UNRESOLVED}
    assert Verdict.LIKELY_FABRICATED not in verdicts.values()
    for v in out.result.verifications:
        http_rows = [c for c in v.coverage if c.provider != "retraction_watch"]
        assert http_rows or v.verdict is Verdict.NOT_CHECKED
        for row in http_rows:
            assert row.outcome is Outcome.UNAVAILABLE
            assert row.unavailable_reason is UnavailableReason.OFFLINE
            assert row.requests == 0
    # Only the refusals themselves are recorded (OfflineTerminal answers before any network code).
    for entry in out.snapshot.entries:
        exchange = out.wiring.builder.exchange(entry.fingerprint)
        assert exchange is not None
        assert exchange.transport_error is UnavailableReason.OFFLINE


def test_offline_without_any_store() -> None:
    out = _offline()
    assert set(_verdicts(out).values()) <= {Verdict.NOT_CHECKED, Verdict.UNRESOLVED}


def test_online_run_fills_the_user_store_and_offline_reuses_it(
    bundle: SnapshotBundle, tmp_path: Path
) -> None:
    conn = open_database(tmp_path / "user.sqlite", USER_STORE_SCHEMA)
    try:
        clock = FakeClock(START)
        options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
        runtime = Runtime(
            clock=clock,
            sleeper=clock,
            project_root=str(GOLDEN_DIR),
            user_conn=conn,
            network=fixture_transport(bundle),
        )
        first = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
        assert first.result.canonical_json() == EXPECTED.read_bytes()
        store = EvidenceStore(conn, clock=clock)
        saved = store.snapshot(first.snapshot.snapshot_id)
        assert saved is not None and saved.snapshot_id == bundle.manifest.snapshot_id
        for ev in first.evidence:
            assert store.evidence(ev.evidence_id) is not None

        # Offline over the warm cache gives the same answers (nothing is sent).
        offline = _offline(user_conn=conn)
        assert _verdicts(offline) == _verdicts(first)
    finally:
        conn.close()


def test_no_store_keeps_the_user_store_untouched(bundle: SnapshotBundle) -> None:
    conn = open_database(":memory:", USER_STORE_SCHEMA)
    try:
        clock = FakeClock(START)
        options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True, no_store=True)
        runtime = Runtime(
            clock=clock,
            sleeper=clock,
            project_root=str(GOLDEN_DIR),
            user_conn=conn,
            network=fixture_transport(bundle),
        )
        out = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
        assert EvidenceStore(conn, clock=clock).list_snapshots() == ()
        assert out.snapshot.snapshot_id == bundle.manifest.snapshot_id
    finally:
        conn.close()


# ----------------------------------------------------------------------------- privacy


def _restricted_config() -> CiteProofConfig:
    return CiteProofConfig(privacy=PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,)))


def test_restricted_policy_keeps_non_doi_identifiers_on_the_machine(bundle: SnapshotBundle) -> None:
    spy = SpyTransport(fixture_transport(bundle))
    out = run_online(spy, config=_restricted_config())
    sent_types = {q.identifier.type for r in spy.requests for q in r.queries if q.identifier is not None}
    assert sent_types == {IdentifierType.DOI}
    assert spy.requests
    assert out.retrieve is not None
    blocked = [
        lk
        for rec in out.retrieve.records
        for lk in rec.lookups
        if lk.unavailable_reason is UnavailableReason.PRIVACY_BLOCKED
    ]
    assert blocked
    assert all(lk.outcome is Outcome.UNAVAILABLE and not lk.evidence_ids for lk in blocked)
    # arXiv identifiers are looked up through their DataCite DOI; the query keeps the arXiv id,
    # so the restricted policy refuses it at planning time and nothing is sent.
    blocked_values = {lk.query.identifier.value for lk in blocked if lk.query.identifier is not None}
    assert {"10.48550/arxiv.1706.03762", "10.48550/arxiv.2401.99999"} <= blocked_values
    # The entries' own arXiv ids never leave the machine: the fabricated one appears nowhere,
    # and no request goes to arXiv. (A registry record may still name a public 10.48550 DOI as
    # a related version; following that DOI is a DOI lookup, which the policy allows.)
    sent_text = " ".join(r.url + " " + str(r.params) for r in spy.requests).lower()
    assert "2401.99999" not in sent_text
    assert not any("arxiv.org" in r.url for r in spy.requests)
    # The arXiv-only fabricated entry cannot be called fabricated without its identifier check.
    assert _verdicts(out)["fabricated2024arxiv"] is not Verdict.LIKELY_FABRICATED


def test_default_policy_sends_public_identifiers(online: tuple[RunOutcome, FixtureTransport]) -> None:
    out = online[0]
    assert out.retrieve is not None
    reasons = {lk.unavailable_reason for rec in out.retrieve.records for lk in rec.lookups}
    assert UnavailableReason.PRIVACY_BLOCKED not in reasons


def test_forged_request_raises_privacy_violation() -> None:
    clock = FakeClock(START)
    network = FixtureTransport({})
    wiring = build_wiring(
        _restricted_config(),
        RunOptions(command="verify", mode=RunMode.ONLINE),
        clock=clock,
        sleeper=clock,
        network=network,
    )
    try:
        transport = wiring.providers.http["arxiv"].transport
        forged = HttpRequest(
            provider="arxiv",
            url="https://export.arxiv.org/api/query",
            params=(("id_list", "1706.03762"),),
            queries=(
                OutboundQuery(
                    provider="arxiv",
                    mode=RetrievalMode.IDENTIFIER_LOOKUP,
                    identifier=Identifier(type=IdentifierType.ARXIV, value="1706.03762"),
                ),
            ),
        )
        with pytest.raises(PrivacyViolation) as info:
            transport.send(forged)
        assert info.value.exit_code == 70
        assert network.calls == []
    finally:
        wiring.close()


# ----------------------------------------------------------------------------- run bookkeeping


def test_project_store_records_the_run(bundle: SnapshotBundle) -> None:
    conn = open_database(":memory:", PROJECT_STORE_SCHEMA)
    try:
        clock = FakeClock(START)
        store = ProjectStore(conn, clock=clock)
        options = RunOptions(command="verify", mode=RunMode.REPLAY, snapshot="s", as_of=AS_OF)
        runtime = Runtime(
            clock=clock,
            sleeper=clock,
            project_root=str(GOLDEN_DIR),
            project_store=store,
            replay=ReplayInput(manifest=bundle.manifest, source=bundle),
        )
        out = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
        runs = store.runs()
        assert len(runs) == 1
        run = runs[0]
        assert run.status == "finished"
        assert run.result_hash == out.result_hash
        assert run.snapshot_id == bundle.manifest.snapshot_id
        assert store.report(run.run_id) == out.report.canonical_json()
        assert [a.path for a in store.inputs()] == [BIB]

        # dry_run writes no project state.
        dry = options.model_copy(update={"dry_run": True})
        run_pipeline((BIB,), config=CiteProofConfig(), options=dry, runtime=runtime)
        assert len(store.runs()) == 1
    finally:
        conn.close()


def test_failed_run_is_marked_failed(tmp_path: Path) -> None:
    conn = open_database(":memory:", PROJECT_STORE_SCHEMA)
    try:
        clock = FakeClock(START)
        store = ProjectStore(conn, clock=clock)
        options = RunOptions(command="verify", mode=RunMode.OFFLINE, as_of=AS_OF)
        runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), project_store=store)
        with pytest.raises(InputError):
            run_pipeline(("missing.bib",), config=CiteProofConfig(), options=options, runtime=runtime)
        assert [r.status for r in store.runs()] == ["failed"]
    finally:
        conn.close()


def test_replay_rejects_a_conflicting_as_of(bundle: SnapshotBundle) -> None:
    clock = FakeClock(START)
    options = RunOptions(command="verify", mode=RunMode.REPLAY, snapshot="s", as_of="2026-01-01")
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(GOLDEN_DIR),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    with pytest.raises(UsageError):
        run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)


def test_replay_needs_its_snapshot() -> None:
    clock = FakeClock(START)
    options = RunOptions(command="verify", mode=RunMode.REPLAY, snapshot="s")
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(GOLDEN_DIR))
    with pytest.raises(UsageError):
        run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)


def test_replay_takes_the_snapshot_date_and_ignores_the_clock(bundle: SnapshotBundle) -> None:
    clock = FakeClock(datetime(2031, 5, 1, tzinfo=UTC))
    options = RunOptions(command="verify", mode=RunMode.REPLAY, snapshot="s", dry_run=True)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(GOLDEN_DIR),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    out = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
    assert out.manifest.as_of_date == AS_OF
    assert out.result.canonical_json() == EXPECTED.read_bytes()


def test_result_does_not_depend_on_the_project_location(bundle: SnapshotBundle, tmp_path: Path) -> None:
    shutil.copy(GOLDEN_DIR / BIB, tmp_path / BIB)
    out = run_replay(bundle, root=tmp_path)
    assert out.result.canonical_json() == EXPECTED.read_bytes()


def test_extract_runs_only_the_front_stages() -> None:
    clock = FakeClock(START)
    options = RunOptions(command="extract", mode=RunMode.OFFLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(GOLDEN_DIR))
    out = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
    assert out.manifest.stages_run == ("ingest", "parse", "normalize")
    assert len(out.result.records) == 40
    assert out.result.verifications == () and out.retrieve is None
    assert out.snapshot.entries == ()


def test_a_command_needing_a_stage_this_build_lacks_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stage that is not provided raises NotImplementedError; the run turns it into a
    typed UsageError that names the stage (never a crash, never a faked result)."""
    from citeproof.errors import UsageError
    from citeproof.pipeline.stages import align as align_stage

    def missing(*_: object, **__: object) -> object:
        raise NotImplementedError("stage 'align' is not implemented yet")

    monkeypatch.setattr(align_stage, "run", missing)
    clock = FakeClock(START)
    options = RunOptions(command="render", mode=RunMode.OFFLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(GOLDEN_DIR))
    with pytest.raises(UsageError, match=r"command 'render' is not available in this build .*'align'"):
        run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
