"""Title boundaries in author-year references: ISO 4 abbreviations inside a venue name
(``IEEE Trans. Pattern Anal. Mach. Intell.``) do not end the title, and a year printed right
after a final title (``Title, 2018.``) is the year, not part of the title."""

from __future__ import annotations

from citeproof.core.refparse.author_year import parse_author_year


def _fields(text: str) -> dict[str, str]:
    return {f.name: f.value for f in parse_author_year(text).fields}


def test_abbreviated_journal_after_a_short_title() -> None:
    fields = _fields(
        "Kaiming He, Georgia Gkioxari, Piotr Dollár, and Ross Girshick. Mask R-CNN. "
        "IEEE Trans. Pattern Anal. Mach. Intell., 42(2):386\u2013397, 2020."
    )
    assert fields["title"] == "Mask R-CNN"
    assert fields["journal"] == "IEEE Trans. Pattern Anal. Mach. Intell"
    assert (fields["volume"], fields["number"], fields["year"]) == ("42", "2", "2020")


def test_abbreviated_language_and_network_journals() -> None:
    fields = _fields(
        "Jane Doe and John Roe. Sparse attention for parsing. Comput. Lang. Netw., 7(1):1\u20139, 2019."
    )
    assert fields["title"] == "Sparse attention for parsing"
    assert fields["journal"].startswith("Comput. Lang. Netw")


def test_year_after_a_final_title_is_the_year() -> None:
    parsed = parse_author_year(
        "Jacob Devlin, Ming-Wei Chang, Kenton Lee, and Kristina Toutanova. BERT: Pre-training of deep "
        "bidirectional transformers for language understanding, 2018."
    )
    fields = {f.name: f.value for f in parsed.fields}
    assert fields["title"] == (
        "BERT: Pre-training of deep bidirectional transformers for language understanding"
    )
    assert fields["year"] == "2018"
    assert parsed.uncertainty.reasons == ()
