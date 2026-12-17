# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001
"""Numbered reference grammars: labels, identifiers, titles (quoted, unquoted, ambiguous),
containers, locators, late years, publishers, entry types and the field-value conversion."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.numeric import (
    GENERIC_NUMERIC,
    MAX_PARSE_TEXT,
    NUMERIC_GRAMMARS,
    body_boundaries,
    parse_numeric,
)
from citeproof.model.enums import Confidence, ProvenanceKind

# (style, text, expected field values)
CASES: list[tuple[str, str, dict[str, str]]] = [
    (
        "ieee",
        "[1] A. Vaswani, N. Shazeer, and I. Polosukhin, “Attention is all you need,” Advances in Neural "
        "Information Processing Systems, vol. 30, pp. 5998–6008, 2017.",
        {
            "label": "1",
            "title": "Attention is all you need",
            "journal": "Advances in Neural Information Processing Systems",
            "volume": "30",
            "pages": "5998–6008",
            "year": "2017",
        },
    ),
    (
        "ieee",
        "[7] K. He, X. Zhang, S. Ren, and J. Sun, “Deep residual learning for image recognition,” in Proc. "
        "IEEE Conf. Comput. Vis. Pattern Recognit. (CVPR), 2016, pp. 770–778.",
        {
            "title": "Deep residual learning for image recognition",
            "booktitle": "Proc. IEEE Conf. Comput. Vis. Pattern Recognit",
            "year": "2016",
            "pages": "770–778",
        },
    ),
    (
        "acm",
        "[12] Yann LeCun, Yoshua Bengio, and Geoffrey Hinton. 2015. Deep Learning. Nature 521, 7553 (2015), "
        "436–444. https://doi.org/10.1038/nature14539",
        {
            "year": "2015",
            "title": "Deep Learning",
            "journal": "Nature",
            "volume": "521",
            "number": "7553",
            "pages": "436–444",
            "doi": "10.1038/nature14539",
        },
    ),
    (
        "lncs",
        "12. Kingma, D.P., Ba, J.: Adam: A method for stochastic optimization. In: 3rd International "
        "Conference on Learning Representations, ICLR 2015 (2015)",
        {
            "label": "12",
            "title": "Adam: A method for stochastic optimization",
            "booktitle": "3rd International Conference on Learning Representations, ICLR 2015",
            "year": "2015",
        },
    ),
    (
        "vancouver",
        "1. Smith J, Doe AB, Lee C. Effects of something on another thing. N Engl J Med. 2020 Jan 2;382(1):"
        "12-20. doi:10.1056/NEJMoa1234567",
        {
            "title": "Effects of something on another thing",
            "journal": "N Engl J Med",
            "year": "2020",
            "volume": "382",
            "number": "1",
            "pages": "12-20",
            "doi": "10.1056/NEJMoa1234567",
        },
    ),
    (
        "elsevier-num",
        "[10] Y. LeCun, Y. Bengio, G. Hinton, Deep learning, Nature 521 (7553) (2015) 436–444. "
        "doi:10.1038/nature14539.",
        {
            "title": "Deep learning",
            "journal": "Nature",
            "volume": "521",
            "number": "7553",
            "year": "2015",
            "pages": "436–444",
            "doi": "10.1038/nature14539",
        },
    ),
    (
        "siam",
        "[12] Y. LeCun, Y. Bengio, and G. Hinton, Deep learning, Nature, 521 (2015), pp. 436–444.",
        {"title": "Deep learning", "journal": "Nature", "volume": "521", "year": "2015", "pages": "436–444"},
    ),
    (
        "biblatex-numeric",
        "[3] Yann LeCun, Yoshua Bengio, and Geoffrey Hinton. “Deep learning”. In: Nature 521.7553 (2015), "
        "pp. 436–444. doi: 10.1038/nature14539.",
        {
            "title": "Deep learning",
            "journal": "Nature",
            "volume": "521",
            "number": "7553",
            "year": "2015",
            "pages": "436–444",
            "doi": "10.1038/nature14539",
        },
    ),
    (
        "plain",
        "[4] Aäron van den Oord and Sander Dieleman. WaveNet: A generative model for raw audio. arXiv "
        "preprint arXiv:1609.03499, 2016.",
        {"title": "WaveNet: A generative model for raw audio", "eprint": "1609.03499", "year": "2016"},
    ),
    (
        "alpha",
        "[Knu84] Donald E. Knuth. The TeXbook. Addison-Wesley, Reading, MA, 1984.",
        {"label": "Knu84", "year": "1984"},
    ),
]


@pytest.mark.parametrize(("style", "text", "values"), CASES)
def test_style_grammars(style: str, text: str, values: dict[str, str]) -> None:
    p = parse_numeric(text, style)
    assert p.style == style
    assert p.family == "numeric"
    for name, value in values.items():
        assert p.value(name) == value, (name, p.fields)
    for f in p.fields:
        assert f.rule_id.startswith(("refparse.numeric.", "refparse.authors.")), f.rule_id
        assert f.rule_id.endswith("@1")


def test_entry_types() -> None:
    assert parse_numeric(CASES[0][1], "ieee").entry_type == "article"
    assert parse_numeric(CASES[1][1], "ieee").entry_type == "inproceedings"
    assert (
        parse_numeric(
            "[8] L. Barrault, Statistical machine translation, Ph.D. thesis, Université du Maine (2011).",
            "elsevier-num",
        ).entry_type
        == "phdthesis"
    )
    assert (
        parse_numeric(
            "[7] J. Smith, J. Doe, A technical report on parsing, Tech. Rep. TR-2018-04, "
            "University of Copenhagen (2018).",
            "elsevier-num",
        ).entry_type
        == "techreport"
    )
    assert (
        parse_numeric("[3] D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984.", "ieee").entry_type
        == "book"
    )


def test_publisher_and_address() -> None:
    p = parse_numeric("[3] D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984.", "ieee")
    assert p.value("title") == "The TeXbook"
    assert p.value("address") == "Reading, MA"
    assert p.value("publisher") == "Addison-Wesley"
    assert p.value("year") == "1984"


def test_identifiers() -> None:
    p = parse_numeric(
        "[1] A. Smith, Title. J. X 1 (2001) 1–2. https://doi.org/10.1000/abc(12)3.", "elsevier-num"
    )
    assert p.value("doi") == "10.1000/abc(12)3"
    p = parse_numeric("[1] A. Smith. Title. Available: https://example.org/a/b.html.")
    assert p.value("url") == "https://example.org/a/b.html"
    p = parse_numeric("[1] A. Smith. Title. arXiv:hep-th/9901001v2, 1999.")
    assert p.value("eprint") == "hep-th/9901001v2"
    p = parse_numeric("[1] A. Smith. Title. DOI 10.1234/ABC.def, 2001.")
    assert p.value("doi") == "10.1234/ABC.def"


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("[12] A. Smith. T. 2001.", "12"),
        ("12. Smith, A.: T. (2001)", "12"),
        ("(12) A. Smith. T. 2001.", "12"),
        ("[Smi01] A. Smith. T. 2001.", "Smi01"),
        ("[vdODZ+16] A. Smith. T. 2016.", "vdODZ+16"),
    ],
)
def test_labels(text: str, label: str) -> None:
    p = parse_numeric(text)
    assert p.value("label") == label
    f = p.field("label")
    assert f is not None and f.span is not None
    assert text[f.span[0] : f.span[1]] == label


def test_ambiguous_title_lists_every_reading() -> None:
    p = parse_numeric("[3] D. E. Knuth, The TeXbook, Addison-Wesley, Reading, MA, 1984.", "elsevier-num")
    t = p.field("title")
    assert t is not None
    assert t.value == "The TeXbook"
    assert t.uncertainty.confidence is Confidence.LOW
    assert t.uncertainty.reasons == ("field_boundary_ambiguous",)
    assert [a.reading for a in t.uncertainty.alternatives] == [
        "The TeXbook, Addison-Wesley",
        "The TeXbook, Addison-Wesley, Reading",
    ]
    assert t.rule_id == "refparse.numeric.title_first_reading@1"
    assert p.uncertainty.confidence is Confidence.LOW


def test_title_without_delimiter() -> None:
    p = parse_numeric("[1] A. Smith. A title that just runs on")
    t = p.field("title")
    assert t is not None
    assert t.value == "A title that just runs on"
    assert t.uncertainty.confidence is Confidence.MEDIUM
    assert "title_boundary_guessed" in t.uncertainty.reasons


def test_no_authors_first_segment_may_be_corporate_author() -> None:
    p = parse_numeric("[1] WHO. Global report on diabetes. Geneva: WHO Press; 2016.")
    assert p.authors is None
    t = p.field("title")
    assert t is not None
    assert t.value == "WHO"
    assert t.uncertainty.confidence is Confidence.LOW
    assert "field_boundary_ambiguous" in t.uncertainty.reasons
    assert [a.reading for a in t.uncertainty.alternatives] == [
        "WHO. Global report on diabetes",
        "Global report on diabetes",
    ]


def test_competing_late_years_are_reported() -> None:
    p = parse_numeric("[1] A. Smith. Title. Reprinted 1999 of the 1950 edition, 2001; 2003.")
    y = p.field("year")
    assert y is not None
    assert y.uncertainty.confidence is Confidence.LOW
    assert "year_ambiguous" in y.uncertainty.reasons
    assert y.uncertainty.alternatives


def test_bare_year_is_a_fallback() -> None:
    p = parse_numeric("[1] A. Smith. Title. Some Press 2001 something")
    y = p.field("year")
    assert y is not None and y.value == "2001"
    assert y.uncertainty.confidence is Confidence.MEDIUM
    assert y.uncertainty.reasons == ("field_from_fallback_rule",)


def test_year_suffix_letter() -> None:
    p = parse_numeric("[1] A. Smith. Title. Journal, 3(1):1–2, 2019b.")
    assert p.value("year") == "2019"
    assert p.year_suffix == "b"
    y = p.field("year")
    assert y is not None and "year_suffix_letter" in y.uncertainty.reasons


def test_editor_list_inside_container() -> None:
    p = parse_numeric(
        "[9] S. R. Bowman, G. Angeli, Recursive neural networks, in: A. Smith, B. Jones (Eds.), Advances in "
        "Compositional Semantics, MIT Press, Cambridge, MA, 2015, pp. 12–34.",
        "elsevier-num",
    )
    assert p.value("title") == "Recursive neural networks"
    assert p.value("editor") == "Smith, A. and Jones, B."
    assert p.value("pages") == "12–34"


def test_entry_level_summary() -> None:
    p = parse_numeric(CASES[0][1], "ieee")
    assert p.uncertainty.confidence is Confidence.HIGH
    assert p.authors is not None and p.authors.families == ("Vaswani", "Shazeer", "Polosukhin")
    assert p.rule_ids == tuple(sorted({f.rule_id for f in p.fields}))
    starts = [f.span[0] if f.span else -1 for f in p.fields]
    assert starts == sorted(starts)
    p2 = parse_numeric("[1]")
    assert p2.field("title") is None
    assert p2.uncertainty.confidence is Confidence.LOW
    assert "missing_expected_delimiter" in p2.uncertainty.reasons


def test_field_values_conversion() -> None:
    p = parse_numeric(CASES[2][1], "acm")
    fvs = p.to_field_values()
    assert [fv.name for fv in fvs] == [f.name for f in p.fields]
    for fv, f in zip(fvs, p.fields, strict=True):
        assert fv.text_span == f.span
        assert fv.value == f.value
        assert fv.provenance.kind is ProvenanceKind.EXTRACTED
        assert fv.provenance.rule_ids == (f.rule_id,)
        assert fv.uncertainty == f.uncertainty


def test_unknown_style_uses_generic_grammar() -> None:
    p = parse_numeric("[1] A. Smith. Title. 2001.", "no-such-style")
    assert p.style == GENERIC_NUMERIC.style


def test_every_grammar_is_numeric_and_described() -> None:
    for key, g in NUMERIC_GRAMMARS.items():
        assert g.style == key
        assert g.family == "numeric"
        assert g.module == "numeric"
        assert g.rule("title") == "refparse.numeric.title@1"
        assert g.description


def test_overlong_entry_is_flagged_and_bounded() -> None:
    text = "[1] A. Smith. A title. Journal 1(2):3–4, 2001. " + "Body text continues here. " * 400
    assert len(text) > MAX_PARSE_TEXT
    p = parse_numeric(text, "plain")
    assert p.raw_text == text
    assert "entry_too_long" in p.uncertainty.reasons
    assert p.uncertainty.confidence.rank <= Confidence.MEDIUM.rank
    assert p.value("title") == "A title"
    assert all(f.span is None or f.span[1] <= MAX_PARSE_TEXT for f in p.fields)


def test_body_boundaries() -> None:
    text = "A title. Journal of Things, 5(2):1–10, 2019."
    assert body_boundaries(text, 0, len(text), "sentence") == [(7, 9)]
    commas = body_boundaries(text, 0, len(text), "comma")
    assert (7, 9) in commas
    assert any(text[b[1] :].startswith("5(2)") for b in commas)
    # abbreviations and initials do not end a sentence
    assert body_boundaries("Proc. of the Conf. on X", 0, 23, "sentence") == []
