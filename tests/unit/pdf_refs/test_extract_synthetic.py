# ruff: noqa: RUF001
"""End-to-end extraction on small synthetic documents with exactly known content."""

from __future__ import annotations

from citeproof.extract.pdf.raw import (
    LinkKind,
    PdfStatus,
    RawLinkAnnotation,
    RawNamedDestination,
    RawPdf,
)
from citeproof.extract.pdf.selfcheck import PdfExtraction, extract_pdf
from citeproof.model.enums import CitationVia, Confidence
from tests.unit.pdf_layout.helpers import ENGINES
from tests.unit.pdf_refs.oracle import wordlist
from tests.unit.pdf_refs.synth import INDENT, LEFT, SMALL, L, baseline_of, bbox, document, heading


def _extract(raw: RawPdf) -> PdfExtraction:
    return extract_pdf(raw, wordlist())


def _codes(x: PdfExtraction) -> list[str]:
    return [d.code for d in x.diagnostics]


NUMERIC_REFS = [
    L("[1] Alice Smith and Bob Jones. A study of reference extraction. Journal of Tests,"),
    L("12(3):45–67, 2019.", x0=LEFT + INDENT),
    L("[2] Carol White. Deep learning for parsing. In Proceedings of the Workshop on"),
    L("Parsing, pages 1–9, 2020.", x0=LEFT + INDENT),
    L("[3] Dan Brown, Eve Black, and Frank Green. Robust layout analysis. Pattern Letters,"),
    L("5:10–20, 2018.", x0=LEFT + INDENT),
]


def _numeric_doc(body: list[L], refs: list[L] | None = None) -> RawPdf:
    return document([[*body, heading(), *(refs or NUMERIC_REFS)]])


def test_numeric_citations_ranges_and_entries() -> None:
    raw = _numeric_doc(
        [
            L("Parsing has been studied before [1, 2] and again [1–3]. A closed interval"),
            L("[0, 1] is not a citation, and neither is [2019]. See also [3]."),
        ]
    )
    x = _extract(raw)
    assert x.status == "ok" and x.split_mode == "numbered_bracket"
    assert [e.label for e in x.entries] == ["1", "2", "3"]
    assert x.entries[0].value("title") == "A study of reference extraction"
    assert x.entries[0].value("year") == "2019"
    assert [(c.text, c.entries) for c in x.citations] == [
        ("[1, 2]", (1, 2)),
        ("[1–3]", (1, 2, 3)),
        ("[3]", (3,)),
    ]
    c = x.citations[0]
    assert c.via is CitationVia.PDF_TEXT and c.kind == "numeric" and c.page == 1
    assert c.regions and c.regions[0].page == 1
    assert "page_label_unavailable" in c.uncertainty.reasons
    assert [c.ordinal for c in x.citations] == [1, 2, 3]
    assert "pdf.selfcheck.uncited_reference" not in _codes(x)


def test_citation_above_n_is_reported_not_kept() -> None:
    x = _extract(_numeric_doc([L("A result [1], a typo [5] and [2], [3] again.")]))
    assert [c.entries for c in x.citations] == [(1,), (2,), (3,)]
    (d,) = [d for d in x.diagnostics if d.code == "pdf.selfcheck.citation_out_of_range"]
    assert d.args == {"number": "5", "page": "1", "count": "3"}


def test_bracket_list_with_repeated_numbers_is_not_a_citation() -> None:
    # table data such as a stride list "[1,1,2,2]" is not a citation group
    x = _extract(_numeric_doc([L("Strides [1,1,2,2] and [1, 2, 2] are used; see [1, 2] and [3].")]))
    assert [(c.text, c.entries) for c in x.citations] == [("[1, 2]", (1, 2)), ("[3]", (3,))]


def test_uncited_reference_is_reported() -> None:
    x = _extract(_numeric_doc([L("Only [1] and [2] are cited here, twice: [1].")]))
    (d,) = [d for d in x.diagnostics if d.code == "pdf.selfcheck.uncited_reference"]
    assert d.args == {"label": "3"}


def test_numbering_gap_is_split_and_reported() -> None:
    refs = [
        L("[1] Alice Smith. First paper title here. Journal A, 2019."),
        L("[2] Bob Jones. Second paper title here. Journal B, 2020."),
        L("[4] Carol White. Fourth paper title here. Journal C, 2021."),
        L("continued text of the fourth entry, pages 1–9.", x0=LEFT + INDENT),
    ]
    x = _extract(_numeric_doc([L("See [1], [2] and [3].")], refs))
    assert [e.number for e in x.entries] == [1, 2, 4]
    assert "numbering_gap" in x.entries[2].uncertainty.reasons
    assert "numbering_gap" not in x.entries[0].uncertainty.reasons
    (d,) = [d for d in x.diagnostics if d.code == "pdf.numbering_gap"]
    assert d.args == {"count": "3", "expected": "3", "found": "4"}


def test_overlong_entry_and_backref_are_flagged() -> None:
    long_tail = [L("more words of an overlong entry that runs on and on " * 1, x0=LEFT + INDENT)] * 9
    refs = [
        L("[1] Alice Smith. A paper with a back-reference list. Journal A, 2019. Cited on"),
        L("pages 1 and 2.", x0=LEFT + INDENT),
        L("[2] Bob Jones. A paper whose entry swallowed body text. Journal B, 2020."),
        *long_tail,
    ]
    x = _extract(_numeric_doc([L("See [1] and [2].")], refs))
    first, second = x.entries
    assert first.raw_text.endswith("Journal A, 2019.")
    assert "backref_stripped" in first.uncertainty.reasons
    assert "entry_too_long" in second.uncertainty.reasons
    assert "pdf.selfcheck.entry_too_long" in _codes(x)


def test_superscript_citations_are_gated() -> None:
    body = [
        L("Earlier work^{1,2} has been extended. A claim.^{3} The value x^{2} is"),
        L("small, 10^{3} is large, and a note here^{1} follows."),
    ]
    foot = L("^{1}This footnote is not a citation.", size=800, font=SMALL, baseline=70000)
    raw = document([[*body, heading(), *NUMERIC_REFS, foot]])
    x = _extract(raw)
    assert [(c.kind, c.entries) for c in x.citations] == [("superscript", (1, 2)), ("superscript", (3,))]
    for c in x.citations:
        assert "superscript_citation_gated" in c.uncertainty.reasons
        assert c.uncertainty.confidence is Confidence.MEDIUM
    (d,) = [d for d in x.diagnostics if d.code == "pdf.selfcheck.superscript_ambiguous"]
    assert d.args == {"number": "1", "page": "1"}


def test_superscripts_are_ignored_when_brackets_are_used() -> None:
    body = [L("Bracketed [1], [2] and [3]. A stray mark^{2} is not read.")]
    x = _extract(_numeric_doc(body))
    assert [c.kind for c in x.citations] == ["numeric"] * 3


AUTHOR_YEAR_REFS = [
    L("Brown, D., Black, E., and Green, F. (2018a). Robust layout analysis. Pattern"),
    L("Letters, 5:10–20.", x0=LEFT + INDENT),
    L("Brown, D., Black, E., and Green, F. (2018b). Reading order in documents."),
    L("Pattern Letters, 6:1–9.", x0=LEFT + INDENT),
    L("Smith, A. and Jones, B. (2019). A study of reference extraction. Journal of"),
    L("Tests, 12(3):45–67.", x0=LEFT + INDENT),
    L("White, C. (2020). Deep learning for parsing. Journal of Tests, 13:1–9.", x0=LEFT),
]


def test_author_year_citations_follow_the_parsed_list() -> None:
    body = [
        L("As Smith and Jones (2019) show, parsing works (White, 2020; Brown et al.,"),
        L("2018a). Later work (Brown et al., 2018b) and White (2020) agree, but Smith"),
        L("(2019) alone is not a reference here."),
    ]
    x = _extract(document([[*body, heading(), *AUTHOR_YEAR_REFS]]))
    assert x.split_mode == "hanging_indent"
    assert len(x.entries) == 4
    assert all("entry_split_by_indent" in e.uncertainty.reasons for e in x.entries)
    got = [(c.text, c.entries) for c in x.citations]
    assert got == [
        ("Smith and Jones (2019)", (3,)),
        ("(White, 2020; Brown et al., 2018a)", (4, 1)),
        ("(Brown et al., 2018b)", (2,)),
        ("White (2020)", (4,)),
    ]
    assert x.citations[1].targets[0].label == "White, 2020"


def test_same_authors_with_several_years_cite_every_year() -> None:
    refs = [
        L("Chen, X., Hu, Y., and Zhang, J. (2025). Streamlining redundant layers. Journal of"),
        L("Tests, 12(3):45–67.", x0=LEFT + INDENT),
        L("Chen, X., Bai, H., and Yuan, T. (2026). A simple linear patch. Pattern Letters,"),
        L("6:1–9.", x0=LEFT + INDENT),
        L("White, C. (2020). Deep learning for parsing. Journal of Tests, 13:1–9.", x0=LEFT),
    ]
    body = [L("Cosine similarity (Chen et al., 2025, 2026) and (Chen et al., 2026, 2025; White, 2020).")]
    x = _extract(document([[*body, heading(), *refs]]))
    got = [(c.text, c.entries) for c in x.citations]
    assert got == [
        ("(Chen et al., 2025, 2026)", (1, 2)),
        ("(Chen et al., 2026, 2025; White, 2020)", (2, 1, 3)),
    ]
    assert all(c.uncertainty.confidence is Confidence.HIGH for c in x.citations)


def test_same_author_and_year_without_suffix_is_ambiguous() -> None:
    refs = [
        L("Brown, D. (2018). Robust layout analysis. Pattern Letters, 5:10–20."),
        L("Brown, D. (2018). Reading order in documents. Pattern Letters, 6:1–9."),
        L("White, C. (2020). Deep learning for parsing. Journal of Tests, 13:1–9."),
        L("continued text of an entry that wraps onto a second line.", x0=LEFT + INDENT),
    ]
    x = _extract(document([[L("Layout matters (Brown, 2018) and (White, 2020)."), heading(), *refs]]))
    first = x.citations[0]
    assert first.targets[0].entries == (1, 2)
    assert "author_year_citation_ambiguous" in first.uncertainty.reasons
    assert first.uncertainty.confidence is Confidence.LOW


def test_alphabetic_labels_are_cited_by_label() -> None:
    refs = [
        L("[Smi19] Alice Smith. A study of reference extraction. Journal of Tests, 2019."),
        L("[Whi20] Carol White. Deep learning for parsing. In Proceedings of the Work-"),
        L("shop on Parsing, pages 1–9, 2020.", x0=LEFT + INDENT),
    ]
    x = _extract(document([[L("Two works [Smi19, Whi20] and [Whi20] again."), heading(), *refs]]))
    assert [e.label for e in x.entries] == ["Smi19", "Whi20"]
    assert x.entries[1].raw_text.endswith("Workshop on Parsing, pages 1–9, 2020.")
    assert [(c.kind, c.entries) for c in x.citations] == [("label", (1, 2)), ("label", (2,))]


def test_flush_left_list_is_split_by_spacing() -> None:
    refs = [
        L("Smith, A. (2019). A study of reference extraction. Journal of Tests,", baseline=baseline_of(3)),
        L("12(3):45–67.", baseline=baseline_of(4)),
        L("White, C. (2020). Deep learning for parsing. Journal of Tests, 13:1–9.", baseline=baseline_of(6)),
        L("Zhang, Q. (2021). Layout. Pattern Letters, 7:1–3.", baseline=baseline_of(8)),
    ]
    head = L("References", size=1440, font="ABCDEF+SFBX1440", baseline=baseline_of(2))
    x = _extract(
        document(
            [[L("See Smith (2019), White (2020) and Zhang (2021).", baseline=baseline_of(0)), head, *refs]]
        )
    )
    assert x.split_mode == "spacing"
    assert [e.value("year") for e in x.entries] == ["2019", "2020", "2021"]
    assert all("entry_split_by_spacing" in e.uncertainty.reasons for e in x.entries)


def _hyperref_doc(*, wrong_link: bool = False) -> RawPdf:
    body = [L("Cited first [1] and then [2]. Unreadable link here.")]
    refs = [
        L("[1] Alice Smith. A study of reference extraction. Journal of Tests, 2019."),
        L("[2] Bob Jones. Second paper title here. Journal B, 2020."),
    ]
    lines = [*body, heading(), *refs]
    # line 0 is the body line, line 1 the heading, lines 2 and 3 the entries
    dests = [
        RawNamedDestination(name="cite.smith2019", page=1, view="XYZ", x=LEFT, top=baseline_of(2) - 1400),
        RawNamedDestination(name="cite.jones2020", page=1, view="XYZ", x=LEFT, top=baseline_of(3) - 1400),
    ]
    b0 = baseline_of(0)
    # "[1]" starts after "Cited first " (12 glyph slots, 2 spaces): x = LEFT + 10*500 + 2*300
    x1 = LEFT + 10 * 500 + 2 * 300
    links = [
        RawLinkAnnotation(
            page=1,
            index=0,
            bbox=bbox(x1, b0 - 1100, x1 + 1500, b0 + 200),
            kind=LinkKind.NAMED,
            dest_name="cite.jones2020" if wrong_link else "cite.smith2019",
        ),
        RawLinkAnnotation(
            page=1,
            index=1,
            bbox=bbox(LEFT + 20000, b0 - 1100, LEFT + 22000, b0 + 200),
            kind=LinkKind.NAMED,
            dest_name="cite.jones2020",
        ),
    ]
    return document([lines], links=links, destinations=dests)


def test_hyperref_anchors_give_keys_and_links_corroborate() -> None:
    x = _extract(_hyperref_doc())
    assert [e.key for e in x.entries] == ["smith2019", "jones2020"]
    assert x.anchors == 2 and x.anchors_agree is True
    first = x.citations[0]
    assert first.corroborated and first.targets[0].key == "smith2019"
    link_only = [c for c in x.citations if c.kind == "link"]
    assert len(link_only) == 1
    assert link_only[0].via is CitationVia.HYPERREF_LINK and link_only[0].entries == (2,)
    assert link_only[0].text  # the words under the link
    occ = first.to_occurrence("a" * 64, {1: "rec1", 2: "rec2"})
    assert occ.occurrence_id == "aaaaaaaaaaaaaaaa:c1"
    assert occ.keys == ("smith2019",) and occ.labels == ("1",) and occ.resolved_record_ids == ("rec1",)
    assert occ.location.pdf_page == 1


def test_link_to_another_reference_is_reported() -> None:
    x = _extract(_hyperref_doc(wrong_link=True))
    assert "pdf.anchor_mismatch" in _codes(x)
    assert not x.citations[0].corroborated


def test_page_labels_are_carried() -> None:
    raw = document([[L("See [1], [2] and [3]."), heading(), *NUMERIC_REFS]], labels=["iv"])
    x = _extract(raw)
    assert x.entries[0].page_label == "iv"
    assert all(
        c.page_label == "iv" and "page_label_unavailable" not in c.uncertainty.reasons for c in x.citations
    )


def test_documents_without_references_or_text() -> None:
    x = _extract(document([[L("Just some text without any list.")]]))
    assert x.status == "no_reference_section" and "pdf.no_reference_section" in _codes(x)
    empty = document([[]])
    x = _extract(empty)
    assert x.status == "no_text_layer" and "pdf.no_text_layer" in _codes(x)
    unread = RawPdf(sha256="1" * 64, size_bytes=3, status=PdfStatus.UNREADABLE, engines=ENGINES)
    x = _extract(unread)
    assert x.status == "unread" and x.entries == () and x.wordlist.sha256 == wordlist().sha256


def test_extraction_is_deterministic() -> None:
    raw = _hyperref_doc()
    assert _extract(raw).canonical_json() == _extract(raw).canonical_json()
