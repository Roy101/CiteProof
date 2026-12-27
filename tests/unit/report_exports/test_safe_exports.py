"""Exports of safe fixes: the corrected ``.bib`` with ``accept_safe``, the diff header naming each
added field, the review list marking written fills, and reports re-stated with the decisions
stored now (``with_decisions``, used by ``?decisions=current``)."""

from __future__ import annotations

import pytest

from citeproof.model.enums import ApprovalState, CorrectionKind
from citeproof.pipeline.stages.corrections import apply_corrections
from citeproof.pipeline.stages.report import file_changes, fill_lines
from citeproof.report.bib_exports import bib_review, corrected_bibs, review_rows, with_decisions
from citeproof.report.diff import ADDED_FIELDS_TITLE, added_fields, diff_report
from tests.unit.report_exports.conftest import Project

pytestmark = [pytest.mark.integration]


def _fills(project: Project) -> list[str]:
    return [
        c.correction_id for c in project.report.result.corrections if c.safe and c.kind is CorrectionKind.FILL
    ]


def test_accept_safe_writes_the_safe_fills_and_nothing_else_proposed(verify_fix: Project) -> None:
    fills = _fills(verify_fix)
    assert fills, "the scenario has safe fills"
    (plain,) = corrected_bibs(
        verify_fix.report, verify_fix.sources(), apply_corrections, approve_autofix=True
    )
    (safe,) = corrected_bibs(
        verify_fix.report, verify_fix.sources(), apply_corrections, approve_autofix=True, accept_safe=True
    )
    assert set(safe.applied) == set(plain.applied) | set(fills)
    (only,) = corrected_bibs(
        verify_fix.report, verify_fix.sources(), apply_corrections, approve_autofix=False, accept_safe=True
    )
    safe_ids = {c.correction_id for c in verify_fix.report.result.corrections if c.safe}
    assert set(only.applied) | {cid for cid, _ in only.skipped} == safe_ids


def test_the_diff_header_names_each_added_field(verify_fix: Project) -> None:
    report = verify_fix.report
    fills = _fills(verify_fix)
    lines = fill_lines(report, fills)
    assert lines[0] == ADDED_FIELDS_TITLE and len(lines) == len(fills) + 1
    by_id = {c.correction_id: c for c in report.result.corrections}
    for cid in fills:
        c = by_id[cid]
        d = c.diffs[0]
        line = f"  {c.key}.{d.field} = {d.after}  (from {d.evidence[0].provider}, evidence {d.evidence[0].evidence_id[:12]})"
        assert line in lines
    # nothing written, no header; a fix is never listed as an added field
    assert added_fields(report.result.corrections, ()) == ()
    fixes = [c.correction_id for c in report.result.corrections if c.kind is CorrectionKind.FIX]
    assert added_fields(report.result.corrections, fixes) == ()
    changes = file_changes(report, verify_fix.sources(), accept_safe=True)
    text = diff_report(changes, report.manifest, notes=lines).decode("utf-8")
    header = text.split("\n--- ", 1)[0]
    assert "# " + ADDED_FIELDS_TITLE in header
    for line in lines[1:]:
        assert "# " + line in header


def test_the_review_list_marks_written_fills(verify_fix: Project) -> None:
    report = verify_fix.report
    fills = _fills(verify_fix)
    rows = {r.record_id: r.reasons for r in review_rows(report, fills)}
    by_id = {c.correction_id: c for c in report.result.corrections}
    for cid in fills:
        reasons = rows[by_id[cid].record_id]
        assert "fill:added" in reasons and "fill:pending" not in reasons
    text = bib_review(report, applied=fills).decode("utf-8")
    for cid in fills:
        d = by_id[cid].diffs[0]
        # a comment cannot hold braces: they are written as parentheses
        value = str(d.after).replace("{", "(").replace("}", ")")
        assert f"added field {d.field} = {value} (from {d.evidence[0].provider}, evidence " in text
    # without them written, the same entries wait for a decision
    pending = {r.record_id: r.reasons for r in review_rows(report, ())}
    for cid in fills:
        assert "fill:pending" in pending[by_id[cid].record_id]


def test_with_decisions_restates_the_report_consistently(verify_fix: Project) -> None:
    report = verify_fix.report
    same = with_decisions(report, {})
    assert same.result.corrections == report.result.corrections
    assert same.result.review_required == report.result.review_required
    assert same.manifest.result_hash == same.result.content_hash() == report.manifest.result_hash
    fills = _fills(verify_fix)
    accepted = with_decisions(report, dict.fromkeys(fills, ApprovalState.APPROVED))
    states = {c.correction_id: c.state for c in accepted.result.corrections}
    assert all(states[cid] is ApprovalState.APPROVED for cid in fills)
    assert accepted.manifest.result_hash == accepted.result.content_hash() != report.manifest.result_hash
    assert accepted.manifest.state.approvals_sha256 != report.manifest.state.approvals_sha256
    # everything but the decisions and what follows from them is unchanged
    assert accepted.result.records == report.result.records
    assert accepted.result.verifications == report.result.verifications
    assert accepted.result.issues == report.result.issues
    (bib,) = corrected_bibs(accepted, verify_fix.sources(), apply_corrections, approve_autofix=False)
    assert set(bib.applied) == set(fills)
