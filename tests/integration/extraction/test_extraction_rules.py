"""Rules CP-EXT-001..003 (``extraction-uncertainty.yaml``) over aligned documents: each fires on
a positive fixture and stays silent on a negative one."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from citeproof.config.models import MatchingConfig
from citeproof.core.consistency.alignment import align_records
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.context import build_engine_input, ctx_facts
from citeproof.core.rules.engine import run_rules
from citeproof.core.rules.loader import RuleSource, load_rules
from citeproof.model.document import Document, InputArtifact
from citeproof.model.enums import Confidence, InputFormat, InputRole, RecordSourceFormat
from citeproof.model.issue import Issue
from citeproof.model.record import BibRecord
from citeproof.pipeline.stages.align import AlignOut
from citeproof.pipeline.stages.parse import ParseOut
from tests.integration.extraction.helpers import (
    AS_OF,
    PDF_ID,
    ROOT,
    Front,
    corpus_project,
    normalized,
    record,
    run_front,
    scratch_dir,
)

pytestmark = pytest.mark.integration

PACK = ROOT / "src" / "citeproof" / "data" / "rules" / "extraction-uncertainty.yaml"


def run_pack(front: Front) -> list[Issue]:
    registry = builtin_registry()
    rules = load_rules(
        [RuleSource(name="builtin:rules/extraction-uncertainty.yaml", text=PACK.read_text(), builtin=True)],
        registry,
    )
    doc = front.document
    engine_input = build_engine_input(
        doc,
        ctx_facts(AS_OF, input_formats=[a.format.value for a in doc.artifacts]),
        stage_findings=front.aligned.findings,
    )
    return list(run_rules(rules.rules, registry, engine_input, as_of_date=AS_OF).issues)


def by_rule(issues: list[Issue], rule_id: str) -> list[Issue]:
    return [i for i in issues if i.rule_id == rule_id]


def project(name: str, extensions: tuple[str, ...]) -> tuple[Path, list[str]]:
    tmp = scratch_dir("citeproof-rules-")
    return tmp, corpus_project(tmp, name, extensions)


# -- CP-EXT-001 -------------------------------------------------------------------------------------


def test_low_confidence_pdf_references_are_reported() -> None:
    front = run_front(*project("chicago", ("pdf",)))
    issues = by_rule(run_pack(front), "CP-EXT-001")
    low = [
        r
        for r in front.document.records
        if r.source_format is RecordSourceFormat.PDF_REFERENCE
        and r.uncertainty.confidence.rank < Confidence.HIGH.rank
    ]
    assert low, "the chicago fixture has an entry whose title crosses a typeface boundary"
    assert sorted(i.record_id or "" for i in issues) == sorted(r.record_id for r in low)
    for issue in issues:
        assert "field_boundary_ambiguous" in issue.message
        assert issue.severity.value == "info"


def test_bib_entries_and_confident_extractions_are_not_reported() -> None:
    front = run_front(*project("vancouver", ("pdf",)))
    assert all(
        r.uncertainty.confidence.rank >= Confidence.HIGH.rank
        for r in front.document.records
        if r.source_format is RecordSourceFormat.PDF_REFERENCE
    )
    assert by_rule(run_pack(front), "CP-EXT-001") == []


# -- CP-EXT-002 -------------------------------------------------------------------------------------


def _synthetic(records: tuple[BibRecord, ...]) -> Front:
    art = InputArtifact(
        artifact_id=PDF_ID, path="paper.pdf", format=InputFormat.PDF, role=InputRole.MANUSCRIPT, size=1
    )
    doc = Document(artifacts=(art,), records=records)
    result = align_records(records, MatchingConfig())
    return Front(
        parsed=ParseOut(document=doc), normalized=doc, aligned=AlignOut(links=result.links, document=doc)
    )


def test_label_only_identity_is_reported() -> None:
    recs = normalized(
        [
            record(
                PDF_ID,
                0,
                RecordSourceFormat.PDF_REFERENCE,
                label="[1]",
                fields={"author": "Knuth, D. E.", "year": "1984"},
            ),
            record(
                PDF_ID,
                1,
                RecordSourceFormat.PDF_REFERENCE,
                label="[2]",
                fields={"title": "Deep learning", "year": "2015"},
            ),
        ]
    )
    assert recs[0].logical_key == "label:[1]"
    assert (recs[1].logical_key or "").startswith("pdf:")
    issues = by_rule(run_pack(_synthetic(recs)), "CP-EXT-002")
    assert [i.record_id for i in issues] == [recs[0].record_id]


# -- CP-EXT-003 -------------------------------------------------------------------------------------


def _stale_bbl(tmp: Path) -> None:
    """Swap the keys of the first two items, as in a .bbl left over from an older compile."""
    bbl = tmp / "ieeetran_conf.bbl"
    text = bbl.read_text(encoding="utf-8")
    keys = re.findall(r"\\bibitem\{([^}]+)\}", text)
    a, b = keys[0], keys[1]
    text = text.replace(f"\\bibitem{{{a}}}", "\\bibitem{@@A@@}").replace(
        f"\\bibitem{{{b}}}", f"\\bibitem{{{a}}}"
    )
    bbl.write_text(text.replace("\\bibitem{@@A@@}", f"\\bibitem{{{b}}}"), encoding="utf-8")


def test_anchors_disagreeing_with_a_stale_bbl_are_reported() -> None:
    tmp, paths = project("ieeetran_conf", ("pdf", "bbl"))
    _stale_bbl(tmp)
    front = run_front(tmp, paths)
    issues = by_rule(run_pack(front), "CP-EXT-003")
    assert len(issues) == 2
    assert all(i.severity.value == "warning" and i.record_id is None for i in issues)
    assert all("hyperref anchors disagree" in i.message for i in issues)
    named = sorted(m.group(1) for i in issues if (m := re.search(r"cite\.(\w+)", i.message)) is not None)
    assert named == ["he2016deep", "vaswani2017attention"]
    assert len({i.discriminator for i in issues}) == 2


def test_consistent_anchors_are_not_reported() -> None:
    front = run_front(*project("ieeetran_conf", ("pdf", "bbl")))
    assert by_rule(run_pack(front), "CP-EXT-003") == []


def test_rule_ids_in_the_pack() -> None:
    text = PACK.read_text(encoding="utf-8")
    assert re.findall(r"id: (CP-EXT-\d+)", text) == ["CP-EXT-001", "CP-EXT-002", "CP-EXT-003"]
