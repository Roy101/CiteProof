"""``thebibliography`` ``.bbl`` files: splitting, decoding to Unicode, labels and records."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.core.normalize.records import normalize_records
from citeproof.formats.bbl.macros import CONDITIONAL_EXPAND
from citeproof.formats.bbl.thebibliography import (
    BIBINFO_RULE,
    parse_bibitem_label,
    parse_thebibliography,
    read_bbl,
    read_thebibliography_bbl,
    strip_tex_comments,
)
from citeproof.formats.latex.auxfile import read_aux
from citeproof.model.base import sha256_hex
from citeproof.model.enums import Confidence, ProvenanceKind, RecordSourceFormat
from tests.unit.formats_bbl.fixtures import (
    ALL_STYLES,
    CITED,
    HANDWRITTEN,
    NOTE09_STYLES,
    PDF_CORPUS,
    note09_expected,
    style_bbl,
)

# apacite's \APACaddressPublisher{address}{publisher} prints "address: publisher"
# (apacite.sty, \DeclareRobustCommand{\APACaddressPublisher}). The prototype in docs/research/09
# dropped the colon and listed that as a known defect ("loses the colon"); the decoder
# implements the macro's definition, so this one reference text differs from the note.
APACITE_CORRECTION = {
    ("apacite", "knuth1984"): "Knuth, D. E. (1984). The TeXbook. Reading, MA: Addison-Wesley.",
}


def _note09_cases() -> list[tuple[str, str, str | None, str]]:
    cases = []
    for style, items in sorted(note09_expected().items()):
        for item in items:
            cases.append((style, item["key"], item["label"], item["text"]))
    return cases


# -- acceptance: decoded text equals the reference outputs of docs/research/09 section 4.4 ------------------


def test_note09_covers_at_least_eight_styles() -> None:
    expected = note09_expected()
    assert set(expected) == set(NOTE09_STYLES)
    assert len(expected) >= 8
    assert all(len(items) == 3 for items in expected.values())


@pytest.mark.parametrize(("style", "key", "label", "text"), _note09_cases())
def test_decoded_text_equals_note09_reference(style: str, key: str, label: str | None, text: str) -> None:
    result = read_bbl(style_bbl(style), path=f"{style}.bbl")
    items = {item.key: item for item in result.items}
    item = items[key]
    assert item.text == APACITE_CORRECTION.get((style, key), text)
    assert item.label_raw == label
    assert item.unknown_macros == ()


@pytest.mark.parametrize("style", NOTE09_STYLES)
def test_item_order_matches_note09(style: str) -> None:
    result = read_bbl(style_bbl(style))
    assert [i.key for i in result.items] == [i["key"] for i in note09_expected()[style]]


@pytest.mark.parametrize("style", ALL_STYLES)
def test_every_style_decodes_cleanly(style: str) -> None:
    result = read_bbl(style_bbl(style), path=f"{style}.bbl")
    assert result.backend == "bibtex"
    assert result.diagnostics == ()
    assert sorted(i.key for i in result.items) == sorted(CITED)
    for item, record in zip(result.items, result.records, strict=True):
        assert item.unknown_macros == ()
        assert item.balanced
        assert record.key == item.key
        assert record.diagnostics == ()
        assert "\\" not in item.text and "{" not in item.text
        assert record.source_format is RecordSourceFormat.BBL_BIBITEM


def test_elsarticle_num_names_and_unsrt_match_their_siblings() -> None:
    # elsarticle-num-names differs from elsarticle-num only in its natbib labels;
    # plain and unsrt differ only in sorting (plain sorts by author, unsrt keeps citation order).
    names = {i.key: i.text for i in read_bbl(style_bbl("elsarticle-num-names")).items}
    num = {i.key: i.text for i in read_bbl(style_bbl("elsarticle-num")).items}
    assert names == num
    unsrt = read_bbl(style_bbl("unsrt")).items
    plain = read_bbl(style_bbl("plain")).items
    assert {i.key: i.text for i in unsrt} == {i.key: i.text for i in plain}
    assert [i.key for i in unsrt] == list(CITED)
    assert [i.key for i in plain] == ["goedel2020", "knuth1984", "vaswani2017"]


# -- labels ---------------------------------------------------------------------------------------


def test_natbib_label() -> None:
    label = parse_bibitem_label('G{\\"o}del et~al.(2020)G{\\"o}del, M{\\"u}ller, and O\'Brien')
    assert (label.kind, label.short, label.year, label.long) == (
        "natbib",
        "G\u00f6del et al.",
        "2020",
        "G\u00f6del, M\u00fcller, and O'Brien",
    )
    assert label.printed == "G\u00f6del et al. (2020)"


def test_elsarticle_braced_label() -> None:
    label = parse_bibitem_label("{Knuth(1984)}")
    assert (label.kind, label.short, label.year, label.long) == ("natbib", "Knuth", "1984", "")


def test_natexlab_year_suffix_in_label() -> None:
    label = parse_bibitem_label("Smith(2020{\\natexlab{a}})")
    assert label.year == "2020a"


def test_apacite_label() -> None:
    raw = (
        '\\protect \\citeauthoryear {G{\\"o}del, M{\\"u}ller\\BCBL {}\\ \\BBA {} O\'Brien}'
        '{G{\\"o}del\\ \\protect \\BOthers {.}}{{\\protect \\APACyear {2020}}}'
    )
    label = parse_bibitem_label(raw)
    assert label.kind == "apacite"
    assert label.short == "G\u00f6del et al."
    assert label.year == "2020"
    assert label.long == "G\u00f6del, M\u00fcller, & O'Brien"
    assert label.printed == "G\u00f6del et al. (2020)"


def test_plain_label_is_printed_in_brackets() -> None:
    label = parse_bibitem_label("Knu84")
    assert label.kind == "plain"
    assert label.printed == "[Knu84]"


def test_unlabelled_items_are_numbered_like_latex() -> None:
    text = (
        "\\begin{thebibliography}{9}\n\\bibitem{a} A.\n\\bibitem[X]{b} B.\n\\bibitem{c} C.\n"
        "\\end{thebibliography}\n"
    )
    items = parse_thebibliography(text).items
    assert [i.printed_label for i in items] == ["[1]", "[X]", "[2]"]


def test_harvard_items() -> None:
    result = read_bbl((PDF_CORPUS / "harvard_agsm.bbl").read_bytes())
    first = result.items[0]
    assert first.key == "fellegi1969theory"
    assert first.label is not None and first.label.kind == "harvard"
    assert first.printed_label == "Fellegi & Sunter (1969)"
    # single TeX quotes are kept as typed (` and '); comparisons fold quote characters
    assert first.text.startswith("Fellegi, I. P. & Sunter, A. B. (1969), `A theory for record linkage'")
    he = result.items[1]
    assert he.label is not None and (he.label.short, he.label.long) == ("He et al.", "He, Zhang, Ren & Sun")


# -- structure: comments, blocks, bibinfo, types ---------------------------------------------------


def test_comment_semantics() -> None:
    assert strip_tex_comments("a%comment\n   b") == "ab"
    assert strip_tex_comments("50\\% off") == "50\\% off"
    assert strip_tex_comments("line\\\\%comment\nnext") == "line\\\\next"
    assert strip_tex_comments("\\url{https://x.org/a%20b} % gone\n x") == "\\url{https://x.org/a%20b} x"
    assert strip_tex_comments("\\href{https://x.org/%7Eme}{me}%\n.") == "\\href{https://x.org/%7Eme}{me}."
    assert strip_tex_comments("tail % no newline") == "tail "


def test_acm_label_split_by_comment_and_newline() -> None:
    items = read_bbl(style_bbl("ACM-Reference-Format")).items
    assert items[0].key == "goedel2020"
    assert items[0].label_raw == 'G{\\"o}del et~al\\mbox{.}(2020)'


def test_newblock_segments() -> None:
    item = next(i for i in read_bbl(style_bbl("plainnat")).items if i.key == "goedel2020")
    assert item.blocks == (
        "Kurt G\u00f6del, Jos\u00e9 M\u00fcller, and Se\u00e1n O'Brien.",
        "On Bayesian inference for \U0001d4aa(n log n) sorting & search.",
        "In Proceedings of the 12th International Conference on Learning Representations (ICLR), "
        "pages 101\u2013115. Springer, 2020.",
        "doi:10.1007/978-3-030-00000-0_7.",
    )
    assert "\\newblock" in item.latex


def test_bibinfo_tags_and_type_comment() -> None:
    result = read_bbl(style_bbl("elsarticle-harv"))
    item = next(i for i in result.items if i.key == "goedel2020")
    assert item.entry_type == "inproceedings"
    tags = [(name, value) for name, _, value in item.bibinfo]
    assert tags[:4] == [
        ("author", "G\u00f6del, K."),
        ("author", "M\u00fcller, J."),
        ("author", "O'Brien, S."),
        ("year", "2020"),
    ]
    record = next(r for r in result.records if r.key == "goedel2020")
    assert record.entry_type == "inproceedings"
    assert record.fields["author"].value == "G\u00f6del, K. and M\u00fcller, J. and O'Brien, S."
    assert record.fields["publisher"].value == "Springer"
    # \bibinfo values are decoded like .bib values (math kept verbatim)
    assert (
        record.fields["title"].value == "On Bayesian inference for $\\mathcal{O}(n \\log n)$ sorting & search"
    )
    assert record.fields["title"].provenance.rule_ids == (BIBINFO_RULE,)
    assert record.fields["title"].uncertainty.confidence is Confidence.HIGH


def test_acm_person_tags_become_an_author_list() -> None:
    record = next(r for r in read_bbl(style_bbl("ACM-Reference-Format")).records if r.key == "vaswani2017")
    assert record.fields["author"].value.split(" and ")[6] == "\u0141ukasz Kaiser"
    assert record.fields["journal"].value == "Advances in Neural Information Processing Systems"
    normalized = normalize_records([record])[0]
    assert [p.family for p in normalized.authors][:2] == ["Vaswani", "Shazeer"]
    assert normalized.issued is not None and normalized.issued.year == 2017


def test_preamble_and_generator() -> None:
    parsed = parse_thebibliography(style_bbl("IEEEtran").decode())
    assert parsed.found and parsed.machine_generated
    assert parsed.generator == "IEEEtran.bst"
    assert parsed.widest_label == "1"
    assert (
        parse_thebibliography(style_bbl("ACM-Reference-Format").decode()).generator
        == "ACM-Reference-Format-Journals"
    )


def test_apacite_conditional_macros_recorded_as_transform() -> None:
    item = next(i for i in read_bbl(style_bbl("apacite")).items if i.key == "knuth1984")
    assert item.transforms[0] == CONDITIONAL_EXPAND


# -- records ----------------------------------------------------------------------------------------


def test_records_from_generated_bbl() -> None:
    data = style_bbl("IEEEtran")
    result = read_thebibliography_bbl(data, path="paper.bbl")
    aid = sha256_hex(data)
    assert [r.record_id for r in result.records] == [f"{aid[:16]}:{n}" for n in range(3)]
    vaswani = result.records[0]
    assert vaswani.key == "vaswani2017"
    assert vaswani.label == "[1]"
    assert vaswani.entry_type == "article"
    assert vaswani.fields["title"].value == "Attention is all you need"
    assert vaswani.fields["journal"].value == "Advances in Neural Information Processing Systems"
    assert vaswani.fields["pages"].value == "5998\u20136008"
    assert vaswani.fields["title"].provenance.kind is ProvenanceKind.EXTRACTED
    assert vaswani.fields["title"].text_span is None
    assert vaswani.raw_text.startswith("\\bibitem{vaswani2017}\nA.~Vaswani")
    loc = vaswani.location
    assert loc.path == "paper.bbl" and loc.logical == "vaswani2017"
    assert loc.line == 23 and loc.column == 1
    assert loc.byte_start is not None and loc.byte_end is not None
    assert data[loc.byte_start : loc.byte_end].decode() == vaswani.raw_text
    normalized = normalize_records(result.records)
    assert [r.logical_key for r in normalized] == ["key:vaswani2017", "key:goedel2020", "key:knuth1984"]
    assert normalized[1].issued is not None and normalized[1].issued.year == 2020


def test_byte_offsets_with_multibyte_text() -> None:
    data = "\\begin{thebibliography}{1}\n\\bibitem{a} J. M\u00fcller, \u201cTitle,\u201d 2020.\n\\bibitem{b} X.\n\\end{thebibliography}\n".encode()
    result = read_bbl(data)
    second = result.records[1]
    assert second.location.byte_start is not None and second.location.byte_end is not None
    assert data[second.location.byte_start : second.location.byte_end] == b"\\bibitem{b} X."


def test_handwritten_list() -> None:
    data = (HANDWRITTEN / "manual.bbl").read_bytes()
    result = read_bbl(data, path="manual.bbl")
    parsed = parse_thebibliography(data.decode())
    assert not parsed.machine_generated
    assert [i.key for i in result.items] == ["lamport1994", "knuth1997", "smith2020", "doe2019"]
    smith = result.items[2]
    assert smith.text == (
        "J. Smith and M. M\u00fcller, \u201cA study of percent signs,\u201d Journal of Examples, vol. 12, no. 3, "
        "pp. 45\u201367, 2020. Available: https://example.org/a%20b_c"
    )
    record = result.records[2]
    assert record.fields["author"].value == "Smith, J. and M\u00fcller, M."
    assert record.fields["title"].value == "A study of percent signs"
    assert record.fields["journal"].value == "Journal of Examples"
    assert record.fields["volume"].value == "12"
    assert record.fields["url"].value == "https://example.org/a%20b_c"
    assert record.fields["year"].value == "2020"
    assert result.records[3].label == "Doe (2019)"
    assert result.records[3].fields["booktitle"].value == "Proc. of the Workshop on Things"
    # the suppression directive targets the item that follows it
    (directive,) = result.directives
    assert directive.rule_ids == ("CP-MET-001",)
    assert directive.justification == "the publisher's own record is wrong"
    assert directive.target_record_id == result.records[1].record_id
    assert directive.location.line == 8


def test_latex_thebibliography_source_format() -> None:
    from citeproof.formats.bbl.thebibliography import bibitem_records

    text = "\\begin{thebibliography}{1}\n\\bibitem{x} A. Author, ``Title,'' \\emph{J. Ex.}, 2001.\n\\end{thebibliography}"
    items = parse_thebibliography(text).items
    records = bibitem_records(
        items,
        artifact_id="ab" * 32,
        path="main.tex",
        source_format=RecordSourceFormat.LATEX_THEBIBLIOGRAPHY,
        first_ordinal=5,
    )
    assert records[0].record_id == f"{'ab' * 8}:5"
    assert records[0].source_format is RecordSourceFormat.LATEX_THEBIBLIOGRAPHY
    assert records[0].location.path == "main.tex"
    assert bibitem_records((), artifact_id="ab" * 32) == ()


# -- the PDF corpus .bbl files: keys and labels agree with the compiled .aux ----------------------

_CORPUS = sorted(p.stem for p in PDF_CORPUS.glob("*.bbl") if p.stem != "biblatex_authoryear")


@pytest.mark.parametrize("name", _CORPUS)
def test_corpus_keys_match_aux(name: str) -> None:
    result = read_bbl((PDF_CORPUS / f"{name}.bbl").read_bytes(), path=f"{name}.bbl")
    aux = read_aux((PDF_CORPUS / f"{name}.aux").read_bytes())
    assert result.backend == "bibtex"
    assert result.diagnostics == ()
    if aux.bibcites:
        assert [r.key for r in result.records] == [b.key for b in aux.bibcites]
    else:  # the harvard package writes \harvardcite instead of \bibcite
        assert sorted(r.key for r in result.records) == sorted(set(aux.cited_keys()))
    for item, record in zip(result.items, result.records, strict=True):
        assert item.unknown_macros == (), (name, item.key)
        assert record.diagnostics == ()
        assert item.text
    labels = aux.labels()
    for item in result.items:
        if item.label is None:
            assert item.printed_label == f"[{labels[item.key]}]"
        elif item.label.year is not None and aux.bibcites:
            assert item.label.year in "".join(b.fields[1] for b in aux.bibcites if b.key == item.key)


# -- malformed input: diagnostics, never exceptions -----------------------------------------------


def test_unclosed_key_is_an_unparsed_item() -> None:
    text = b"\\begin{thebibliography}{1}\n\\bibitem{ok} Fine.\n\\bibitem{broken Never closed.\n\\end{thebibliography}\n"
    result = read_bbl(text)
    assert [r.key for r in result.records] == ["ok"]
    (diag,) = result.diagnostics
    assert diag.code == "bbl.unparsed_item"
    assert diag.args == {"index": "2", "reason": "missing or unclosed citation key"}
    assert diag.location is not None and diag.location.line == 3


def test_unclosed_label_and_empty_key() -> None:
    text = b"\\begin{thebibliography}{1}\n\\bibitem[Oops{x} A.\n\\bibitem{} B.\n\\bibitem{c} C.\n\\end{thebibliography}"
    result = read_bbl(text)
    assert [r.key for r in result.records] == ["c"]
    assert [d.args["reason"] for d in result.diagnostics] == ["unclosed label", "empty citation key"]


def test_unbalanced_body_gives_diagnostic_on_record() -> None:
    text = b"\\begin{thebibliography}{1}\n\\bibitem{a} A. Author, \\emph{Title.\n\\bibitem{b} B.\n\\end{thebibliography}"
    result = read_bbl(text)
    assert [r.key for r in result.records] == ["a", "b"]
    assert [d.code for d in result.records[0].diagnostics] == ["bbl.unbalanced_braces"]
    assert result.records[0].diagnostics[0].args == {"line": "2"}
    assert not result.items[0].balanced


def test_unknown_macro_reported_not_guessed() -> None:
    text = b"\\begin{thebibliography}{1}\n\\bibitem{a} A. Author, \\fancymacro{Title}, 2020.\n\\end{thebibliography}"
    result = read_bbl(text)
    record = result.records[0]
    assert result.items[0].unknown_macros == ("fancymacro",)
    assert [(d.code, d.args) for d in record.diagnostics] == [
        ("bbl.unknown_macro", {"macro": "\\fancymacro", "key": "a"})
    ]
    assert "unknown_macro_dropped" in record.uncertainty.reasons
    assert record.uncertainty.confidence.rank <= Confidence.MEDIUM.rank


def test_not_a_bibliography() -> None:
    result = read_bbl(b"Hello world, no bibliography here.\n")
    assert result.records == ()
    assert result.backend is None
    assert [d.code for d in result.diagnostics] == ["bbl.backend_unknown"]


def test_fragment_without_environment_is_read() -> None:
    result = read_bbl(b"\\bibitem{a} A. Author. Title. 2020.\n")
    assert result.backend is None
    assert [r.key for r in result.records] == ["a"]
    assert result.diagnostics == ()


def test_empty_environment() -> None:
    result = read_bbl(b"\\begin{thebibliography}{}\n\\end{thebibliography}\n")
    assert result.records == () and result.diagnostics == () and result.backend == "bibtex"


def test_latin1_fallback() -> None:
    data = "\\begin{thebibliography}{1}\n\\bibitem{a} J. M\u00fcller. Title. 2020.\n\\end{thebibliography}\n".encode(
        "latin-1"
    )
    result = read_bbl(data)
    assert result.encoding == "latin-1"
    assert [(d.code, d.args) for d in result.diagnostics] == [
        ("bbl.encoding_fallback", {"encoding": "latin-1"})
    ]
    assert "M\u00fcller" in result.items[0].text
    loc = result.records[0].location
    assert loc.byte_start is not None and loc.byte_end is not None
    assert data[loc.byte_start : loc.byte_end].decode("latin-1") == result.records[0].raw_text


def test_multiple_environments() -> None:
    text = (
        b"\\begin{thebibliography}{1}\n\\bibitem{a} A.\n\\end{thebibliography}\n"
        b"\\begin{thebibliography}{1}\n\\bibitem{b} B.\n\\end{thebibliography}\n"
    )
    result = read_bbl(text)
    assert [r.key for r in result.records] == ["a", "b"]
    assert [r.ordinal for r in result.records] == [0, 1]


def test_reading_is_deterministic() -> None:
    for style in ALL_STYLES:
        a = read_bbl(style_bbl(style))
        b = read_bbl(style_bbl(style))
        assert [r.model_dump() for r in a.records] == [r.model_dump() for r in b.records]


def test_fixture_paths_exist() -> None:
    assert Path(HANDWRITTEN / "manual.bbl").is_file()


# -- the natbib label constrains the free-text parse ----------------------------------------------

_LABELLED = r"""\begin{thebibliography}{4}
\bibitem[Gulshan et~al.(2016)Gulshan, Peng, Coram, and Webster]{g}
Gulshan, V., Peng, L., Coram, M., Webster, D. R., Dec. 2016. Development and validation of a
deep learning algorithm. JAMA 316 (22), 2402--2410.
\bibitem[Brown et~al.(1992)Brown, Desouza, Mercer, Pietra, and Lai]{b}
Peter~F Brown, Peter~V Desouza, Robert~L Mercer, Vincent~J Della~Pietra, and Jenifer~C Lai. 1992.
\newblock Class-based n-gram models of natural language.
\newblock \emph{Computational linguistics}, 18(4):467--479.
\bibitem[Smith(2010)]{s}
Jones, A., 2011. Something else. J 1, 2.
\bibitem[Nolan(2005)]{n}
Nolan, A. Title without a year. J 1, 2.
\end{thebibliography}"""


def test_natbib_label_constrains_the_text_parse() -> None:
    from citeproof.formats.bbl.thebibliography import LABEL_YEAR_RULE, bibitem_records, label_surnames

    items = parse_thebibliography(_LABELLED).items
    assert label_surnames(items[1].label) == ("Brown", "Desouza", "Mercer", "Pietra", "Lai")
    assert label_surnames(items[2].label) is None or label_surnames(items[2].label) == ("Smith",)
    g, b, s, n = bibitem_records(items, artifact_id="ab" * 32)
    assert g.fields["year"].value == "2016"
    assert g.fields["title"].value == "Development and validation of a deep learning algorithm"
    assert g.uncertainty.confidence is Confidence.HIGH
    assert b.fields["author"].value.count(" and ") == 4
    assert b.fields["title"].value == "Class-based n-gram models of natural language"
    # the label says Smith (2010); the text says Jones, 2011
    assert s.uncertainty.confidence is Confidence.LOW
    assert s.fields["year"].uncertainty.confidence is Confidence.LOW
    assert s.fields["author"].uncertainty.confidence is Confidence.LOW
    # no year in the text: taken from the label
    assert n.fields["year"].value == "2005"
    assert n.fields["year"].provenance.rule_ids == (LABEL_YEAR_RULE,)
