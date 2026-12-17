"""The 'stats' stage: definitions from packaged data, document facts, backend detection, and a
full offline pipeline run (metrics and diagnostics in the result, deterministic)."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig, ManuscriptConfig, RunOptions
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.stats.definitions import CATALOGUE_KEYS
from citeproof.model.base import sha256_hex
from citeproof.model.document import Document, InputArtifact
from citeproof.model.enums import InputFormat, InputRole, ProvenanceKind
from citeproof.model.fields import Provenance
from citeproof.model.manifest import AnalysisResult
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages import stats
from citeproof.pipeline.wiring import load_relevance_table
from citeproof.plugins import PluginSet
from tests.integration.style_compare.helpers import pipeline
from tests.unit.stats import helpers as h
from tests.unit.stats.helpers import E, U, summary, value

BIB = r"""@article{doe20, author = {Doe, Jane}, title = {One}, journal = {Nature}, year = {2020}, doi = {10.5555/one}}
@article{doe20b, author = {Doe, J.}, title = {One}, journal = {Nature}, year = {2020}, doi = {10.5555/one}}
@book{knuth84, author = {Knuth, Donald E.}, title = {The TeXbook}, publisher = {Addison-Wesley}, year = {1984}}
@misc{roe19, author = {Roe, Richard}, title = {Preprint}, eprinttype = {arXiv}, eprint = {1901.00001}, year = {2019}}
"""
TEX = r"""\documentclass{article}
\begin{document}
See \cite{doe20} and \cite{doe20b,knuth84}. \nocite{roe19}
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""


def ctx() -> RunContext:
    return RunContext(
        config=CiteProofConfig(),
        options=RunOptions(command="check", as_of="2026-12-13"),
        as_of_date="2026-12-13",
        checks=builtin_registry(),
        plugins=PluginSet(),
        relevance=load_relevance_table(),
    )


PLAIN = "@book{knuth84, author = {Knuth, Donald E.}, title = {T}, publisher = {A}, year = {1984}}\n"


def document(*, biblatex: bool = False, authors: bool = True, bib: str = BIB) -> Document:
    fmt = InputFormat.BIBLATEX if biblatex else InputFormat.BIBTEX
    arts = sorted(
        [
            InputArtifact(
                artifact_id=h.BIB_ARTIFACT, path="refs.bib", format=fmt, role=InputRole.BIBLIOGRAPHY, size=1
            ),
            InputArtifact(
                artifact_id=sha256_hex(b"x.bcf"),
                path="paper.bcf",
                format=InputFormat.BCF,
                role=InputRole.COMPILED_ARTIFACT,
                size=1,
            ),
        ][: 2 if biblatex else 1],
        key=lambda a: a.artifact_id,
    )
    people = (h.person("Doe", "Jane"),) if authors else ()
    return Document(
        artifacts=tuple(arts),
        records=h.records(bib),
        manuscript_authors=people,
        manuscript_authors_provenance=Provenance(kind=ProvenanceKind.USER) if authors else None,
    )


def test_stage_reads_document_facts_and_reports_diagnostics() -> None:
    doc = document()
    result = AnalysisResult.canonical(records=doc.records)
    out = stats.run(ctx(), stats.StatsIn(result, document=doc, duplicates_run=False))
    # no citation data, no style evaluation, no verification results (no provider strata)
    omitted = {"citation_occurrence_count", "style_violation_count", "provider_outcome_distribution"}
    assert {m.key for m in out.metrics} == set(CATALOGUE_KEYS) - omitted
    assert summary(value(out.metrics, "self_citation_ratio")) == (2, 4, "0.500000", 0, 0)
    codes = sorted(d.code for d in out.diagnostics)
    assert codes == ["stats.duplicates_not_run", "stats.no_citation_data", "stats.style_not_evaluated"]


def test_stage_without_a_document_has_no_manuscript_facts() -> None:
    result = AnalysisResult.canonical(records=h.records(BIB))
    out = stats.run(ctx(), stats.StatsIn(result))
    assert value(out.metrics, "self_citation_ratio").denominator == 0
    assert value(out.metrics, "cited_entry_ratio").not_applicable == 4


def test_detect_backend() -> None:
    assert stats.detect_backend(None, None) == "unknown"
    plain = document(bib=PLAIN)
    assert stats.detect_backend(plain, None) == "unknown"
    assert stats.detect_backend(plain, "bibtex") == "bibtex"
    assert stats.detect_backend(document(biblatex=True, bib=PLAIN), None) == "biber"  # a .bcf input
    assert stats.detect_backend(document(biblatex=True, bib=PLAIN), "unknown") == "biber"
    assert stats.detect_backend(document(), None) == "biber"  # biblatex fields (eprinttype)


def test_stage_uses_given_definitions() -> None:
    only = tuple(d for d in h.definitions() if d.key == "bibliography_size")
    result = AnalysisResult.canonical(records=h.records(BIB))
    out = stats.run(ctx(), stats.StatsIn(result, definitions=only))
    assert [(m.key, m.value) for m in out.metrics] == [("bibliography_size", "4")]


# ------------------------------------------------------------------------------- pipeline
def _project(tmp: Path) -> tuple[str, ...]:
    (tmp / "refs.bib").write_text(BIB, encoding="utf-8")
    (tmp / "paper.tex").write_text(TEX, encoding="utf-8")
    return ("paper.tex", "refs.bib")


@pytest.mark.integration
def test_stats_command_runs_end_to_end(tmp_path: Path) -> None:
    cfg = CiteProofConfig(manuscript=ManuscriptConfig(authors=("Doe, Jane",)))
    outcome = pipeline(tmp_path, _project(tmp_path), command="stats", config=cfg)
    result = outcome.result
    assert "stats" in outcome.manifest.stages_run
    m = result.metrics
    assert value(m, "bibliography_size").value == "4"
    assert value(m, "citation_occurrence_count").value == "2"  # \nocite is not a citation
    assert value(m, "citation_frequency").breakdown == {"0": 1, "1": 3}
    assert value(m, "type_distribution").breakdown == {"article": 2, "book": 1, "misc": 1}
    assert value(m, "venue_distribution").breakdown == {"eprint:arxiv": 1, "nature": 2}
    assert value(m, "publisher_distribution").breakdown == {"addison wesley": 1}
    assert summary(value(m, "self_citation_ratio")) == (2, 4, "0.500000", 0, 0)
    # the two doe20 entries share a DOI: one confirmed group
    assert value(m, "duplicate_groups", E, "confirmed").numerator == 1
    assert value(m, "unique_publications", U).value == "3"
    assert value(m, "citation_frequency", U).breakdown == {"0": 1, "1": 1, "2": 1}
    codes = {d.code for d in result.diagnostics}
    assert "stats.citation_source" in codes
    assert "stats.manuscript_authors_unknown" not in codes


@pytest.mark.integration
def test_stats_command_is_deterministic(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    first = pipeline(a, _project(a), command="stats")
    second = pipeline(b, _project(b), command="stats")
    assert first.result_hash == second.result_hash
    assert first.result.metrics == second.result.metrics
    assert "stats.manuscript_authors_unknown" in {d.code for d in first.result.diagnostics}
