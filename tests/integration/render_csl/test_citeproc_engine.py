# Typographic quotes and dashes in engine output are the subject matter here.
# ruff: noqa: RUF001
"""The citeproc-py CSL engine: sandboxed subprocess, post-fixes, gap suppression, replay."""

from __future__ import annotations

import json
from pathlib import Path
from typing import ClassVar

import pytest

from citeproof.adapters.sandbox.runner import SandboxStatus
from citeproof.model.enums import Outcome, RenderStatus, StyleKind
from citeproof.render.base import RenderEngine
from citeproof.render.citeproc_py import (
    CITEPROC_MISSING,
    WORKER_SOURCE,
    CiteprocPyEngine,
    known_gap_ids,
    month_terms,
    post_fix_entry,
    word_nocase,
)
from citeproof.render.pandoc import STATUS_OUTPUT
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.integration.render_csl.helpers import (
    KEYS,
    FakeRunner,
    NoSandbox,
    csl_style,
    fake_tool,
    missing_tool,
    no_subprocess,
    request,
    runner,
)

pytestmark = pytest.mark.integration


def test_engine_satisfies_the_protocol_and_declares_the_gaps() -> None:
    engine = CiteprocPyEngine(NoSandbox())
    assert isinstance(engine, RenderEngine)
    assert engine.name == "citeproc_py" and engine.style_kind is StyleKind.CSL
    assert engine.suppressed_categories() == known_gap_ids()


def test_missing_python_or_citeproc_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    no_python = CiteprocPyEngine(FakeRunner(SandboxStatus.OK), python=missing_tool("python", "no python"))
    result = no_python.render(request())
    assert result.status is RenderStatus.UNAVAILABLE and result.reason == "no python"
    assert result.entries == ()
    no_citeproc = CiteprocPyEngine(FakeRunner(SandboxStatus.OK), python=fake_tool("python", "3.12.0"))
    import citeproof.render.citeproc_py as mod

    monkeypatch.setattr(mod, "_citeproc_version", lambda: None)  # simulate a missing package
    status = no_citeproc.probe()
    assert not status.available and status.reason == CITEPROC_MISSING


def test_without_an_os_sandbox_citeproc_py_is_refused() -> None:
    engine = CiteprocPyEngine(NoSandbox(), python=fake_tool("python", "3.12.0"))
    status = engine.probe()
    assert not status.available
    expected = (
        "the citeproc-py fallback renderer runs only inside an OS sandbox, and none is available "
        "(bubblewrap not installed); --allow-unsandboxed-styles (sandbox.allow_unsandboxed_styles = "
        "true) runs it with resource limits only"
    )
    assert status.reason == expected
    result = engine.render(request())
    assert result.status is RenderStatus.UNAVAILABLE and result.reason == expected


def test_allowing_unsandboxed_styles_lets_citeproc_py_run_with_limits_only() -> None:
    engine = CiteprocPyEngine(NoSandbox(allow=True), python=fake_tool("python", "3.12.0"))
    status = engine.probe()
    assert status.available and status.engine is not None
    assert status.engine.isolation == "rlimits-only"
    assert status.engine.detail["sandbox_level"] == "limits-only"


def test_citeproc_py_jobs_are_marked_untrusted() -> None:
    fake = FakeRunner(SandboxStatus.FATAL, exit_code=1, reason="python exited with status 1")
    CiteprocPyEngine(fake, python=fake_tool("python", "3.12.0")).render(request())
    (job,) = fake.jobs
    assert job.untrusted == "the citeproc-py fallback renderer"


def test_job_runs_the_fixed_worker_on_fixed_files() -> None:
    fake = FakeRunner(SandboxStatus.FATAL, exit_code=1, reason="python exited with status 1")
    result = CiteprocPyEngine(fake, python=fake_tool("python", "3.12.0")).render(request())
    (job,) = fake.jobs
    assert job.args == ("-I", "-B", "-c", WORKER_SOURCE)
    names = [n for n, _ in job.files]
    assert names[:2] == ["job.json", "style.csl"]
    assert "locales-en-US.xml" in names
    payload = json.loads(dict(job.files)["job.json"])
    assert payload["ids"] == ["r1", "r2", "r3"] and payload["locale"] == "en-US"
    assert not any(key in dict(job.files)["job.json"].decode() for key in KEYS)
    # a failing worker is an error with a fixed reason, never a substitute rendering
    assert result.status is RenderStatus.ERROR
    assert result.reason == "citeproc-py could not render the style (exit status 1)"
    assert result.entries == () and result.suppressed_categories == known_gap_ids()


def test_non_english_locale_ships_the_fallback_files() -> None:
    from citeproof.render.base import RenderRequest
    from citeproof.render.styles import StyleResolver
    from tests.integration.render_csl.helpers import records

    style = StyleResolver().resolve("csl:apa", locale="de-AT")
    fake = FakeRunner(SandboxStatus.FATAL, exit_code=1)
    req = RenderRequest(records=records(), style=style, cite_keys=KEYS)  # type: ignore[arg-type]
    CiteprocPyEngine(fake, python=fake_tool("python", "3.12.0")).render(req)
    names = [n for n, _ in fake.jobs[0].files]
    assert {"locales-de-AT.xml", "locales-de-DE.xml", "locales-en-US.xml"} <= set(names)


@pytest.mark.parametrize(
    ("status", "extra", "reason"),
    [
        (
            SandboxStatus.TIMEOUT,
            {"reason": "python exceeded the wall timeout of 10.0 s"},
            "citeproc-py exceeded the wall timeout of 10.0 s",
        ),
        (
            SandboxStatus.RESOURCE_LIMIT,
            {"reason": "python hit the fsize resource limit", "limit": "fsize"},
            "citeproc-py hit the fsize resource limit",
        ),
        (
            SandboxStatus.FATAL,
            {"reason": "python was terminated by signal 9", "signal": 9},
            "citeproc-py was terminated by signal 9",
        ),
    ],
)
def test_failure_reasons(status: SandboxStatus, extra: dict[str, object], reason: str) -> None:
    out = CiteprocPyEngine(FakeRunner(status, **extra), python=fake_tool("python", "3.12.0")).render_outcome(
        request()
    )
    assert out.result.reason == reason and out.result.entries == ()
    assert out.evidence is not None and out.evidence.outcome is Outcome.UNAVAILABLE


def test_unreadable_worker_output_is_an_error() -> None:
    fake = FakeRunner(SandboxStatus.OK, exit_code=0, stdout=b"not json")
    result = CiteprocPyEngine(fake, python=fake_tool("python", "3.12.0")).render(request())
    assert result.status is RenderStatus.ERROR and result.reason == "citeproc-py output is unreadable"


def test_worker_warnings_and_missing_items_become_findings() -> None:
    stdout = json.dumps(
        {
            "html": [["r1", "<i>x</i>"]],
            "missing": ["r2"],
            "plain": [["r1", "[1]A. Vaswani, x"]],
            "versions": {},
            "warnings": ["UserWarning: The following arguments for Reference are unsupported: foo", "odd"],
        }
    ).encode()
    fake = FakeRunner(SandboxStatus.OK, exit_code=0, stdout=stdout)
    result = CiteprocPyEngine(fake, python=fake_tool("python", "3.12.0")).render(request())
    assert result.status is RenderStatus.OK_WITH_WARNINGS
    assert [(f.code, f.key) for f in result.findings] == [
        ("citeproc_py.warning.citation_not_found", "goedel2020"),
        ("citeproc_py.warning.other", None),
        ("citeproc_py.warning.unsupported_variable", None),
    ]
    (entry,) = result.entries
    assert entry.key == "vaswani2017" and entry.label == "[1]" and entry.text == "A. Vaswani, x"
    assert entry.latex == "<i>x</i>"


def test_post_fix_entry() -> None:
    months = month_terms(csl_style("nlm-citation-sequence").locale.data)  # type: ignore[union-attr]
    assert "Mar" in months and "March" in months and months.index("March") < months.index("Mar")
    assert post_fix_entry(
        "1.Gödel K. J Mach Learn Res. 2020Mar;21(4):101–15.", split_label=True, months=months
    ) == (
        "1.",
        "Gödel K. J Mach Learn Res. 2020 Mar;21(4):101–15.",
    )
    assert post_fix_entry("[12]A.  B", split_label=True, months=()) == ("[12]", "A. B")
    assert post_fix_entry("[1]A. B", split_label=False, months=()) == (None, "[1]A. B")
    # a year followed by a word that merely starts like a month is left alone
    assert post_fix_entry("2020Marching", split_label=False, months=months) == (None, "2020Marching")


def test_word_nocase() -> None:
    assert word_nocase('On <span class="nocase">B</span>ayesian') == "On Bayesian"
    assert word_nocase('<span class="nocase">BERT</span> and x') == '<span class="nocase">BERT</span> and x'
    assert word_nocase('a <span class="nocase">TCP/IP</span>.') == 'a <span class="nocase">TCP/IP</span>.'


class TestLive:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [pytest.mark.integration, pytest.mark.sandbox]

    def test_ieee_with_post_fixes(self, tmp_path: Path) -> None:
        sink = SnapshotBuilder()
        out = CiteprocPyEngine(runner(tmp_path), sink=sink).render_outcome(request("ieee"))
        result = out.result
        assert result.status is RenderStatus.OK, (result.reason, result.engine_messages)
        assert [e.label for e in result.entries] == ["[1]", "[2]", "[3]"]
        assert result.entries[2].text == "D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984."
        assert result.suppressed_categories == known_gap_ids()
        assert result.engine is not None
        assert result.engine.name == "citeproc_py" and result.engine.version == "0.13.1"
        assert result.engine.isolation == "bwrap"
        assert result.engine.detail["style"] == "ieee"
        assert out.run is not None and sink.render(out.run.fingerprint) == out.run
        assert {n for n, _ in out.run.outputs} == {STATUS_OUTPUT, "stderr", "stdout"}

    def test_nlm_month_and_label_post_fixes(self, tmp_path: Path) -> None:
        result = CiteprocPyEngine(runner(tmp_path)).render(request("nlm-citation-sequence"))
        goedel = next(e for e in result.entries if e.key == "goedel2020")
        assert goedel.label == "2."
        assert goedel.text is not None and goedel.text.startswith("Gödel K, Müller J, O'Brien S.")
        assert "2020 Mar;21(4):101–15." in goedel.text
        assert goedel.latex is not None and "2020Mar" in goedel.latex  # engine output kept verbatim

    def test_case_protection_inside_a_word(self, tmp_path: Path) -> None:
        result = CiteprocPyEngine(runner(tmp_path)).render(request("chicago-author-date"))
        goedel = next(e for e in result.entries if e.key == "goedel2020")
        assert goedel.text is not None and "“On Bayesian Inference for Sorting & Search”." in goedel.text

    def test_rendering_twice_is_identical_and_replay_runs_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sink = SnapshotBuilder()
        engine = CiteprocPyEngine(runner(tmp_path), sink=sink)
        first = engine.render_outcome(request("apa"))
        second = engine.render_outcome(request("apa"))
        assert first.result == second.result and first.outputs == second.outputs
        with no_subprocess(monkeypatch):
            replay = CiteprocPyEngine(source=sink, python=missing_tool("python", "absent")).render_outcome(
                request("apa")
            )
        assert replay.replayed and replay.result == first.result

    def test_edge_entries_render(self, tmp_path: Path) -> None:
        keys = ("waals2021", "roe2019", "doe2018", "web2022")
        result = CiteprocPyEngine(runner(tmp_path)).render(request("apa", keys, "edge.bib"))
        assert result.status in (RenderStatus.OK, RenderStatus.OK_WITH_WARNINGS), result.reason
        texts = {e.key: e.text or "" for e in result.entries}
        assert set(texts) == set(keys)
        assert "BERT" in texts["waals2021"] and "in press" in texts["waals2021"]
