"""Entry splitting (``extract.pdf.splitter``) on hand-built reference lines."""

from __future__ import annotations

import re
from dataclasses import replace

from citeproof.extract.pdf.anchors import AnchorTarget
from citeproof.extract.pdf.lines import Line, build_lines
from citeproof.extract.pdf.splitter import (
    BRACKET_MARKER_RE,
    DOT_MARKER_RE,
    SplitMode,
    sequence_hits,
    split_entries,
)
from tests.unit.pdf_layout.helpers import word

LEFT = 7200
INDENT = 1000


def _lines(
    spec: list[tuple[str, int]], *, page: int = 1, column: int = 0, start: int = 0, pitch: int = 1400
) -> list[Line]:
    """One line per ``(text, x0)`` with a constant pitch; ``order`` continues from ``start``."""
    out: list[Line] = []
    for k, (text, x0) in enumerate(spec):
        ws = []
        x = x0
        for j, t in enumerate(text.split(" ")):
            ws.append(word(t, x, 10000 + pitch * k, index=100 * (start + k) + j, page=page))
            x += len(t) * 500 + 300
        (ln,) = build_lines(ws, page=page, column=column)
        out.append(replace(ln, order=start + k))
    return out


def _texts(result_entries: tuple[object, ...]) -> list[str]:
    return [" | ".join(ln.text for ln in e.lines) for e in result_entries]  # type: ignore[attr-defined]


def test_sequence_hits_counts_only_continuing_markers() -> None:
    texts = ["[1] A", "cont", "[2] B", "[12] in text", "[3] C"]
    assert sequence_hits(texts, BRACKET_MARKER_RE) == 3
    assert sequence_hits(["2018. Title", "1. A", "2. B"], DOT_MARKER_RE) == 2
    assert sequence_hits(["[1] A", "[2] B", "[4] D"], BRACKET_MARKER_RE) == 2
    assert sequence_hits(["[1] A", "[2] B", "[4] D"], BRACKET_MARKER_RE, max_gap=5) == 3
    assert sequence_hits(["[3] C", "[4] D"], BRACKET_MARKER_RE, max_gap=5) == 0


def test_bracket_markers_split_only_on_the_expected_number() -> None:
    lines = _lines(
        [
            ("[1] Author One. Title one. Journal,", LEFT),
            ("as noted in [12] of the text, 2019.", LEFT + INDENT),
            ("[2] Author Two. Title two. Journal, 2020.", LEFT),
            ("[3] Author Three. Title three. Journal, 2021.", LEFT),
        ]
    )
    r = split_entries(lines)
    assert r.mode is SplitMode.NUMBERED_BRACKET
    assert [e.number for e in r.entries] == [1, 2, 3]
    assert len(r.entries[0].lines) == 2
    assert all(e.reasons == () for e in r.entries)


def test_dot_markers_and_year_continuations() -> None:
    lines = _lines(
        [
            ("1. Smith, A.: A title. Journal 5, 1-9", LEFT),
            ("2019. More text of entry one.", LEFT + INDENT),
            ("2. Jones, B.: Another title. Journal 6, 2-3 (2020)", LEFT),
            ("3. White, C.: Third. Journal 7 (2021)", LEFT),
        ]
    )
    r = split_entries(lines)
    assert r.mode is SplitMode.NUMBERED_DOT
    assert [len(e.lines) for e in r.entries] == [2, 1, 1]


def test_numbering_gap_starts_an_entry_left_of_the_continuation_indent() -> None:
    lines = _lines(
        [
            ("[1] A. One. Title. J, 2019.", LEFT),
            ("[2] B. Two. Title. J, 2020.", LEFT),
            ("continued", LEFT + INDENT),
            ("[4] D. Four. Title. J, 2021.", LEFT),
            ("continued", LEFT + INDENT),
        ]
    )
    r = split_entries(lines)
    assert [e.number for e in r.entries] == [1, 2, 4]
    assert r.entries[2].reasons == ("numbering_gap",)


def test_short_numbered_lists_need_every_marker_in_sequence() -> None:
    one = split_entries(_lines([("[1] Only entry. Title. J, 2019.", LEFT)]))
    assert one.mode is SplitMode.NUMBERED_BRACKET and len(one.entries) == 1


def test_lines_before_the_first_marker_are_orphans() -> None:
    lines = _lines(
        [
            ("stray line", LEFT),
            ("[1] A. One. Title. J, 2019.", LEFT),
            ("[2] B. Two. Title. J, 2020.", LEFT),
            ("[3] C. Three. Title. J, 2021.", LEFT),
        ]
    )
    r = split_entries(lines)
    assert [ln.text for ln in r.orphans] == ["stray line"]
    # never dropped: the orphan lines are an entry of their own, flagged
    assert len(r.entries) == 4
    assert [ln.text for ln in r.entries[0].lines] == ["stray line"]
    assert r.entries[0].reasons == ("orphan_lines",) and r.entries[0].number is None
    assert [e.number for e in r.entries[1:]] == [1, 2, 3]


def test_alphabetic_labels_split_the_list() -> None:
    lines = _lines(
        [
            ("[ADG+16] M. Andrychowicz, M. Denil, S. Gomez, et al. Learning to", LEFT),
            ("learn by gradient descent. In NIPS, 2016.", LEFT + INDENT),
            ("[AI19] WeChat AI. Tr-mt (ensemble), December 2019.", LEFT),
            ("[BES10] S. Baccianella, A. Esuli, and F. Sebastiani. Sentiwordnet", LEFT),
            ("3.0. In LREC, 2010.", LEFT + INDENT),
            ("[Knu84] D. E. Knuth. The TeXbook. Addison-Wesley, 1984.", LEFT),
            ("[WPN + 19] A. Wang, Y. Pruksachatkun, N. Nangia, et al. SuperGLUE.", LEFT),
            ("In NeurIPS, 2019.", LEFT + INDENT),
        ]
    )
    r = split_entries(lines)
    assert r.mode is SplitMode.ALPHA_LABEL
    assert [len(e.lines) for e in r.entries] == [2, 1, 2, 1, 2]
    assert r.orphans == ()


def test_unsorted_or_numberless_bracket_words_are_not_labels() -> None:
    unsorted = _lines(
        [(f"[{w}] Title {i}. 2019.", LEFT) for i, w in enumerate(["Zed19", "Abc18", "Mno17", "Bcd16"])]
    )
    assert split_entries(unsorted).mode is not SplitMode.ALPHA_LABEL
    words = _lines([(f"[{w}] Title. 2019.", LEFT) for w in ["Online", "Online", "Online"]])
    assert split_entries(words).mode is not SplitMode.ALPHA_LABEL


def test_hanging_indent_split() -> None:
    lines = _lines(
        [
            ("Smith, A. (2019). Title one.", LEFT),
            ("Journal of Tests.", LEFT + INDENT),
            ("Jones, B. (2020). Title two.", LEFT),
            ("White, C. (2021). Title three. Journal.", LEFT),
            ("continued once more.", LEFT + INDENT),
        ]
    )
    r = split_entries(lines)
    assert r.mode is SplitMode.HANGING_INDENT
    assert [len(e.lines) for e in r.entries] == [2, 1, 2]
    assert all(e.reasons == ("entry_split_by_indent",) for e in r.entries)


def test_column_of_continuation_lines_is_not_split() -> None:
    first = _lines(
        [
            ("Smith, A. (2019). Title one.", LEFT),
            ("Journal of Tests.", LEFT + INDENT),
            ("Jones, B. (2020). Title two that runs on", LEFT),
            ("into the next column", LEFT + INDENT),
        ]
    )
    # the second column holds only the rest of Jones' entry, all indented
    second = _lines(
        [("and continues here,", 31000 + INDENT), ("and ends here.", 31000 + INDENT)],
        column=1,
        start=4,
    )
    r = split_entries([*first, *second])
    assert [len(e.lines) for e in r.entries] == [2, 4]


def test_flush_left_list_is_split_by_vertical_gaps() -> None:
    a = _lines([("Smith, A. (2019). Title one.", LEFT), ("Journal of Tests.", LEFT)])
    b = _lines([("Jones, B. (2020). Title two.", LEFT)], start=2)
    b = [replace(ln, baseline=ln.baseline + 4000, top=ln.top + 4000, bottom=ln.bottom + 4000) for ln in b]
    r = split_entries([*a, *b])
    assert r.mode is SplitMode.SPACING
    assert [len(e.lines) for e in r.entries] == [2, 1]
    assert r.entries[0].reasons == ("entry_split_by_spacing",)


def _anchor(key: str, order: int | None) -> AnchorTarget:
    return AnchorTarget(f"cite.{key}", key, 1, LEFT, 0, order)


def test_agreeing_anchors_add_keys_and_drop_layout_reasons() -> None:
    lines = _lines(
        [
            ("Smith, A. (2019). Title one.", LEFT),
            ("Journal of Tests.", LEFT + INDENT),
            ("Jones, B. (2020). Title two.", LEFT),
        ]
    )
    r = split_entries(lines, [_anchor("smith", 0), _anchor("jones", 2)])
    assert r.anchors_used and r.anchors_agree is True
    assert [e.key for e in r.entries] == ["smith", "jones"]
    assert all(e.reasons == () for e in r.entries)
    assert r.diagnostics == ()


def test_disagreeing_anchors_win_and_are_reported() -> None:
    lines = _lines(
        [
            ("Smith, A. (2019). Title one.", LEFT),
            ("Journal of Tests.", LEFT + INDENT),
            ("Jones, B. (2020). Title two.", LEFT),
        ]
    )
    # the anchors say the second line starts an entry of its own
    r = split_entries(lines, [_anchor("smith", 0), _anchor("tests", 1), _anchor("jones", 2)])
    assert r.mode is SplitMode.HYPERREF_ANCHOR and r.anchors_agree is False
    assert [e.key for e in r.entries] == ["smith", "tests", "jones"]
    assert all(e.reasons == ("split_by_hyperref_anchor",) for e in r.entries)
    (d,) = r.diagnostics
    assert d.code == "pdf.anchor_mismatch"


def test_unplaceable_anchors_are_not_used_for_splitting() -> None:
    lines = _lines(
        [("[1] A. One. T. J, 2019.", LEFT), ("[2] B. Two. T. J, 2020.", LEFT), ("[3] C. T. J.", LEFT)]
    )
    r = split_entries(lines, [_anchor("a", 0), _anchor("b", None), _anchor("c", 2)])
    assert not r.anchors_used and len(r.entries) == 3
    (d,) = r.diagnostics
    assert d.code == "pdf.anchor_mismatch" and re.search(r"2 of 3", d.args["detail"])
    dup = split_entries(lines, [_anchor("a", 0), _anchor("b", 0)])
    assert not dup.anchors_used


def test_empty_input() -> None:
    r = split_entries([])
    assert r.entries == () and r.orphans == ()


def _spaced(page: int, entries: list[list[str]], start: int) -> list[Line]:
    """Flush-left entries on one page, each separated from the next by a wide gap."""
    out: list[Line] = []
    shift = 0
    k = start
    for entry in entries:
        for text in entry:
            (ln,) = _lines([(text, LEFT)], page=page, start=k)
            dy = 1400 * (k - start) + shift
            out.append(replace(ln, baseline=ln.baseline + dy, top=ln.top + dy, bottom=ln.bottom + dy))
            k += 1
        shift += 800
    return out


def test_an_author_date_opening_at_the_top_of_a_page_starts_an_entry() -> None:
    # glossa-25426: "Chomsky, Noam. 1986. Barriers. ... MIT Press" ended page 38 and
    # "Chomsky, Noam. 2001. Derivation by Phase. ..." opened page 39; they were one entry
    p1 = _spaced(
        1,
        [
            [
                "Aldridge, Edith. 2018. C-T inheritance and the left",
                "periphery in Old Japanese. Glossa 3. 1-22.",
            ],
            ["Biberauer, Theresa. 2014. A syntactic universal.", "Linguistic Inquiry 45. 169-225."],
            ["Chomsky, Noam. 1986. Barriers. Cambridge, MA: MIT Press"],
        ],
        0,
    )
    p2 = _spaced(
        2,
        [
            ["Chomsky, Noam. 2001. Derivation by Phase. In Kenstowicz,", "Michael (ed.), Ken Hale, 1-52."],
            ["Davis, Colin. 2020. Crossing and stranding at edges.", "Glossa 5. 1-32."],
        ],
        10,
    )
    r = split_entries([*p1, *p2])
    assert r.mode is SplitMode.SPACING
    firsts = [e.first.text for e in r.entries]
    assert firsts == [
        "Aldridge, Edith. 2018. C-T inheritance and the left",
        "Biberauer, Theresa. 2014. A syntactic universal.",
        "Chomsky, Noam. 1986. Barriers. Cambridge, MA: MIT Press",
        "Chomsky, Noam. 2001. Derivation by Phase. In Kenstowicz,",
        "Davis, Colin. 2020. Crossing and stranding at edges.",
    ]


def test_a_page_break_inside_an_author_list_continues_the_entry() -> None:
    # glossa-27783: the year of a long author list is on its second line; a page break before
    # that line must not start an entry there
    p1 = _spaced(
        1,
        [
            ["Aldridge, Edith. 2018. C-T inheritance.", "Glossa 3. 1-22."],
            ["Biberauer, Theresa. 2014. A syntactic universal.", "Linguistic Inquiry 45. 169-225."],
            ["Crone, Nathan E. & Hao, Lei & Hart, John, Jr. & Boatman, Dana &"],
        ],
        0,
    )
    p2 = _spaced(
        2,
        [
            [
                "Lesser, Ronald P. & Gordon, Barry. 2001. Electrocorticographic",
                "gamma activity. Neurology 57.",
            ],
            ["Davis, Colin. 2020. Crossing and stranding at edges.", "Glossa 5. 1-32."],
        ],
        10,
    )
    r = split_entries([*p1, *p2])
    texts = _texts(r.entries)
    assert len(r.entries) == 4
    assert texts[2].startswith("Crone, Nathan E.") and "Lesser, Ronald P." in texts[2]


def test_a_list_without_a_shared_opening_keeps_page_tops_as_continuations() -> None:
    p1 = _spaced(
        1,
        [
            ["First entry text without a date", "more text"],
            ["Second entry text", "more"],
            ["Third entry, Some Name. 2001. and it goes on"],
        ],
        0,
    )
    p2 = _spaced(2, [["Smith, Ann. 2002. A line that looks like an opening."]], 10)
    r = split_entries([*p1, *p2])
    assert len(r.entries) == 3
    assert _texts(r.entries)[-1] == (
        "Third entry, Some Name. 2001. and it goes on | Smith, Ann. 2002. A line that looks like an opening."
    )
