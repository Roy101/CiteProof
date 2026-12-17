# ruff: noqa: RUF001
"""Line-break decisions and field confidence in PDF extraction (``extract.pdf.selfcheck``).

A field whose text holds an ambiguous line-break decision has two readings and nothing in
the text decides between them, so it is never reported at HIGH; a hyphen kept before a
capital letter inside a name is a real hyphen and leaves names at HIGH.
"""

from __future__ import annotations

from citeproof.core.refparse.numeric import parse_numeric
from citeproof.extract.pdf.joiner import join_lines
from citeproof.extract.pdf.selfcheck import _with_alternatives
from citeproof.model.enums import Confidence
from tests.unit.pdf_refs.oracle import wordlist


def _fields(*lines: str, style: str = "plain") -> dict[str, tuple[str | None, Confidence, tuple[str, ...]]]:
    j = join_lines(list(lines), wordlist())
    parsed, _ = _with_alternatives(parse_numeric(j.text, style), j.text, j.decisions)
    return {
        f.name: (f.value, f.uncertainty.confidence, tuple(a.reading for a in f.uncertainty.alternatives))
        for f in parsed.fields
    }


def test_doi_cut_after_a_dot_is_medium_with_the_short_reading() -> None:
    f = _fields(
        "[BHO20] K. Buchin and D. Oláh. Sometimes reliable spanners of almost linear size. In ESA 2020,",
        "pages 27:1–27:15, 2020, doi:10.4230/LIPIcs.",
        "ESA.2020.27.",
    )
    value, conf, alts = f["doi"]
    assert value == "10.4230/LIPIcs.ESA.2020.27"
    assert conf is Confidence.MEDIUM and alts == ("10.4230/LIPIcs",)


def test_doi_cut_after_a_bracket_is_medium_with_the_short_reading() -> None:
    f = _fields(
        "[12] Xi Dong and Huajia Wang. Aspects of holography. Journal of High Energy Physics,",
        "2012(6):41, 2012. doi: 10.1007/jhep06(2012)",
        "041.",
    )
    value, conf, alts = f["doi"]
    assert value == "10.1007/jhep06(2012)041"
    assert conf is Confidence.MEDIUM and alts == ("10.1007/jhep06(2012)",)


def test_title_with_an_ambiguous_capital_break_is_medium() -> None:
    f = _fields(
        "[11] Yan Gong and Yin Zhang. Relation-",
        "Adapter: Learning and transferring visual relation with diffusion transformers. In Advances",
        "in Neural Information Processing Systems 38, 2025.",
    )
    value, conf, _ = f["title"]
    assert value is not None and value.startswith("Relation-Adapter")
    assert conf is Confidence.MEDIUM


def test_hyphen_kept_in_a_name_leaves_the_author_high() -> None:
    f = _fields(
        "[6] R. Ha, Pin-",
        "Han Ho, and X. Shen, “SS-trees: a cross-layer organizational approach,” in 2nd International",
        "Conference on Broadband Networks, 2005.",
        style="ieee",
    )
    value, conf, _ = f["author"]
    assert value is not None and "Pin-Han" in value
    assert conf is Confidence.HIGH
