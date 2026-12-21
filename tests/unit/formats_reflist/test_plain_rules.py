# ruff: noqa: RUF001
"""Rules for pasted plain text: openings of wrapped ACM, Springer and MLA lists, and the
grammar rules that only a pasted list uses (:class:`PlainText`). Each rule has a fixture it
reads and one it must keep doubting; the grammar rules leave other inputs (PDF, .bbl)
as they were."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.detect import parse_reference
from citeproof.core.refparse.numeric import PlainText
from citeproof.formats.reflist import _final_stop_optional, read_reference_list
from citeproof.formats.reflist.normalize import normalize_list
from citeproof.formats.reflist.split import split_list
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import words


def _wrapped(refs: list[str], width: int) -> str:
    lines: list[str] = []
    for ref in refs:
        while len(ref) > width:
            cut = ref.rfind(" ", 0, width)
            lines.append(ref[:cut])
            ref = ref[cut + 1 :]
        lines.append(ref)
    return "\n".join(lines) + "\n"


def _openings(text: str) -> list[str]:
    seg = split_list(normalize_list(text).lines, paragraphs=False)
    assert seg.strategy == "entry_split_by_opening"
    return [s.lines[0].text[:12] for s in seg.segments]


# -- openings ----------------------------------------------------------------------------------

ACM = [
    "Kaiming He, Xiangyu Zhang, Shaoqing Ren, and Jian Sun. 2016. Deep residual learning for "
    "image recognition. In Proceedings of the IEEE Conference on Computer Vision and Pattern "
    "Recognition. 770-778.",
    "J Bowlby. 1973. Separation: Anxiety and anger. Attachment and loss, Vol. 2. Basic Books, New York.",
    "Diederik P. Kingma and Jimmy Ba. 2015. Adam: A method for stochastic optimization. In "
    "International Conference on Learning Representations.",
    "Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, "
    "Lukasz Kaiser, and Illia Polosukhin. 2017. Attention is all you need. In Advances in Neural "
    "Information Processing Systems 30. 5998-6008.",
]

SPRINGER = [
    "He K, Zhang X, Ren S, Sun J (2016) Deep residual learning for image recognition. In: "
    "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition, pp 770-778",
    "Kingma DP, Ba J (2015) Adam: a method for stochastic optimization. In: International "
    "Conference on Learning Representations",
    "Vaswani A, Shazeer N (2017) Attention is all you need. In: Advances in Neural Information "
    "Processing Systems, pp 5998-6008",
    "LeCun Y, Bengio Y, Hinton G (2015) Deep learning. Nature 521:436-444",
    "Srivastava N, Hinton G, Krizhevsky A (2014) Dropout: a simple way to prevent neural networks "
    "from overfitting. J Mach Learn Res 15:1929-1958",
    "Atlas Collaboration, Aad G, Abbott B (2012) Observation of a new particle. Phys Lett B 716:1-29",
]

MLA = [
    "Bowlby, John. Attachment and Loss. Hogarth Press, 1969.",
    "Nornes. Cinema Babel: Translating Global Cinema. 2007.",
    "Kingma, Diederik P., and Jimmy Ba. “Adam: A Method for Stochastic Optimization.” "
    "International Conference on Learning Representations, 2015.",
    "World Health Organization. “Global Tuberculosis Report 2020.” Geneva, 2020.",
    "LeCun, Yann, et al. “Deep Learning.” Nature, vol. 521, no. 7553, 2015, pp. 436–44.",
    "Smith, John. “Bridges.” Journal of Bridges, vol. 3, 2010, pp. 1–9.",
]


@pytest.mark.parametrize("width", [50, 60, 70])
def test_acm_names_then_year_open_a_reference_whatever_the_name_form(width: int) -> None:
    # "J Bowlby. 1973." (bare initial, direct order) opens like "Kaiming He, ... 2016."
    assert _openings(_wrapped(ACM, width)) == [r[:12] for r in ACM]


@pytest.mark.parametrize("width", [50, 60, 70])
def test_springer_compact_names_then_year_open_a_reference(width: int) -> None:
    # a list without final stops: the year in brackets after compact names opens a reference
    # even after a line that does not end like one; an organisation may lead the names
    seg = split_list(normalize_list(_wrapped(SPRINGER, width)).lines, paragraphs=False)
    assert [s.lines[0].text[:12] for s in seg.segments] == [r[:12] for r in SPRINGER]
    assert all(s.boundary is Confidence.MEDIUM or s.confirmable for s in seg.segments)
    # the reference before such an opening did not end like one: never confirmed
    assert not seg.segments[1].confirmable


def test_a_compact_opening_after_a_line_that_goes_on_is_not_taken() -> None:
    # "..., Zhang X," ends with a comma: the names go on, so "Ren S, Sun J (2016)" on the
    # next line is the rest of the same author list
    text = (
        "He K, Zhang X,\nRen S, Sun J (2016) Deep residual learning for image recognition. In: CVPR, "
        "pp 770-778\n" + "".join(_wrapped(SPRINGER[1:], 60))
    )
    seg = split_list(normalize_list(text).lines, paragraphs=False)
    assert seg.segments[0].lines[0].text.startswith("He K, Zhang X,")
    assert seg.segments[0].lines[1].text.startswith("Ren S, Sun J (2016)")


def test_a_single_name_and_an_organisation_with_a_quoted_title_open_a_reference() -> None:
    assert _openings(_wrapped(MLA, 70)) == [r[:12] for r in MLA]


def test_a_single_name_split_over_lines_is_not_guessed() -> None:
    # at 50 columns "Nornes." does not hold a whole reference on its line: it stays with the
    # reference before it, and the text of the two is never read
    seg = split_list(normalize_list(_wrapped(MLA, 50)).lines, paragraphs=False)
    assert "Nornes" not in [s.lines[0].text[:6] for s in seg.segments]
    reading = read_reference_list(_wrapped(MLA, 50), words=words())
    holder = next(e for e in reading.entries if "Nornes" in e.text)
    assert holder.tier is not ReadTier.READABLE and not holder.identity_fields_high


def test_an_abbreviated_venue_after_a_name_is_not_a_single_name_opening() -> None:
    refs = [
        "Bowlby, John. Attachment and Loss. Hogarth Press, 1969.",
        "Silva, Ana. Teatro e cidade.",
        "Bras. Contemp., no. 47 (2016): 1–20.",
        "Smith, John. “Bridges.” Journal of Bridges, vol. 3, 2010, pp. 1–9.",
        "Jones, Mary. “Roads.” Journal of Roads, vol. 4, 2011, pp. 2–8.",
    ]
    starts = _openings(_wrapped(refs, 70))
    assert "Bras. Contem" not in starts


# -- grammar rules of pasted text ---------------------------------------------------------------


def _title(text: str, style: str, plain: PlainText | None) -> tuple[str | None, Confidence | None]:
    field = parse_reference(text, style, plain=plain).field("title")
    if field is None:
        return None, None
    return field.value, field.uncertainty.confidence


@pytest.mark.parametrize(
    ("text", "title"),
    [
        # a publisher's short name closes the reference
        ("Bowlby, J. (1969). Attachment and loss. Hogarth.", "Attachment and loss"),
        # a known city and a publisher
        ("Smith, J. (2010). A study of bridges. New York: Guilford.", "A study of bridges"),
        # a repository
        (
            "Saravia, L. (2017). Neutral: a stochastic model. figshare. "
            "https://doi.org/10.6084/m9.figshare.9",
            "Neutral: a stochastic model",
        ),
        # a page note after the title
        ("Smith, J. (2010). Hydraulic machines (pp. 1–150). Springer.", "Hydraulic machines"),
        # the dots of an abbreviated journal name are not sentence ends
        (
            "Kuhn, H. W. (1975). Abstract of a method. J. Inf. Process. Cybern., 8(10), 1–12.",
            "Abstract of a method",
        ),
        # "Part I" after a full stop continues the title
        (
            "Wojtowytsch, S. (2020). Kolmogorov widths. Part I: Discrete time analysis. Hogarth.",
            "Kolmogorov widths. Part I: Discrete time analysis",
        ),
        # "Messrs." is not a sentence end
        (
            "Hale, T. (1890). Letter to Messrs. Brown and Sons on drainage. Hogarth.",
            "Letter to Messrs. Brown and Sons on drainage",
        ),
    ],
)
def test_plain_text_rules_settle_the_title(text: str, title: str) -> None:
    assert _title(text, "apa", PlainText()) == (title, Confidence.HIGH)
    # without the option (PDF, .bbl) the reading is what it was: the title stays in doubt
    # or keeps the text after it
    assert _title(text, "apa", None) != (title, Confidence.HIGH)


@pytest.mark.parametrize(
    "text",
    [
        # "Part I: Discrete time analysis" is no closing part (it continues the title, see
        # test_author_grammar_plain.py); "Ridgelines: Some notes" after a full stop is no imprint
        # a colon after a word that is not a known city is no imprint
        "Wojtowytsch, S. (2020). Kolmogorov widths. Ridgelines: Some notes.",
    ],
)
def test_text_that_only_looks_like_a_closing_part_keeps_the_title_in_doubt(text: str) -> None:
    _, confidence = _title(text, "apa", PlainText())
    assert confidence is not Confidence.HIGH


def test_a_missing_final_stop_is_a_guess_unless_the_list_never_uses_one() -> None:
    text = "Smith J (2010) Attachment and loss"
    assert _title(text, "springer", PlainText()) == ("Attachment and loss", Confidence.MEDIUM)
    assert _title(text, "springer", None) == ("Attachment and loss", Confidence.MEDIUM)
    assert _title(text, "springer", PlainText(final_stop_optional=True)) == (
        "Attachment and loss",
        Confidence.HIGH,
    )


def test_final_stop_optional_reads_only_endings_without_a_link() -> None:
    no_stop = ["Smith J (2010) A title. J Bridges 3:1-9", "Jones M (2011) Roads. Nature 4:2-8"]
    with_doi = "Lee K (2012) Rails. Science 5:3-7. https://doi.org/10.1000/xyz"
    assert _final_stop_optional([*no_stop, "Kim H (2013) Ships. Cell 6:1-2"])
    # a full stop before a link does not count
    assert _final_stop_optional([*no_stop, "Kim H (2013) Ships. Cell 6:1-2", with_doi])
    # too few endings to tell
    assert not _final_stop_optional([*no_stop, with_doi])
    # a list that ends its references with a full stop
    stops = [t + "." for t in no_stop]
    assert not _final_stop_optional([*stops, "Kim H (2013) Ships. Cell 6:1-2."])


# -- edge cases --------------------------------------------------------------------------------


def _title_field(entry):  # type: ignore[no-untyped-def]
    return next(f for f in entry.parsed.fields if f.name == "title")


def test_a_run_to_end_title_with_an_imprint_tail_stays_a_guess() -> None:
    """In a list without final stops, a title read to the end of the reference that ends in
    ", Springer, Cham" may hold the series and imprint: the end of the title stays MEDIUM."""
    text = (
        "1. Albrecht K, Moreno P (2019) Sediment transport in braided river channels Earth Surface Notes, "
        "Springer, Cham https://doi.org/10.9999/jfd.2019.0154\n"
        "2. Castellanos D (2018) Phonological drift in isolated island dialects. J Lang Var 30(1):77-98\n"
        "3. Dvorak M, Lindqvist A (2021) Grain boundary diffusion in sintered ceramics. Mater Interfaces Q "
        "45(4):512-530\n"
    )
    first = read_reference_list(text, words=words()).entries[0]
    assert _title_field(first).uncertainty.confidence.rank <= Confidence.MEDIUM.rank
    assert not first.identity_fields_high


def test_a_title_holding_a_page_or_edition_note_is_never_accusable() -> None:
    text = (
        "Berg, K. (1994). Methods for planning information systems (2. ed.) (pp. I–IX, 1–401). Prentice Hall.\n\n"
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial "
        "Dynamics, 12(3), 145–167. https://doi.org/10.9999/jfd.2019.0145\n"
    )
    berg, albrecht = read_reference_list(text, words=words()).entries
    assert not berg.identity_fields_high
    assert "title_tail_ambiguous" in berg.reasons
    assert albrecht.tier is ReadTier.READABLE and albrecht.identity_fields_high


def test_the_publisher_pattern_is_not_tried_without_a_colon(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Place: Publisher`` needs a colon; without one the pattern is not run (it is quadratic
    in the length of a long reference)."""
    from citeproof.core.refparse import numeric

    calls: list[int] = []
    real = numeric._PUBLISHER_RE

    class Counting:
        def finditer(self, *args: object):  # type: ignore[no-untyped-def]
            calls.append(1)
            return real.finditer(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(numeric, "_PUBLISHER_RE", Counting())
    ref = "Smith, J. (2020). " + "Aa. " * 400 + "End"
    read_reference_list(ref + "\n", words=words())
    assert calls == []
    read_reference_list("Smith, J. (2020). A book title. Berlin: Springer.\n", words=words())
    assert calls
