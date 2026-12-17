"""The align stage in the pipeline: resolved citations, stage findings reaching the rules,
record links in the result, the extracted-BibTeX export data and determinism."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, MatchingConfig, RunOptions
from citeproof.core.consistency.alignment import (
    ANCHOR_MISMATCH,
    ExtractedBibEntry,
    align_records,
    extracted_bib_entries,
    resolve_citations,
)
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import Document, InputArtifact
from citeproof.model.enums import (
    CitationVia,
    Confidence,
    InputFormat,
    InputRole,
    LinkMethod,
    RecordSourceFormat,
    RunMode,
)
from citeproof.model.links import RecordLink
from citeproof.model.location import SourceLocation
from citeproof.model.rules_context import DocumentFacts, SubFinding
from citeproof.pipeline import orchestrator
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.pipeline.stages import align, render
from tests.integration.extraction.helpers import (
    AS_OF,
    BBL_ID,
    BIB_ID,
    PDF_ID,
    WORKS,
    corpus_project,
    normalized,
    oracle_keys,
    printed,
    record,
    run_context,
    run_front,
    scratch_dir,
)
from tests.integration.extraction.test_extraction_rules import _stale_bbl
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable

pytestmark = pytest.mark.integration

PDF = RecordSourceFormat.PDF_REFERENCE
BIB = RecordSourceFormat.BIBTEX_ENTRY


def occurrence(n: int, *ids: str, keys: tuple[str, ...] = ()) -> CitationOccurrence:
    return CitationOccurrence(
        occurrence_id=f"{'a' * 16}:c{n}",
        via=CitationVia.LATEX_COMMAND,
        keys=keys,
        resolved_record_ids=ids,
        location=SourceLocation(path="paper.tex", line=1),
    )


# -- citation resolution --------------------------------------------------------------------------


def test_citations_gain_the_records_linked_to_theirs() -> None:
    links = (
        RecordLink(
            left_record_id=f"{BIB_ID[:16]}:0", right_record_id=f"{PDF_ID[:16]}:3", method=LinkMethod.METADATA
        ),
        RecordLink(
            left_record_id=f"{BBL_ID[:16]}:0", right_record_id=f"{PDF_ID[:16]}:3", method=LinkMethod.LABEL
        ),
    )
    tex = occurrence(0, f"{BIB_ID[:16]}:0", keys=("k",))
    pdf = occurrence(1, f"{PDF_ID[:16]}:3")
    unrelated = occurrence(2)
    out = resolve_citations((tex, pdf, unrelated), links)
    assert out[0].resolved_record_ids == (f"{BIB_ID[:16]}:0", f"{BBL_ID[:16]}:0", f"{PDF_ID[:16]}:3")
    assert out[1].resolved_record_ids == (f"{PDF_ID[:16]}:3", f"{BIB_ID[:16]}:0", f"{BBL_ID[:16]}:0")
    assert out[2] == unrelated
    assert resolve_citations(out, links) == out  # idempotent


def test_align_stage_returns_the_resolved_document_and_findings() -> None:
    recs = normalized(
        [
            record(BIB_ID, 0, BIB, key="he2016deep", fields=WORKS["he2016deep"]),
            record(PDF_ID, 0, PDF, fields=printed("he2016deep")),
        ]
    )
    art = InputArtifact(
        artifact_id=PDF_ID, path="paper.pdf", format=InputFormat.PDF, role=InputRole.MANUSCRIPT, size=1
    )
    bib = InputArtifact(
        artifact_id=BIB_ID, path="refs.bib", format=InputFormat.BIBTEX, role=InputRole.BIBLIOGRAPHY, size=1
    )
    cite = occurrence(0, recs[1].record_id).model_copy(update={"occurrence_id": f"{PDF_ID[:16]}:c0"})
    doc = Document(artifacts=(bib, art), records=recs, citations=(cite,))
    out = align.run(run_context(), align.AlignIn(doc))
    assert [link.method for link in out.links] == [LinkMethod.METADATA]
    assert out.document is not None
    assert out.document.citations[0].resolved_record_ids == (recs[1].record_id, recs[0].record_id)
    assert out.findings == {}
    plain = Document(artifacts=(bib, art), records=recs)
    assert align.run(run_context(), align.AlignIn(plain)).document == plain


# -- through the orchestrator ------------------------------------------------------------------------


def _no_render(ctx: object, inp: render.RenderIn) -> render.RenderOut:
    return render.RenderOut(renders=(), comparisons=())


def test_alignment_reaches_the_result_and_the_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``render`` command runs align then rules; its own render stage is replaced by an
    empty one here, so the test sees only what alignment contributes."""
    monkeypatch.setattr(render, "run", _no_render)
    tmp = scratch_dir("citeproof-orch-")
    paths = corpus_project(tmp, "ieeetran_conf", ("pdf", "bbl", "tex"))
    _stale_bbl(tmp)
    clock = FakeClock(datetime(2026, 12, 11, 9, 0, tzinfo=UTC))
    options = RunOptions(command="render", mode=RunMode.OFFLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp))
    out = run_pipeline(paths, config=CiteProofConfig(), options=options, runtime=runtime)
    result = out.result
    assert out.manifest.stages_run == ("ingest", "parse", "normalize", "align", "render", "rules")
    assert result.record_links
    ext3 = [i for i in result.issues if i.rule_id == "CP-EXT-003"]
    assert len(ext3) == 2
    pdf_ids = {r.record_id for r in result.records if r.source_format is PDF}
    assert all(pdf_ids & set(c.resolved_record_ids) for c in result.citations)
    again = run_pipeline(paths, config=CiteProofConfig(), options=options, runtime=runtime)
    assert again.result_hash == out.result_hash


def test_stage_findings_are_merged_into_the_consistency_facts() -> None:
    facts = DocumentFacts(
        record_count=1,
        citation_count=0,
        stage_findings={"coverage.no_citations": (SubFinding(discriminator="x"),)},
    )
    finding = SubFinding(discriminator="b", message_args={"detail": "d"})
    merged = orchestrator._with_stage_findings(
        facts, {ANCHOR_MISMATCH: (finding,), "coverage.no_citations": (SubFinding(discriminator="y"),)}
    )
    assert merged.stage_findings[ANCHOR_MISMATCH] == (finding,)
    assert merged.stage_findings["coverage.no_citations"] == (SubFinding(discriminator="x"),)
    assert orchestrator._with_stage_findings(facts, {}) is facts
    assert orchestrator._merge_stage_findings({"a": (finding,)}, {"a": (finding,), "b": ()}) == {
        "a": (finding, finding),
        "b": (),
    }


# -- extracted BibTeX export data ---------------------------------------------------------------


def test_extracted_entries_take_linked_keys_and_annotate_uncertain_fields() -> None:
    tmp = scratch_dir("citeproof-export-")
    front = run_front(tmp, corpus_project(tmp, "chicago", ("pdf",)))
    entries = extracted_bib_entries(front.document, front.aligned.links)
    assert [e.key for e in entries] == oracle_keys("chicago")
    assert {e.key_source for e in entries} == {"linked_entry"}
    by_id = front.by_id()
    for e in entries:
        rec = by_id[e.record_id]
        assert e.linked_record_id is not None and by_id[e.linked_record_id].key == e.key
        assert e.confidence is rec.uncertainty.confidence
        assert dict(e.fields).get("title") == rec.field_value("title")
        low = {n for n, fv in rec.fields.items() if fv.uncertainty.confidence.rank < Confidence.HIGH.rank}
        assert {a.field for a in e.annotations} >= low
        assert e.review_required(Confidence.HIGH) == (
            rec.uncertainty.confidence.rank < Confidence.HIGH.rank or bool(low)
        )
    assert any(e.review_required() for e in entries)
    assert not any(e.review_required(Confidence.UNKNOWN) for e in entries)


def test_unlinked_extracted_entries_get_unique_generated_keys() -> None:
    recs = normalized(
        [
            record(PDF_ID, 0, PDF, fields=printed("he2016deep")),
            record(PDF_ID, 1, PDF, fields=printed("he2016deep")),
            record(PDF_ID, 2, PDF, fields={"title": "?"}),
            record(BBL_ID, 0, RecordSourceFormat.BBL_BIBITEM, key="he2016deep", fields={"title": "other"}),
        ]
    )
    art = InputArtifact(
        artifact_id=PDF_ID, path="p.pdf", format=InputFormat.PDF, role=InputRole.MANUSCRIPT, size=1
    )
    bbl = InputArtifact(
        artifact_id=BBL_ID, path="p.bbl", format=InputFormat.BBL, role=InputRole.COMPILED_ARTIFACT, size=1
    )
    doc = Document(artifacts=(bbl, art), records=recs)
    entries = extracted_bib_entries(doc, align_records(recs, MatchingConfig()).links)
    keys = {e.record_id: (e.key, e.key_source) for e in entries}
    assert keys[recs[0].record_id] == ("he2016deep", "citation_key")
    assert keys[recs[1].record_id] == ("he2016deepa", "generated")
    assert keys[recs[2].record_id] == ("he2016deepb", "generated")
    assert keys[recs[3].record_id] == ("ref3", "generated")
    assert all(isinstance(e, ExtractedBibEntry) for e in entries)


# -- determinism ----------------------------------------------------------------------------------


@pytest.mark.slow
def test_alignment_is_identical_across_processes_and_hash_seeds() -> None:
    runs = run_callable("tests.integration.extraction.helpers:alignment_json", DEFAULT_SEEDS)
    assert len(runs) == len(DEFAULT_SEEDS)
    assert_seed_independent(runs)
    assert runs[0].stdout.startswith(b"[{")
