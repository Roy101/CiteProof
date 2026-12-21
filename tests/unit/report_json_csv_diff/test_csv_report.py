"""CSV exports: RFC 4180 shape, fixed columns, header comment, stable rows and round trips."""

from __future__ import annotations

import csv
import io

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.model.duplicates import RelatedLink
from citeproof.model.enums import MatchDecision, Population, RelatedKind, Severity
from citeproof.model.issue import Suppression
from citeproof.model.manifest import Report, SoftwareVersions
from citeproof.model.matching import MatchResult
from citeproof.model.metrics import MetricValue, ratio_value
from citeproof.model.suggestion import ReviewRequired
from citeproof.report.csv_report import (
    COLUMNS,
    CSV_FILES,
    csv_reports,
    duplicates_csv,
    issues_csv,
    manifest_header,
    matched_work,
    metrics_breakdown_csv,
    metrics_csv,
    read_csv,
    references_csv,
    related_csv,
)
from citeproof.report.textsafe import escape_direction
from tests.unit.report_json_csv_diff.builders import base_report, with_result

TRICKY_TITLE = 'Deep "Residual" Learning,\r\nfor Image Recognition — Ünïcödé'
FORMULA_TITLE = '=HYPERLINK("http://example.invalid","x")'


def _rewrite(rows: list[list[str]]) -> bytes:
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue().encode("utf-8")


def _raw_rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))


@pytest.fixture(scope="module")
def report() -> Report:
    base = base_report()
    rec, rec2 = base.result.records
    title = rec.fields["title"].model_copy(update={"value": TRICKY_TITLE, "raw": TRICKY_TITLE})
    rec = rec.model_copy(update={"fields": {**rec.fields, "title": title}})
    title2 = rec2.fields["title"].model_copy(update={"value": FORMULA_TITLE, "raw": FORMULA_TITLE})
    rec2 = rec2.model_copy(update={"fields": {**rec2.fields, "title": title2}})
    issue = base.result.issues[0]
    group = base.result.duplicate_groups[0]
    metrics = (
        MetricValue(
            key="doi_coverage",
            version="1.0.0",
            kind="ratio",
            population=Population.ORIGINAL_ENTRIES,
            numerator=1,
            denominator=3,
            value=ratio_value(1, 3),
            excluded_unknown=1,
        ),
        MetricValue(
            key="bibliography_size",
            version="1.0.0",
            kind="count",
            population=Population.ORIGINAL_ENTRIES,
            numerator=2,
            value="2",
        ),
        MetricValue(
            key="entry_type_distribution",
            version="1.0.0",
            kind="distribution",
            population=Population.UNIQUE_PUBLICATIONS,
            numerator=3,
            denominator=3,
            breakdown={"misc": 1, "article": 2},
        ),
        MetricValue(
            key="doi_coverage",
            version="1.0.0",
            kind="ratio",
            population=Population.ORIGINAL_ENTRIES,
            stratum="article",
            numerator=0,
            denominator=0,
            not_applicable=2,
        ),
    )
    related = (
        RelatedLink(
            a=rec.record_id,
            b=f"group:{group.group_id}",
            kind=RelatedKind.PREPRINT_OF,
            direction="a_to_b",
            rule_ids=("CP-DUP-005",),
        ),
    )
    review = (ReviewRequired(record_id=rec2.record_id, key=rec2.key, reasons=("verdict:UNRESOLVED", "a:b")),)
    return with_result(
        base,
        records=(rec, rec2),
        issues=(issue,),
        metrics=metrics,
        related_links=related,
        review_required=review,
    )


@pytest.fixture(scope="module")
def tables(report: Report) -> dict[str, bytes]:
    return csv_reports(report)


class TestShape:
    def test_every_file_is_written(self, tables: dict[str, bytes]) -> None:
        assert list(tables) == sorted(CSV_FILES) == sorted(COLUMNS)
        assert set(tables) >= {"references.csv", "issues.csv", "duplicates.csv", "metrics.csv"}

    @pytest.mark.parametrize("name", sorted(CSV_FILES))
    def test_round_trips_through_csv_reader(self, tables: dict[str, bytes], name: str) -> None:
        data = tables[name]
        rows = _raw_rows(data)
        assert _rewrite(rows) == data
        comments = [r for r in rows if r and r[0].startswith("#")]
        assert all(len(r) == 1 for r in comments)
        header = rows[len(comments)]
        assert tuple(header) == COLUMNS[name]
        assert all(len(r) == len(header) for r in rows[len(comments) :])

    @pytest.mark.parametrize("name", sorted(CSV_FILES))
    def test_crlf_utf8_without_bom(self, tables: dict[str, bytes], name: str) -> None:
        data = tables[name]
        assert not data.startswith(b"\xef\xbb\xbf")
        data.decode("utf-8")
        assert data.endswith(b"\r\n")
        outside_quotes = data.replace(b"\r\n", b"")
        # the only bare line breaks are the ones inside the quoted tricky title
        assert outside_quotes.count(b"\n") == 0 or name == "references.csv"

    @pytest.mark.parametrize("name", sorted(CSV_FILES))
    def test_read_csv(self, tables: dict[str, bytes], name: str) -> None:
        table = read_csv(tables[name])
        assert table.columns == COLUMNS[name]
        assert table.comments[0] == ("", f"citeproof {name} layout 1")

    def test_deterministic(self, report: Report, tables: dict[str, bytes]) -> None:
        assert csv_reports(report) == tables


class TestHeaderComment:
    def test_records_the_run_identity(self, report: Report, tables: dict[str, bytes]) -> None:
        m = report.manifest
        for data in tables.values():
            table = read_csv(data)
            assert table.comment("config_hash") == m.config_hash
            assert table.comment("rules_hash") == m.rules_hash
            assert table.comment("snapshot_id") == m.snapshot_id
            assert table.comment("result_hash") == m.result_hash
            assert table.comment("as_of_date") == m.as_of_date
            assert table.comment("suppressions_sha256") == m.state.suppressions_sha256
            assert table.comment("baseline_sha256") == m.state.baseline_sha256
            assert table.comment("approvals_sha256") == m.state.approvals_sha256
            assert table.comment("citeproof") == m.versions.citeproof
            assert table.comment("python") == "3.12.15"
            assert table.comment("packages") == "bibtexparser==2.1.0 rapidfuzz==3.14.7"
            assert table.comment("style") == "none"
            assert table.comment("engines") == "none"
            assert b"lab-pc-07" not in data

    def test_comment_values_cannot_break_the_csv(self, report: Report) -> None:
        versions = SoftwareVersions(
            citeproof='1.0,"x"\nnext',
            python="3.12.15",
            unicodedata="15.1.0",
            packages={"odd,name": 'v"1'},
        )
        manifest = report.manifest.model_copy(update={"versions": versions})
        header = dict(manifest_header(manifest))
        assert header["citeproof"] == "1.0__x__next"
        assert header["packages"] == "odd_name==v_1"
        data = metrics_csv(Report(manifest=manifest, result=report.result))
        rows = _raw_rows(data)
        assert _rewrite(rows) == data
        assert rows[1] == ["# citeproof: 1.0__x__next"]


class TestReferences:
    def test_rows(self, report: Report) -> None:
        rows = read_csv(references_csv(report)).dicts()
        assert [r["key"] for r in rows] == ["he2016deep", "HeZRS16"]
        first, second = rows
        assert first["title"] == TRICKY_TITLE
        assert second["title"] == "'" + FORMULA_TITLE
        assert first["path"] == "refs.bib" and first["ordinal"] == "0" and first["line"] == "3"
        assert first["verdict"] == "VERIFIED_WITH_CORRECTIONS"
        assert first["matched_work"] == "doi:10.1109/cvpr.2016.90"
        assert first["match_decision"] == "match" and first["match_weight"] == "14000"
        assert first["providers_found"] == "crossref" and first["providers_unavailable"] == ""
        assert first["field_differences"] == "1"
        assert (first["errors"], first["warnings"], first["infos"]) == ("0", "1", "0")
        assert first["first_author"] == "He" and first["author_count"] == str(
            len(report.result.records[0].authors)
        )
        assert first["doi"] == "10.1109/cvpr.2016.90"
        group = report.result.duplicate_groups[0]
        assert first["duplicate_group"] == second["duplicate_group"] == group.group_id
        assert first["duplicate_class"] == "confirmed"
        assert second["verdict"] == "" and second["review_required"] == "a:b; verdict:UNRESOLVED"
        assert first["review_required"] == ""

    def test_suppressed_issues_are_not_counted(self, report: Report) -> None:
        issue = report.result.issues[0]
        suppressed = issue.model_copy(
            update={"suppressions": (Suppression(kind="external", justification="checked by hand"),)}
        )
        rows = read_csv(references_csv(with_result(report, issues=(suppressed,)))).dicts()
        assert rows[0]["warnings"] == "0"
        issue_rows = read_csv(issues_csv(with_result(report, issues=(suppressed,)))).dicts()
        assert issue_rows[0]["suppressed"] == "yes"

    def test_records_sorted_by_path_then_ordinal(self, report: Report) -> None:
        rec, rec2 = report.result.records
        moved = rec2.model_copy(
            update={"location": rec2.location.model_copy(update={"path": "a.bib"}), "ordinal": 1}
        )
        rows = read_csv(references_csv(with_result(report, records=(rec, moved)))).dicts()
        assert [r["path"] for r in rows] == ["a.bib", "refs.bib"]


class TestIssues:
    def test_row(self, report: Report) -> None:
        (row,) = read_csv(issues_csv(report)).dicts()
        issue = report.result.issues[0]
        assert row["rule_id"] == "CP-META-001" and row["severity"] == Severity.WARNING.value
        assert row["category"] == "metadata" and row["field"] == "year"
        assert row["path"] == "refs.bib" and row["line"] == "3" and row["column"] == "1"
        assert row["pdf_page"] == "" and row["original"] == "" and row["expected"] == "2016"
        assert row["correction_policy"] == "suggest"
        assert issue.fix is not None and row["correction_id"] == issue.fix.correction_id
        assert row["evidence_count"] == "1"
        assert row["baseline_state"] == "" and row["suppressed"] == "no"
        assert row["fingerprint_identity"] == "a" * 32 and row["fingerprint_value"] == "b" * 32

    def test_suppression_not_computed_is_empty(self, report: Report) -> None:
        issue = report.result.issues[0].model_copy(update={"suppressions": None})
        (row,) = read_csv(issues_csv(with_result(report, issues=(issue,)))).dicts()
        assert row["suppressed"] == ""

    def test_message_with_formula_start_is_guarded(self, report: Report) -> None:
        issue = report.result.issues[0].model_copy(update={"message": "-1 pages", "original": "@x"})
        (row,) = read_csv(issues_csv(with_result(report, issues=(issue,)))).dicts()
        assert row["message"] == "'-1 pages" and row["original"] == "'@x"


class TestDuplicates:
    def test_members(self, report: Report) -> None:
        rows = read_csv(duplicates_csv(report)).dicts()
        group = report.result.duplicate_groups[0]
        assert [(r["key"], r["canonical"], r["migrate_to"]) for r in rows] == [
            ("he2016deep", "yes", ""),
            ("HeZRS16", "no", "he2016deep"),
        ]
        assert {r["group_id"] for r in rows} == {group.group_id}
        assert {r["class"] for r in rows} == {"confirmed"}
        assert rows[0]["path"] == "refs.bib" and rows[0]["triggered_rule_ids"] == ""

    def test_related(self, report: Report) -> None:
        (row,) = read_csv(related_csv(report)).dicts()
        assert row["a_key"] == "he2016deep" and row["b_key"] == "he2016deep"
        assert row["kind"] == "preprint_of" and row["direction"] == "a_to_b"
        assert row["rule_ids"] == "CP-DUP-005" and row["evidence_count"] == "0"


class TestMetrics:
    def test_metrics_columns_follow_the_statistics_catalogue(self) -> None:
        assert COLUMNS["metrics.csv"] == (
            "key",
            "version",
            "population",
            "stratum",
            "kind",
            "numerator",
            "denominator",
            "value",
            "excluded_unknown",
            "not_applicable",
        )
        assert COLUMNS["metrics_breakdown.csv"] == ("key", "population", "stratum", "bucket", "count")

    def test_values(self, report: Report) -> None:
        rows = read_csv(metrics_csv(report)).rows
        assert rows == (
            ("bibliography_size", "1.0.0", "original_entries", "", "count", "2", "", "2", "0", "0"),
            ("doi_coverage", "1.0.0", "original_entries", "", "ratio", "1", "3", "0.333333", "1", "0"),
            ("doi_coverage", "1.0.0", "original_entries", "article", "ratio", "0", "0", "", "0", "2"),
            (
                "entry_type_distribution",
                "1.0.0",
                "unique_publications",
                "",
                "distribution",
                "3",
                "3",
                "",
                "0",
                "0",
            ),
        )

    def test_breakdown(self, report: Report) -> None:
        rows = read_csv(metrics_breakdown_csv(report)).rows
        assert rows == (
            ("entry_type_distribution", "unique_publications", "", "article", "2"),
            ("entry_type_distribution", "unique_publications", "", "misc", "1"),
        )


class TestReader:
    def test_rejects_a_ragged_row(self) -> None:
        with pytest.raises(ValueError, match="row 1 has 1 cells"):
            read_csv(b"# x\r\na,b\r\n1\r\n")

    def test_rejects_missing_header(self) -> None:
        with pytest.raises(ValueError, match="missing CSV header"):
            read_csv(b"# x\r\n")

    def test_rejects_unterminated_comment(self) -> None:
        with pytest.raises(ValueError, match="unterminated"):
            read_csv(b"# x")


_TEXT = st.text(st.characters(codec="utf-8"), max_size=40)


@settings(max_examples=60, deadline=None)
@given(title=_TEXT, key=st.from_regex(r"[A-Za-z0-9_:\-]{1,20}", fullmatch=True))
def test_any_text_round_trips(title: str, key: str) -> None:
    base = base_report()
    rec, rec2 = base.result.records
    field = rec.fields["title"].model_copy(update={"value": title, "raw": title})
    rec = rec.model_copy(update={"fields": {**rec.fields, "title": field}, "key": key})
    report = with_result(base, records=(rec, rec2))
    data = references_csv(report)
    rows = _raw_rows(data)
    assert _rewrite(rows) == data
    row = read_csv(data).dicts()[0]
    guarded = title.startswith(("=", "+", "-", "@", "\t", "\r"))
    shown = escape_direction(title)  # direction controls are shown as codes
    assert row["title"] == ("'" + shown if guarded else shown)
    assert row["key"] == ("'" + key if key.startswith("-") else key)


def _best(candidate: str, cluster: str) -> MatchResult:
    return MatchResult(
        record_id="r",
        candidate_id=candidate,
        work_cluster_id=cluster,
        comparisons=(),
        constraints=(),
        total_weight=13000,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(),
    )


def test_matched_work_names_the_matched_registry_record() -> None:
    """ligo2016: the article (PRL DOI) was the best match, but its cluster also held an
    aggregator record of the preprint, and the column showed the preprint's arXiv id."""
    prl = "10.1103/physrevlett.116.061102"
    assert matched_work(_best(f"crossref:{prl}", "arxiv:1602.03837")) == f"doi:{prl}"
    # an arXiv DOI record and records of other providers keep the cluster id
    assert matched_work(_best("datacite:10.48550/arxiv.1602.03837", "arxiv:1602.03837")) == "arxiv:1602.03837"
    assert matched_work(_best("openalex:W2290406924", "arxiv:1602.03837")) == "arxiv:1602.03837"
