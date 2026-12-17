# ruff: noqa: RUF001
"""Line joining and de-hyphenation (``extract.pdf.joiner``)."""

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.extract.pdf.joiner import (
    COMPOUND_PREFIXES,
    JoinedText,
    WordList,
    join_lines,
    strip_superscripts,
)
from tests.unit.pdf_refs.oracle import wordlist

WORDS = WordList.from_words(
    [
        "image",
        "residual",
        "attention",
        "based",
        "operation",
        "cooperation",
        "computer",
        "tree",
        "bank",
        "training",
    ]
)


def _join(*lines: str, words: WordList = WORDS) -> JoinedText:
    return join_lines(list(lines), words)


def test_plain_lines_are_joined_with_one_space() -> None:
    j = _join("Deep residual learning for", "  image recognition.  ")
    assert j.text == "Deep residual learning for image recognition."
    assert j.decisions == ()


def test_known_joined_word_drops_the_hyphen() -> None:
    j = _join("Deep resid-", "ual learning")
    assert j.text == "Deep residual learning"
    (d,) = j.decisions
    assert (d.kind, d.left, d.right, d.result, d.ambiguous) == (
        "dictionary_joined",
        "resid",
        "ual",
        "residual",
        False,
    )
    assert d.rule_id == "pdf.joiner.dictionary_joined@1"
    assert d.line == 1 and j.text[d.offset :].startswith("ual")


def test_capitalised_left_part_is_looked_up_case_insensitively() -> None:
    assert _join("In Com-", "puter Vision").text == "In Computer Vision"


def test_compound_prefix_keeps_the_hyphen() -> None:
    j = _join("BERT: Pre-", "training of deep")
    assert j.text == "BERT: Pre-training of deep"
    (d,) = j.decisions
    # "Pre-training" and "Pretraining" are both written; the line end does not say which
    assert d.kind == "compound_prefix" and d.ambiguous and d.alternative == "Pretraining"


def test_prefix_with_two_word_readings_is_ambiguous() -> None:
    j = _join("a co-", "operation of")
    assert j.text == "a cooperation of"
    (d,) = j.decisions
    assert d.kind == "dictionary_joined" and d.ambiguous and d.alternative == "co-operation"


def test_two_words_whose_join_is_unknown_keep_the_hyphen_ambiguously() -> None:
    j = _join("an attention-", "based model")
    assert j.text == "an attention-based model"
    (d,) = j.decisions
    assert d.kind == "compound_words" and d.ambiguous and d.alternative == "attentionbased"


def test_unknown_parts_fall_back_to_joining_ambiguously() -> None:
    j = _join("prediction with Al-", "phaFold. Nature")
    assert j.text == "prediction with AlphaFold. Nature"
    (d,) = j.decisions
    assert d.kind == "fallback_joined" and d.ambiguous and d.alternative == "Al-phaFold"


def test_hyphen_before_upper_case_or_digit_is_kept_without_space() -> None:
    assert _join("Ming-", "Wei Chang").text == "Ming-Wei Chang"
    j = _join("pages 101–", "119, 2020")
    assert j.text == "pages 101–119, 2020"
    assert j.decisions[0].kind == "dash_kept"
    assert _join("ISBN 0-201-", "52983-1.").text == "ISBN 0-201-52983-1."


def test_free_standing_dash_is_followed_by_a_space() -> None:
    assert _join("Title –", "a subtitle").text == "Title – a subtitle"


def test_soft_hyphen_is_dropped() -> None:
    j = _join("trans­", "lation")
    assert j.text == "translation"
    assert j.decisions[0].kind == "soft_hyphen"


def test_url_after_slash_continues_without_space() -> None:
    j = _join("2019. https://", "doi.org/10.18653/v1/N19-1423.")
    assert j.text == "2019. https://doi.org/10.18653/v1/N19-1423."
    (d,) = j.decisions
    assert d.kind == "url_continued" and not d.ambiguous


def test_doi_broken_after_a_dot_has_an_alternative_reading() -> None:
    j = _join("pp. 1735–1780. doi: 10.1162/neco.", "1997.9.8.1735.")
    assert j.text.endswith("doi: 10.1162/neco.1997.9.8.1735.")
    (d,) = j.decisions
    assert d.kind == "url_continued" and d.ambiguous
    assert d.result == "10.1162/neco.1997.9.8.1735." and d.alternative == "10.1162/neco"


def test_doi_broken_after_a_hyphen_keeps_it_with_an_alternative() -> None:
    j = _join("https://doi.org/10.1002/j.1538-", "7305.1948.tb01338.x.")
    assert j.text == "https://doi.org/10.1002/j.1538-7305.1948.tb01338.x."
    (d,) = j.decisions
    assert d.ambiguous and d.alternative == "https://doi.org/10.1002/j.15387305.1948.tb01338.x."


def test_doi_followed_by_a_new_sentence_is_not_glued() -> None:
    assert _join("doi:10.1000/xyz.", "Accessed 2020.").text == "doi:10.1000/xyz. Accessed 2020."


@pytest.mark.parametrize(
    ("left", "right", "joined", "alternative"),
    [
        # a DOI suffix continued after a dot on an upper-case word with a digit
        (
            "2020, doi:10.4230/LIPIcs.",
            "ESA.2020.27.",
            "2020, doi:10.4230/LIPIcs.ESA.2020.27.",
            "doi:10.4230/LIPIcs",
        ),
        (
            "DOI: https://doi.org/10.1074/jbc.",
            "M607145200, PMID: 17158880",
            "DOI: https://doi.org/10.1074/jbc.M607145200, PMID: 17158880",
            "https://doi.org/10.1074/jbc",
        ),
        # a DOI suffix continued after a closing bracket on a digit
        (
            "DOI: https://doi.org/10.1016/0092-8674(87)",
            "90576-9, PMID: 3319189",
            "DOI: https://doi.org/10.1016/0092-8674(87)90576-9, PMID: 3319189",
            "https://doi.org/10.1016/0092-8674(87)",
        ),
        ("doi: 10.1007/jhep06(2012)", "041.", "doi: 10.1007/jhep06(2012)041.", "10.1007/jhep06(2012)"),
        ("doi:10.4230/LIPIcs.", "SoCG.2021.43.", "doi:10.4230/LIPIcs.SoCG.2021.43.", "doi:10.4230/LIPIcs"),
    ],
)
def test_doi_continued_after_a_dot_or_bracket_is_ambiguous(
    left: str, right: str, joined: str, alternative: str
) -> None:
    j = _join(left, right)
    assert j.text == joined
    (d,) = j.decisions
    assert d.kind == "url_continued" and d.ambiguous and d.alternative == alternative


def test_a_bare_volume_number_is_not_taken_for_a_doi() -> None:
    assert _join("vol. 10.", "pp. 1–9").text == "vol. 10. pp. 1–9"


def test_segments_map_back_to_the_source_lines() -> None:
    lines = ["  [1] A. Author. Deep resid-", "ual learning. In", "Proc. CVPR, 2016."]
    j = join_lines(lines, WORDS)
    assert j.text == "[1] A. Author. Deep residual learning. In Proc. CVPR, 2016."
    for seg in j.segments:
        assert (
            j.text[seg.start : seg.end]
            == lines[seg.source][seg.src_start : seg.src_start + seg.end - seg.start]
        )
    start = j.text.index("residual")
    pieces = j.source_spans(start, start + len("residual"))
    assert [(p[0], lines[p[0]][p[1] : p[2]]) for p in pieces] == [(0, "resid"), (1, "ual")]
    assert j.source_at(j.text.index("Proc.")) == 2


def test_empty_lines_contribute_nothing() -> None:
    j = _join("", "  ", "Title.", "")
    assert j.text == "Title."
    assert _join().text == ""


def test_strip_superscripts_keeps_content_and_offsets() -> None:
    text, idx = strip_superscripts("The L^{A}TEX Companion^{1}.")
    assert text == "The LATEX Companion1."
    assert len(idx) == len(text)
    original = "The L^{A}TEX Companion^{1}."
    assert all(original[i] == c for i, c in zip(idx, text, strict=True))


def test_wordlist_hash_and_lookup() -> None:
    data = b"Image\nresidual\ndog's\n\n"
    wl = WordList.from_bytes(data, "test.txt")
    assert wl.sha256 == hashlib.sha256(data).hexdigest()
    assert "image" in wl and "IMAGE" in wl and "dog's" not in wl and 5 not in wl
    assert wl.ref.words == 2 and wl.ref.name == "test.txt"
    assert WordList.from_words(["b", "a"]).sha256 == WordList.from_words(["a", "b", "a"]).sha256


def test_packaged_wordlist_drives_real_decisions() -> None:
    wl = wordlist()
    assert len(wl.words) > 70_000
    assert join_lines(["Deep resid-", "ual"], wl).text == "Deep residual"
    assert join_lines(["self-", "attention"], wl).text == "self-attention"
    assert "self" in COMPOUND_PREFIXES


@given(st.lists(st.text(alphabet="abcXYZ -–/.­19", max_size=12), max_size=6))
def test_join_never_raises_and_segments_are_consistent(lines: list[str]) -> None:
    j = join_lines(lines, WORDS)
    assert j == join_lines(lines, WORDS)
    for seg in j.segments:
        assert (
            j.text[seg.start : seg.end]
            == lines[seg.source][seg.src_start : seg.src_start + seg.end - seg.start]
        )
    for d in j.decisions:
        assert 0 <= d.offset <= len(j.text)


@pytest.mark.parametrize(("left", "right"), [("tree-", "bank"), ("multi-", "granularity")])
def test_known_hard_cases_are_flagged_or_kept(left: str, right: str) -> None:
    j = _join(f"a {left}", f"{right} model")
    (d,) = j.decisions
    assert d.ambiguous or d.kind == "compound_prefix"


@pytest.mark.parametrize(
    ("left", "right", "joined", "kind", "alternative"),
    [
        # all-capital parts: a word known joined, two known words, or an acronym pair
        ("UNI-", "VERSE", "UNIVERSE", "dictionary_joined", None),
        ("IEEE-", "CS Press", "IEEE-CS Press", "compound_words", "IEEECS"),
        # a word with lower-case letters, then a capitalised word: the hyphen is kept, but the
        # line end does not say whether it belongs to the word
        ("Relation-", "Adapter: Learning", "Relation-Adapter: Learning", "dash_kept", "RelationAdapter:"),
        ("RN-", "NPool: Efficient", "RN-NPool: Efficient", "dash_kept", "RNNPool:"),
    ],
)
def test_hyphen_before_a_capital_letter(
    left: str, right: str, joined: str, kind: str, alternative: str | None
) -> None:
    j = join_lines([left, right], wordlist())
    assert j.text == joined
    (d,) = j.decisions
    assert d.kind == kind
    if alternative is not None:
        assert d.ambiguous and d.alternative == alternative


def test_a_hyphen_after_a_single_letter_is_kept() -> None:
    # gen-K-validation-017 #10: "spam e-" / "mails": hyphenation never breaks after one letter
    words = WordList.from_words(["emails", "mails", "ray", "xray"])
    j = _join("filter spam e-", "mails for iPhone", words=words)
    assert j.text == "filter spam e-mails for iPhone"
    (d,) = j.decisions
    assert (d.kind, d.result, d.alternative, d.ambiguous) == ("dash_kept", "e-mails", "emails", False)
    assert _join("an X-", "ray image", words=words).text == "an X-ray image"


def test_two_long_words_at_a_line_end_hyphen_are_ambiguous() -> None:
    # gen-R-dev-012.ieeetran #22: "waste-" / "water" printed for "waste-water"
    words = WordList.from_words(["waste", "water", "wastewater", "net", "work", "network"])
    j = _join("from waste-", "water treatment", words=words)
    assert j.text == "from wastewater treatment"
    (d,) = j.decisions
    assert (d.kind, d.alternative, d.ambiguous) == ("dictionary_joined", "waste-water", True)
    # a three-letter part is a hyphenation break, not a compound: "net-" / "work"
    (d,) = _join("neural net-", "work design", words=words).decisions
    assert (d.kind, d.result, d.ambiguous) == ("dictionary_joined", "network", False)
    # a word ending is not the second word of a compound: R-dev-003.ieeetran [30] "genera-" /
    # "tors" (BSRNG title) and vancouver "steward-" / "ship" are plain hyphenation breaks
    words = WordList.from_words(["genera", "tors", "generators", "steward", "ship", "stewardship"])
    (d,) = _join("random number genera-", "tors", words=words).decisions
    assert (d.kind, d.result, d.ambiguous) == ("dictionary_joined", "generators", False)
    (d,) = _join("data steward-", "ship", words=words).decisions
    assert (d.result, d.ambiguous) == ("stewardship", False)
