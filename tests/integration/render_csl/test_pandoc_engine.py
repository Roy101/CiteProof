# Typographic quotes and dashes in engine output are the subject matter here.
# ruff: noqa: RUF001
"""The pandoc CSL engine: sandboxed rendering, evidence, snapshot recording and replay."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import ClassVar

import pytest

from citeproof.adapters.sandbox.runner import SandboxStatus
from citeproof.model.base import canonical_dumps
from citeproof.model.document import StyleRef
from citeproof.model.enums import EvidenceKind, Outcome, RenderStatus, StyleKind, UnavailableReason
from citeproof.model.snapshot import render_fingerprint
from citeproof.render.base import RenderEngine, RenderRequest, ResolvedLocale, ResolvedStyle
from citeproof.render.pandoc import STATUS_OUTPUT, PandocEngine
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.integration.render_csl.helpers import (
    KEYS,
    FakeRunner,
    NoSandbox,
    csl_style,
    fake_tool,
    missing_tool,
    no_subprocess,
    records,
    request,
    runner,
)

engine_marks = [pytest.mark.integration, pytest.mark.sandbox, pytest.mark.pandoc]

#: pandoc 3.9 output for the docs/research/09 items (docs/research/09 section 5.3), label + text.
NOTE_IEEE = (
    "[1] A. Vaswani et al., “Attention is all you need,” in Advances in Neural Information Processing "
    "Systems, Red Hook, NY: Curran Associates, Inc., 2017, pp. 5998–6008.",
    "[2] K. Gödel, J. Müller, and S. O’Brien, “On Bayesian inference for sorting & search,” J. Mach. Learn. "
    "Res., vol. 21, no. 4, pp. 101–115, Mar. 2020, doi: 10.1007/978-3-030-00000-0_7.",
    "[3] D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984.",
)


def test_pandoc_engine_satisfies_the_protocol() -> None:
    engine = PandocEngine(NoSandbox())
    assert isinstance(engine, RenderEngine)
    assert engine.name == "pandoc" and engine.style_kind is StyleKind.CSL
    assert engine.suppressed_categories() == ()


@pytest.mark.integration
def test_missing_pandoc_is_unavailable_without_output() -> None:
    reason = "pandoc not installed (neither on PATH nor pypandoc_binary)"
    engine = PandocEngine(FakeRunner(SandboxStatus.OK), pandoc=missing_tool("pandoc", reason))
    status = engine.probe()
    assert not status.available and status.reason == reason
    result = engine.render(request())
    assert result.status is RenderStatus.UNAVAILABLE
    assert result.reason == reason and result.entries == () and result.engine is None


@pytest.mark.integration
def test_missing_bubblewrap_runs_pandoc_with_limits_only() -> None:
    """pandoc renders official and user CSL styles at every level (it runs with --sandbox)."""
    engine = PandocEngine(NoSandbox(), pandoc=fake_tool("pandoc", "3.9"))
    status = engine.probe()
    assert status.available and status.engine is not None
    assert status.engine.isolation == "rlimits-only"
    assert status.engine.detail["sandbox_level"] == "limits-only"
    assert engine.untrusted is None


@pytest.mark.integration
def test_a_bst_style_is_refused() -> None:
    bst = ResolvedStyle(
        ref=StyleRef(
            kind=StyleKind.BST, name="plain", sha256=hashlib.sha256(b"x").hexdigest(), source="kpsewhich"
        ),
        data=b"x",
        requested="plain",
        location="plain.bst",
    )
    req = RenderRequest(records=records(), style=bst, cite_keys=KEYS)
    with pytest.raises(ValueError, match="renders csl styles"):
        PandocEngine(NoSandbox()).render(req)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("status", "extra", "expected", "outcome", "why"),
    [
        (
            SandboxStatus.TIMEOUT,
            {"reason": "pandoc exceeded the wall timeout of 10.0 s"},
            RenderStatus.TIMEOUT,
            Outcome.UNAVAILABLE,
            UnavailableReason.TIMEOUT,
        ),
        (
            SandboxStatus.RESOURCE_LIMIT,
            {"reason": "pandoc hit the cpu resource limit", "limit": "cpu"},
            RenderStatus.RESOURCE_LIMIT,
            Outcome.UNAVAILABLE,
            UnavailableReason.UNEXPECTED_RESPONSE,
        ),
        (
            SandboxStatus.FATAL,
            {"reason": "pandoc exited with status 83", "exit_code": 83, "stderr": b"Error parsing\n"},
            RenderStatus.ERROR,
            Outcome.UNAVAILABLE,
            UnavailableReason.UNEXPECTED_RESPONSE,
        ),
    ],
)
def test_failure_statuses_map_and_keep_no_output(
    status: SandboxStatus, extra: dict[str, object], expected: RenderStatus, outcome: Outcome, why: object
) -> None:
    fake = FakeRunner(status, **extra)
    sink = SnapshotBuilder()
    out = PandocEngine(fake, pandoc=fake_tool("pandoc", "3.9"), sink=sink).render_outcome(request())
    result = out.result
    assert result.status is expected
    assert result.reason == extra["reason"]
    assert result.entries == ()
    assert result.engine is not None and result.engine.name == "pandoc"
    assert out.evidence is not None and out.evidence.outcome is outcome
    assert out.evidence.unavailable_reason is why
    assert out.run is not None and sink.render(out.run.fingerprint) == out.run
    assert result.evidence is not None and result.evidence.evidence_id == out.evidence.evidence_id


@pytest.mark.integration
def test_ok_without_output_file_is_an_error() -> None:
    fake = FakeRunner(SandboxStatus.OK, exit_code=0)
    result = PandocEngine(fake, pandoc=fake_tool("pandoc", "3.9")).render(request())
    assert result.status is RenderStatus.ERROR and result.reason == "pandoc produced no output"


@pytest.mark.integration
def test_job_uses_fixed_file_names_and_no_keys_on_the_command_line() -> None:
    fake = FakeRunner(SandboxStatus.OK, exit_code=0)
    PandocEngine(fake, pandoc=fake_tool("pandoc", "3.9")).render(request())
    (job,) = fake.jobs
    assert [name for name, _ in job.files] == ["doc.md", "refs.json", "style.csl"]
    assert "--sandbox" in job.args and "--citeproc" in job.args
    assert not any(key in arg for key in KEYS for arg in job.args)
    doc = dict(job.files)["doc.md"].decode()
    assert "[@r1] [@r2] [@r3]" in doc and "lang: en-US" in doc
    refs = json.loads(dict(job.files)["refs.json"])
    assert [item["id"] for item in refs] == ["r1", "r2", "r3"]
    assert not any(key in dict(job.files)["refs.json"].decode() for key in KEYS)


class TestLive:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = engine_marks

    def test_ieee_matches_the_research_note(self, tmp_path: Path) -> None:
        sink = SnapshotBuilder()
        out = PandocEngine(runner(tmp_path), sink=sink).render_outcome(request("ieee"))
        result = out.result
        assert result.status is RenderStatus.OK, result.reason
        assert tuple(f"{e.label} {e.text}" for e in result.entries) == NOTE_IEEE
        assert [e.key for e in result.entries] == list(KEYS)
        # engine identity, style and locale hashes are recorded
        assert result.engine is not None and result.engine.name == "pandoc"
        assert result.engine.isolation == "bwrap"
        style = csl_style("ieee")
        assert style.locale is not None
        assert result.engine.detail["style_sha256"] == style.ref.sha256
        assert result.engine.detail["locale_sha256"] == style.locale.sha256
        assert result.engine.detail["locale_mode"] == "inline"
        # evidence and run
        assert out.evidence is not None and out.run is not None
        assert out.evidence.kind is EvidenceKind.RENDER and out.evidence.render_run_id == out.run.run_id
        assert out.evidence.outcome is Outcome.FOUND
        assert result.evidence is not None and result.evidence.evidence_id == out.evidence.evidence_id
        assert out.evidence.expected_id() == out.evidence.evidence_id
        run = out.run
        assert run.style_sha256 == style.render_sha256 and run.exit_status == 0
        assert run.fingerprint == render_fingerprint(
            "pandoc", run.style_sha256, run.input_sha256, run.options_sha256
        )
        assert [n for n, _ in run.outputs] == sorted(["out.html", STATUS_OUTPUT, "stderr", "stdout"])
        assert sink.render(run.fingerprint) == run
        for name, sha in run.outputs:
            assert hashlib.sha256(sink.blob(sha)).hexdigest() == sha
            assert out.outputs[name] == sink.blob(sha)

    def test_rendering_twice_is_identical(self, tmp_path: Path) -> None:
        engine = PandocEngine(runner(tmp_path))
        first = engine.render_outcome(request("apa"))
        second = engine.render_outcome(request("apa"))
        assert first.result == second.result
        assert first.outputs == second.outputs
        assert first.run is not None and second.run is not None
        assert first.run.run_id == second.run.run_id
        assert canonical_dumps(first.result.model_dump(mode="json")) == canonical_dumps(
            second.result.model_dump(mode="json")
        )

    def test_replay_answers_without_running_pandoc(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sink = SnapshotBuilder()
        live = PandocEngine(runner(tmp_path), sink=sink).render_outcome(request("nlm-citation-sequence"))
        with no_subprocess(monkeypatch):
            replay = PandocEngine(source=sink, pandoc=missing_tool("pandoc", "absent")).render_outcome(
                request("nlm-citation-sequence")
            )
        assert replay.replayed and not live.replayed
        assert replay.result == live.result
        assert replay.evidence is not None and live.evidence is not None
        assert replay.evidence.evidence_id == live.evidence.evidence_id
        assert replay.evidence.from_cache

    def test_replay_miss_is_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with no_subprocess(monkeypatch):
            result = PandocEngine(source=SnapshotBuilder()).render(request("ieee"))
        assert result.status is RenderStatus.UNAVAILABLE
        assert result.reason is not None and "snapshot" in result.reason

    def test_the_pinned_locale_is_what_pandoc_uses(self, tmp_path: Path) -> None:
        style = csl_style("ieee")
        assert style.locale is not None
        changed = style.locale.data.replace(
            b'<term name="and">and</term>', b'<term name="and">und-pinned</term>'
        )
        assert changed != style.locale.data
        locale = ResolvedLocale(
            tag=style.locale.tag,
            requested=style.locale.requested,
            data=changed,
            sha256=hashlib.sha256(changed).hexdigest(),
            source="test",
        )
        custom = ResolvedStyle(
            ref=style.ref,
            data=style.data,
            requested=style.requested,
            location=style.location,
            locale=locale,
        )
        req = RenderRequest(records=records(), style=custom, cite_keys=KEYS)
        result = PandocEngine(runner(tmp_path)).render(req)
        goedel = next(e for e in result.entries if e.key == "goedel2020")
        assert goedel.text is not None and "Müller, und-pinned S. O’Brien" in goedel.text

    def test_edge_entries_render(self, tmp_path: Path) -> None:
        keys = ("waals2021", "roe2019", "doe2018", "web2022")
        result = PandocEngine(runner(tmp_path)).render(request("apa", keys, "edge.bib"))
        assert result.status is RenderStatus.OK, (result.reason, result.engine_messages)
        texts = {e.key: e.text or "" for e in result.entries}
        assert set(texts) == set(keys)
        assert "van der Waals" in texts["waals2021"] and "in press" in texts["waals2021"]
        assert "BERT" in texts["waals2021"] and "TCP/IP" in texts["waals2021"]
        assert "Example University" in texts["roe2019"]

    def test_invalid_style_is_an_error_with_evidence(self, tmp_path: Path) -> None:
        style = csl_style("ieee")
        broken = style.data.replace(b"<bibliography", b"<bibliographyx", 1)
        sha = hashlib.sha256(broken).hexdigest()
        bad = ResolvedStyle(
            ref=StyleRef(kind=StyleKind.CSL, name="broken", sha256=sha, source="user"),
            data=broken,
            requested="broken",
            location="broken.csl",
            locale=style.locale,
        )
        req = RenderRequest(records=records(), style=bad, cite_keys=KEYS)
        result = PandocEngine(runner(tmp_path)).render(req)
        assert result.status is RenderStatus.ERROR
        assert result.reason is not None and result.reason.startswith("pandoc exited with status")
        assert result.entries == () and result.evidence is not None
