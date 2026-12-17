"""Unit tests of the report view model, the filters and the rendering options."""

from __future__ import annotations

import pytest

from citeproof.core.diagnostics import diagnostic
from citeproof.model.enums import (
    BaselineState,
    MetricUnit,
    Population,
    RelatedKind,
    RetractionStatus,
    RuleCategory,
    Severity,
    Verdict,
)
from citeproof.model.fields import Diagnostic
from citeproof.model.location import SourceLocation
from citeproof.model.metrics import MetricDefinition, MetricTerm
from citeproof.report import html_report
from citeproof.report.html_report import (
    FILTERS,
    RETRACTION_TONE,
    SEVERITY_TONE,
    VERDICT_LABEL,
    VERDICT_ORDER,
    VERDICT_TONE,
    anchor_id,
    build_view,
    diagnostic_message,
    format_location,
    render_html,
    stylesheet_csp,
)
from tests.unit.report_html.helpers import render
from tests.unit.report_html.sample import sample_report


# ----------------------------------------------------------------------------- vocabularies
def test_every_verdict_has_a_label_tone_and_place() -> None:
    assert set(VERDICT_ORDER) == set(Verdict)
    assert len(VERDICT_ORDER) == len(set(VERDICT_ORDER))
    assert set(VERDICT_LABEL) == set(Verdict) == set(VERDICT_TONE)
    assert set(html_report.VERDICT_MEANING) == set(Verdict)


def test_verdict_colours_follow_the_visual_system() -> None:
    assert VERDICT_TONE[Verdict.LIKELY_FABRICATED] == "error"
    assert VERDICT_TONE[Verdict.ID_POINTS_ELSEWHERE] == "error"
    for v in (Verdict.METADATA_MISMATCH, Verdict.HYBRID_SUSPECTED, Verdict.AMBIGUOUS):
        assert VERDICT_TONE[v] == "warning"
    assert VERDICT_TONE[Verdict.VERIFIED] == "verified"
    for v in (Verdict.UNVERIFIED, Verdict.UNRESOLVED, Verdict.NOT_CHECKED):
        assert VERDICT_TONE[v] == "neutral"


def test_every_enum_value_has_a_label() -> None:
    assert set(SEVERITY_TONE) == set(Severity)
    assert set(RETRACTION_TONE) == set(RetractionStatus)
    assert set(html_report.RETRACTION_LABEL) == set(RetractionStatus)
    assert set(html_report.CATEGORY_LABEL) == set(RuleCategory)
    assert set(html_report.BASELINE_LABEL) == set(BaselineState)
    assert set(html_report.RELATED_LABEL) == set(RelatedKind)


def test_filters_are_strings_and_complete() -> None:
    assert sorted(FILTERS) == list(FILTERS)
    assert FILTERS["verdict_label"](Verdict.NOT_CHECKED) == "Not checked"
    assert FILTERS["severity_tone"](Severity.WARNING) == "warning"
    assert FILTERS["humanize"](Population.ORIGINAL_ENTRIES) == "original entries"
    assert FILTERS["anchor"]("ab:1", "ref") == "ref-ab-1"
    assert FILTERS["related_label"](RelatedKind.ERRATUM) == "is an erratum to"
    assert FILTERS["baseline_label"](None) == ""


# ----------------------------------------------------------------------------- helpers
def test_anchor_id_is_a_valid_html_id() -> None:
    assert anchor_id("ref", "0123456789abcdef:12") == "ref-0123456789abcdef-12"
    assert anchor_id("x", "a b/c<d>") == "x-a-b-c-d-"


@pytest.mark.parametrize(
    ("loc", "expected"),
    [
        (None, ""),
        (SourceLocation(path="refs.bib", line=12, column=3), "refs.bib:12:3"),
        (SourceLocation(path="refs.bib", line=12), "refs.bib:12"),
        (SourceLocation(path="paper.pdf", pdf_page=4), "paper.pdf, p. 4"),
        (SourceLocation(path="paper.pdf", pdf_page=4, page_label="4"), "paper.pdf, p. 4"),
        (SourceLocation(path="paper.pdf", pdf_page=4, page_label="iv"), "paper.pdf, p. 4 (printed iv)"),
        (SourceLocation(path="paper.tex", line=3, pdf_page=1), "paper.tex:3, p. 1"),
        (SourceLocation(logical="he2016deep.title"), "he2016deep.title"),
        (SourceLocation(), ""),
    ],
)
def test_format_location(loc: SourceLocation | None, expected: str) -> None:
    assert format_location(loc) == expected


def test_diagnostic_messages_use_the_fixed_templates() -> None:
    d = diagnostic("bib.crossref_missing", {"parent": "p", "key": "k"})
    assert diagnostic_message(d) == "Cross-reference 'p' of 'k' does not exist."
    plugin = Diagnostic(code="plugin.custom_code", args={"b": "2", "a": "1"})
    assert diagnostic_message(plugin) == "plugin.custom_code(a=1, b=2)"
    assert diagnostic_message(Diagnostic(code="plugin.bare")) == "plugin.bare"


def test_stylesheet_csp_hashes_the_exact_text() -> None:
    csp = stylesheet_csp("a{color:#1f2328}")
    assert csp.startswith("default-src 'none'; style-src 'sha256-")
    assert stylesheet_csp("a{color:#1f2328} ") != csp


@pytest.mark.parametrize(
    "bad", ["a{}</style><script>x</script>", "<!-- a -->", "@import 'x.css';", "a{background:url(x.png)}"]
)
def test_unsafe_stylesheets_are_refused(bad: str) -> None:
    from citeproof.adapters.templates import template_environment

    with pytest.raises(ValueError, match="stylesheet"):
        render_html(sample_report(), template_environment(), stylesheet=bad)


def test_clean_text_replaces_characters_html_forbids() -> None:
    clean = html_report._clean_text
    assert clean("a\x00b\x0bc\td\ne\rf\x7f") == "a�b�c\td\ne\rf�"
    assert clean("x\udcffy") == "x�y"
    assert clean("Gödel") == "Gödel"


# ----------------------------------------------------------------------------- view model
def test_issues_are_ordered_most_serious_first_with_suppressed_last() -> None:
    view = build_view(sample_report())
    order = [(r.suppressed, r.issue.severity) for r in view.issues]
    assert order[0] == (False, Severity.ERROR)
    assert order[-1][0] is True
    ranks = [-sev.rank for sup, sev in order if not sup]
    assert ranks == sorted(ranks)


def test_summary_counts() -> None:
    report = sample_report()
    view = build_view(report)
    counts = {row.code: row.count for row in view.verdict_rows}
    assert [row.code for row in view.verdict_rows] == [v.value for v in VERDICT_ORDER]
    assert counts["VERIFIED"] == 1 and counts["VERIFIED_WITH_CORRECTIONS"] == 1
    assert counts["UNVERIFIED"] == 1 and counts["NOT_CHECKED"] == 1
    assert sum(counts.values()) + view.not_verified == len(report.result.records)
    # the 'off' baseline-absent issue is not counted; the suppressed one is counted apart
    assert view.severity_totals == (1, 1, 2)
    assert view.suppressed_total == 1
    by_cat = {row.category: row for row in view.category_rows}
    assert RuleCategory.COVERAGE not in by_cat
    assert by_cat[RuleCategory.INTEGRITY].suppressed == 1
    assert by_cat[RuleCategory.INTEGRITY].counts == (0, 0, 0)
    assert {row.code: row.count for row in view.baseline_rows} == {
        "new": 3,
        "updated": 1,
        "unchanged": 1,
        "absent": 1,
    }


def test_records_rows() -> None:
    view = build_view(sample_report())
    labels = [row.ref.label for row in view.records]
    # ordered by source path, then by position in the file
    assert labels == [
        "[1] He et al. 2016, Deep residual learning for image recognition",
        "he2016deep",
        "HeZRS16",
        "ghost2021",
        "offline2020",
        "he2015arxiv",
    ]
    printed = view.records[0].ref
    assert printed.secondary is not None and printed.secondary.startswith("pdf:")
    assert printed.mono is False
    he = view.records[1]
    assert (he.found, he.not_found, he.unavailable) == (2, 0, 1)
    assert he.severity_counts == (0, 0, 1)
    assert len(he.corrections) == 1
    assert he.citation_count == 1
    assert he.fields[0][0] == "doi"
    ghost = view.records[3]
    assert ghost.review_reasons == ("verdict:UNVERIFIED",)
    assert ghost.severity_counts == (0, 0, 0)  # its only issue is suppressed


def test_references_between_sections_resolve() -> None:
    view = build_view(sample_report())
    group = view.groups[0]
    assert group.canonical.label == "HeZRS16"
    assert [m.canonical for m in group.members] == [False, True]
    related = view.related[0]
    labels = {related.a.label, related.b.label}
    assert labels == {"he2015arxiv", "group of HeZRS16"}
    assert all(ref.href and ref.href.startswith("#") for ref in (related.a, related.b))
    assert view.migrations[0].group.href == f"#dup-{group.group.group_id}"
    assert [t.label for t in view.citations[0].targets] == ["he2016deep", "HeZRS16"]
    assert view.links[0].right.label.startswith("[1] He et al. 2016, ")
    unknown = html_report._Refs((), ()).any("group:missing")
    assert unknown.href is None and unknown.label == "group:missing"


def test_rules_table_merges_descriptors_applicability_and_issue_counts() -> None:
    view = build_view(sample_report())
    rows = {r.rule_id: r for r in view.rules}
    assert list(rows) == sorted(rows)
    assert rows["CP-ZZZ-999"].descriptor is None and rows["CP-ZZZ-999"].applicability is not None
    assert rows["CP-INT-006"].applicability is None and rows["CP-INT-006"].issues == 1
    assert rows["CP-COV-003"].issues == 1


def test_metric_definitions_add_names() -> None:
    definition = MetricDefinition(
        key="entry_verified_rate",
        name="Verified entry rate",
        version="1.0.0",
        unit=MetricUnit.ENTRY,
        kind="ratio",
        populations=(Population.ORIGINAL_ENTRIES,),
        definition="Share of entries that were verified.",
        measurement_function="X = A / B",
        numerator=MetricTerm(id="A", description="verified entries"),
        denominator=MetricTerm(id="B", description="entries with a decided verdict"),
        applicability="always",
        missing_data_policy="exclude unknown",
    )
    view = build_view(sample_report(), (definition,))
    row = next(m for m in view.metrics if m.metric.key == "entry_verified_rate")
    assert (row.name, row.measurement) == ("Verified entry rate", "X = A / B")
    text = render(sample_report(), metric_definitions=(definition,)).decode("utf-8")
    assert "Verified entry rate" in text and "X = A / B" in text
    distribution = next(m for m in view.metrics if m.metric.key == "verdict_distribution")
    assert [k for k, _ in distribution.breakdown] == sorted(k for k, _ in distribution.breakdown)


# ----------------------------------------------------------------------------- rendering options
def test_evidence_links_only_with_an_evidence_base() -> None:
    static = render(sample_report()).decode("utf-8")
    assert 'href="/evidence/' not in static
    linked = render(sample_report(), evidence_base="/evidence/").decode("utf-8")
    assert 'href="/evidence/' in linked


def test_title_override_and_header_context() -> None:
    text = render(sample_report(), title="Thesis bibliography").decode("utf-8")
    assert "<title>Thesis bibliography</title>" in text
    assert "<h1>Thesis bibliography</h1>" in text
    assert "check report, as of 2026-12-11" in text


def test_sections_of_stages_that_did_not_run_say_so() -> None:
    report = sample_report()
    manifest = report.manifest.model_copy(update={"stages_run": ("ingest", "parse", "normalize")})
    from citeproof.model.manifest import Report

    text = render(Report(manifest=manifest, result=report.result, rules=report.rules)).decode("utf-8")
    for message in (
        "Verification did not run for this command",
        "Duplicate detection did not run for this command.",
        "Style rendering did not run for this command.",
        "Statistics were not computed for this command.",
    ):
        assert message in text


def test_empty_sections_say_there_is_nothing() -> None:
    report = sample_report()
    empty = report.result.model_copy(
        update={
            "issues": (),
            "corrections": (),
            "review_required": (),
            "duplicate_groups": (),
            "related_links": (),
            "key_migration_map": None,
            "key_renames": (),
            "citations": (),
            "record_links": (),
            "renders": (),
            "style_comparisons": (),
            "metrics": (),
            "suggestions": (),
            "diagnostics": (),
        }
    )
    from citeproof.model.manifest import Report

    manifest = report.manifest.model_copy(update={"result_hash": empty.content_hash()})
    text = render(Report(manifest=manifest, result=empty, rules=report.rules)).decode("utf-8")
    for message in (
        "No rule reported an issue.",
        "No corrections were proposed.",
        "No reference needs manual review.",
        "No duplicate entries were found.",
        "No citations were read",
        "No style was configured or detected",
        "No metric was applicable to these inputs.",
        "No change to the manuscript text is suggested.",
        "No diagnostics.",
        "No issues.",
    ):
        assert message in text, message
