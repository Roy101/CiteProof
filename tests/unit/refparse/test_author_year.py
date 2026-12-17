# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001
"""Author-year grammars: APA, Chicago, Harvard, Elsevier Harvard, natbib, ACL and MLA."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.author_year import AUTHOR_YEAR_GRAMMARS, GENERIC_AUTHOR_YEAR, parse_author_year
from citeproof.model.enums import Confidence

CASES: list[tuple[str, str, tuple[str, ...], dict[str, str]]] = [
    (
        "apa",
        "LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436–444. "
        "https://doi.org/10.1038/nature14539",
        ("LeCun", "Bengio", "Hinton"),
        {
            "year": "2015",
            "title": "Deep learning",
            "journal": "Nature",
            "volume": "521",
            "number": "7553",
            "pages": "436–444",
            "doi": "10.1038/nature14539",
        },
    ),
    (
        "apa",
        "Vaswani, A., Shazeer, N., & Polosukhin, I. (2017). Attention is all you need. Advances in Neural "
        "Information Processing Systems, 30, 5998–6008.",
        ("Vaswani", "Shazeer", "Polosukhin"),
        {
            "year": "2017",
            "title": "Attention is all you need",
            "journal": "Advances in Neural Information Processing Systems",
            "volume": "30",
            "pages": "5998–6008",
        },
    ),
    (
        "chicago",
        "Bowman, S. R. and G. Angeli (2015). Recursive neural networks can learn logical semantics. In A. "
        "Smith and B. Jones (Eds.), Advances in Compositional Semantics, pp. 12–34. Cambridge, MA: MIT Press.",
        ("Bowman", "Angeli"),
        {
            "year": "2015",
            "title": "Recursive neural networks can learn logical semantics",
            "editor": "Smith, A. and Jones, B.",
            "booktitle": "Advances in Compositional Semantics",
            "pages": "12–34",
        },
    ),
    (
        "chicago",
        "Kuhn, Thomas S. 1962. The Structure of Scientific Revolutions. Chicago: University of Chicago Press.",
        ("Kuhn",),
        {
            "year": "1962",
            "title": "The Structure of Scientific Revolutions",
            "address": "Chicago",
            "publisher": "University of Chicago Press",
        },
    ),
    (
        "harvard",
        "King, Jr., M. L. & Abernathy, R. (1963), ‘Letters from the field', The Atlantic Monthly 212(2), 78–88.",
        ("King", "Abernathy"),
        {
            "year": "1963",
            "title": "Letters from the field",
            "journal": "The Atlantic Monthly",
            "volume": "212",
            "number": "2",
            "pages": "78–88",
        },
    ),
    (
        "harvard",
        "Møller, S. & Erdős, P. (2010). Sorting, searching, and hashing revisited, Software: Practice and "
        "Experience 40(7): 551–570.",
        ("Møller", "Erdős"),
        {
            "year": "2010",
            "title": "Sorting, searching, and hashing revisited",
            "journal": "Software: Practice and Experience",
            "volume": "40",
        },
    ),
    (
        "elsevier-harv",
        "Bowman, S.R., Angeli, G., 2015. Recursive neural networks can learn logical semantics, in: Smith, A., "
        "Jones, B. (Eds.), Advances in Compositional Semantics. MIT Press, Cambridge, MA, pp. 12–34.",
        ("Bowman", "Angeli"),
        {"year": "2015", "title": "Recursive neural networks can learn logical semantics", "pages": "12–34"},
    ),
    (
        "natbib",
        "Diederik P. Kingma and Jimmy Ba. Adam: A method for stochastic optimization. In ICLR, 2015.",
        ("Kingma", "Ba"),
        {"year": "2015", "title": "Adam: A method for stochastic optimization", "booktitle": "ICLR"},
    ),
    (
        "acl",
        "Jacob Devlin, Ming-Wei Chang, Kenton Lee, and Kristina Toutanova. 2019. BERT: Pre-training of deep "
        "bidirectional transformers for language understanding. In Proceedings of NAACL-HLT, pages "
        "4171–4186, Minneapolis, Minnesota.",
        ("Devlin", "Chang", "Lee", "Toutanova"),
        {
            "year": "2019",
            "title": "BERT: Pre-training of deep bidirectional transformers for language understanding",
            "booktitle": "Proceedings of NAACL-HLT",
            "pages": "4171–4186",
        },
    ),
    (
        "mla",
        "Vaswani, Ashish, et al. “Attention Is All You Need.” Advances in Neural Information Processing "
        "Systems, vol. 30, 2017, pp. 5998–6008.",
        ("Vaswani",),
        {
            "year": "2017",
            "title": "Attention Is All You Need",
            "journal": "Advances in Neural Information Processing Systems",
            "volume": "30",
            "pages": "5998–6008",
        },
    ),
]


@pytest.mark.parametrize(("style", "text", "families", "values"), CASES)
def test_style_grammars(style: str, text: str, families: tuple[str, ...], values: dict[str, str]) -> None:
    p = parse_author_year(text, style)
    assert p.style == style
    assert p.family == "author-year"
    assert p.field("label") is None
    assert p.authors is not None
    assert p.authors.families == families
    for name, value in values.items():
        assert p.value(name) == value, (name, p.fields)
    for f in p.fields:
        assert f.rule_id.startswith(("refparse.author_year.", "refparse.authors.")), f.rule_id


def test_date_forms_after_authors() -> None:
    for text, rule in (
        ("Smith, J. (2019a). Title. Journal, 1(2), 3–4.", "year_after_authors_paren"),
        ("Smith, J. (2019, March 3). Title. Journal.", "year_after_authors_paren"),
        ("Smith, J., 2019. Title. Journal 1, 3–4.", "year_after_authors"),
        ("John Smith. 2019. Title. Journal 1, 3–4.", "year_after_authors"),
    ):
        p = parse_author_year(text)
        y = p.field("year")
        assert y is not None and y.value == "2019", text
        assert y.rule_id == f"refparse.author_year.{rule}@1", text
        assert p.value("title") == "Title", text
    p = parse_author_year("Smith, J. (2019a). Title. Journal, 1(2), 3–4.")
    assert p.year_suffix == "a"


def test_no_date() -> None:
    p = parse_author_year(
        "Smith, J. (n.d.). Untitled notes on parsing. Retrieved from https://example.org/notes"
    )
    y = p.field("year")
    assert y is not None
    assert y.value is None
    assert y.uncertainty.confidence is Confidence.UNKNOWN
    assert y.uncertainty.reasons == ("year_not_numeric",)
    assert p.value("title") == "Untitled notes on parsing"
    assert p.value("url") == "https://example.org/notes"
    assert p.uncertainty.confidence is Confidence.UNKNOWN


def test_comma_titles_in_harvard_are_reported() -> None:
    p = parse_author_year("Knuth, D. E. (1984), The TeXbook, Addison-Wesley, Reading, MA.", "harvard")
    t = p.field("title")
    assert t is not None
    assert t.value == "The TeXbook"
    assert t.uncertainty.confidence is Confidence.LOW
    assert "field_boundary_ambiguous" in t.uncertainty.reasons
    assert t.uncertainty.alternatives[0].reading == "The TeXbook, Addison-Wesley"


def test_grammar_catalogue() -> None:
    assert set(AUTHOR_YEAR_GRAMMARS) == {"apa", "chicago", "harvard", "elsevier-harv", "natbib", "acl", "mla"}
    for key, g in AUTHOR_YEAR_GRAMMARS.items():
        assert g.style == key
        assert g.family == "author-year"
        assert g.label == "none"
        assert g.rule("title") == "refparse.author_year.title@1"
    assert parse_author_year("Smith, J. (2019). T.", "unknown-style").style == GENERIC_AUTHOR_YEAR.style


# -- author lists that used to leak into the title ------------------------------------------------


def test_inverted_full_given_names() -> None:
    p = parse_author_year(
        "Hinton, Geoffrey, Deng, Li, Yu, Dong, Dahl, George E, and Kingsbury, Brian. Deep neural "
        "networks for acoustic modeling in speech recognition. IEEE Signal Processing Magazine, "
        "29(6):82-97, 2012a."
    )
    assert p.value("author") == (
        "Hinton, Geoffrey and Deng, Li and Yu, Dong and Dahl, George E and Kingsbury, Brian"
    )
    assert p.value("title") == "Deep neural networks for acoustic modeling in speech recognition"
    assert p.value("year") == "2012"


def test_inverted_names_joined_by_and_with_a_bare_initial() -> None:
    p = parse_author_year(
        "Kingma, Diederik P and Welling, Max. Auto-Encoding Variational Bayes. In The 2nd "
        "International Conference on Learning Representations (ICLR), 2013."
    )
    assert p.value("author") == "Kingma, Diederik P and Welling, Max"
    assert p.value("title") == "Auto-Encoding Variational Bayes"


def test_a_month_before_the_year() -> None:
    p = parse_author_year(
        "Gulshan, V., Peng, L., Coram, M., Webster, D. R., Dec. 2016. Development and validation "
        "of a deep learning algorithm. JAMA 316 (22), 2402-2410."
    )
    assert p.value("year") == "2016"
    assert p.value("title") == "Development and validation of a deep learning algorithm"


def test_a_family_name_with_lowercase_particles() -> None:
    p = parse_author_year(
        "Litjens, G., Sanchez, C. I., Hulsbergen-van de Kaa, C., Bult, P., van Ginneken, B., "
        "2016. Deep learning as a tool. Sci Rep 6, 26286."
    )
    assert p.value("author") == (
        "Litjens, G. and Sanchez, C. I. and Hulsbergen-van de Kaa, C. and Bult, P. and van Ginneken, B."
    )


def test_a_multiword_direct_surname() -> None:
    p = parse_author_year(
        "Erik F Tjong Kim Sang and Fien De Meulder. 2003. Introduction to the conll-2003 shared "
        "task: Language-independent named entity recognition. In CoNLL."
    )
    assert p.value("year") == "2003"
    assert (p.value("title") or "").startswith("Introduction to the conll-2003")


def test_a_title_that_starts_like_a_name_list_is_low_confidence() -> None:
    p = parse_author_year("Smith, John, Doe, Jane, 2019. Deng, Li, Yu, Dong. Journal, 2019.")
    assert p.uncertainty.confidence is Confidence.LOW
    assert "title_boundary_guessed" in p.uncertainty.reasons


def test_an_author_list_that_runs_into_the_title_is_low_confidence() -> None:
    p = parse_author_year(
        "Brown, Peter F, Desouza, Peter V, Mercer, Robert L, Della Pietra, Vincent J, and Lai, "
        "Jenifer C. 1992. Class-based n-gram models of natural language. Computational "
        "linguistics, 18(4):467-479."
    )
    assert p.uncertainty.confidence is Confidence.LOW
