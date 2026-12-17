"""An engine or official style that was unavailable in a live run is recorded and replayed.

Without this record, a snapshot made without TeX (the browser edition, an install without a
TeX distribution) replayed on a computer with TeX would render with the local bibtex, find no
recorded run and report another reason (or stop with exit 5 under ``--strict``), so the
``result_hash`` would differ between editions.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from citeproof.adapters.sandbox.runner import SandboxStatus
from citeproof.errors import DeterminismViolation
from citeproof.model.document import StyleRef
from citeproof.model.enums import RenderStatus, StyleKind
from citeproof.pipeline.engines import recorded_bst_styles, recorded_missing_bst_styles
from citeproof.render.base import ResolvedStyle, StyleUnavailable
from citeproof.render.bibtex import (
    STATUS_OUTPUT,
    STYLE_LOOKUP_ENGINE,
    STYLE_NAME,
    UNAVAILABLE_VERSION,
    BibtexEngine,
    recorded_unavailable_reason,
    style_lookup_fingerprint,
)
from citeproof.render.styles import BstLookup, StyleResolver
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.integration.render_bibtex.helpers import fake_bibtex, request
from tests.integration.render_csl.helpers import FakeRunner, missing_tool, no_subprocess

T0 = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
NO_BIBTEX = "bibtex not found (TeX Live not installed)"
NO_KPSEWHICH = "kpsewhich is not installed (no TeX installation found)"


class _Clock:
    def now(self) -> datetime:
        return T0


def _entries(builder: SnapshotBuilder) -> tuple[object, ...]:
    return builder.manifest("2026-12-11", tool_version="0.1.0", created_at=T0).entries


# -- bibtex itself unavailable --------------------------------------------------------------------


def test_a_missing_bibtex_is_recorded_as_an_unavailable_run() -> None:
    sink = SnapshotBuilder()
    engine = BibtexEngine(FakeRunner(SandboxStatus.OK), bibtex=missing_tool("bibtex", NO_BIBTEX), sink=sink)
    engine.clock = _Clock()  # type: ignore[assignment]
    out = engine.render_outcome(request())
    assert out.result.status is RenderStatus.UNAVAILABLE and out.result.reason == NO_BIBTEX
    assert out.run is None and out.evidence is None  # the result is the same as before
    (run,) = sink.renders.values()
    assert run.engine.name == "bibtex" and run.engine.version == UNAVAILABLE_VERSION
    assert run.exit_status is None and [name for name, _ in run.outputs] == [STATUS_OUTPUT]
    assert run.fingerprint == engine.fingerprint(request())
    assert recorded_unavailable_reason(run, sink) == NO_BIBTEX
    # not mistaken for a recorded official style
    assert recorded_bst_styles(_entries(sink), sink) == {}  # type: ignore[arg-type]


def test_an_official_style_travels_with_the_unavailable_record() -> None:
    data = b"% plain stand-in\nENTRY {} {} {}\n"
    sha = hashlib.sha256(data).hexdigest()
    official = ResolvedStyle(
        ref=StyleRef(kind=StyleKind.BST, name="plain", sha256=sha, source="kpsewhich"),
        data=data,
        requested="plain",
        location="/texmf/plain.bst",
    )
    sink = SnapshotBuilder()
    engine = BibtexEngine(bibtex=missing_tool("bibtex", NO_BIBTEX), sink=sink)
    assert engine.render(request(official)).reason == NO_BIBTEX
    (run,) = sink.renders.values()
    assert sorted(name for name, _ in run.outputs) == [STATUS_OUTPUT, STYLE_NAME]
    # a replay takes the style from the snapshot, so it finds this record by the same fingerprint
    assert recorded_bst_styles(_entries(sink), sink) == {"plain": data}  # type: ignore[arg-type]
    assert recorded_unavailable_reason(run, sink) == NO_BIBTEX


def test_an_unavailable_sandbox_is_recorded_too() -> None:
    sink = SnapshotBuilder()
    reason = "bubblewrap could not set up the sandbox"
    engine = BibtexEngine(
        FakeRunner(SandboxStatus.UNAVAILABLE, reason=reason), bibtex=fake_bibtex(), sink=sink
    )
    assert engine.render(request()).reason == reason
    (run,) = sink.renders.values()
    assert recorded_unavailable_reason(run, sink) == reason


@pytest.mark.parametrize("strict", [False, True])
def test_the_replay_reuses_the_recorded_unavailable_outcome(
    monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    sink = SnapshotBuilder()
    live = BibtexEngine(FakeRunner(SandboxStatus.OK), bibtex=missing_tool("bibtex", NO_BIBTEX), sink=sink)
    recorded = live.render(request())
    with no_subprocess(monkeypatch):
        # the replaying computer has a working bibtex: the recorded outcome still wins
        replay = BibtexEngine(source=sink, bibtex=fake_bibtex(), strict=strict).render_outcome(request())
    assert replay.result == recorded
    assert replay.replayed and replay.stage_findings == {} and replay.diagnostics == ()


# -- the official style could not be found ---------------------------------------------------------


def _missing_style(name: str = "plain", reason: str = NO_KPSEWHICH) -> StyleUnavailable:
    return StyleUnavailable(ref=StyleRef(kind=StyleKind.BST, name=name, source="kpsewhich"), reason=reason)


def test_a_missing_official_style_is_recorded_and_read_back() -> None:
    sink = SnapshotBuilder()
    engine = BibtexEngine(sink=sink, bibtex=fake_bibtex())
    engine.record_style_unavailable(_missing_style())
    engine.record_style_unavailable(_missing_style("alpha", "BibTeX style 'alpha.bst' is not installed"))
    (first, second) = sorted(sink.renders.values(), key=lambda r: r.engine.detail["style"])
    assert first.engine.name == STYLE_LOOKUP_ENGINE
    assert second.fingerprint == style_lookup_fingerprint("plain")
    assert recorded_missing_bst_styles(_entries(sink), sink) == {  # type: ignore[arg-type]
        "alpha": "BibTeX style 'alpha.bst' is not installed",
        "plain": NO_KPSEWHICH,
    }


def test_only_official_styles_of_live_runs_are_recorded() -> None:
    sink = SnapshotBuilder()
    engine = BibtexEngine(sink=sink, bibtex=fake_bibtex())
    engine.record_style_unavailable(
        StyleUnavailable(ref=StyleRef(kind=StyleKind.BST, name="x", source="plugin"), reason="no plugin")
    )
    engine.record_style_unavailable(
        StyleUnavailable(ref=StyleRef(kind=StyleKind.CSL, name="apa", source="csl-snapshot"), reason="r")
    )
    assert sink.renders == {}
    replaying = BibtexEngine(source=SnapshotBuilder(), sink=sink, bibtex=fake_bibtex())
    replaying.record_style_unavailable(_missing_style())
    assert sink.renders == {}


def test_one_run_cannot_record_two_reasons_for_one_style() -> None:
    sink = SnapshotBuilder()
    engine = BibtexEngine(sink=sink, bibtex=fake_bibtex())
    engine.record_style_unavailable(_missing_style())
    engine.record_style_unavailable(_missing_style())  # the same outcome again is fine
    with pytest.raises(DeterminismViolation):
        engine.record_style_unavailable(_missing_style(reason="other"))


def test_the_resolver_reports_the_recorded_reason_without_asking_kpsewhich() -> None:
    asked: list[str] = []

    def locator(name: str) -> BstLookup:
        asked.append(name)
        return BstLookup(f"/texlive/{name}.bst")

    resolver = StyleResolver(bst_locator=locator, recorded_missing_bst={"plain": NO_KPSEWHICH})
    style = resolver.resolve_bst("plain")
    assert isinstance(style, StyleUnavailable) and style.reason == NO_KPSEWHICH
    assert style.ref.source == "kpsewhich" and asked == []
    # a recorded style file wins over a recorded miss
    both = StyleResolver(
        bst_locator=locator, recorded_bst={"plain": b"% s\n"}, recorded_missing_bst={"plain": NO_KPSEWHICH}
    )
    assert not isinstance(both.resolve_bst("plain"), StyleUnavailable)
