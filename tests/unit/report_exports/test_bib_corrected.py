"""``bib-corrected``: accepted corrections written through the span writer into the input bytes."""

from __future__ import annotations

from collections.abc import Iterable

import pytest

from citeproof.core.corrections.planner import select_applicable
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.correction import Correction
from citeproof.model.enums import ApprovalState, CorrectionMode, Verdict
from citeproof.pipeline.stages.corrections import AppliedCorrections, apply_corrections
from citeproof.report.bib_exports import (
    CorrectedBib,
    corrected_bibs,
    corrected_name,
    export_files,
)
from tests.unit.report_exports.conftest import CORRECTIONS_GOLDEN, Project, with_result

pytestmark = [pytest.mark.integration]

#: Verdicts of entries whose publication was not identified.
UNIDENTIFIED = {
    Verdict.UNRESOLVED,
    Verdict.UNVERIFIED,
    Verdict.LIKELY_FABRICATED,
    Verdict.AMBIGUOUS,
    Verdict.HYBRID_SUSPECTED,
    Verdict.NOT_CHECKED,
}


def _approve_all(project: Project) -> Project:
    approved = tuple(
        c.model_copy(update={"state": ApprovalState.APPROVED}) for c in project.report.result.corrections
    )
    report = with_result(project.report, corrections=approved)
    return Project(report, project.root)


def _single(project: Project, *, approve_autofix: bool = True) -> CorrectedBib:
    (bib,) = corrected_bibs(
        project.report, project.sources(), apply_corrections, approve_autofix=approve_autofix
    )
    return bib


def test_corrected_name() -> None:
    assert corrected_name("refs.bib") == "refs.corrected.bib"
    assert corrected_name("lib/main.bib") == "lib/main.corrected.bib"
    assert corrected_name("refs") == "refs.corrected.bib"
    assert corrected_name("a.b/refs.BIB") == "a.b/refs.corrected.BIB"


def test_autofix_corrections_are_written_by_default(verify_fix: Project) -> None:
    corrections = verify_fix.report.result.corrections
    autofix = {c.correction_id for c in corrections if c.mode is CorrectionMode.AUTOFIX}
    assert autofix, "the scenario has autofix corrections"
    bib = _single(verify_fix)
    assert bib.name == "refs.corrected.bib"
    assert set(bib.applied) | {cid for cid, _ in bib.skipped} == autofix
    assert bib.applied and bib.changed
    expected = apply_corrections(
        verify_fix.sources()[bib.artifact_id],
        corrections,
        artifact_id=bib.artifact_id,
        path="refs.bib",
        approve_autofix=True,
    )
    assert bib.data == expected.data


def test_without_autofix_consent_nothing_proposed_is_written(verify_fix: Project) -> None:
    bib = _single(verify_fix, approve_autofix=False)
    assert bib.applied == () and bib.skipped == ()
    assert bib.data == verify_fix.sources()[bib.artifact_id]
    assert not bib.changed


def test_approved_corrections_match_the_corrections_golden(verify_fix: Project) -> None:
    approved = _approve_all(verify_fix)
    bib = _single(approved, approve_autofix=False)
    assert bib.data == CORRECTIONS_GOLDEN.read_bytes()
    assert set(bib.applied) == {
        c.correction_id for c in select_applicable(approved.report.result.corrections)
    } - {cid for cid, _ in bib.skipped}


def test_rejected_autofix_is_not_written(verify_fix: Project) -> None:
    corrections = tuple(
        c.model_copy(update={"state": ApprovalState.REJECTED}) if c.mode is CorrectionMode.AUTOFIX else c
        for c in verify_fix.report.result.corrections
    )
    report = with_result(verify_fix.report, corrections=corrections)
    (bib,) = corrected_bibs(report, verify_fix.sources(), apply_corrections)
    assert bib.applied == ()
    assert bib.data == verify_fix.sources()[bib.artifact_id]


def test_corrected_output_reparses_without_failed_blocks(verify_fix: Project) -> None:
    for project in (verify_fix, _approve_all(verify_fix)):
        bib = _single(project)
        read = read_bib(bib.data, artifact_id=bib.artifact_id, path=bib.name)
        assert [b for b in read.bib_file.blocks if b.kind == "failed"] == []
        before = read_bib(project.sources()[bib.artifact_id], artifact_id=bib.artifact_id)
        assert [r.key for r in read.records] == [r.key for r in before.records]


def test_unresolved_entries_are_unchanged(verify_fix: Project) -> None:
    """Every entry whose publication was not identified keeps its exact bytes, even with every
    planned correction approved; no correction targets an UNRESOLVED entry at all."""
    approved = _approve_all(verify_fix)
    bib = _single(approved)
    result = approved.report.result
    verdicts = {v.record_id: v.verdict for v in result.verifications}
    targeted = {d.effective_target for c in result.corrections for d in c.diffs}
    unresolved = [r for r in result.records if verdicts.get(r.record_id) is Verdict.UNRESOLVED]
    assert unresolved, "the scenario has an UNRESOLVED entry"
    assert not {r.record_id for r in unresolved} & targeted
    unidentified = [
        r for r in result.records if verdicts.get(r.record_id) in UNIDENTIFIED and r.record_id not in targeted
    ]
    assert len(unidentified) >= len(unresolved)
    after = {r.ordinal: r for r in read_bib(bib.data, artifact_id=bib.artifact_id).records}
    for record in unidentified:
        assert record.raw_text.encode("utf-8") in bib.data
        assert after[record.ordinal].raw_text == record.raw_text
        assert after[record.ordinal].key == record.key


def test_stale_or_missing_bytes_are_refused(verify_fix: Project) -> None:
    sources = verify_fix.sources()
    (artifact_id,) = sources
    with pytest.raises(ValueError, match="changed after the run"):
        corrected_bibs(verify_fix.report, {artifact_id: sources[artifact_id] + b"\n"}, apply_corrections)
    with pytest.raises(ValueError, match=r"bytes of refs\.bib"):
        corrected_bibs(verify_fix.report, {}, apply_corrections)


def test_writer_receives_the_run_and_consent(verify_fix: Project) -> None:
    calls: list[tuple[str, str | None, bool, int]] = []

    def writer(
        data: bytes,
        corrections: Iterable[Correction],
        *,
        artifact_id: str,
        path: str | None = None,
        approve_autofix: bool = False,
        accept_safe: bool = False,
    ) -> AppliedCorrections:
        assert not accept_safe
        calls.append((artifact_id, path, approve_autofix, len(tuple(corrections))))
        return AppliedCorrections(data=data, applied=(), skipped=())

    corrected_bibs(verify_fix.report, verify_fix.sources(), writer, approve_autofix=False)
    (artifact,) = verify_fix.report.manifest.inputs
    assert calls == [(artifact.artifact_id, "refs.bib", False, len(verify_fix.report.result.corrections))]


def test_non_bib_inputs_are_not_rewritten(latex_planted: Project) -> None:
    bibs = corrected_bibs(latex_planted.report, latex_planted.sources(), apply_corrections)
    assert [b.path for b in bibs] == ["refs.bib"]
    # the planted run only proposes suggestions: nothing is written without approval
    assert bibs[0].data == (latex_planted.root / "refs.bib").read_bytes()


def test_export_files_bib_corrected(verify_fix: Project) -> None:
    files = export_files(
        verify_fix.report, ["bib-corrected"], sources=verify_fix.sources(), writer=apply_corrections
    )
    assert list(files) == ["refs.corrected.bib"]
    assert files["refs.corrected.bib"] == _single(verify_fix).data
    with pytest.raises(ValueError, match="span writer"):
        export_files(verify_fix.report, ["bib-corrected"])
    with pytest.raises(ValueError, match="unknown export kind"):
        export_files(verify_fix.report, ["bib-everything"])
