"""Rule catalogue completeness: every packaged rule id has a positive and a negative fixture test.

``FIXTURE_TESTS`` maps each rule id of RULE_SPECIFICATION.md section 15 (kept equal to
``data/rules/*.yaml`` by ``tests/test_builtin_rules.py``) to the test that shows the rule firing
on a planted fixture and the test that shows it silent on a clean one. Both may be the same
test when it asserts both sides (the parametrized ``positive_and_negative`` tables).

The checks below make the index honest: the keys equal the packaged ids, every referenced
test function exists, and its module names the rule id.
"""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = ROOT / "src" / "citeproof" / "data" / "rules"
TESTS = ROOT / "tests"

_CONS = "unit/consistency/test_checks_rules.py"
_DUP = "unit/duplicates/test_stage_rules.py"
_SUPP = "unit/rules_engine/test_suppressions_baseline.py"
_CLEAN_ENG = "integration/pipeline_verify/test_engine_rules_clean_run.py::test_engine_rule_is_evaluated_and_silent_on_a_clean_run"
_EXT = "integration/extraction/test_extraction_rules.py"
_TXT = "integration/extraction/test_parse_reflist.py"
_INT = "unit/rulepack_syntax_integrity/test_integrity_pack.py"
_META = "unit/rulepack_metadata_status/test_metadata_pack.py"
_STAT = "unit/rulepack_metadata_status/test_status_pack.py"
_STYLE = "integration/style_compare/test_checks.py"
_SYN = "unit/rulepack_syntax_integrity/test_syntax_pack.py"


def _both(ref: str) -> tuple[str, str]:
    return ref, ref


FIXTURE_TESTS: dict[str, tuple[str, str]] = {
    # manuscript consistency and coverage
    **{
        rid: (f"{_CONS}::test_planted_latex_project", f"{_CONS}::test_clean_latex_project")
        for rid in (
            "CP-CONS-001",
            "CP-CONS-002",
            "CP-CONS-003",
            "CP-CONS-004",
            "CP-CONS-006",
            "CP-CONS-007",
            "CP-CONS-008",
            "CP-COV-001",
            "CP-COV-002",
        )
    },
    "CP-CONS-005": _both(f"{_CONS}::test_title_case_mix_rule"),
    "CP-COV-003": (f"{_CONS}::test_no_citations_rule", f"{_CONS}::test_clean_latex_project"),
    # duplicates
    **{
        f"CP-DUP-00{n}": (
            f"{_DUP}::test_every_duplicate_rule_fires_on_the_planted_fixture",
            f"{_DUP}::test_no_duplicate_rule_fires_on_the_clean_fixture",
        )
        for n in range(1, 10)
    },
    # engine diagnostics
    "CP-ENG-001": (f"{_SUPP}::test_unjustified_and_unused_directives_become_engine_issues", _CLEAN_ENG),
    "CP-ENG-002": (f"{_SUPP}::test_unjustified_and_unused_directives_become_engine_issues", _CLEAN_ENG),
    "CP-ENG-003": _both(
        "golden/corrections/test_corrections_golden.py::test_approval_survives_unrelated_edit_and_orphans_after_value_change"
    ),
    "CP-ENG-004": (
        "integration/render_bibtex/test_engine.py::test_modified_recorded_version_differs_lenient_gives_cp_eng_004",
        _CLEAN_ENG,
    ),
    "CP-ENG-005": (f"{_SUPP}::test_external_record_matching_value_status_and_expiry", _CLEAN_ENG),
    "CP-ENG-006": (f"{_SUPP}::test_deprecated_ids_in_directives_apply_to_the_replacement", _CLEAN_ENG),
    "CP-ENG-007": (
        "integration/pipeline_verify/test_provider_unavailable.py::test_offline_run_reports_every_consulted_provider_once",
        "integration/pipeline_verify/test_provider_unavailable.py::test_disabled_providers_are_not_reported",
    ),
    # extraction uncertainty
    "CP-EXT-001": (
        f"{_EXT}::test_low_confidence_pdf_references_are_reported",
        f"{_EXT}::test_bib_entries_and_confident_extractions_are_not_reported",
    ),
    "CP-EXT-002": _both(f"{_EXT}::test_label_only_identity_is_reported"),
    "CP-EXT-003": (
        f"{_EXT}::test_anchors_disagreeing_with_a_stale_bbl_are_reported",
        f"{_EXT}::test_consistent_anchors_are_not_reported",
    ),
    **{
        rid: (
            f"{_TXT}::test_unreadable_and_identifier_only_references_are_reported",
            f"{_TXT}::test_readable_references_are_not_reported",
        )
        for rid in ("CP-EXT-004", "CP-EXT-005")
    },
    "CP-EXT-006": (
        f"{_TXT}::test_list_that_cannot_be_split_is_reported",
        f"{_TXT}::test_readable_references_are_not_reported",
    ),
    "CP-EXT-007": (
        f"{_TXT}::test_heading_and_leading_text_are_reported",
        f"{_TXT}::test_readable_references_are_not_reported",
    ),
    # reference integrity
    **{
        rid: _both(f"{_INT}::test_verdict_rules_fire_only_for_their_verdict")
        for rid in (
            "CP-INT-001",
            "CP-INT-002",
            "CP-INT-003",
            "CP-INT-004",
            "CP-INT-005",
            "CP-INT-006",
            "CP-INT-007",
            "CP-INT-014",
        )
    },
    **{
        rid: _both(f"{_INT}::test_identifier_rules")
        for rid in ("CP-INT-008", "CP-INT-009", "CP-INT-010", "CP-INT-013")
    },
    **{rid: _both(f"{_INT}::test_signal_rules") for rid in ("CP-INT-011", "CP-INT-012", "CP-INT-015")},
    # metadata accuracy
    "CP-META-001": _both(f"{_META}::test_metadata_mismatch_rule_reads_only_the_verdict"),
    **{
        f"CP-META-{n:03d}": _both(f"{_META}::test_rule_positive_and_negative")
        for n in (2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15)
    },
    "CP-META-009": _both(f"{_META}::test_year_after_reference_date_uses_the_run_date_only"),
    # publication status
    **{
        rid: (f"{_STAT}::test_retraction_rules_positive", f"{_STAT}::test_retraction_rules_negative")
        for rid in ("CP-STAT-001", "CP-STAT-002", "CP-STAT-004", "CP-STAT-005", "CP-STAT-006", "CP-STAT-008")
    },
    "CP-STAT-003": (
        f"{_STAT}::test_superseded_preprint_from_a_registry_relation",
        f"{_STAT}::test_preprint_without_a_known_published_version",
    ),
    "CP-STAT-007": _both(f"{_STAT}::test_notice_cited_instead_of_the_work"),
    # style compliance
    **{
        rid: (f"{_STYLE}::test_pack_positive_cases", f"{_STYLE}::test_pack_negative_cases")
        for rid in ("CP-STYLE-001", "CP-STYLE-003", "CP-STYLE-004", "CP-STYLE-010", "CP-STYLE-011")
    },
    # the clean pack case leaves CP-STYLE-005 only on the entry with the bad field forms
    "CP-STYLE-005": (f"{_STYLE}::test_pack_positive_cases", f"{_STYLE}::test_pack_negative_cases"),
    "CP-STYLE-002": (f"{_CONS}::test_numeric_pdf_rules", f"{_CONS}::test_numeric_latex_ordering_rules"),
    "CP-STYLE-006": (f"{_CONS}::test_numeric_latex_ordering_rules", f"{_CONS}::test_numeric_pdf_rules"),
    "CP-STYLE-007": (f"{_CONS}::test_numeric_latex_ordering_rules", f"{_CONS}::test_numeric_pdf_rules"),
    "CP-STYLE-008": (f"{_CONS}::test_author_year_pdf_rules", f"{_CONS}::test_numeric_pdf_rules"),
    "CP-STYLE-009": (f"{_CONS}::test_numeric_pdf_rules", f"{_CONS}::test_numeric_latex_ordering_rules"),
    # bibtex syntax
    "CP-SYN-001": _both(f"{_SYN}::test_syn_001_failed_block_projects_the_stage_finding"),
    "CP-SYN-002": _both(f"{_SYN}::test_syn_002_duplicate_key_uses_the_logical_key_suffix"),
    "CP-SYN-007": _both(f"{_SYN}::test_syn_007_missing_crossref_target"),
    **{
        f"CP-SYN-{n:03d}": _both(f"{_SYN}::test_rule_positive_and_negative")
        for n in (3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14, 15, 16)
    },
}


def _packaged_ids() -> list[str]:
    ids: list[str] = []
    for path in sorted(RULES_DIR.glob("*.yaml")):
        ids.extend(re.findall(r"^\s*-\s*id:\s*(CP-[A-Z]+-\d{3})\s*$", path.read_text(encoding="utf-8"), re.M))
    return sorted(ids)


@cache
def _module(rel: str) -> tuple[str, frozenset[str]]:
    text = (TESTS / rel).read_text(encoding="utf-8")
    names = frozenset(
        node.name
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    )
    return text, names


def _mentions(text: str, rule_id: str) -> bool:
    if rule_id in text:
        return True
    # ranges written as f-strings, e.g. f"CP-ENG-00{n}" for n in range(1, 7)
    prefix, number = rule_id.rsplit("-", 1)
    for m in re.finditer(re.escape(prefix) + r"-(\d*)\{n(?::0?3d)?\}\" for n in range\((\d+), (\d+)\)", text):
        lead, lo, hi = m.group(1), int(m.group(2)), int(m.group(3))
        if number.startswith(lead) and lo <= int(number[len(lead) :]) < hi:
            return True
    return False


def test_index_covers_exactly_the_packaged_rules() -> None:
    packaged = _packaged_ids()
    assert len(packaged) == len(set(packaged))
    assert sorted(FIXTURE_TESTS) == packaged


@pytest.mark.parametrize("rule_id", sorted(FIXTURE_TESTS))
def test_rule_has_positive_and_negative_fixture_tests(rule_id: str) -> None:
    for ref in FIXTURE_TESTS[rule_id]:
        rel, func = ref.split("::")
        assert (TESTS / rel).is_file(), ref
        text, names = _module(rel)
        assert func in names, f"{ref}: no such test function"
        assert _mentions(text, rule_id), f"{rel} never names {rule_id}"
