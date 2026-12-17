# Typographic quotes and CJK names are test data here.
# ruff: noqa: RUF001
"""Author and title boundaries the printed text does not settle are never reported at HIGH.

Every case is a minimised reference from the extraction benchmark (dev and validation
documents) that came out wrong at HIGH confidence; each has a negative twin whose reading the
text does settle.
"""

from __future__ import annotations

from citeproof.core.refparse.author_year import parse_author_year
from citeproof.core.refparse.authors import ParsedReference, parse_authors
from citeproof.core.refparse.numeric import parse_numeric
from citeproof.model.enums import Confidence


def _f(p: ParsedReference, name: str) -> tuple[str | None, Confidence, tuple[str, ...]]:
    for f in p.fields:
        if f.name == name:
            return f.value, f.uncertainty.confidence, f.uncertainty.reasons
    raise AssertionError(f"no {name} in {[f.name for f in p.fields]}")


def test_a_family_name_alone_before_a_colon_may_be_the_title() -> None:
    # gen-R-validation-004.ieeetran #24: the book "Persuasion: Theory & Research" by O'Keefe
    p = parse_numeric("[24] O’Keefe, Persuasion: Theory & Research, 2002.", "ieee")
    _, conf, reasons = _f(p, "author")
    assert conf is Confidence.LOW and "field_boundary_ambiguous" in reasons
    assert _f(p, "title")[1].rank <= Confidence.MEDIUM.rank
    # gen-R-validation-009.ieeetran #1
    p = parse_numeric("[1] Prothero, Evolution: What the Fossils Say and Why It Matters, 2007.", "ieee")
    assert _f(p, "author")[1] is Confidence.LOW


def test_written_out_names_ending_at_a_colon_may_be_the_main_title() -> None:
    # gen-R-validation-006.ieeetran #31: one author, a title with a subtitle
    p = parse_numeric(
        "[31] AlSayyad, Consuming Tradition, Manufacturing Heritage: Global Norms and Urban Forms in "
        "the Age of Tourism, 2001.",
        "ieee",
    )
    assert _f(p, "author")[1] is Confidence.LOW
    assert _f(p, "title")[1].rank <= Confidence.MEDIUM.rank


def test_names_without_a_title_after_them_may_hold_the_title() -> None:
    # gen-R-dev-014.ieeetran #1: "Gotisches Elementarbuch" is the book, not a second author
    p = parse_numeric("[1] Streitberg Wilhelm, Gotisches Elementarbuch, 1920.", "ieee")
    _, conf, reasons = _f(p, "author")
    assert conf is Confidence.LOW and "field_boundary_ambiguous" in reasons


def test_initials_and_a_quoted_title_keep_the_authors_high() -> None:
    p = parse_numeric(
        "[2] T. Z. Velasquez, C. Morgan, and Z. V. Battle, “Role of hepcidin in chronic hepatocellular "
        "carcinoma,” Current Directions in Psychological Science, vol. 25, no. 12, pp. 224–246, 2013.",
        "ieee",
    )
    assert _f(p, "author")[1] is Confidence.HIGH
    assert _f(p, "title")[1] is Confidence.HIGH
    p = parse_numeric(
        "[3] D. E. Knuth, The Art of Computer Programming: Fundamental Algorithms, 1968.", "ieee"
    )
    assert _f(p, "author")[1] is Confidence.HIGH


def test_a_space_before_the_full_stop_after_the_title_marks_a_gap_in_the_text() -> None:
    # arxiv-1810.04805: "MaskGAN: Better text generation via filling in the ______", the blank
    # is a drawn rule that the text layer does not hold
    p = parse_author_year(
        "William Fedus, Ian Goodfellow, and Andrew M Dai. 2018. Maskgan: Better text generation via "
        "filling in the . arXiv preprint arXiv:1801.07736.",
        "acl",
    )
    value, conf, reasons = _f(p, "title")
    assert value == "Maskgan: Better text generation via filling in the"
    assert conf is Confidence.MEDIUM and "title_boundary_guessed" in reasons
    p = parse_author_year(
        "William Fedus, Ian Goodfellow, and Andrew M Dai. 2018. Maskgan: Better text generation via "
        "filling in the gap. arXiv preprint arXiv:1801.07736.",
        "acl",
    )
    assert _f(p, "title")[1] is Confidence.HIGH


def test_caseless_names_split_by_a_comma_are_ambiguous() -> None:
    # synth-biblatex-authoryear #6: "王, 小明" is one name (family, given) or two
    authors = parse_authors("王, 小明 and 华 李 (2021). “中文参考文献的抽取测试”.")
    assert authors is not None
    assert authors.uncertainty.confidence is Confidence.LOW
    assert "author_grammar_ambiguous" in authors.uncertainty.reasons
    assert authors.uncertainty.alternatives


def test_cased_names_split_by_a_comma_are_not_ambiguous() -> None:
    authors = parse_authors("Παπαδόπουλος, Γιώργος and Ελένη Οικονόμου (2019). “Μια μελέτη”.")
    assert authors is not None
    assert authors.uncertainty.confidence is Confidence.HIGH
    assert authors.families == ("Παπαδόπουλος", "Οικονόμου")
