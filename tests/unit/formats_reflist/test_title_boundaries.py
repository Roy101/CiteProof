# ruff: noqa: RUF001
"""Where a pasted title ends and its container starts (synthetic shapes, made-up words).

Each rule is checked in the shape it reads and in a near shape it must leave alone:

* a part number after the title's last full stop (``Models. I.``, ``Flows. Part II.``) belongs
  to the title, unless it reads as an initial (``I. Brandow, editor``) or a subtitle may follow
  it before a comma (``Rainfall. II. Second-order terms, Zelt. Wav. Lett.``);
* a single ``I``/``V``/``X`` after a word (``Formula I.``), a capital after a dash (``A - Z.``)
  and a capital glued to a digit (``Zq0.8N.``) may end the title: they are not initials;
* a container printed after a comma (``Title, Zeltica: a journal of ...``) is split off only
  when it names a serial; a plain capitalised tail keeps the title below high confidence;
* the last sentence of one capitalised word is the publisher (``Title. Quorvan.``), but not
  when a comma and a capital before it may set off a series;
* an imprint or a journal with its volume right before a link ends the title;
* no field ends inside a bracket (``(2. Aufl.)``), in numbered styles too;
* a quotation that opens the title and is followed by more words is part of the title.
"""

from __future__ import annotations

import pytest

from citeproof.core.refparse import numeric
from citeproof.formats.reflist import ReflistEntry, read_reference_list
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import words


def _entry(style: str, text: str) -> ReflistEntry:
    (entry,) = read_reference_list(text, words=words(), style=style).entries
    return entry


READ: list[tuple[str, str, str, str | None]] = [
    (
        "apa",
        "Quorvan, T. (2011). Spectral drift in braided lattices. II. Journal of Zeltic Waves, 12(3), 45–67.",
        "Spectral drift in braided lattices. II",
        "Journal of Zeltic Waves",
    ),
    (
        "apa",
        "Quorvan, T. (2011). Spectral drift in braided lattices. I. Zeltika, 11(6), 415–422.",
        "Spectral drift in braided lattices. I",
        "Zeltika",
    ),
    (
        "elsevier-harv",
        "Quorvan, T., Lorr, B., 2011. Spectral drift in braided lattices. Part III. Zeltic Wave Letters "
        "12, 45–67.",
        "Spectral drift in braided lattices. Part III",
        "Zeltic Wave Letters",
    ),
    (
        "vancouver",
        "1. Quorvan T, Lorr B. Spectral drift in braided lattices. IV. Zeltic Wave Lett. 2011;12(3):45–67.",
        "Spectral drift in braided lattices. IV",
        None,
    ),
    (
        "elsevier-harv",
        "Brandow, K., Lorr, T., 2020. Gradual drift in reduplicated forms, Zeltica: a journal of "
        "general phonology. https://doi.org/10.9999/zz.1075",
        "Gradual drift in reduplicated forms",
        "Zeltica: a journal of general phonology",
    ),
    (
        "elsevier-harv",
        "Brandow, K., Lorr, T., 2023. Improvements to QRVN, Proceedings of the Symposium on Zeltic "
        "Search. https://doi.org/10.9999/zz.27289",
        "Improvements to QRVN",
        "Proceedings of the Symposium on Zeltic Search",
    ),
    (
        "elsevier-harv",
        "Brandow, K., 2014. The quiet environment of a flaring zelt, Quorvany & Zeltics. "
        "https://doi.org/10.9999/zz.4",
        "The quiet environment of a flaring zelt",
        "Quorvany & Zeltics",
    ),
    (
        "chicago",
        "Brandow, Kel. 1990. Dictionary of zeltic phonology. Quorvan.",
        "Dictionary of zeltic phonology",
        None,
    ),
    (
        "chicago",
        "Brandow, Kel. 1990. Zeltic terms from A - Z. Quorvan.",
        "Zeltic terms from A - Z",
        None,
    ),
    (
        "apa",
        "Lorr, T., & Brandow, K. (2023). Reference values for the zeltic formula I. National Institute "
        "of Quorvan Standards. https://doi.org/10.9999/nqs.260",
        "Reference values for the zeltic formula I",
        None,
    ),
    (
        "harvard",
        "Lorr, T. (2016) Social life in a zeltic village. Quorvan Press. Available at: "
        "https://doi.org/10.9999/qp.12.",
        "Social life in a zeltic village",
        None,
    ),
    (
        "apa",
        "Lorr, T. (2017). Suspended tones in Zeltic: Clitics vs. Affixes. Quorva: A Journal of General "
        "Phonology, 2(1). https://doi.org/10.9999/qj.130",
        "Suspended tones in Zeltic: Clitics vs. Affixes",
        None,
    ),
    (
        "apa",
        "Lorr, T. (2020). Water splitting over doped hexagonal Zq0.2Qv0.8N. Zelt Catal Lett, 263, 118330.",
        "Water splitting over doped hexagonal Zq0.2Qv0.8N",
        None,
    ),
    (
        "apa",
        "Lorr, T., & Brandow, K. (2017). “Off-Zelt” 18Q-ZV-1451 binding in quorvan tissue. Journal of "
        "Zeltic Medicine, 59(1), 117–120.",
        "“Off-Zelt” 18Q-ZV-1451 binding in quorvan tissue",
        "Journal of Zeltic Medicine",
    ),
    (
        "apa",
        "Lorr, T. (1994). Current zeltic diagnosis and treatment (10th e, pp. 952–954). Quorvan-Hall.",
        "Current zeltic diagnosis and treatment",
        None,
    ),
    (
        "elsevier-harv",
        "Lorr, T., 2008. Admission schemes for zeltic traffic (PhD thesis). University of Quorva, Spain.",
        "Admission schemes for zeltic traffic",
        None,
    ),
    (
        "harvard",
        "Lorr, T. (1995) Inequality Reconsidered ( London: Quorvan Foundation).",
        "Inequality Reconsidered",
        None,
    ),
]


@pytest.mark.parametrize(("style", "text", "title", "container"), READ)
def test_title_and_container_are_read(style: str, text: str, title: str, container: str | None) -> None:
    entry = _entry(style, text)
    field = entry.parsed.field("title")
    assert field is not None
    assert field.value == title
    assert field.uncertainty.confidence is Confidence.HIGH
    assert entry.tier is ReadTier.READABLE
    if container is not None:
        assert (entry.parsed.value("journal") or entry.parsed.value("booktitle")) == container


#: Near shapes whose title is a guess: the reference is never readable with a cut title.
NOT_READ: list[tuple[str, str, str]] = [
    # an edition after a comma ran into the title
    (
        "apa",
        "Lorr, T. (1994). Current zeltic diagnosis and treatment, 10th e. Quorvan-Hall, Brandow.",
        "Current zeltic diagnosis and treatment, 10th e",
    ),
    # a subtitle may follow the part number before the comma that opens the journal
    (
        "elsevier-harv",
        "Quorvan, T., Lorr, B., 1996. Spectral drift in braided lattices. II. Second-order terms and "
        "limits, Zelt. Wav. Lett., 175, 47–65.",
        "Spectral drift in braided lattices. II",
    ),
    # a capitalised tail after a comma names no serial: it may be the end of the title
    (
        "elsevier-harv",
        "Brandow, K., 2020. Gradual drift in reduplicated forms, Quiet Rivers. https://doi.org/10.9999/zz.9",
        "Gradual drift in reduplicated forms",
    ),
    # a comma and a capital before a one-word publisher may set off a series
    (
        "elsevier-harv",
        "Brandow, K., 1994. Methods of zeltic counting, Guides to applied quorvanics. Teubnar.",
        "Methods of zeltic counting, Guides to applied quorvanics",
    ),
    # the comma is inside the journal's name, after a sentence end
    (
        "apa",
        "Lorr, T. (2018). The smart zelt: a chance for quorvan governance? International Review of "
        "Zelt, Quorvans & Technology. https://doi.org/10.9999/rz.1463961",
        "The smart zelt: a chance for quorvan governance? International Review of Zelt",
    ),
]


@pytest.mark.parametrize(("style", "text", "wrong"), NOT_READ)
def test_a_guessed_title_end_is_not_read_as_reliable(style: str, text: str, wrong: str) -> None:
    entry = _entry(style, text)
    field = entry.parsed.field("title")
    if field is not None and field.value == wrong:
        assert field.uncertainty.confidence.rank < Confidence.HIGH.rank
        assert entry.tier is not ReadTier.READABLE


def test_a_numbered_title_is_not_cut_inside_a_bracket() -> None:
    entry = _entry(
        "ieee",
        "[3] T. H. Quorvan, Online-Zelt - Rechtsfragen im Quorv (2. Aufl.). Brandow, 1999, pp. 1–383.",
    )
    assert entry.parsed.value("title") != "Online-Zelt - Rechtsfragen im Quorv (2"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Drift. I. Zeltika, 11(6), 415–422.", "Drift. I"),
        ("Drift. II. The Zeltic Journal 770, 15.", "Drift. II"),
        ("Drift. Part 2. Zeltic Letters 12, 4.", "Drift. Part 2"),
        ("Drift. I. Brandow, editor. Quorvan.", None),
        ("Drift. V. K. Lorr. Quorvan.", None),
        ("Drift. I. Lorr and K. Brandow. Quorvan.", None),
        ("Drift. IIII. Zeltika 11, 4.", None),
        ("Drift. II. Second-order terms, Zelt. Wav. Lett., 175, 47–65.", None),
    ],
)
def test_part_numeral_after_a_title(text: str, expected: str | None) -> None:
    i = text.index(".")
    end = numeric._part_numeral_end(text, i, len(text))
    assert (text[:end] if end is not None else None) == expected


@pytest.mark.parametrize(
    ("text", "numeral"),
    [
        ("the zeltic formula I. Next", True),
        ("World War I. Next", True),
        ("from A - Z. Next", True),
        ("hexagonal Zq0.8N. Next", True),
        ("Kel I. Next", True),
        ("Brandow, K. I. Next", False),
        ("QRVN I. Next", False),
        ("the zeltic formula B. Next", False),
    ],
)
def test_a_capital_that_is_not_an_initial(text: str, numeral: bool) -> None:
    i = text.index(". Next")
    assert numeric._numeral_after_word(text, i, 0) is numeral


def test_an_abbreviation_in_lower_case_does_not_end_a_title_like_a_journal() -> None:
    assert not numeric._abbreviated_tail("Clitics vs. Affixes")
    assert numeric._abbreviated_tail("On zeltic languages. J. Inf. Quorv")
