"""Line normalization: headings, leading text, web labels, typography."""

from __future__ import annotations

import pytest

from citeproof.formats.reflist.normalize import is_reference_heading, normalize_list


@pytest.mark.parametrize("text", ["References", "REFERENCES", "Bibliography", "Works Cited", "7. References"])
def test_reference_headings(text: str) -> None:
    assert is_reference_heading(text)


@pytest.mark.parametrize("text", ["References to the past are many.", "Smith, J. (2019). References."])
def test_sentences_are_not_headings(text: str) -> None:
    assert not is_reference_heading(text)


def test_heading_and_leading_text_are_dropped_and_reported() -> None:
    norm = normalize_list("Some notes.\nReferences\nSmith, J. (2019). A title. J. X, 1, 2-3.\n")
    assert [ln.text for ln in norm.lines] == ["", "", "Smith, J. (2019). A title. J. X, 1, 2-3.", ""]
    assert [(d.line, d.reason) for d in norm.dropped] == [
        (1, "leading_text_dropped"),
        (2, "reference_heading_stripped"),
    ]


def test_web_link_labels_are_removed() -> None:
    norm = normalize_list("Smith, J. (2019). A title. J. X, 1, 2-3. [Google Scholar] [CrossRef]")
    assert norm.lines[0].text == "Smith, J. (2019). A title. J. X, 1, 2-3."
    assert norm.dropped[0].reason == "web_link_label_removed"


def test_typography_is_cleaned_and_offsets_kept() -> None:
    text = "\u2022 Smith,\u00a0J. (2019). \ufb01ne \u200btitle.\n  next"
    norm = normalize_list(text)
    first, second = norm.lines
    assert first.text == "Smith, J. (2019). fine title."
    assert (first.start, first.end) == (0, text.index("\n"))
    assert second.indent == 2 and second.text == "next"


@pytest.mark.parametrize(
    "text",
    ["## References", "WORKS CITED:", "IV. Bibliography", "References and Notes", "Literaturverzeichnis"],
)
def test_more_reference_headings(text: str) -> None:
    assert is_reference_heading(text)


def test_essay_before_the_list_is_dropped_with_its_line_numbers() -> None:
    text = (
        "Rivers move sediment.\n"
        "\n"
        "This essay argues that braided channels matter.\n"
        "References\n"
        "Smith, J. (2019). A title. J. X, 1, 2-3.\n"
        "Bibliography\n"
        "Jones, K. (2020). Another. J. Y, 4, 5-6.\n"
    )
    norm = normalize_list(text)
    assert [(d.line, d.end_line, d.reason) for d in norm.dropped] == [
        (1, 3, "leading_text_dropped"),
        (4, 4, "reference_heading_stripped"),
        (6, 6, "reference_heading_stripped"),
    ]
    assert norm.dropped[0].text == "Rivers move sediment. This essay argues that braided channels matter."
    kept = [ln.number for ln in norm.lines if ln.text]
    assert kept == [5, 7]


def test_a_list_without_heading_keeps_every_line() -> None:
    text = "Smith, J. (2019). A title. J. X, 1, 2-3.\nJones, K. (2020). Another. J. Y, 4, 5-6.\n"
    norm = normalize_list(text)
    assert norm.dropped == ()
    assert [ln.number for ln in norm.lines if ln.text] == [1, 2]


def test_offsets_point_into_the_canonical_text() -> None:
    text = "References\nSmith, J. (2019). A title.\n\tJ. X, 1, 2-3.\n"
    norm = normalize_list(text)
    for ln in norm.lines:
        assert text[ln.start : ln.end] == text.split("\n")[ln.number - 1]
    assert norm.lines[2].indent == 4


def test_soft_hyphen_kept_only_at_the_line_end() -> None:
    norm = normalize_list("Sedi\u00adment trans\u00ad\nport")
    assert norm.lines[0].text == "Sediment trans\u00ad"


@pytest.mark.parametrize("bullet", ["\u2022 ", "- ", "* ", "\u2013 ", "\u25aa"])
def test_list_bullets_are_dropped(bullet: str) -> None:
    norm = normalize_list(f"{bullet}Smith, J. (2019). A title.")
    assert norm.lines[0].text == "Smith, J. (2019). A title."


@pytest.mark.parametrize("dash", ["- ", "\u2013 "])
@pytest.mark.parametrize("before", ["beyond the river", "beyond the river,", "beyond the river;"])
def test_a_dash_that_continues_a_wrapped_line_is_kept(dash: str, before: str) -> None:
    norm = normalize_list(
        f"[3] K. Quorvan, \u201cDrift {before}\n{dash}the quiet banks,\u201d Zelt. Riv., 2019."
    )
    assert norm.lines[1].text == f"{dash}the quiet banks,\u201d Zelt. Riv., 2019."


@pytest.mark.parametrize(
    "before", ["Zelt. Riv., 2019.", "Zelt Riv 12:45-67", "https://doi.org/10.9999/x.abc", ""]
)
def test_a_dash_after_a_finished_line_is_a_bullet(before: str) -> None:
    norm = normalize_list(f"{before}\n- Quorvan, K. (2019). Drift. Zelt. Riv.")
    assert norm.lines[1].text == "Quorvan, K. (2019). Drift. Zelt. Riv."


def test_a_hyphenated_name_at_the_start_is_not_a_bullet() -> None:
    assert normalize_list("-Smith").lines[0].text == "-Smith"
