"""Readability of the HTML report: publications, record labels and the summary findings.

The References table lists one row per publication (a .bib entry with the .bbl item and the
PDF reference aligned with it), records without a citation key are labelled by first author,
year and a short title, and the summary leads with the findings that matter most.
"""

from __future__ import annotations

import re
from functools import cache
from typing import Any

import pytest

from citeproof.model.enums import (
    LinkMethod,
    RecordSourceFormat,
    RetractionStatus,
    RuleCategory,
    Severity,
    Verdict,
)
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.model.links import RecordLink
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import Report
from citeproof.model.person import Person
from citeproof.model.record import BibRecord, DateParts
from citeproof.model.verdict import VerificationResult
from citeproof.report.html_report import (
    KEY_FINDINGS,
    build_view,
    group_publications,
    record_label,
)
from tests.support.factories import make_field, make_person
from tests.unit.report_html.helpers import check_html, render
from tests.unit.report_html.sample import _fp, sample_report

BIB = "a" * 64
BBL = "b" * 64
PDF = "c" * 64


def _rec(
    artifact: str,
    ordinal: int,
    fmt: RecordSourceFormat,
    *,
    key: str | None = None,
    label: str | None = None,
    title: str | None = None,
    authors: tuple[Person, ...] = (),
    year: int | None = None,
) -> BibRecord:
    path = {BIB: "refs.bib", BBL: "paper.bbl", PDF: "paper.pdf"}[artifact]
    loc = SourceLocation(artifact_id=artifact, path=path, line=ordinal + 1)
    fields = {"title": make_field("title", title, location=loc)} if title else {}
    logical = f"key:{key.casefold()}" if key else f"pdf:{artifact[:15]}{ordinal}"
    return BibRecord(
        record_id=f"{artifact[:16]}:{ordinal}",
        artifact_id=artifact,
        ordinal=ordinal,
        source_format=fmt,
        key=key,
        label=label,
        logical_key=logical,
        entry_type="article",
        original_entry_type="article",
        fields=fields,
        authors=authors,
        issued=DateParts(year=year) if year else None,
        raw_text="x",
        location=loc,
    )


def _bib(i: int, key: str) -> BibRecord:
    return _rec(BIB, i, RecordSourceFormat.BIBTEX_ENTRY, key=key)


def _bbl(i: int, key: str) -> BibRecord:
    return _rec(BBL, i, RecordSourceFormat.BBL_BIBITEM, key=key)


def _pdf(i: int, title: str = "A title", family: str = "Doe") -> BibRecord:
    return _rec(
        PDF, i, RecordSourceFormat.PDF_REFERENCE, title=title, authors=(make_person(family, None),), year=2020
    )


def _link(a: BibRecord, b: BibRecord) -> RecordLink:
    return RecordLink(left_record_id=a.record_id, right_record_id=b.record_id, method=LinkMethod.KEY)


# ----------------------------------------------------------------------------- grouping
def test_bib_bbl_and_pdf_records_form_one_publication() -> None:
    a, b = _bib(0, "alpha"), _bib(1, "beta")
    a_bbl, b_bbl = _bbl(0, "alpha"), _bbl(1, "beta")
    a_pdf, b_pdf = _pdf(0), _pdf(1)
    records = (a_pdf, b_bbl, a, b_pdf, a_bbl, b)
    links = (_link(a, a_bbl), _link(a, a_pdf), _link(a_bbl, a_pdf), _link(b_bbl, b_pdf), _link(b, b_bbl))
    groups = group_publications(records, links)
    assert groups == (
        (a.record_id, (a.record_id, a_bbl.record_id, a_pdf.record_id)),
        (b.record_id, (b.record_id, b_bbl.record_id, b_pdf.record_id)),
    )
    # a PDF reference linked only through the .bbl item still joins the publication
    assert b_pdf.record_id in groups[1][1]


def test_grouping_is_independent_of_input_order() -> None:
    a, a_bbl, a_pdf, lone = _bib(0, "alpha"), _bbl(0, "alpha"), _pdf(0), _pdf(1)
    links = [_link(a, a_bbl), _link(a_bbl, a_pdf)]
    first = group_publications((a, a_bbl, a_pdf, lone), links)
    second = group_publications((lone, a_pdf, a_bbl, a), list(reversed(links)))
    assert first == second


def test_unaligned_records_are_publications_of_their_own() -> None:
    a, stray_bbl, stray_pdf = _bib(0, "alpha"), _bbl(0, "other"), _pdf(0)
    groups = group_publications((a, stray_bbl, stray_pdf), ())
    assert [g[0] for g in groups] == [a.record_id, stray_bbl.record_id, stray_pdf.record_id]
    assert all(len(g[1]) == 1 for g in groups)


def test_two_bib_entries_are_never_merged_and_a_shared_reference_is_listed_under_both() -> None:
    a, b, shared = _bib(0, "LeCun15"), _bib(1, "lecun2015deep"), _pdf(0)
    groups = group_publications((a, b, shared), (_link(a, shared), _link(b, shared)))
    assert groups == (
        (a.record_id, (a.record_id, shared.record_id)),
        (b.record_id, (b.record_id, shared.record_id)),
    )


def test_bbl_items_lead_when_there_is_no_bib_file() -> None:
    item, printed = _bbl(0, "alpha"), _pdf(0)
    assert group_publications((printed, item), (_link(item, printed),)) == (
        (item.record_id, (item.record_id, printed.record_id)),
    )


def test_links_to_unknown_records_are_ignored() -> None:
    a = _bib(0, "alpha")
    ghost = RecordLink(left_record_id=a.record_id, right_record_id="0" * 16 + ":9", method=LinkMethod.KEY)
    assert group_publications((a,), (ghost,)) == ((a.record_id, (a.record_id,)),)


# ----------------------------------------------------------------------------- labels
def test_keyed_records_are_labelled_by_their_key() -> None:
    ref = record_label(_bib(0, "he2016deep"))
    assert (ref.label, ref.secondary, ref.mono) == ("he2016deep", None, True)


@pytest.mark.parametrize(
    ("families", "others", "expected"),
    [
        (("He",), False, "He 2020, A title"),
        (("Hochreiter", "Schmidhuber"), False, "Hochreiter and Schmidhuber 2020, A title"),
        (("Devlin", "Chang", "Lee"), False, "Devlin et al. 2020, A title"),
        (("Smith",), True, "Smith et al. 2020, A title"),
    ],
)
def test_pdf_records_are_labelled_by_author_year_and_title(
    families: tuple[str, ...], others: bool, expected: str
) -> None:
    people = tuple(make_person(f, None) for f in families)
    if others:
        people += (Person(raw="others", is_others=True),)
    rec = _rec(PDF, 0, RecordSourceFormat.PDF_REFERENCE, title="A {T}itle", authors=people, year=2020)
    ref = record_label(rec)
    assert ref.label == expected.replace("A title", "A Title")
    assert ref.secondary == rec.logical_key and ref.secondary.startswith("pdf:")
    assert ref.mono is False


def test_long_titles_are_cut_at_a_word_boundary() -> None:
    title = "BERT: Pre-training of deep bidirectional transformers for language understanding"
    rec = _rec(
        PDF, 0, RecordSourceFormat.PDF_REFERENCE, title=title, authors=(make_person("Devlin"),), year=2019
    )
    label = record_label(rec).label
    assert label == "Devlin 2019, BERT: Pre-training of deep bidirectional…"
    assert len(label.split(", ", 1)[1]) <= 48


def test_printed_label_prefix_missing_year_and_corporate_authors() -> None:
    corp = Person(raw="{ATLAS Collaboration}", literal="ATLAS Collaboration")
    rec = _rec(PDF, 0, RecordSourceFormat.PDF_REFERENCE, label="[7]", title="Observation", authors=(corp,))
    assert record_label(rec).label == "[7] ATLAS Collaboration n.d., Observation"
    no_author = _rec(PDF, 1, RecordSourceFormat.PDF_REFERENCE, title="Untitled note", year=1999)
    assert record_label(no_author).label == "Untitled note (1999)"


def test_records_without_author_or_title_fall_back_to_their_stable_key() -> None:
    rec = _rec(PDF, 0, RecordSourceFormat.PDF_REFERENCE, label="[3]")
    ref = record_label(rec)
    assert (ref.label, ref.secondary, ref.mono) == ("[3]", None, True)
    bare = _rec(PDF, 1, RecordSourceFormat.PDF_REFERENCE)
    assert record_label(bare).label == bare.logical_key


# ----------------------------------------------------------------------------- view and rendering
def test_sample_view_counts_publications_and_records_separately() -> None:
    report = sample_report()
    view = build_view(report)
    assert len(view.records) == len(report.result.records) == 6
    assert len(view.publications) == 5
    hez = next(p for p in view.publications if p.ref.label == "HeZRS16")
    assert [m.tag for m in hez.members] == [".bib", "PDF"]
    assert hez.sources == ".bib, PDF"
    assert view.record_sources == ((".bib entries", 5), ("PDF reference", 1))
    nav = {item.anchor: item.count for item in view.nav}
    assert nav["references"] == 5 and nav["details"] == 6
    verdicts = {row.code: (row.publications, row.count) for row in view.verdict_rows}
    assert verdicts["VERIFIED"] == (1, 1)


def test_references_table_has_one_row_per_publication() -> None:
    text = render(sample_report()).decode("utf-8")
    section = text[text.index('id="references"') : text.index('id="issues"')]
    table = section[section.index('<table class="publications">') : section.index("</table>")]
    rows = re.findall(r"^<tr>", table[table.index("<tbody>") :], flags=re.MULTILINE)
    assert len(rows) == 5
    assert "<strong>5 publications</strong> from 6 records" in section
    assert '2 records <span class="muted">(.bib, PDF)</span>' in section
    assert "[1] He et al. 2016, Deep residual learning for image recognition" in section
    assert re.search(r'<span class="mono muted secondary-key">pdf:[0-9a-f]{16}</span>', section)


def test_pdf_labels_are_used_wherever_a_record_is_referenced() -> None:
    text = render(sample_report()).decode("utf-8")
    issues = text[text.index('id="issues"') : text.index('id="corrections"')]
    assert '<a href="#ref-' in issues and "He et al. 2016" in issues
    details = text[text.index('id="details"') :]
    assert "<span>[1] He et al. 2016, Deep residual learning for image recognition</span>" in details


def _key_findings_order(text: str) -> list[str]:
    """Codes of the key findings: rows first, then the collapsed ones (count 0 or not checked)."""
    table = text[text.index('id="key-findings"') : text.index('id="other-findings"')]
    rows = re.findall(r'data-finding="([a-z_]+)"', table)
    collapsed = re.findall(r'data-findings-none="([a-z_ ]+)"', table)
    return rows + (collapsed[0].split() if collapsed else [])


def test_summary_leads_with_the_findings_that_matter_most() -> None:
    text = render(sample_report()).decode("utf-8")
    summary = text[text.index('id="summary"') : text.index('id="references"')]
    assert summary.index("Findings that matter most") < summary.index("Other findings")
    assert summary.index("Other findings") < summary.index("<caption>Verdicts</caption>")
    assert sorted(_key_findings_order(text)) == sorted(KEY_FINDINGS)
    assert "Issues: 1 error, 1 warning, 2 info; 1 suppressed." in summary


# ----------------------------------------------------------------------------- findings
def _with(report: Report, **updates: Any) -> Report:
    result = type(report.result).model_validate({**report.result.model_dump(), **updates})
    manifest = report.manifest.model_copy(update={"result_hash": result.content_hash()})
    return Report(manifest=manifest, result=result, rules=report.rules)


def _revalidate(v: VerificationResult, **changes: Any) -> VerificationResult:
    data = v.model_dump()
    data.update(changes)
    return VerificationResult.model_validate(data)


def test_findings_collect_identifier_retraction_and_coverage_problems() -> None:
    report = sample_report()
    records = {r.key: r for r in report.result.records if r.key}
    verifications = []
    for v in report.result.verifications:
        if v.record_id == records["he2016deep"].record_id:
            v = _revalidate(v, verdict=Verdict.ID_POINTS_ELSEWHERE)
        elif v.record_id == records["ghost2021"].record_id:
            v = _revalidate(v, retraction={**v.retraction.model_dump(), "status": RetractionStatus.RETRACTED})
        verifications.append(v)
    template = report.result.issues[0]
    extra = (
        Issue.model_validate(
            {
                **template.model_dump(),
                "rule_id": "CP-COV-001",
                "category": RuleCategory.COVERAGE,
                "severity": Severity.ERROR,
                "record_id": None,
                "key": "goodfellow2014",
                "fingerprints": _fp("cov-001"),
                "message": "Citation key 'goodfellow2014' does not exist in the bibliography.",
                "suppressions": (),
            }
        ),
        Issue.model_validate(
            {
                **template.model_dump(),
                "rule_id": "CP-COV-002",
                "category": RuleCategory.COVERAGE,
                "severity": Severity.WARNING,
                "record_id": records["offline2020"].record_id,
                "key": "offline2020",
                "fingerprints": _fp("cov-002"),
                "message": "'offline2020' is never cited in the manuscript.",
                "suppressions": (),
            }
        ),
    )
    changed = _with(
        report,
        verifications=tuple(verifications),
        issues=tuple(sorted(report.result.issues + extra, key=issue_sort_key)),
    )
    view = build_view(changed)
    found = {f.code: [i.label for i in f.items] for f in view.key_findings}
    assert found == {
        "likely_fabricated": [],
        "id_points_elsewhere": ["he2016deep"],
        "retracted": ["ghost2021"],
        "cited_missing": ["goodfellow2014"],
        "uncited": ["offline2020"],
    }
    text = render(changed).decode("utf-8")
    assert check_html(text.encode("utf-8")).errors == []
    table = text[text.index('id="key-findings"') : text.index('id="other-findings"')]
    assert (
        '<span class="badge tone-error" data-state="id_points_elsewhere">Identifier points elsewhere</span>'
        in table
    )
    # findings with nothing found are folded into one grey "None:" line, not given a row each
    assert 'data-finding="likely_fabricated"' not in table
    assert '<span class="none-line"><strong>None:</strong> likely fabricated references.</span>' in table


def test_findings_of_stages_that_did_not_run_say_so() -> None:
    report = sample_report()
    manifest = report.manifest.model_copy(update={"stages_run": ("ingest", "parse", "normalize")})
    text = render(Report(manifest=manifest, result=report.result, rules=report.rules)).decode("utf-8")
    table = text[text.index('id="key-findings"') : text.index('id="other-findings"')]
    assert (
        "Not checked by this command: likely fabricated references, identifiers that point elsewhere, "
        in table
    )
    assert "cited keys missing from the bibliography, uncited entries." in table
    assert 'data-finding="' not in table


@cache
def _verify_bib_report() -> Report:
    from tests.golden.verify_bib.scenario import run_replay

    return run_replay().report


@pytest.mark.integration
def test_likely_fabricated_publications_come_first_in_a_real_run() -> None:
    report = _verify_bib_report()
    view = build_view(report)
    fabricated = next(f for f in view.key_findings if f.code == "likely_fabricated")
    expected = sum(1 for v in report.result.verifications if v.verdict is Verdict.LIKELY_FABRICATED)
    assert fabricated.count == expected >= 3
    text = render(report).decode("utf-8")
    summary = text[text.index('id="summary"') : text.index('id="references"')]
    assert summary.index('data-finding="likely_fabricated"') < summary.index("<caption>Verdicts</caption>")
    for item in fabricated.items:
        assert item.href is not None and item.href in summary
