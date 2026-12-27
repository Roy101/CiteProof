"""Text filters of the web pages: reason codes as sentences, ratios as percentages, rule
summaries without internal codes, and BibTeX values without their delimiting braces."""

from __future__ import annotations

import pytest

from citeproof.core.corrections.planner import FILL_GATES
from citeproof.report.html_report import field_text, field_texts
from citeproof.web.filters import (
    correction_reason,
    percent,
    registry_name,
    review_reason,
    rule_summary,
    user_text,
)


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("rule:CP-META-007", "Proposed by rule CP-META-007."),
        ("", ""),
        (None, ""),
    ],
)
def test_correction_reason(reason: str | None, expected: str) -> None:
    assert correction_reason(reason) == expected


def test_correction_reasons_are_sentences_without_codes() -> None:
    for reason in (
        "verdict:VERIFIED_WITH_CORRECTIONS",
        "downgraded:identifier_lookup",
        "consolidation:3a085f02",
    ):
        text = correction_reason(reason)
        assert text and text[0].isupper() and text.endswith((".", ")")), text
        assert "VERIFIED_WITH" not in text and "identifier_lookup" not in text and "3a085f02" not in text


@pytest.mark.parametrize("gate", FILL_GATES)
def test_every_fill_gate_has_a_sentence(gate: str) -> None:
    text = correction_reason(f"rule:CP-META-013; fill:{gate}")
    assert text.startswith("Proposed by rule CP-META-013. Not a safe fix: ")
    assert text.endswith(".") and f"fill:{gate}" not in text and "_" not in text


@pytest.mark.parametrize("gate", ["pages_form", "conflict_unknown", "protection"])
def test_new_autofix_gates_have_sentences(gate: str) -> None:
    text = correction_reason(f"downgraded:{gate}")
    assert text.startswith("A suggestion, not an automatic fix: ") and f"downgraded:{gate}" not in text


def test_registry_names() -> None:
    assert registry_name("crossref") == "Crossref"
    assert registry_name("datacite") == "DataCite"
    assert registry_name("unknown-registry") == "unknown-registry"
    assert registry_name(None) == ""


def test_fill_review_reasons() -> None:
    assert "registry" in review_reason("fill:pending") and "fill:" not in review_reason("fill:pending")
    assert "check it" in review_reason("fill:added")


def test_review_reason() -> None:
    assert review_reason("verdict:UNVERIFIED") == "verdict: Unverified"
    assert "correction:" not in review_reason("correction:pending")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.875000", "87.5 %"), ("1.000000", "100 %"), ("0.000000", "0 %"), (None, ""), ("n/a", "n/a")],
)
def test_percent(value: str | None, expected: str) -> None:
    assert percent(value) == expected


def test_user_text_drops_references_to_project_documents() -> None:
    assert user_text("Bibliography size (docs/STATISTICS.md section 2.1).") == "Bibliography size."
    assert user_text(None) == ""


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        (
            "Verdict LIKELY_FABRICATED: no MATCH or POSSIBLE candidate anywhere "
            "(core.refparse.reasons). More detail follows.",
            "Verdict “likely fabricated”: no match or possible candidate anywhere.",
        ),
        (
            "Verdict AMBIGUOUS - the two best candidates differ.",
            "Verdict “ambiguous”: the two best candidates differ.",
        ),
        ("Uses e.g. a DOI (internal.doi_prefix_venue_mismatch). Second.", "Uses e.g. a DOI."),
        ("Keeps acronyms such as DOI and ISBN; drops the rest.", "Keeps acronyms such as DOI and ISBN."),
        (None, ""),
    ],
)
def test_rule_summary(description: str | None, expected: str) -> None:
    assert rule_summary(description) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("{10.1109/cvpr.2016.90}", "10.1109/cvpr.2016.90"),
        ('"Deep learning"', "Deep learning"),
        ("{{Deep} Learning}", "{Deep} Learning"),
        ("{A} and {B}", "{A} and {B}"),
        ("plain", "plain"),
        (None, ""),
    ],
)
def test_field_text(value: str | None, expected: str) -> None:
    assert field_text(value) == expected


def test_field_texts_keep_braces_when_they_are_the_change() -> None:
    assert field_texts("{x}", "x") == ("{x}", "x")
    assert field_texts("{a}", "{b}") == ("a", "b")
    assert field_texts(None, "{b}") == (None, "b")
