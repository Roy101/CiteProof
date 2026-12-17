"""Manuscript correction suggestions: selection, pages, text and the three exports."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from citeproof.model.enums import BaselineState, RuleCategory, Severity
from citeproof.model.issue import Issue, Suppression
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import Report
from citeproof.model.suggestion import ManuscriptSuggestion
from citeproof.report.suggestions import (
    SUGGESTION_CSV_COLUMNS,
    SUGGESTIONS_FORMAT,
    build_suggestions,
    is_manuscript_finding,
    suggestion_sort_key,
    suggestions_csv,
    suggestions_json,
    suggestions_markdown,
)
from tests.unit.report_exports.conftest import CONSISTENCY, Project, styled_pdf_run, with_result

pytestmark = [pytest.mark.integration]


def _suggestions(report: Report) -> tuple[ManuscriptSuggestion, ...]:
    return build_suggestions(report.result, report.manifest.inputs)


def _bounded_text(pdf: Path, s: ManuscriptSuggestion) -> str:
    """Text inside the suggestion's regions, read independently with PDFium."""
    doc = pdfium.PdfDocument(str(pdf))
    try:
        out: list[str] = []
        for region in s.location.regions:
            page = doc[region.page - 1]
            _, height = page.get_size()
            b = region.bbox
            text = page.get_textpage().get_text_bounded(
                left=b.x0 / 100 - 1,
                bottom=height - b.bottom / 100 - 1,
                right=b.x1 / 100 + 1,
                top=height - b.top / 100 + 1,
            )
            out.append(text)
        return " ".join(re.sub(r"\s+", " ", t) for t in out)
    finally:
        doc.close()


def _check_pdf_pages(report: Report, pdf: Path) -> list[ManuscriptSuggestion]:
    checked = []
    for s in _suggestions(report):
        assert s.location.pdf_page is not None and s.page_unavailable_reason is None
        assert s.location.regions and {r.page for r in s.location.regions} == {s.location.pdf_page}
        text = _bounded_text(pdf, s)
        original = re.sub(r"\s+", " ", s.original_text)
        assert original[:60] in text, (s.rule_ids, original, text)
        checked.append(s)
    return checked


# --------------------------------------------------------------------------- PDF pages
def test_pdf_suggestions_carry_the_pages_of_their_text(pdf_numeric: Project) -> None:
    checked = _check_pdf_pages(pdf_numeric.report, pdf_numeric.root / "numeric_planted.pdf")
    uncited = [s for s in checked if s.rule_ids == ("CP-COV-002",)]
    assert len(uncited) == 1 and uncited[0].location.pdf_page == 2
    assert uncited[0].original_text.startswith("[6] Donald E. Knuth. Literate programming.")


@pytest.mark.tex
@pytest.mark.sandbox
@pytest.mark.parametrize(
    ("name", "style", "golden"),
    [
        ("numeric_planted.pdf", "unsrt", "pdf_numeric.json"),
        ("authoryear_planted.pdf", "plainnat", "pdf_authoryear.json"),
    ],
)
def test_styled_pdf_suggestions_match_the_golden_pages(
    tmp_path: Path, name: str, style: str, golden: str
) -> None:
    report = styled_pdf_run(tmp_path, name, style).report
    suggestions = _suggestions(report)
    expected = json.loads((CONSISTENCY / "expected" / golden).read_text(encoding="utf-8"))
    for row in expected:
        hits = [s for s in suggestions if row["rule_id"] in s.rule_ids and s.key == row["key"]]
        assert hits, row
        assert {s.location.pdf_page for s in hits} == {row["page"]}, row
    for s in suggestions:
        assert s.location.pdf_page is not None
        text = _bounded_text(tmp_path / name, s)
        # PDF citation labels are normalized (``Smith et al. 2019`` for ``Smith et al. (2019)``)
        assert (
            s.location.regions == () or re.findall(r"\w+", s.original_text)[0].casefold() in text.casefold()
        )


# --------------------------------------------------------------------------- LaTeX project
def test_every_coverage_and_consistency_issue_has_a_page_or_a_reason(latex_planted: Project) -> None:
    result = latex_planted.report.result
    suggestions = _suggestions(latex_planted.report)
    wanted = [
        i
        for i in result.issues
        if i.category in (RuleCategory.COVERAGE, RuleCategory.CONSISTENCY) and not i.suppressions
    ]
    assert len(wanted) >= 10
    for issue in wanted:
        hits = [s for s in suggestions if issue.rule_id in s.rule_ids and s.record_id == issue.record_id]
        assert hits, issue.rule_id
        for s in hits:
            assert (s.location.pdf_page is None) == (s.page_unavailable_reason == "no_pdf_or_synctex")
    assert all(s.page_unavailable_reason == "no_pdf_or_synctex" for s in suggestions)


@pytest.mark.tex  # CP-CONS-003 needs the style resolved (kpsewhich)
def test_latex_suggestions_carry_line_and_text(latex_planted: Project) -> None:
    suggestions = _suggestions(latex_planted.report)
    tex = (latex_planted.root / "paper.tex").read_text(encoding="utf-8").splitlines()
    missing = [s for s in suggestions if "CP-COV-001" in s.rule_ids]
    assert len(missing) == 1
    (s,) = missing
    assert s.location.path == "paper.tex" and s.location.line is not None
    assert s.original_text == "\\citep{shannon1948mathematical,missing2020key}"
    assert s.original_text in tex[s.location.line - 1]
    assert s.proposed_text is None
    protect = [s for s in suggestions if "CP-CONS-003" in s.rule_ids]
    assert len(protect) == 1, "the two CP-CONS-003 findings with one proposal are merged"
    assert protect[0].original_text == "Fast Bayesian Inference for BERT Language Models"
    assert protect[0].proposed_text == "Fast {Bayesian} Inference for {BERT} Language Models"
    assert protect[0].location.path == "refs.bib" and protect[0].location.line == 72
    merged = [s for s in suggestions if s.rule_ids == ("CP-CONS-001", "CP-CONS-007")]
    assert len(merged) == 1 and merged[0].original_text == "IEEE Trans. Pattern Anal. Mach. Intell."


def test_suggestions_are_sorted_and_unique(latex_planted: Project) -> None:
    suggestions = _suggestions(latex_planted.report)
    keys = [suggestion_sort_key(s) for s in suggestions]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)


# --------------------------------------------------------------------------- PDF + .tex + .bib
def test_bib_location_with_a_pdf_has_a_reason(pdf_tex: Project) -> None:
    (uncited,) = [s for s in _suggestions(pdf_tex.report) if "CP-COV-002" in s.rule_ids]
    assert uncited.key == "hochreiter1997long"
    assert uncited.location.path == "refs.bib"
    assert uncited.page_unavailable_reason == "location_not_mapped"


def _bib_issue(project: Project, key: str) -> Issue:
    return next(
        i
        for i in project.report.result.issues
        if i.key == key and i.location is not None and i.location.path == "refs.bib"
    )


def test_bib_record_finding_points_at_the_printed_reference(pdf_tex: Project) -> None:
    result = pdf_tex.report.result
    issue = _bib_issue(pdf_tex, "he2016deep").model_copy(
        update={"rule_id": "CP-CONS-003", "category": RuleCategory.CONSISTENCY, "original": "Deep Residual"}
    )
    report = with_result(pdf_tex.report, issues=(issue,))
    (s,) = _suggestions(report)
    links = [li for li in result.record_links if li.left_record_id == issue.record_id]
    (link,) = links
    printed = next(r for r in result.records if r.record_id == link.right_record_id)
    assert s.location == printed.location
    assert s.location.path == "paper.pdf" and s.location.pdf_page == 1
    assert s.page_unavailable_reason is None
    assert "He" in _bounded_text(pdf_tex.root / "paper.pdf", s)


# --------------------------------------------------------------------------- selection
def test_selection_rules(pdf_tex: Project) -> None:
    inputs = pdf_tex.report.manifest.inputs
    manuscript = frozenset(a.artifact_id for a in inputs if a.path in ("paper.pdf", "paper.tex"))
    pdf_issue = next(i for i in pdf_tex.report.result.issues if i.location and i.location.path == "paper.pdf")
    bib_issue = _bib_issue(pdf_tex, "he2016deep")
    assert pdf_issue.rule_id == "CP-INT-014" and pdf_issue.severity is Severity.INFO
    assert not is_manuscript_finding(pdf_issue, manuscript), "an info finding without a proposal"
    warning = pdf_issue.model_copy(update={"severity": Severity.WARNING})
    assert is_manuscript_finding(warning, manuscript)
    assert is_manuscript_finding(pdf_issue.model_copy(update={"expected": "x"}), manuscript)
    assert is_manuscript_finding(pdf_issue.model_copy(update={"category": RuleCategory.STYLE}), manuscript)
    assert not is_manuscript_finding(bib_issue.model_copy(update={"severity": Severity.ERROR}), manuscript)
    consistency = bib_issue.model_copy(update={"category": RuleCategory.CONSISTENCY})
    assert is_manuscript_finding(consistency, manuscript)
    for update in (
        {"category": RuleCategory.ENGINE},
        {"category": RuleCategory.EXTRACTION},
        {"baseline_state": BaselineState.ABSENT, "severity": Severity.OFF},
        {"suppressions": (Suppression(kind="external", justification="accepted"),)},
    ):
        assert not is_manuscript_finding(warning.model_copy(update=update), manuscript), update
    no_location = warning.model_copy(update={"location": None})
    records = {r.record_id: r for r in pdf_tex.report.result.records}
    assert is_manuscript_finding(no_location, manuscript, records)
    assert not is_manuscript_finding(no_location, manuscript)


def test_existing_result_suggestions_are_kept(latex_planted: Project) -> None:
    extra = ManuscriptSuggestion(
        location=SourceLocation(path="paper.tex", line=3),
        page_unavailable_reason="no_pdf_or_synctex",
        rule_ids=("CP-COV-001",),
        original_text="\\cite{x}",
        proposed_text="\\cite{y}",
    )
    report = with_result(latex_planted.report, suggestions=(extra,))
    suggestions = _suggestions(report)
    assert extra in suggestions
    assert len(suggestions) == len(_suggestions(latex_planted.report)) + 1


# --------------------------------------------------------------------------- exports
def test_json_export(latex_planted: Project) -> None:
    data = suggestions_json(latex_planted.report)
    doc = json.loads(data)
    assert doc["format"] == SUGGESTIONS_FORMAT
    assert doc["result_hash"] == latex_planted.report.manifest.result_hash
    parsed = tuple(ManuscriptSuggestion.model_validate(s) for s in doc["suggestions"])
    assert parsed == _suggestions(latex_planted.report)
    assert data == suggestions_json(latex_planted.report)


def test_csv_export_round_trips(latex_planted: Project) -> None:
    data = suggestions_csv(latex_planted.report)
    rows = list(csv.reader(data.decode("utf-8").splitlines(keepends=True)))
    assert tuple(rows[0]) == SUGGESTION_CSV_COLUMNS
    suggestions = _suggestions(latex_planted.report)
    assert len(rows) == len(suggestions) + 1
    for row, s in zip(rows[1:], suggestions, strict=True):
        record = dict(zip(SUGGESTION_CSV_COLUMNS, row, strict=True))
        assert record["path"] == (s.location.path or "")
        assert record["line"] == ("" if s.location.line is None else str(s.location.line))
        assert record["rule_ids"] == ";".join(s.rule_ids)
        assert record["original_text"] == s.original_text
        assert record["proposed_text"] == (s.proposed_text or "")
        assert record["page_unavailable_reason"] == (s.page_unavailable_reason or "")


@pytest.mark.tex  # includes the CP-CONS-003 suggestion
def test_markdown_export(latex_planted: Project, pdf_numeric: Project) -> None:
    text = suggestions_markdown(latex_planted.report).decode()
    assert text.startswith("# Manuscript correction suggestions\n")
    assert (
        text.index("## Bibliography-wide findings") < text.index("## paper.tex") < text.index("## refs.bib")
    )
    assert "- Line 7, column 31; no page: the run has no PDF and no SyncTeX data: CP-COV-001" in text
    assert "  - Proposed: Fast {Bayesian} Inference for {BERT} Language Models" in text
    assert "  - Proposed: manual action required" in text
    assert "\\\\citep" in text  # Markdown escaping of the backslash
    pdf = suggestions_markdown(pdf_numeric.report).decode()
    assert "## numeric\\_planted.pdf" in pdf
    assert "- Page 2: CP-COV-002, reference `[6]`" in pdf


def test_empty_markdown(verify_fix: Project) -> None:
    report = with_result(verify_fix.report, issues=())
    text = suggestions_markdown(report).decode()
    assert "Suggestions: 0" in text and "No manuscript findings." in text


def test_proposed_text_comes_from_the_attached_correction() -> None:
    """An issue without an expected value but with a fix: the fix is rendered, removals as
    ``remove <field>``; with no location the related location is used."""
    from citeproof.core.rules.fingerprints import fingerprints
    from citeproof.model.correction import Correction, FieldDiff
    from citeproof.model.enums import CorrectionMode
    from citeproof.model.evidence import EvidenceRef
    from citeproof.report.suggestions import suggestion_for

    ev = EvidenceRef(evidence_id="1" * 64, provider="crossref", json_paths=("$.message",))
    common = {"record_id": "ab" * 8 + ":0", "logical_key": "key:x", "key": "x", "evidence": (ev,)}
    change = FieldDiff.model_validate(
        {
            **common,
            "field": "volume",
            "op": "change",
            "before": "{5}",
            "after": "{6}",
            "basis": "identifier_lookup",
        }
    )
    removal = FieldDiff.model_validate(
        {
            **common,
            "field": "doi",
            "op": "remove",
            "before": "{10.1/x}",
            "after": None,
            "basis": "identifier_lookup",
        }
    )
    fix = Correction(
        correction_id=Correction.compute_id((change, removal)),
        record_id=change.record_id,
        key="x",
        diffs=(change, removal),
        mode=CorrectionMode.SUGGEST,
    )
    where = SourceLocation(artifact_id="cd" * 32, path="paper.tex", line=3, column=1)
    issue = Issue(
        rule_id="CP-COV-001",
        rule_version="1.0.0",
        severity=Severity.WARNING,
        category=RuleCategory.COVERAGE,
        message="m",
        record_id=None,
        key="x",
        related_locations=(where,),
        fix=fix,
        correction_policy=CorrectionMode.SUGGEST,
        fingerprints=fingerprints("CP-COV-001", "key:x", None, "", None),
    )
    s = suggestion_for(issue, records={}, citations=(), neighbours={}, has_pdf=False)
    assert s.proposed_text == "volume = {6}; remove doi"
    assert s.location == where
    assert s.page_unavailable_reason == "no_pdf_or_synctex"
    assert s.evidence == (ev,)
