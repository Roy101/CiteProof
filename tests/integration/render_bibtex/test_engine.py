"""The bibtex engine without TeX: status mapping, unavailability, evidence, recording and replay.

A fake runner answers with fixed sandbox results (including real ``.bbl``/``.blg`` bytes), so
these tests run everywhere; the live behaviour is in ``test_live.py``.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from citeproof.adapters.sandbox.runner import SandboxStatus
from citeproof.config.models import RulesConfig
from citeproof.core.diagnostics import render as render_diagnostic
from citeproof.core.rules.engine import run_rules
from citeproof.core.rules.loader import load_rule_text
from citeproof.errors import SnapshotError, SnapshotMissError
from citeproof.model.document import StyleRef
from citeproof.model.enums import EvidenceKind, Outcome, RenderStatus, StyleKind, UnavailableReason
from citeproof.model.render import EngineFinding
from citeproof.model.snapshot import RenderRun, render_fingerprint
from citeproof.render.base import RenderEngine, RenderRequest, ResolvedLocale, ResolvedStyle
from citeproof.render.bibtex import (
    AUX_NAME,
    BBL_NAME,
    BIB_NAME,
    BLG_NAME,
    STATUS_OUTPUT,
    STYLE_NAME,
    BibtexEngine,
    ReplayEngineDiffers,
    decode_bbl_checked,
)
from citeproof.snapshot.recorder import SnapshotBuilder
from citeproof.snapshot.replay import compare_engine
from tests.integration.render_bibtex.helpers import KEYS, SAMPLE, fake_bibtex, fake_bst, records, request
from tests.integration.render_csl.helpers import FakeRunner, NoSandbox, missing_tool, no_subprocess
from tests.unit.rules_engine.helpers import AS_OF, RULES_DIR, document, engine_input, full_registry

BBL = (SAMPLE.parents[3] / "fixtures" / "bbl" / "bibtex" / "IEEEtran.bbl").read_bytes()
BLG_CLEAN = b"This is BibTeX, Version 0.99e (TeX Live 2026)\nDatabase file #1: refs.bib\n"
BLG_WARN = BLG_CLEAN + b"Warning--empty journal in knuth1984\n(There was 1 warning)\n"


def ok_runner(blg: bytes = BLG_CLEAN, stdout: bytes = b"", **extra: object) -> FakeRunner:
    fields: dict[str, object] = {
        "exit_code": 0,
        "stdout": stdout,
        "outputs": ((BBL_NAME, BBL), (BLG_NAME, blg)),
    }
    fields.update(extra)
    return FakeRunner(SandboxStatus.OK, **fields)


def test_engine_satisfies_the_protocol() -> None:
    engine = BibtexEngine(NoSandbox())
    assert isinstance(engine, RenderEngine)
    assert engine.name == "bibtex" and engine.style_kind is StyleKind.BST
    assert engine.suppressed_categories() == ()


def test_missing_bibtex_is_unavailable_without_output() -> None:
    reason = "bibtex not found (TeX Live not installed)"
    fake = ok_runner()
    engine = BibtexEngine(fake, bibtex=missing_tool("bibtex", reason))
    status = engine.probe()
    assert not status.available and status.reason == reason
    out = engine.render_outcome(request())
    assert out.result.status is RenderStatus.UNAVAILABLE
    assert out.result.reason == reason and out.result.entries == () and out.result.engine is None
    assert out.run is None and out.evidence is None and fake.jobs == []


def test_without_an_os_sandbox_a_user_bst_is_refused() -> None:
    engine = BibtexEngine(NoSandbox(), bibtex=fake_bibtex())
    status = engine.probe()
    assert status.available and status.engine is not None
    assert status.engine.isolation == "rlimits-only"
    assert status.engine.detail["sandbox_level"] == "limits-only"
    result = engine.render(request())  # fake_bst() is a user style
    assert result.status is RenderStatus.UNAVAILABLE
    assert result.reason == (
        "a user-supplied .bst style runs only inside an OS sandbox, and none is available "
        "(bubblewrap not installed); --allow-unsandboxed-styles (sandbox.allow_unsandboxed_styles = "
        "true) runs it with resource limits only"
    )
    assert result.engine is None and result.entries == ()


def test_official_and_user_bst_jobs_are_marked() -> None:
    fake = ok_runner()
    engine = BibtexEngine(fake, bibtex=fake_bibtex())
    engine.render(request())
    data = b"ENTRY {} {} {}\n"
    sha = hashlib.sha256(data).hexdigest()
    official = ResolvedStyle(
        ref=StyleRef(kind=StyleKind.BST, name="plain", sha256=sha, source="kpsewhich"),
        data=data,
        requested="plain",
        location="plain.bst",
    )
    engine.render(request(official))
    user_job, official_job = fake.jobs
    assert user_job.untrusted == "a user-supplied .bst style"
    assert official_job.untrusted is None


def test_runner_reporting_unavailable_is_unavailable() -> None:
    fake = FakeRunner(SandboxStatus.UNAVAILABLE, reason="bubblewrap could not set up the sandbox")
    result = BibtexEngine(fake, bibtex=fake_bibtex()).render(request())
    assert result.status is RenderStatus.UNAVAILABLE
    assert result.reason == "bubblewrap could not set up the sandbox"


def test_a_csl_style_is_refused() -> None:
    data = b"<style/>"
    locale_data = b"<locale/>"
    csl = ResolvedStyle(
        ref=StyleRef(kind=StyleKind.CSL, name="x", sha256=hashlib.sha256(data).hexdigest(), source="user"),
        data=data,
        requested="x",
        location="x.csl",
        locale=ResolvedLocale(
            tag="en-US",
            requested="en-US",
            data=locale_data,
            sha256=hashlib.sha256(locale_data).hexdigest(),
            source="test",
        ),
    )
    req = RenderRequest(records=records(), style=csl, cite_keys=KEYS)
    with pytest.raises(ValueError, match="renders bst styles"):
        BibtexEngine(NoSandbox()).render(req)


def test_job_uses_fixed_names_and_no_user_string_on_the_command_line() -> None:
    fake = ok_runner()
    BibtexEngine(fake, bibtex=fake_bibtex()).render(request())
    (job,) = fake.jobs
    assert job.args == ("-terse", "job")
    assert [name for name, _ in job.files] == [AUX_NAME, BIB_NAME, STYLE_NAME]
    assert job.collect == (BBL_NAME, BLG_NAME)
    assert job.error_exit_codes == (2,)
    files = dict(job.files)
    assert files[AUX_NAME] == (
        b"\\relax\n\\citation{vaswani2017}\n\\citation{goedel2020}\n\\citation{knuth1984}\n"
        b"\\bibstyle{style}\n\\bibdata{refs}\n"
    )
    assert files[STYLE_NAME] == fake_bst().data
    assert not any(key in arg for key in KEYS for arg in job.args)


def test_ok_run_decodes_entries_and_records_evidence() -> None:
    sink = SnapshotBuilder()
    engine = BibtexEngine(ok_runner(stdout=b"line one\n\nline two\n"), bibtex=fake_bibtex(), sink=sink)
    out = engine.render_outcome(request())
    result = out.result
    assert result.status is RenderStatus.OK and result.reason is None
    assert [e.key for e in result.entries] == list(KEYS)
    assert [e.label for e in result.entries] == ["[1]", "[2]", "[3]"]
    assert result.engine_messages == ("line one", "line two")
    assert result.engine is not None and result.engine.name == "bibtex"
    assert result.engine.detail["style_sha256"] == fake_bst().ref.sha256
    assert "pylatexenc" in result.engine.detail["input_escape"]
    assert out.evidence is not None and out.run is not None
    assert out.evidence.kind is EvidenceKind.RENDER and out.evidence.outcome is Outcome.FOUND
    assert out.evidence.render_run_id == out.run.run_id and out.evidence.provider == "bibtex"
    assert result.evidence is not None and result.evidence.evidence_id == out.evidence.evidence_id
    run = out.run
    assert run.fingerprint == engine.fingerprint(request())
    assert run.fingerprint == render_fingerprint(
        "bibtex", fake_bst().render_sha256, run.input_sha256, run.options_sha256
    )
    assert [n for n, _ in run.outputs] == sorted([BBL_NAME, BLG_NAME, STATUS_OUTPUT, "stderr", "stdout"])
    assert sink.render(run.fingerprint) == run
    for name, sha in run.outputs:
        assert (
            hashlib.sha256(sink.blob(sha)).hexdigest() == sha == hashlib.sha256(out.outputs[name]).hexdigest()
        )


def test_warnings_give_ok_with_warnings() -> None:
    result = BibtexEngine(ok_runner(BLG_WARN), bibtex=fake_bibtex()).render(request())
    assert result.status is RenderStatus.OK_WITH_WARNINGS
    assert result.findings == (
        EngineFinding(code="bibtex.warning.empty_field", key="knuth1984", field="journal"),
    )


def test_exit_status_two_is_an_error_that_keeps_the_output() -> None:
    blg = BLG_CLEAN + (
        b"`journal' is a missing field, not a string, for entry knuth1984\n"
        b"while executing---line 1983 of file style.bst\n"
    )
    fake = FakeRunner(
        SandboxStatus.ERROR,
        exit_code=2,
        reason="bibtex exited with status 2",
        outputs=((BBL_NAME, BBL), (BLG_NAME, blg)),
    )
    out = BibtexEngine(fake, bibtex=fake_bibtex()).render_outcome(request())
    assert out.result.status is RenderStatus.ERROR
    assert out.result.reason == "bibtex exited with status 2"
    assert [e.key for e in out.result.entries] == list(KEYS)
    assert out.result.findings == (
        EngineFinding(code="bibtex.error.missing_field", key="knuth1984", field="journal", line=1983),
    )
    assert out.evidence is not None and out.evidence.outcome is Outcome.UNAVAILABLE
    assert out.evidence.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_ok_without_bbl_is_an_error() -> None:
    fake = FakeRunner(SandboxStatus.OK, exit_code=0, outputs=((BLG_NAME, BLG_CLEAN),))
    result = BibtexEngine(fake, bibtex=fake_bibtex()).render(request())
    assert result.status is RenderStatus.ERROR and result.reason == "bibtex produced no .bbl file"
    assert result.entries == ()


@pytest.mark.parametrize(
    ("status", "extra", "expected", "why"),
    [
        (
            SandboxStatus.TIMEOUT,
            {"reason": "bibtex exceeded the wall timeout of 3.0 s"},
            RenderStatus.TIMEOUT,
            UnavailableReason.TIMEOUT,
        ),
        (
            SandboxStatus.RESOURCE_LIMIT,
            {"reason": "bibtex hit the fsize resource limit", "limit": "fsize", "signal": 25},
            RenderStatus.RESOURCE_LIMIT,
            UnavailableReason.UNEXPECTED_RESPONSE,
        ),
        (
            SandboxStatus.FATAL,
            {
                "reason": "bibtex exited with status 1",
                "exit_code": 1,
                "outputs": ((BBL_NAME, BBL), (BLG_NAME, b"I couldn't open file name `job.aux'\n")),
            },
            RenderStatus.ERROR,
            UnavailableReason.UNEXPECTED_RESPONSE,
        ),
    ],
)
def test_failures_keep_no_entries(
    status: SandboxStatus, extra: dict[str, object], expected: RenderStatus, why: UnavailableReason
) -> None:
    sink = SnapshotBuilder()
    out = BibtexEngine(FakeRunner(status, **extra), bibtex=fake_bibtex(), sink=sink).render_outcome(request())
    assert out.result.status is expected and out.result.reason == extra["reason"]
    assert out.result.entries == ()
    assert out.evidence is not None and out.evidence.outcome is Outcome.UNAVAILABLE
    assert out.evidence.unavailable_reason is why
    assert out.run is not None and sink.render(out.run.fingerprint) == out.run
    if status is SandboxStatus.FATAL:
        assert out.result.findings == (EngineFinding(code="bibtex.error.fatal"),)


def test_unsafe_cited_key_is_left_out_and_reported() -> None:
    recs = records()
    bad = recs[0].model_copy(update={"key": "bad key"})
    req = RenderRequest(records=(bad, *recs[1:]), style=fake_bst(), cite_keys=("bad key", "goedel2020"))
    fake = ok_runner()
    result = BibtexEngine(fake, bibtex=fake_bibtex()).render(req)
    files = dict(fake.jobs[0].files)
    assert b"bad key" not in files[AUX_NAME] and b"bad key" not in files[BIB_NAME]
    assert b"\\citation{goedel2020}" in files[AUX_NAME]
    assert EngineFinding(code="bibtex.input.unsafe_key", key="bad key") in result.findings
    assert result.status is RenderStatus.OK_WITH_WARNINGS


def test_options_and_input_enter_the_fingerprint() -> None:
    engine = BibtexEngine(ok_runner(), bibtex=fake_bibtex())
    base = engine.fingerprint(request())
    assert engine.fingerprint(request()) == base
    assert engine.fingerprint(request(keys=("knuth1984", "goedel2020"))) != base
    assert engine.fingerprint(request(), macros=(("foo", "{Foo}"),)) != base
    assert engine.fingerprint(request(fake_bst(b"ENTRY {} {} {}\n% other\n"))) != base
    other = BibtexEngine(FakeRunner(SandboxStatus.OK), bibtex=fake_bibtex())
    other.runner.config = other.runner.config.model_copy(update={"max_print_line": 79})
    assert other.fingerprint(request()) != base


# -- replay ----------------------------------------------------------------------------------------


def _recorded() -> tuple[SnapshotBuilder, RenderRun]:
    sink = SnapshotBuilder()
    out = BibtexEngine(ok_runner(BLG_WARN), bibtex=fake_bibtex(), sink=sink).render_outcome(request())
    assert out.run is not None
    return sink, out.run


class _ChangedVersion:
    """A snapshot source whose recorded engine version was modified."""

    def __init__(self, inner: SnapshotBuilder, version: str) -> None:
        self._inner = inner
        self._version = version

    def render(self, fingerprint: str) -> RenderRun | None:
        run = self._inner.render(fingerprint)
        if run is None:
            return None
        fields = run.model_dump(exclude={"run_id"})
        fields["engine"] = run.engine.model_copy(update={"version": self._version})
        return RenderRun.build(**fields)

    def blob(self, sha256: str) -> bytes:
        return self._inner.blob(sha256)


def test_replay_answers_without_starting_a_process(monkeypatch: pytest.MonkeyPatch) -> None:
    sink, run = _recorded()
    live = BibtexEngine(ok_runner(BLG_WARN), bibtex=fake_bibtex()).render_outcome(request())
    with no_subprocess(monkeypatch):
        replay = BibtexEngine(source=sink, bibtex=fake_bibtex()).render_outcome(request())
    assert replay.replayed and not live.replayed
    assert replay.result == live.result
    assert replay.run == run
    assert replay.evidence is not None and live.evidence is not None
    assert replay.evidence.evidence_id == live.evidence.evidence_id and replay.evidence.from_cache
    assert replay.engine_comparison == "same"
    assert replay.stage_findings == {} and replay.diagnostics == ()


def test_replay_without_local_bibtex_still_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    sink, _ = _recorded()
    with no_subprocess(monkeypatch):
        replay = BibtexEngine(
            source=sink, bibtex=missing_tool("bibtex", "bibtex not found (TeX Live not installed)")
        ).render_outcome(request())
    assert replay.result.status is RenderStatus.OK_WITH_WARNINGS
    assert replay.engine_comparison == "missing" and replay.stage_findings == {}


def test_replay_miss_is_unavailable_or_exit_5_when_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    with no_subprocess(monkeypatch):
        result = BibtexEngine(source=SnapshotBuilder(), bibtex=fake_bibtex()).render(request())
        assert result.status is RenderStatus.UNAVAILABLE
        assert result.reason is not None and "snapshot" in result.reason
        with pytest.raises(SnapshotMissError) as exc:
            BibtexEngine(source=SnapshotBuilder(), bibtex=fake_bibtex(), strict=True).render(request())
    assert exc.value.exit_code == 5


def test_modified_recorded_version_differs_lenient_gives_cp_eng_004(monkeypatch: pytest.MonkeyPatch) -> None:
    sink, run = _recorded()
    source = _ChangedVersion(sink, "0.99d")
    changed = source.render(run.fingerprint)
    assert changed is not None
    local = fake_bibtex().engine_info(run.engine.isolation)
    assert compare_engine(changed.engine, local) == "different"
    with no_subprocess(monkeypatch):
        out = BibtexEngine(source=source, bibtex=fake_bibtex()).render_outcome(request())
    assert out.engine_comparison == "different"
    assert out.result.status is RenderStatus.OK_WITH_WARNINGS  # the recorded output is used
    assert out.result.engine is not None and out.result.engine.version == "0.99d"
    (finding,) = out.stage_findings["engine.replay_differs"]
    assert finding.discriminator == "bibtex"
    assert "0.99d" in finding.message_args["detail"] and "0.99e" in finding.message_args["detail"]
    (diag,) = out.diagnostics
    assert diag.code == "engine.replay_differs"
    assert render_diagnostic(diag).startswith("The recorded bibtex (bibtex 0.99d, ")
    # the stage finding becomes a CP-ENG-004 issue in the rule engine
    path = RULES_DIR / "engine-diagnostics.yaml"
    rules = list(load_rule_text(path.read_text(encoding="utf-8"), path.name, full_registry(), builtin=True))
    res = run_rules(
        rules,
        full_registry(),
        engine_input(document=document(stage_findings=dict(out.stage_findings))),
        as_of_date=AS_OF,
        config=RulesConfig(),
    )
    issues = [i for i in res.issues if i.rule_id == "CP-ENG-004"]
    assert len(issues) == 1 and issues[0].discriminator == "bibtex"
    assert "0.99d" in issues[0].message


def test_modified_recorded_version_is_exit_5_when_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    sink, _ = _recorded()
    with no_subprocess(monkeypatch), pytest.raises(ReplayEngineDiffers) as exc:
        BibtexEngine(source=_ChangedVersion(sink, "0.99d"), bibtex=fake_bibtex(), strict=True).render(
            request()
        )
    assert isinstance(exc.value, SnapshotError) and exc.value.exit_code == 5
    assert "0.99d" in str(exc.value)


def test_changed_executable_hash_alone_is_the_same_engine() -> None:
    # The same bibtex release built for another processor architecture has another binary.
    sink, run = _recorded()
    out = BibtexEngine(source=sink, bibtex=fake_bibtex(sha="1" * 64)).render_outcome(request())
    assert out.engine_comparison == "same"
    assert out.stage_findings == {}
    local = fake_bibtex(sha="1" * 64).engine_info(run.engine.isolation)
    assert local is not None and local.executable_sha256 != run.engine.executable_sha256
    assert compare_engine(run.engine, local) == "same"


def test_corrupt_recorded_status_is_an_error(tmp_path: Path) -> None:
    sink, run = _recorded()

    class _BadStatus:
        def render(self, fingerprint: str) -> RenderRun | None:
            return sink.render(fingerprint)

        def blob(self, sha256: str) -> bytes:
            status_sha = dict(run.outputs)[STATUS_OUTPUT]
            return b"not json" if sha256 == status_sha else sink.blob(sha256)

    result = BibtexEngine(source=_BadStatus(), bibtex=fake_bibtex()).render(request())
    assert result.status is RenderStatus.ERROR
    assert result.reason == "the recorded rendering status is unreadable"


def test_invalid_utf8_in_one_bibitem_is_contained() -> None:
    good = "\\bibitem{a2}\nJ.~Nguy\u1ec5n.\n\\newblock \u0110\u1ed5i m\u1edbi.\n\n".encode()
    bad = b"\\bibitem{a1}\n\xe4.~Zhang.\n\\newblock T1.\n\n"
    data = b"\\begin{thebibliography}{1}\n\n" + bad + good + b"\\end{thebibliography}\n"
    entries, invalid = decode_bbl_checked(data)
    assert invalid == ("a1",)
    by_key = {e.key: e for e in entries}
    assert by_key["a1"].text is None
    assert by_key["a2"].text == "J. Nguy\u1ec5n. \u0110\u1ed5i m\u1edbi."
    valid_entries, none = decode_bbl_checked(data.replace(b"\xe4", b"Z"))
    assert none == () and all(e.text for e in valid_entries)
