# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001
"""Style detection (features, scoring, families) and list-level parsing (repeat dashes,
generic fallback)."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.authors import RULE_REPEAT
from citeproof.core.refparse.detect import (
    CATALOGUE,
    WEIGHTS,
    detect_style,
    entry_features,
    grammar_for,
    parse_reference,
    parse_reference_list,
)
from citeproof.model.enums import Confidence

IEEE = [
    "[1] A. Vaswani, N. Shazeer, and I. Polosukhin, “Attention is all you need,” Advances in Neural "
    "Information Processing Systems, vol. 30, pp. 5998–6008, 2017.",
    "[2] K. He, X. Zhang, S. Ren, and J. Sun, “Deep residual learning for image recognition,” in Proc. "
    "CVPR, 2016, pp. 770–778.",
    "[3] Y. LeCun, Y. Bengio, and G. Hinton, “Deep learning,” Nature, vol. 521, no. 7553, pp. 436–444, 2015.",
]
APA = [
    "LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436–444.",
    "He, K., Zhang, X., Ren, S., & Sun, J. (2016). Deep residual learning for image recognition. In "
    "Proceedings of CVPR (pp. 770–778).",
    "Vaswani, A., & Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information "
    "Processing Systems, 30, 5998–6008.",
]
VANCOUVER = [
    "1. LeCun Y, Bengio Y, Hinton G. Deep learning. Nature. 2015;521(7553):436-44.",
    "2. Smith J, Doe AB, Lee C. Effects of something. N Engl J Med. 2020;382(1):12-20.",
]


def test_entry_features() -> None:
    f = entry_features(IEEE[0])
    assert f.label == "bracket"
    assert f.authors == "direct"
    assert f.after == "comma_quote"
    assert f.quoted
    assert "vol_no_pp" in f.markers
    f = entry_features(APA[0])
    assert (f.label, f.authors, f.after, f.quoted, f.comma_body) == (
        "none",
        "inverted",
        "paren_year",
        False,
        False,
    )
    f = entry_features(VANCOUVER[0])
    assert (f.label, f.authors, f.after) == ("dot", "vancouver", "period")
    assert "vancouver_semicolon" in f.markers
    f = entry_features("[Knu84] Donald E. Knuth. The TeXbook. Addison-Wesley, 1984.")
    assert f.label == "alpha"
    f = entry_features("Smith, J., 2019. Title. Journal 1, 2–3.")
    assert f.after == "comma_year"
    f = entry_features("Smith, J.: Title. Journal 1, 2–3 (2019)")
    assert f.after == "colon"
    assert "year_paren_end" in f.markers
    f = entry_features("John Smith. 2019. Title.")
    assert f.after == "dot_year"
    f = entry_features("Smith, J. (2019), ‘Title’, Journal 1, 2–3.")
    assert f.after == "paren_year_comma"
    f = entry_features("")
    assert (f.label, f.authors, f.after) == ("none", None, "none")


@pytest.mark.parametrize(
    ("texts", "family", "style", "style_class"),
    [
        (IEEE, "numeric-bracket", "ieee", "numeric"),
        (APA, "author-year", "apa", "author-year"),
        (VANCOUVER, "numeric-dot", "vancouver", "numeric"),
    ],
)
def test_detect_lists(texts: list[str], family: str, style: str, style_class: str) -> None:
    d = detect_style(texts)
    assert d.family == family
    assert d.style == style
    assert d.style_class == style_class
    assert d.entries == len(texts)
    assert d.scores[0].style == style
    assert [s.score for s in d.scores] == sorted((s.score for s in d.scores), reverse=True)
    assert {s.style for s in d.scores} == {k for k, sig in CATALOGUE.items() if sig.family == family}
    assert d.grammar.style == style


def test_empty_and_mixed_lists_are_undetected() -> None:
    d = detect_style([])
    assert d.family == "unknown"
    assert d.confidence is Confidence.UNKNOWN
    assert d.reasons == ("style_undetected",)
    assert d.style_class == "unknown"
    assert detect_style(["", "  "]).entries == 0
    d = detect_style([IEEE[0], APA[0], VANCOUVER[0], APA[1]])
    assert d.family == "unknown"
    assert "style_undetected" in d.reasons
    assert d.style == "generic-numeric"


def test_minority_labels_lower_confidence() -> None:
    d = detect_style([*APA, IEEE[0]])
    assert d.family == "author-year"
    assert d.confidence is Confidence.MEDIUM
    assert "competing_parse" in d.reasons


def test_no_signature_fits_uses_generic_grammar() -> None:
    d = detect_style(["[1] something odd", "[2] another odd thing"])
    assert d.family == "numeric-bracket"
    assert d.style == "generic-numeric"
    assert d.confidence is Confidence.LOW
    assert "style_undetected" in d.reasons
    p = parse_reference("[1] something odd", d)
    assert "style_undetected" in p.uncertainty.reasons
    assert p.uncertainty.confidence.rank <= Confidence.MEDIUM.rank


def test_grammar_for() -> None:
    assert grammar_for("ieee").style == "ieee"
    assert grammar_for("apa").style == "apa"
    assert grammar_for("nope").style == "generic-numeric"
    assert grammar_for("nope", "author-year").style == "generic-author-year"
    assert grammar_for("generic-author-year").style == "generic-author-year"


def test_weights_are_integers() -> None:
    assert all(isinstance(v, int) and v > 0 for v in WEIGHTS.values())
    for sig in CATALOGUE.values():
        assert sig.family in ("numeric-bracket", "numeric-dot", "alphabetic", "author-year")


def test_parse_reference_variants() -> None:
    by_style = parse_reference(APA[0], "apa")
    by_detection = parse_reference(APA[0], detect_style(APA))
    single = parse_reference(APA[0])
    assert by_style == by_detection == single
    assert by_style.value("title") == "Deep learning"


def test_generic_fallback_for_an_entry_the_style_cannot_read() -> None:
    d = detect_style(VANCOUVER)
    # an entry with full given names does not fit the Vancouver author grammar's preference,
    # but the parse still finds authors, title and year
    p = parse_reference("3. Yann LeCun, Yoshua Bengio. Deep learning. Nature. 2015;521:436-44.", d)
    assert p.authors is not None
    assert p.authors.families == ("LeCun", "Bengio")
    assert p.value("title") == "Deep learning"
    assert p.value("year") == "2015"


def test_repeat_dash_takes_previous_authors() -> None:
    texts = [
        "[14] M. Hansen and L. Olsen, “Citation practices,” Scand. J. Inf. Sci., vol. 12, pp. 1–19, 2019.",
        "[15] ——, “Reference errors in student writing,” Scand. J. Inf. Sci., vol. 12, pp. 20–41, 2019.",
    ]
    first, second = parse_reference_list(texts)
    assert first.authors is not None and second.authors is not None
    assert second.authors.families == ("Hansen", "Olsen")
    assert second.authors.rule_id == RULE_REPEAT
    field = second.field("author")
    assert field is not None
    assert field.value == "Hansen, M. and Olsen, L."
    assert field.rule_id == RULE_REPEAT
    assert field.span is not None
    assert texts[1][field.span[0] : field.span[1]] == "——"
    assert all(pp.span == field.span for pp in second.authors.persons)
    assert "name_unparseable" not in second.uncertainty.reasons
    assert second.uncertainty.confidence is Confidence.HIGH


def test_repeat_dash_without_previous_entry_stays_unknown() -> None:
    (p,) = parse_reference_list(["[1] ——, “A title,” J. X, vol. 1, pp. 1–2, 2001."])
    f = p.field("author")
    assert f is not None
    assert f.value is None
    assert f.uncertainty.confidence is Confidence.UNKNOWN
    assert "name_unparseable" in f.uncertainty.reasons


def test_list_parsing_preserves_order_and_count() -> None:
    texts = [*APA, "", "Not a reference at all"]
    out = parse_reference_list(texts)
    assert [p.raw_text for p in out] == texts
    assert out[3].fields == () or all(f.span is not None for f in out[3].fields)
