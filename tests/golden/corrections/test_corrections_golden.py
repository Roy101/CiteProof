"""Golden corrections over the ``verify_bib`` scenario (40 entries, every verdict row).

A replay of the committed ``verify_bib`` snapshot with the ``fix`` command plans the
corrections; the golden files are the planned corrections with the review rows
(``expected/corrections.json``) and the bibliography with every planned correction approved
(``expected/refs.corrected.bib``). See ``NOTE.md``. Rewrite with ``CITEPROOF_UPDATE_GOLDEN=1``
and review the diff.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import PROJECT_STORE_SCHEMA, open_database
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.base import canonical_dumps
from citeproof.model.correction import Correction
from citeproof.model.enums import ApprovalState, CorrectionMode, RunMode
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages.corrections import apply_corrections
from citeproof.pipeline.wiring import ReplayInput
from citeproof.snapshot.bundle import SnapshotBundle
from tests.golden.verify_bib.scenario import AS_OF, BIB, GOLDEN_DIR, START, load_bundle
from tests.support.golden import assert_golden

HERE = Path(__file__).resolve().parent
EXPECTED_JSON = HERE / "expected" / "corrections.json"
EXPECTED_BIB = HERE / "expected" / "refs.corrected.bib"
SOURCE_BIB = GOLDEN_DIR / BIB

pytestmark = [pytest.mark.golden, pytest.mark.integration, pytest.mark.slow]


def fix_run(
    bundle: SnapshotBundle, root: Path = GOLDEN_DIR, store: ProjectStore | None = None, *, dry: bool = True
) -> RunOutcome:
    options = RunOptions(
        command="fix",
        mode=RunMode.REPLAY,
        snapshot=bundle.manifest.snapshot_id,
        strict_replay=True,
        as_of=AS_OF,
        dry_run=dry,
    )
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(root),
        project_store=store,
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    return run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)


@pytest.fixture(scope="module")
def bundle() -> SnapshotBundle:
    return load_bundle()


@pytest.fixture(scope="module")
def outcome(bundle: SnapshotBundle) -> RunOutcome:
    return fix_run(bundle)


def view(outcome: RunOutcome) -> dict[str, Any]:
    result = outcome.result
    keys = {r.record_id: r.key for r in result.records}
    return {
        "corrections": [
            {
                "key": c.key,
                "mode": c.mode.value,
                "state": c.state.value,
                "reason": c.reason,
                "correction_id": c.correction_id,
                "diffs": [
                    {
                        "target": keys.get(d.effective_target),
                        "field": d.field,
                        "op": d.op.value,
                        "before": d.before,
                        "after": d.after,
                        "basis": d.basis.value,
                        "rule_id": d.rule_id,
                        "agreeing_lineages": list(d.agreeing_lineages),
                        "evidence": len(d.evidence),
                    }
                    for d in c.diffs
                ],
            }
            for c in sorted(result.corrections, key=lambda c: (c.key or "", c.reason, c.correction_id))
        ],
        "review_required": [{"key": r.key, "reasons": list(r.reasons)} for r in result.review_required],
        "issues_with_fix": sorted(
            f"{i.rule_id} {i.key} {i.field}" for i in result.issues if i.fix is not None
        ),
    }


def approve_all(corrections: tuple[Correction, ...]) -> list[Correction]:
    return [c.model_copy(update={"state": ApprovalState.APPROVED}) for c in corrections]


def corrected(outcome: RunOutcome) -> tuple[bytes, Any]:
    (artifact,) = [a for a in outcome.manifest.inputs if a.path == BIB]
    return _apply(SOURCE_BIB.read_bytes(), outcome, artifact.artifact_id)


def _apply(data: bytes, outcome: RunOutcome, artifact_id: str) -> tuple[bytes, Any]:
    out = apply_corrections(data, approve_all(outcome.result.corrections), artifact_id=artifact_id, path=BIB)
    return out.data, out


class TestCorrectionsGolden:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [pytest.mark.golden]

    def test_expected_corrections(self, outcome: RunOutcome) -> None:
        assert_golden(canonical_dumps(view(outcome)), EXPECTED_JSON)

    def test_expected_corrected_bib(self, outcome: RunOutcome) -> None:
        data, _ = corrected(outcome)
        assert_golden(data, EXPECTED_BIB)

    def test_every_diff_has_evidence_or_a_rule_id(self, outcome: RunOutcome) -> None:
        diffs = [d for c in outcome.result.corrections for d in c.diffs]
        assert diffs
        assert all(d.evidence or d.rule_id for d in diffs)
        # registry values always carry their evidence
        assert all(d.evidence for d in diffs if d.basis.value in ("identifier_lookup", "search_match"))

    def test_corrected_bib_preserves_bytes_outside_edits(self, outcome: RunOutcome) -> None:
        source = SOURCE_BIB.read_bytes()
        data, res = corrected(outcome)
        assert res.applied
        targets = {
            d.effective_target
            for c in outcome.result.corrections
            if c.correction_id in res.applied
            for d in c.diffs
        }
        aid = next(a.artifact_id for a in outcome.manifest.inputs if a.path == BIB)
        before = read_bib(source, artifact_id=aid)
        after = read_bib(data, artifact_id=aid)
        assert not [b for b in after.bib_file.blocks if b.kind == "failed"]
        assert len(before.bib_file.blocks) == len(after.bib_file.blocks)
        for old, new in zip(before.records, after.records, strict=True):
            assert old.key == new.key  # keys, order and count are kept
            if old.record_id not in targets:
                assert old.raw_text == new.raw_text
            else:
                edited = {
                    d.field
                    for c in outcome.result.corrections
                    if c.correction_id in res.applied
                    for d in c.diffs
                    if d.effective_target == old.record_id
                }
                for name, fv in old.fields.items():
                    if name not in edited:
                        assert new.fields[name].raw == fv.raw
        for ob, nb in zip(before.bib_file.blocks, after.bib_file.blocks, strict=True):
            if ob.record_id is None:  # comments, @string, @preamble
                assert source[ob.span.start : ob.span.end] == data[nb.span.start : nb.span.end]

    def test_unresolved_entries_are_kept_and_listed(self, outcome: RunOutcome) -> None:
        data, _ = corrected(outcome)
        keys = {r.key for r in read_bib(data).records}
        review = {r.key: r.reasons for r in outcome.result.review_required}
        assert "verdict:UNRESOLVED" in review["unresolved2019notitle"]
        assert "verdict:LIKELY_FABRICATED" in review["fabricated2019doi"]
        assert {"unresolved2019notitle", "fabricated2019doi", "notchecked"} <= keys
        for c in outcome.result.corrections:
            assert c.key not in ("unresolved2019notitle", "fabricated2019doi", "ren2015faster")

    def test_autofix_only_for_verified_with_corrections(self, outcome: RunOutcome) -> None:
        verdicts = {v.record_id: v.verdict.value for v in outcome.result.verifications}
        auto = [c for c in outcome.result.corrections if c.mode is CorrectionMode.AUTOFIX]
        assert auto
        assert {verdicts[c.record_id] for c in auto} == {"VERIFIED_WITH_CORRECTIONS"}

    def test_two_runs_are_identical(self, bundle: SnapshotBundle, outcome: RunOutcome) -> None:
        assert fix_run(bundle).result_hash == outcome.result_hash


# -- approvals through the project store (ADR-023) -------------------------------------------


def _store() -> tuple[Any, ProjectStore]:
    conn = open_database(":memory:", PROJECT_STORE_SCHEMA)
    return conn, ProjectStore(conn, clock=FakeClock(START))


def _project(tmp: Path, text: bytes) -> Path:
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / BIB).write_bytes(text)
    return tmp


def _by_key_reason(outcome: RunOutcome, key: str, reason: str) -> Correction:
    return next(c for c in outcome.result.corrections if c.key == key and c.reason.startswith(reason))


def test_approval_survives_unrelated_edit_and_orphans_after_value_change(
    tmp_path: Path, bundle: SnapshotBundle, outcome: RunOutcome
) -> None:
    conn, store = _store()
    try:
        target = _by_key_reason(outcome, "shannon1948year", "rule:CP-META-004")
        store.set_approval(target, ApprovalState.APPROVED, note="checked")

        # 1. The stored approval is matched by content identity.
        again = fix_run(bundle, store=store)
        assert _by_key_reason(again, "shannon1948year", "rule:CP-META-004").state is ApprovalState.APPROVED
        assert not [i for i in again.result.issues if i.rule_id == "CP-ENG-003"]

        # 2. An unrelated edit elsewhere (a new comment, another entry's value) keeps it.
        source = SOURCE_BIB.read_bytes()
        edited = source.replace(b"% Golden scenario", b"% Edited header.\n% Golden scenario", 1)
        assert edited != source
        moved = fix_run(bundle, root=_project(tmp_path / "edited", edited), store=store)
        kept = _by_key_reason(moved, "shannon1948year", "rule:CP-META-004")
        assert kept.correction_id == target.correction_id
        assert kept.state is ApprovalState.APPROVED

        # 3. A changed value gives a new identity: the approval is orphaned (CP-ENG-003).
        changed_bytes = _change_year_delimiters(source)
        changed = fix_run(bundle, root=_project(tmp_path / "changed", changed_bytes), store=store)
        new = _by_key_reason(changed, "shannon1948year", "rule:CP-META-004")
        assert new.correction_id != target.correction_id
        assert new.state is ApprovalState.PROPOSED
        orphan = [i for i in changed.result.issues if i.rule_id == "CP-ENG-003"]
        assert len(orphan) == 1
        assert target.correction_id[:12] in orphan[0].message
        assert changed.result.rule_applicability  # the rule pass ran again with the finding
    finally:
        conn.close()


def _change_year_delimiters(source: bytes) -> bytes:
    """``shannon1948year``'s ``year = {1949}`` written as ``year = 1949``: the same value to a
    registry, a different ``before`` for the correction."""
    text = source.decode()
    start = text.index("@article{shannon1948year")
    end = text.index("\n}", start)
    entry = text[start:end]
    assert "{1949}" in entry
    return (text[:start] + entry.replace("{1949}", "1949", 1) + text[end:]).encode()


def test_corrected_output_of_an_edited_copy(tmp_path: Path, bundle: SnapshotBundle) -> None:
    """The writer works on the user's current bytes: a copy with a different header still gets
    every planned correction, and the header survives."""
    source = SOURCE_BIB.read_bytes()
    edited = b"% local note\n" + source
    root = _project(tmp_path / "copy", edited)
    out = fix_run(bundle, root=root)
    aid = next(a.artifact_id for a in out.manifest.inputs if a.path == BIB)
    data, res = _apply(edited, out, aid)
    assert data.startswith(b"% local note\n")
    assert res.applied
    shutil.rmtree(root)
