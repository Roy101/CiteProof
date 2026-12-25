"""Splitting a list into references: S1 numbers, S2 paragraphs, S3 blank lines, S4 indents,
S5 one per line, S6 openings, the fallback, and the doubts recorded on a reference."""

from __future__ import annotations

import pytest

from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.normalize import normalize_list
from citeproof.formats.reflist.split import break_inside_word, cut_short, shape_problem, split_list
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import APA, IEEE, words
from tests.unit.formats_reflist.styles import NUMBERED, STYLES, UNNUMBERED_VARIANTS, VARIANTS, paste


def _split(text: str, *, paragraphs: bool = False):  # type: ignore[no-untyped-def]
    return split_list(normalize_list(text).lines, paragraphs=paragraphs)


def _spans(seg) -> tuple[tuple[int, int], ...]:  # type: ignore[no-untyped-def]
    return tuple((s.lines[0].number, s.lines[-1].number) for s in seg.segments)


def _expected_strategy(style: str, variant: str) -> str:
    if variant in ("bracket", "dot-tab", "glued") or style in NUMBERED:
        return "entry_split_by_number"
    return {
        "base": "entry_split_by_line",
        "blank": "entry_split_by_blank_line",
        "wrapped": "entry_split_by_opening",
        "wrapped-indent": "entry_split_by_indent",
    }[variant]


# -- one fixture per style and paste variant ---------------------------------------------------


@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("style", sorted(STYLES))
def test_every_style_and_variant_is_split_at_the_gold_boundaries(style: str, variant: str) -> None:
    p = paste(style, variant)
    seg = _split(p.text)
    assert _spans(seg) == p.spans
    assert seg.strategy == _expected_strategy(style, variant)
    if seg.strategy == "entry_split_by_opening":
        assert all(s.boundary is Confidence.MEDIUM for s in seg.segments)
        assert all("entry_boundary_uncertain" in s.reasons for s in seg.segments)
    else:
        assert all(s.boundary is Confidence.HIGH for s in seg.segments)
    if variant == "glued":
        assert all("glued_label" in s.reasons for s in seg.segments)


@pytest.mark.parametrize("variant", UNNUMBERED_VARIANTS)
@pytest.mark.parametrize("style", sorted(NUMBERED))
def test_numbered_styles_without_numbers_never_read_a_merged_entry(style: str, variant: str) -> None:
    p = paste(style, variant)
    reading = read_reference_list(p.text, words=words())
    for e in reading.entries:
        covered = [s for s in p.spans if s[0] >= e.line and s[1] <= e.end_line]
        if len(covered) >= 2:
            assert e.tier is ReadTier.UNREADABLE


@pytest.mark.parametrize("style", sorted(set(STYLES) - NUMBERED))
def test_wrapped_references_are_read_but_keep_their_boundary_doubt(style: str) -> None:
    reading = read_reference_list(paste(style, "wrapped").text, words=words())
    assert reading.strategy == "entry_split_by_opening"
    for e in reading.entries:
        assert "entry_boundary_uncertain" in e.reasons  # never accused (identity not reliable)
        if e.tier is ReadTier.READABLE:
            assert e.boundary is Confidence.HIGH


# -- S1 printed numbers ------------------------------------------------------------------------


def test_numbered_list_with_wrapped_lines() -> None:
    seg = _split(IEEE)
    assert seg.strategy == "entry_split_by_number"
    assert [s.label for s in seg.segments] == ["[1]", "[2]"]
    assert [len(s.lines) for s in seg.segments] == [1, 3]


def test_dot_numbers_and_glued_labels() -> None:
    text = "1.Smith, J. (2019). A first title. J. X, 1, 2-3.\n2. Jones, K. (2020). Another. J. Y, 4, 5-6.\n"
    seg = _split(text)
    assert seg.strategy == "entry_split_by_number"
    assert seg.segments[0].reasons == ("entry_split_by_number", "glued_label")
    assert [s.label for s in seg.segments] == ["1.", "2."]


def test_decimal_numbers_are_not_labels() -> None:
    assert _split("1.5 Smith J (2019) Title of work. Journal 1, 2-3.\n").strategy != "entry_split_by_number"


def test_a_list_starting_at_a_later_number() -> None:
    text = "\n".join(f"[{n + 7}] {ref}" for n, ref in enumerate(APA)) + "\n"
    seg = _split(text)
    assert [s.label for s in seg.segments] == ["[7]", "[8]", "[9]"]


# -- S2 to S5 ----------------------------------------------------------------------------------


def test_document_paragraphs() -> None:
    seg = _split("\n".join(APA), paragraphs=True)
    assert seg.strategy == "entry_split_by_paragraph"
    assert len(seg.segments) == 3


def test_blank_line_separated_list() -> None:
    seg = _split("\n\n".join(APA) + "\n")
    assert seg.strategy == "entry_split_by_blank_line"
    assert len(seg.segments) == 3


def test_hanging_indent() -> None:
    text = "".join(f"{ref[:70]}\n    {ref[70:].lstrip()}\n" for ref in APA)
    seg = _split(text)
    assert seg.strategy == "entry_split_by_indent"
    assert _spans(seg) == ((1, 2), (3, 4), (5, 6))
    assert all(s.boundary is Confidence.HIGH for s in seg.segments)


def test_first_line_indent() -> None:
    text = "".join(f"    {ref[:70]}\n{ref[70:].lstrip()}\n" for ref in APA)
    seg = _split(text)
    assert seg.strategy == "entry_split_by_indent"
    assert _spans(seg) == ((1, 2), (3, 4), (5, 6))


def test_an_indented_line_that_is_a_reference_of_its_own_is_doubted() -> None:
    # one reference per line, the second indented by accident: indents cannot be trusted there
    text = f"{APA[0]}\n {APA[1]}\n{APA[2]}\n"
    seg = _split(text)
    assert seg.strategy == "entry_split_by_indent"
    assert seg.segments[0].boundary is Confidence.MEDIUM
    assert "entry_boundary_uncertain" in seg.segments[0].reasons


def test_one_reference_per_line() -> None:
    seg = _split("\n".join(APA) + "\n")
    assert seg.strategy == "entry_split_by_line"
    assert all(s.boundary is Confidence.HIGH for s in seg.segments)


# -- S6 openings and the fallback --------------------------------------------------------------


def _wrapped(refs: list[str], width: int = 60) -> str:
    lines: list[str] = []
    for ref in refs:
        while len(ref) > width:
            cut = ref.rfind(" ", 0, width)
            lines.append(ref[:cut])
            ref = ref[cut + 1 :]
        lines.append(ref)
    return "\n".join(lines) + "\n"


def test_wrapped_unnumbered_list_is_split_by_openings() -> None:
    seg = _split(_wrapped(APA))
    assert seg.strategy == "entry_split_by_opening"
    assert len(seg.segments) == 3
    assert all(s.boundary is Confidence.MEDIUM for s in seg.segments)
    # a wrapped author list ("L., Gomez, A. N., ... (2017).") looks like an opening: not confirmed
    assert [s.confirmable for s in seg.segments] == [False, True, True]


def test_a_line_ending_with_an_initial_does_not_end_a_reference() -> None:
    refs = [
        "Mayet, A., Andreo, V., Bedubourg, G., Victorion, S., Plantec, J., Soullie, B., Meynard, "
        "J.\nDedieu, J., & Migliani, R. (2011). Food-borne outbreak of norovirus infection. Euro "
        "Surveillance, 16(30), 1-5.",
        APA[1],
        APA[2],
    ]
    seg = _split("\n".join(refs) + "\n")
    assert _spans(seg)[0] == (1, 2)


def test_an_organization_as_author_opens_a_reference() -> None:
    refs = [APA[0], "World Health Organization. (2019). Global report on drowning. WHO Press.", APA[2]]
    seg = _split(_wrapped(refs))
    assert len(seg.segments) == 3
    assert seg.segments[1].lines[0].text.startswith("World Health Organization")


def test_a_reference_with_an_opening_inside_is_not_confirmable() -> None:
    # the second reference opens with a name the opening rule does not know: the first segment
    # holds two references; a later line opens like a reference, so it is never confirmed
    refs = [APA[0], "J Bowlby and P Shaver, 1969, Attachment and loss. Hogarth, London.", APA[1], APA[2]]
    seg = _split(_wrapped(refs))
    merged = [s for s in seg.segments if any(ln.text.startswith("J Bowlby") for ln in s.lines[1:])]
    assert merged and not merged[0].confirmable


def test_text_that_opens_like_no_reference_is_not_guessed() -> None:
    parts = [part.strip() for ref in APA for part in (ref[:70], ref[70:])]
    seg = _split("\n".join(["Notes kept while reading, to be sorted later.", *parts]) + "\n")
    assert seg.strategy == "segmentation_failed"
    assert all(s.boundary is Confidence.LOW for s in seg.segments)


def test_twenty_five_unnumbered_apa_references_are_never_one_entry() -> None:
    refs = [
        f"Author{chr(65 + i % 26)}, B. (20{10 + i % 10}). Study number {i} of river sediment. "
        f"Journal of Things, {i + 1}, {i + 10}-{i + 20}."
        for i in range(25)
    ]
    seg = _split("\n".join(refs) + "\n")
    assert seg.strategy == "entry_split_by_line"
    assert len(seg.segments) == 25
    seg = _split(_wrapped(refs))
    assert len(seg.segments) == 25
    reading = read_reference_list(" ".join(refs) + "\n", words=words())
    assert len(reading.entries) == 1 and reading.entries[0].tier is ReadTier.UNREADABLE


# -- doubts on the text of a reference ----------------------------------------------------------


@pytest.mark.parametrize(
    ("prev", "nxt"),
    [
        ("Sediment transport in b", "raided river channels."),  # the parts make a word
        ("Thermal tolerance of in", "tertidal limpets"),  # a part in lower case is not a word
        ("Journal of Fluvial Dynamics, 14", "5-167."),  # digit to digit
        ("Journal of Fluvial Dynamics, 12", "(3), 145-167."),  # digit to bracket
        ("pp. 77", "-98."),  # a line starting with a dash
        ("https://doi.org/10.99", "99/jfd.2019.0145"),  # inside a link
        ("Botanical Review Letters, 3(2), 33-51. ht", "tps://doi.org/10.9999/brl"),
        ("Albrecht, K., & Moreno, P", ". (2019). Sediment"),  # closing punctuation starts a line
    ],
)
def test_breaks_inside_a_word(prev: str, nxt: str) -> None:
    assert break_inside_word(prev, nxt, words())


@pytest.mark.parametrize(
    ("prev", "nxt"),
    [
        ("Sediment transport in braided river", "channels. Journal of Fluvial Dynamics,"),
        ("Albrecht, K., &", "Moreno, P. (2019)."),
        ("Self-", "attention in transformers."),  # hyphens are the joiner's
        ("Journal of Fluvial Dynamics, 12(3), 145-167.", "https://doi.org/10.9999/jfd"),
        ("https://doi.org/10.9999/jfd.2019.0145.", "Accessed 3 May 2020."),
    ],
)
def test_breaks_between_words(prev: str, nxt: str) -> None:
    assert not break_inside_word(prev, nxt, words())


def test_a_reference_cut_off_inside_its_doi() -> None:
    assert cut_short("Journal, 30(1), 77-98. https://doi.org/10.9999/j")
    assert not cut_short("Journal, 30(1), 77-98. https://doi.org/10.9999/jlv.2018.0077")
    reading = read_reference_list(APA[2][:-10] + "\n", words=words())
    assert "identifier_cut_short" in reading.entries[0].reasons


def test_shape_test() -> None:
    assert shape_problem(APA[0]) is None
    assert shape_problem("Too short (2019).") == "entry_too_short"
    assert shape_problem("A sentence without any year or identifier in it at all.") == "no_year_no_identifier"
    assert shape_problem("word " * 300 + "2019") == "entry_too_long"


def test_a_line_after_a_doi_starts_a_reference_in_a_list_of_one_reference_per_line() -> None:
    # ``split.line_after_doi@1``: one line ends open (no one-per-line split), and one line opens
    # with a group name and an unclosed year bracket that no opening pattern knows
    text = (
        "Underhill, J. (1933). Sleep and memory in fen voles. Alpine Fen Letters, 28(12), 239-260. "
        "https://doi.org/10.9999/afl.1933.24\n"
        "International Consortium for Karst Fens (1910. Pollen records of a mountain lake. Alpine Fen "
        "Letters, 28(1), 1-9. https://doi.org/10.9999/afl.1910.25\n"
        "Quorvan, T. (2015). Willow roots in drained fens. Lowland Science, 13(1), 1-9. Retrieved from the "
        "archive of fen studies,\n"
        "Ostlund, A. (2016). Moss cover after a summer fire. Zeltic Mire Letters, 4(2), 10-19. "
        "https://doi.org/10.9999/zml.2016.4\n"
    )
    seg = split_list(normalize_list(text).lines)
    assert [s.lines[0].number for s in seg.segments] == [1, 2, 3, 4]
