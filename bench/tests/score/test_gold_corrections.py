"""Gold and scoring corrections: issue-gold adjudications, extraction-gold adjudications, the
family-name comparison form and the PDF duplicate-group key mapping (EVALUATION.md 13.20)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from citeproof_bench.adjudicate import apply_issue_adjudications, gold_row_sha256
from citeproof_bench.score import consistency
from citeproof_bench.score.common import GoldSet, Projection
from citeproof_bench.score.consistency import consistency_rows
from citeproof_bench.score.extraction import (
    DocGold,
    GoldEntry,
    GoldFields,
    apply_extraction_adjudications,
    fields_equal,
    fold_family,
)


def _issue(code: str, rules: list[str], lk: str | None, polarity: str = "expected") -> dict[str, Any]:
    return {
        "case_id": "K-dev-001",
        "code": code,
        "discriminator": None,
        "expected_page": None,
        "field": None,
        "logical_key": lk,
        "note": None,
        "polarity": polarity,
        "rule_ids": rules,
        "split": "dev",
        "suite": "K",
        "track": "tex",
    }


def test_issue_adjudications_update_remove_add_and_stale() -> None:
    dash = _issue("S-DASH", ["CP-STYLE-005"], "key:a")
    mix = _issue("K-VENUE-MIX", ["CP-CONS-001"], None)
    issues = {"K-dev-001": [dash, mix]}
    added = _issue("ORGANIC", ["CP-CONS-003"], "key:b")
    entries = [
        {
            "action": "update",
            "case_id": "K-dev-001",
            "gold_sha256": gold_row_sha256(dash),
            "changes": {"rule_ids": ["CP-STYLE-001"]},
            "procedure": "style-dash-rendered@1",
        },
        {"action": "remove", "case_id": "K-dev-001", "gold_sha256": gold_row_sha256(mix), "procedure": "p@1"},
        {"action": "add", "case_id": "K-dev-001", "row": added, "procedure": "organic-finding-review@1"},
        # the same removal again no longer finds its row: stale, never applied elsewhere
        {"action": "remove", "case_id": "K-dev-001", "gold_sha256": gold_row_sha256(mix), "procedure": "p@1"},
    ]
    counts = apply_issue_adjudications(issues, entries)
    assert counts == {"applied": 3, "stale": 1}
    rows = issues["K-dev-001"]
    assert [r["code"] for r in rows] == ["S-DASH", "ORGANIC"]
    assert rows[0]["rule_ids"] == ["CP-STYLE-001"]
    assert rows[0]["adjudication"]["previous"] == {"rule_ids": ["CP-STYLE-005"]}
    assert rows[1]["adjudication"]["procedure"] == "organic-finding-review@1"
    with pytest.raises(ValueError, match="unknown issue adjudication action"):
        apply_issue_adjudications(issues, [{"action": "drop", "case_id": "x", "procedure": "p@1"}])


def test_committed_issue_and_extraction_logs_apply_without_stale_entries() -> None:
    gold = GoldSet.load()
    assert gold.issue_adjudications["stale"] == 0 and gold.issue_adjudications["applied"] >= 1
    dash = [g for rows in gold.issues.values() for g in rows if g["code"] == "S-DASH"]
    assert dash and all(g["rule_ids"] == ["CP-STYLE-001"] for g in dash)
    nocite = [g for rows in gold.issues.values() for g in rows if g["code"] == "CONTROL-NOCITE"]
    assert nocite and all(g["tracks"] == ["tex"] for g in nocite)


def _proj(track: str, data: dict[str, Any]) -> Projection:
    return Projection(f"K-dev-001.{track}", "K-dev-001", "K", "dev", track, None, 0, data)


def test_tex_only_control_is_not_scored_on_the_pdf_track() -> None:
    control = {**_issue("CONTROL-NOCITE", ["CP-COV-002"], "key:n", "forbidden"), "tracks": ["tex"]}
    gold = GoldSet(issues={"K-dev-001": [control]})
    issue = {"rule_id": "CP-COV-002", "logical_key": "key:n", "key": "n", "discriminator": None}
    data = {"issues": [issue], "records": []}
    rows, _left = consistency_rows("dev", "default", [_proj("tex", data)], gold)
    alarms = {r.stratum: r for r in rows if r.metric == "control_false_alarm_rate"}
    assert alarms["track=tex|all"].numerator == 1
    rows, _left = consistency_rows("dev", "default", [_proj("pdf", data)], gold)
    assert not [r for r in rows if r.metric == "control_false_alarm_rate"]


def test_pdf_duplicate_group_members_map_to_gold_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(consistency, "record_key_map", lambda _p, _g: {"r1": "a", "r2": "b"})
    data = {
        "records": [
            {"record_id": "r1", "logical_key": "pdf:x1"},
            {"record_id": "r2", "logical_key": "pdf:x2"},
        ],
        "issues": [
            {"rule_id": "CP-DUP-001", "logical_key": "group:pdf:x2,pdf:x1", "record_id": "r1"},
            {"rule_id": "CP-COV-002", "logical_key": "pdf:x2", "record_id": "r2"},
        ],
    }
    got = consistency.normalized_issues(_proj("pdf", data), GoldSet())
    assert got[0]["logical_key"] == "group:key:a,key:b"
    assert got[1]["logical_key"] == "key:b" and got[1]["key"] == "b"


def test_family_name_comparison_form() -> None:
    assert fold_family("de Alecrim Jr.") == "alecrim"
    assert fold_family("Wurmbrand, Susanne") == "wurmbrand"
    assert fold_family("van der Hulst") == "hulst"
    assert fold_family("Sandvik") == "sandvik"
    assert fold_family("III") == "iii"  # a lone word is kept
    assert fields_equal("authors", ("Vargas", "Alecrim"), ("Vargas", "de Alecrim Jr."))
    assert not fields_equal("authors", ("Vargas", "Jr"), ("Vargas", "de Alecrim Jr."))


def _doc(fields: GoldFields) -> DocGold:
    return DocGold(
        doc_id="gen-R-dev-002.plainnat",
        group="generated",
        split="dev",
        entries_source="generator",
        entries=(GoldEntry(index=27, key="k", text=None, fields=fields, field_method="generator"),),
        anchors_valid=True,
    )


def test_extraction_adjudications_apply_only_to_the_recorded_value() -> None:
    gold = _doc(GoldFields(doi="10.1109/bibe.2012.6399738", authors=("Adger, DavidGillian Ramchand",)))
    entries = [
        {
            "doc_id": "gen-R-dev-002.plainnat",
            "gold_index": 27,
            "field": "doi",
            "previous": "10.1109/bibe.2012.6399738",
            "value": "10.1109/bibe.201-2.6399738",
        },
        {
            "doc_id": "gen-R-dev-002.plainnat",
            "gold_index": 27,
            "field": "authors",
            "previous": ["Adger, DavidGillian Ramchand"],
            "value": None,
        },
        {
            "doc_id": "gen-R-dev-002.plainnat",
            "gold_index": 27,
            "field": "title",
            "previous": "x",
            "value": "y",
        },
        {"doc_id": "other", "gold_index": 27, "field": "doi", "previous": None, "value": "z"},
    ]
    new, applied, stale = apply_extraction_adjudications(gold, entries)
    assert (applied, stale) == (2, 1)
    assert new.entries[0].fields.doi == "10.1109/bibe.201-2.6399738"
    assert new.entries[0].fields.authors is None  # not scored
    assert new.entries[0].fields.title is None


def test_points_elsewhere_is_true_for_a_donor_identifier_hybrid_whose_doi_is_printed(
    make_ref: Callable[..., Any],
) -> None:
    from citeproof_bench.score.fabricated import ipe_true

    ref = make_ref

    hybrid = {"gold_class": "hybrid", "generator_type": "H-TA/VI"}
    assert ipe_true(ref(verdict="ID_POINTS_ELSEWHERE", doi_in_input=True, **hybrid))
    # the style did not print the donor DOI: the statement is not about the reference read
    assert not ipe_true(ref(verdict="ID_POINTS_ELSEWHERE", doi_in_input=False, **hybrid))
    assert not ipe_true(
        ref(verdict="ID_POINTS_ELSEWHERE", doi_in_input=True, gold_class="hybrid", generator_type="H-COAUTH")
    )
    assert ipe_true(ref(verdict="ID_POINTS_ELSEWHERE", gold_class="wrong_doi"))
    assert not ipe_true(ref(verdict="ID_POINTS_ELSEWHERE", gold_class="genuine_clean"))


def test_brace_protected_corporate_author_is_one_literal_name() -> None:
    from citeproof_bench.score.common import parse_names
    from citeproof_bench.score.correction import diff_correct

    # values carry their field delimiters: one more brace pair protects the corporate name
    assert parse_names("{{Atlas Collaboration}}") == [("Atlas Collaboration", "")]
    assert parse_names("{Atlas Collaboration}") == [("Collaboration", "Atlas")]
    assert parse_names("{{Atlas Collaboration} and Aad, G.}") == [("Atlas Collaboration", ""), ("Aad", "G.")]
    gold = {"authors": [{"family": "Atlas Collaboration", "initials": "", "literal": True}]}
    assert diff_correct("author", "{{Atlas Collaboration}}", gold)
    assert not diff_correct("author", "Collaboration, Atlas", gold)


def test_issue_adjudications_of_another_corpus_make_no_rows_and_no_stale_count() -> None:
    issues: dict[str, list[dict[str, object]]] = {"R-dev-001": []}
    entries = [
        {"action": "add", "case_id": "R-dev-999", "procedure": "p@1", "row": {"code": "x"}},
        {"action": "remove", "case_id": "R-dev-999", "procedure": "p@1", "gold_sha256": "0" * 64},
    ]
    counts = apply_issue_adjudications(issues, entries, cases={"R-dev-001"})
    assert counts == {"applied": 0, "stale": 0}
    assert set(issues) == {"R-dev-001"}


def test_an_adjudication_tagged_with_another_corpus_is_left_out() -> None:
    from citeproof_bench.adjudicate import for_corpus

    entries = [
        {"case_id": "a", "corpus": "corpus-v2"},
        {"case_id": "b"},
        {"case_id": "c", "corpus": "corpus-v3"},
    ]
    assert [e["case_id"] for e in for_corpus(entries, "corpus-v3")] == ["b", "c"]
