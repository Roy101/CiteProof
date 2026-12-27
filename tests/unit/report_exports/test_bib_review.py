"""``bib-review``: every review-required entry, with its reasons as comments."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.enums import ApprovalState, CorrectionKind, CorrectionMode
from citeproof.report.bib_exports import bib_review
from tests.integration.style_compare.helpers import pipeline
from tests.unit.report_exports.conftest import Project

pytestmark = [pytest.mark.integration]

REVIEW_HEAD = re.compile(r"^@comment\{review (\S+)$", re.MULTILINE)


def _reparse(data: bytes) -> list[str]:
    read = read_bib(data, artifact_id="ef" * 32, path="review-required.bib")
    assert [b for b in read.bib_file.blocks if b.kind == "failed"] == []
    return [r.key or "" for r in read.records]


def _blocks(text: str) -> dict[str, str]:
    """review title -> comment body."""
    out: dict[str, str] = {}
    for chunk in text.split("@comment{review ")[1:]:
        title, _, rest = chunk.partition("\n")
        out[title] = rest.split("}\n", 1)[0]
    return out


def test_every_review_row_is_listed_with_its_reasons(verify_fix: Project) -> None:
    result = verify_fix.report.result
    data = bib_review(verify_fix.report)
    text = data.decode("utf-8")
    assert result.review_required
    assert _reparse(data) == [r.key for r in result.review_required]
    assert REVIEW_HEAD.findall(text) == [r.key for r in result.review_required]
    blocks = _blocks(text)
    records = {r.record_id: r for r in result.records}
    for row in result.review_required:
        body = blocks[row.key or ""]
        assert "  reasons: " + "; ".join(row.reasons) in body
        assert "  source: refs.bib, line " in body
        # the entry follows its comment exactly as written in refs.bib
        assert records[row.record_id].raw_text in text


def test_unresolved_entries_are_copied_verbatim(verify_fix: Project) -> None:
    source = (verify_fix.root / "refs.bib").read_bytes()
    data = bib_review(verify_fix.report)
    read = read_bib(data, artifact_id="ef" * 32)
    by_key = {r.key: r for r in read.records}
    for row in verify_fix.report.result.review_required:
        if "verdict:UNRESOLVED" in row.reasons:
            assert by_key[row.key].raw_text.encode() in source


def test_findings_and_pending_corrections_are_listed(verify_fix: Project) -> None:
    result = verify_fix.report.result
    text = bib_review(verify_fix.report).decode()
    blocks = _blocks(text)
    keys = {r.record_id: r.key for r in result.records}
    pending = [
        c
        for c in result.corrections
        if c.mode is CorrectionMode.SUGGEST and c.state is ApprovalState.PROPOSED
    ]
    assert pending
    for c in pending:
        body = blocks[keys[c.record_id] or ""]
        what = "added field" if c.kind is CorrectionKind.FILL else "correction"
        assert f"pending {what} {c.correction_id[:12]} (suggest)" in body
        for d in c.diffs:
            assert f" {d.field}" in body
    with_issue = [i for i in result.issues if i.record_id is not None and not i.suppressions]
    for issue in with_issue:
        if any(r.record_id == issue.record_id for r in result.review_required):
            assert f"finding {issue.rule_id} ({issue.severity.value}): " in blocks[issue.key or ""]


def test_extracted_records_are_written_as_extracted_entries(pdf_numeric: Project) -> None:
    data = bib_review(pdf_numeric.report)
    keys = _reparse(data)
    assert len(keys) == len(pdf_numeric.report.result.review_required) == 6
    text = data.decode()
    assert text.count("x-citeproof-confidence = ") == 6
    assert "reasons: verdict:NOT_CHECKED" in text
    assert "finding CP-STYLE" in text or "finding CP-INT-014" in text


def test_macros_are_named(tmp_path: Path) -> None:
    (tmp_path / "refs.bib").write_text(
        '@string{tpami = "IEEE Trans. Pattern Anal. Mach. Intell."}\n\n'
        "@article{girshick2016region,\n  author = {Girshick, Ross},\n"
        "  title = {Region-based convolutional networks},\n  journal = tpami,\n  year = 2016,\n}\n",
        encoding="utf-8",
        newline="\n",
    )
    report = pipeline(tmp_path, ("refs.bib",), command="fix").report
    data = bib_review(report)
    assert _reparse(data) == ["girshick2016region"]
    text = data.decode()
    assert "uses macros defined in the source file: tpami" in text
    assert "  journal = tpami,\n" in text


def test_comment_text_cannot_break_the_file(verify_fix: Project) -> None:
    text = bib_review(verify_fix.report).decode()
    for line in text.splitlines():
        if line.lstrip().startswith("@"):
            assert re.match(r"^@(comment\{|[A-Za-z]+\s*[{(])", line), line
