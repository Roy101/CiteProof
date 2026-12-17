"""CSL engine choice: pandoc first, citeproc-py as fallback, unavailable with neither."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import ClassVar

import pytest

from citeproof.adapters.sandbox.runner import SandboxStatus
from citeproof.model.document import StyleRef
from citeproof.model.enums import RenderStatus, StyleKind
from citeproof.render.base import RenderEngine, RenderRequest, ResolvedStyle
from citeproof.render.citeproc_py import CiteprocPyEngine, CslRenderer, known_gap_ids
from citeproof.render.pandoc import PandocEngine
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.integration.render_csl.helpers import (
    KEYS,
    FakeRunner,
    fake_tool,
    missing_tool,
    no_subprocess,
    records,
    request,
    runner,
)

pytestmark = pytest.mark.integration

PANDOC_MISSING = "pandoc not installed (neither on PATH nor pypandoc_binary)"


def _engines(runner_: FakeRunner, *, pandoc: bool, python: bool) -> tuple[PandocEngine, CiteprocPyEngine]:
    p = PandocEngine(
        runner_, pandoc=fake_tool("pandoc", "3.9") if pandoc else missing_tool("pandoc", PANDOC_MISSING)
    )
    c = CiteprocPyEngine(
        runner_,
        python=fake_tool("python", "3.12.0")
        if python
        else missing_tool("python", "the Python interpreter path is unknown"),
    )
    return p, c


def test_renderer_satisfies_the_protocol() -> None:
    renderer = CslRenderer(_engines(FakeRunner(SandboxStatus.FATAL), pandoc=True, python=True))
    assert isinstance(renderer, RenderEngine)
    assert renderer.style_kind is StyleKind.CSL


def test_pandoc_is_preferred_when_available() -> None:
    fake = FakeRunner(SandboxStatus.FATAL, exit_code=2, reason="pandoc exited with status 2")
    renderer = CslRenderer(_engines(fake, pandoc=True, python=True))
    chosen = renderer.probe().engine
    assert chosen is not None and chosen.name == "pandoc"
    result = renderer.render(request())
    assert result.engine is not None and result.engine.name == "pandoc"
    assert renderer.suppressed_categories() == ()
    # pandoc failed: that is reported, never replaced by the fallback engine
    assert result.status is RenderStatus.ERROR and len(fake.jobs) == 1
    assert fake.jobs[0].engine.name == "pandoc"


def test_citeproc_py_is_the_fallback() -> None:
    fake = FakeRunner(SandboxStatus.FATAL, exit_code=1)
    renderer = CslRenderer(_engines(fake, pandoc=False, python=True))
    result = renderer.render(request())
    assert result.engine is not None and result.engine.name == "citeproc_py"
    assert result.suppressed_categories == known_gap_ids()
    assert renderer.suppressed_categories() == known_gap_ids()


def test_engine_order_is_configurable() -> None:
    fake = FakeRunner(SandboxStatus.FATAL, exit_code=1)
    p, c = _engines(fake, pandoc=True, python=True)
    result = CslRenderer((c, p)).render(request())
    assert result.engine is not None and result.engine.name == "citeproc_py"
    with pytest.raises(ValueError, match="unknown CSL engine"):
        CslRenderer(order=("pandoc", "citeproc-js"))
    with pytest.raises(ValueError):
        CslRenderer(())


def test_both_engines_missing_is_unavailable_with_reasons_and_no_output() -> None:
    renderer = CslRenderer(_engines(FakeRunner(SandboxStatus.OK), pandoc=False, python=False))
    status = renderer.probe()
    assert not status.available
    result = renderer.render(request())
    assert result.status is RenderStatus.UNAVAILABLE
    assert result.entries == () and result.engine is None and result.evidence is None
    assert result.reason == (
        "no CSL engine is available (pandoc: " + PANDOC_MISSING + "; "
        "citeproc_py: the Python interpreter path is unknown)"
    )
    assert renderer.suppressed_categories() == ()


def test_a_csl_rendering_is_never_presented_as_bst_output() -> None:
    bst = ResolvedStyle(
        ref=StyleRef(
            kind=StyleKind.BST, name="IEEEtran", sha256=hashlib.sha256(b"x").hexdigest(), source="kpsewhich"
        ),
        data=b"x",
        requested="IEEEtran",
        location="IEEEtran.bst",
    )
    renderer = CslRenderer(_engines(FakeRunner(SandboxStatus.OK), pandoc=True, python=True))
    with pytest.raises(ValueError):
        renderer.render(RenderRequest(records=records(), style=bst, cite_keys=KEYS))


class TestLive:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [
        pytest.mark.integration,
        pytest.mark.sandbox,
        pytest.mark.pandoc,
    ]

    def test_default_renderer_uses_pandoc_and_replays_the_recorded_engine(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sink = SnapshotBuilder()
        live = CslRenderer(runner=runner(tmp_path), sink=sink).render_outcome(request("ieee"))
        assert live.result.engine is not None and live.result.engine.name == "pandoc"
        assert live.result.status is RenderStatus.OK
        with no_subprocess(monkeypatch):
            replay = CslRenderer(source=sink).render_outcome(request("ieee"))
        assert replay.replayed and replay.result == live.result

    def test_replay_finds_a_fallback_rendering(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        sink = SnapshotBuilder()
        r = runner(tmp_path)
        engines = (
            PandocEngine(r, pandoc=missing_tool("pandoc", PANDOC_MISSING), sink=sink),
            CiteprocPyEngine(r, sink=sink),
        )
        live = CslRenderer(engines).render_outcome(request("apa"))
        assert live.result.engine is not None and live.result.engine.name == "citeproc_py"
        with no_subprocess(monkeypatch):
            replay = CslRenderer(source=sink).render_outcome(request("apa"))
            assert replay.result == live.result
            miss = CslRenderer(source=sink).render(request("ieee"))
        assert miss.status is RenderStatus.UNAVAILABLE and miss.reason is not None
        assert "snapshot" in miss.reason


@pytest.mark.slow
@pytest.mark.sandbox
@pytest.mark.pandoc
def test_renderings_do_not_depend_on_the_hash_seed() -> None:
    from tests.support.processes import assert_seed_independent, run_callable

    assert_seed_independent(run_callable("tests.integration.render_csl.helpers:seed_probe"))
