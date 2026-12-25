"""Registry of uncertainty reason codes (``Uncertainty.reasons``). Codes are stable wire strings.

Every extractor, grammar, normalizer and aligner may only emit codes listed here; the
registry tests in ``tests/unit/registries`` scan ``src/`` for reason literals and fail on
unregistered ones. Codes are snake_case (``[a-z][a-z0-9]*(_[a-z0-9]+)*``). The table is
append-only since the first release: a code is never renamed, removed or re-purposed.

The same codes appear in ``OutboundQuery.title_reasons`` and
``PrivacyPolicy.blocked_title_reasons`` (ARCHITECTURE.md section 14) and in
``EntryFacts.extraction_reasons`` (RULE_SPECIFICATION.md, rule CP-EXT-001).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

__all__ = [
    "DOI_ONLY_REASON",
    "DOI_ONLY_STYLES",
    "IDENTITY_UNRELIABLE_REASONS",
    "READING_ENTRY_REASONS",
    "READING_FIELD_REASONS",
    "READING_NEUTRAL_REASONS",
    "READING_UNRELIABLE_REASONS",
    "REASONS",
    "checked_reasons",
]

REASONS: Final[dict[str, str]] = {
    # -- glyphs and characters (extract.pdf.chars) -------------------------------------------
    "cid_glyph_unmapped": "a glyph had no Unicode mapping ((cid:N))",
    "ligature_unmapped": "a ligature glyph could not be decomposed",
    "math_symbol_glyph": "a letter was read from a math symbol font, whose Unicode mapping is unreliable",
    "outside_page_box": "text lies outside the visible page box (negative/out-of-range coordinates)",
    "outside_clip_path": "a glyph lies outside the clipping region in force, so it is not visible",
    # -- layout and reading order (extract.pdf.layout, lines, sections) -------------------------
    "column_order_uncertain": "reading order between columns/bands could not be decided",
    "math_font_line_skipped": "a line set in a math font was skipped inside the reference section",
    "section_end_uncertain": "the end of the reference section was found by fallback heuristics only",
    "reference_heading_missing": "the reference list has no printed heading; it was found by its markers",
    # -- entry splitting and joining (extract.pdf.splitter, joiner) -----------------------------
    "backref_stripped": "a trailing back-reference page list was removed from the entry",
    "dehyphenation_ambiguous": "a line-end hyphen may or may not belong to the word",
    "entry_split_by_indent": "entry boundaries were inferred from hanging indents only",
    "entry_too_long": "the entry is unusually long and may contain body text",
    "numbering_gap": "the printed reference numbers are not the continuous sequence 1..N",
    "split_by_hyperref_anchor": "entry boundaries were taken from hyperref cite destinations",
    "entry_split_by_spacing": "entry boundaries were inferred from vertical spacing only",
    "orphan_lines": "lines before the first detected entry start were kept as an entry of their own",
    # -- field grammars (core.refparse) -------------------------------------------------------
    "author_grammar_ambiguous": "more than one author-list grammar fits the entry",
    "author_list_truncated": "the printed author list ends in 'et al.' or 'and others'",
    "locator_role_uncertain": "this number may be the first page or an article number",
    "container_role_uncertain": "a name after the title without locators: journal, publisher or school",
    "competing_parse": "two field assignments scored within the ambiguity margin (see alternatives)",
    "doi_reading_alternatives": "the DOI has more than one plausible reading (e.g. across a line break)",
    "field_boundary_ambiguous": "the split between two fields is not unique",
    "field_from_fallback_rule": "a field was assigned by the fallback 'rest of the string' rule",
    "missing_expected_delimiter": "a delimiter the detected style requires was not found",
    "style_undetected": "the reference style could not be detected; a generic grammar was used",
    "title_boundary_guessed": "the start or end of the title was not marked by a delimiter",
    "year_ambiguous": "the entry contains more than one plausible publication year",
    # -- decoding (formats.bbl, core.normalize.latex) -------------------------------------------
    "unknown_macro_dropped": "an unknown LaTeX macro was dropped while decoding the text",
    # -- normalized views (core.normalize; BibRecord.view_uncertainty) ----------------------------
    "date_unparseable": "the date fields could not be parsed into a year, month and day",
    "identifier_unparseable": "an identifier field could not be parsed into a valid identifier",
    "name_unparseable": "a name list could not be split into persons unambiguously",
    "pages_unparseable": "the pages field could not be parsed into a range or article number",
    "undefined_macro_in_value": "the field value refers to an undefined @string macro",
    # -- identifiers and dates (VERIFICATION_PROTOCOL.md sections 8.4 and 8.6) --------------------
    "line_break_in_identifier": "an identifier was broken across lines; its internal whitespace was removed",
    "year_not_numeric": "the year field holds no numeric year (in press, forthcoming, n.d.)",
    "year_suffix_letter": "a trailing disambiguation letter was dropped from the year (2019a)",
    # -- citations and pages (extract.pdf.citations, report suggestions) ----------------------------
    "author_year_citation_ambiguous": "an author-year citation matches more than one reference",
    "citation_target_unresolved": "a cited item matches no entry of the reference list",
    "numeric_citation_ambiguous": "a bracketed number pair may be an interval or data rather than a citation",
    "numeric_parenthesis_citation": "a parenthesised number group was read as a numeric citation",
    "page_label_unavailable": "the printed page label is unknown (no /PageLabels entry)",
    "superscript_citation_gated": "a superscript number was accepted as a citation by gating rules",
    "superscript_footnote_ambiguous": "a superscript number may be a citation or a footnote mark",
    # -- identity and alignment (core.consistency.alignment) -------------------------------------
    "label_only_identity": "the record's identity rests on its printed label (title unknown)",
    "link_by_label_only": "the cross-artifact link rests on the printed label only",
    "link_by_order_only": "the cross-artifact link rests on list order only",
    "link_metadata_near_threshold": "the metadata link score lies close to the decision threshold",
    # -- plain-text reference lists: splitting (formats.reflist.split) ---------------------------
    "entry_split_by_number": "entry boundaries were taken from the printed reference numbers",
    "entry_split_by_paragraph": "entry boundaries were taken from the document's paragraphs",
    "entry_split_by_blank_line": "entry boundaries were taken from blank lines between references",
    "entry_split_by_line": "every line of the list was read as one reference",
    "entry_split_by_opening": "entry boundaries were inferred from how references open (wrapped text)",
    "entry_boundary_uncertain": "the start or end of this reference in the list is not certain",
    "segmentation_failed": "the list could not be split into references reliably",
    "entry_merged_suspected": "the text looks like two or more references run together",
    "entry_too_short": "the text is too short to be a reference",
    "no_year_no_identifier": "the text holds neither a publication year nor an identifier",
    "line_break_inside_word": (
        "a line of the reference ends inside a word, number or link, so the text may be broken"
    ),
    "identifier_cut_short": (
        "the identifier that ends the reference is too short to be complete; the text may be cut off"
    ),
    # -- plain-text reference lists: reading (formats.reflist.gate, caps) ------------------------
    "unparseable": "the reference grammars could not read the authors, title and year",
    "parse_unstable": "reading the reference in the second-best style gives other identity fields",
    "title_tail_ambiguous": "the end of the title is not marked clearly (a short part or repository follows)",
    "title_contains_venue": "the title appears to run on into the venue",
    "title_internal_abbreviation": "an abbreviation inside the title may have ended it early",
    "title_starts_with_name": "the title starts like a personal name, so the author list may have run on",
    "author_list_shape_irregular": "the author list has an unusual shape (initials, hyphens, capitals)",
    "corporate_author_suspected": "the author may be an organisation rather than a person",
    "numbers_inside_title": "numbers inside the title may have been read as volume, issue or pages",
    "nested_quotes": "the quoted title contains another quotation",
    "style_detection_weak": "the reference style of this entry was not detected reliably",
    "glued_label": "the reference number is joined to the text without a space",
    "title_overlaps_emphasis": "the title runs into text the document sets in italics",
    "quoted_name_in_authors": (
        "a quoted word among the author names (a nickname) may have been read as the title"
    ),
    "running_header_suspected": (
        "a line inside the reference looks like a page header or footer, whose words may have "
        "been read as part of the title"
    ),
    "name_form_differs": (
        "most references of the list open with a name such as 'Family AB', and this one does not "
        "or was read with another first name: its authors and title may be cut in the wrong place"
    ),
    # -- plain-text reference lists: text not read (formats.reflist.normalize, docx) -------------
    "reference_heading_stripped": "a heading such as 'References' was removed before reading",
    "leading_text_dropped": "text before the reference list was not read as references",
    "web_link_label_removed": "web page link labels such as '[Google Scholar]' were removed",
    "docx_field_code_dropped": "a field code instruction of the document was not read",
    "docx_deleted_text_dropped": "text marked as deleted in the document was not read",
    "invisible_control_characters": (
        "control or text-direction characters were removed; the text may display differently from "
        "what was read"
    ),
    "text_encoding_damaged": "the text holds characters that could not be decoded (U+FFFD)",
    "identifier_glued_to_text": "the identifier runs into the text after it; where it ends is not certain",
    "identifier_annotated": (
        "the identifier follows a note (a dataset, a reprint, an erratum, a comment): it may name "
        "another work than the reference"
    ),
    "style_checked_by_doi_only": (
        "lists in this reference style are checked by their DOIs only: the style did not meet the "
        "reading targets of the held-out benchmark"
    ),
}


#: Reasons that make the identity fields (title, first author, year) of a reference read from
#: plain text unreliable even at HIGH confidence: such a reference is never accused
#: (VERIFICATION_PROTOCOL.md section 7.3, ``identity_fields_high``).
IDENTITY_UNRELIABLE_REASONS: Final[frozenset[str]] = frozenset(
    {
        "author_grammar_ambiguous",
        "author_list_shape_irregular",
        "competing_parse",
        "corporate_author_suspected",
        "entry_boundary_uncertain",
        "entry_merged_suspected",
        "field_boundary_ambiguous",
        "field_from_fallback_rule",
        "identifier_cut_short",
        "identifier_annotated",
        "identifier_glued_to_text",
        "invisible_control_characters",
        "line_break_inside_word",
        "missing_expected_delimiter",
        "name_form_differs",
        "nested_quotes",
        "parse_unstable",
        "quoted_name_in_authors",
        "running_header_suspected",
        "segmentation_failed",
        "style_checked_by_doi_only",
        "style_detection_weak",
        "style_undetected",
        "text_encoding_damaged",
        "title_boundary_guessed",
        "title_contains_venue",
        "title_internal_abbreviation",
        "title_overlaps_emphasis",
        "title_starts_with_name",
        "title_tail_ambiguous",
        "unparseable",
        "year_ambiguous",
    }
)


#: Reason codes that put one field of a reference in doubt and are carried by that field: the
#: volume, issue and pages of a title with numbers in it, a DOI with several readings or broken
#: across lines, a word joined across a line-end hyphen, a name or venue whose role is not
#: certain, a value that could not be parsed.
READING_FIELD_REASONS: Final[frozenset[str]] = frozenset(
    {
        "container_role_uncertain",
        "date_unparseable",
        "locator_role_uncertain",
        "dehyphenation_ambiguous",
        "doi_reading_alternatives",
        "identifier_unparseable",
        "line_break_in_identifier",
        "name_unparseable",
        "numbers_inside_title",
        "pages_unparseable",
    }
)

#: The registered reason codes that do NOT put a reading of plain text in doubt: how a list was
#: split into references, text that was dropped before reading (a heading, deleted text, link
#: labels), notes on a value that was read (a year suffix letter, a truncated author list), and
#: the codes of other inputs (PDF glyphs and layout, citations in a text, cross-artifact links,
#: BibTeX macros). Every other code of :data:`REASONS` means "not read reliably": a new code is
#: therefore counted as unreliable until it is listed here, so a reader flag can never be
#: forgotten by the verdict and the corrected list (tests/unit/registries).
READING_NEUTRAL_REASONS: Final[frozenset[str]] = frozenset(
    {
        "author_list_truncated",
        "author_year_citation_ambiguous",
        "backref_stripped",
        "cid_glyph_unmapped",
        "citation_target_unresolved",
        "column_order_uncertain",
        "docx_deleted_text_dropped",
        "docx_field_code_dropped",
        "entry_split_by_blank_line",
        "entry_split_by_indent",
        "entry_split_by_line",
        "entry_split_by_number",
        "entry_split_by_opening",
        "entry_split_by_paragraph",
        "entry_split_by_spacing",
        "label_only_identity",
        "leading_text_dropped",
        "ligature_unmapped",
        "link_by_label_only",
        "link_by_order_only",
        "link_metadata_near_threshold",
        "math_font_line_skipped",
        "math_symbol_glyph",
        "numbering_gap",
        "numeric_citation_ambiguous",
        "numeric_parenthesis_citation",
        "orphan_lines",
        "outside_clip_path",
        "outside_page_box",
        "page_label_unavailable",
        "reference_heading_missing",
        "reference_heading_stripped",
        "section_end_uncertain",
        "split_by_hyperref_anchor",
        "superscript_citation_gated",
        "superscript_footnote_ambiguous",
        "undefined_macro_in_value",
        "unknown_macro_dropped",
        "web_link_label_removed",
        "year_not_numeric",
        "year_suffix_letter",
    }
)

#: Every reason code that means "this field, or this reference, was not read reliably": every
#: registered code that is not :data:`READING_NEUTRAL_REASONS` (the identity reasons above, the
#: field reasons and the reasons about the reference as a whole: a damaged, glued, too short or
#: too long reference, and any code added later). A reference read from plain text receives an
#: accusing verdict or ``METADATA_MISMATCH`` only when no reason of :data:`READING_ENTRY_REASONS`
#: is on the reference and none of these is on a field the verdict could rest on (title, authors,
#: year, DOI, venue, volume, issue, pages); a detail of it is written into the corrected list only
#: under the same test for that detail and for the fields the match rests on
#: (VERIFICATION_PROTOCOL.md section 7.3, ``verdict.text_basis@1``; ``report.reflist_exports``).
READING_UNRELIABLE_REASONS: Final[frozenset[str]] = frozenset(REASONS) - READING_NEUTRAL_REASONS

#: The reasons of :data:`READING_UNRELIABLE_REASONS` that make a whole reference unreliable when
#: they are on the reference itself. A field reason on the reference (where the reader also
#: lists it) is judged on the field that carries it.
READING_ENTRY_REASONS: Final[frozenset[str]] = READING_UNRELIABLE_REASONS - READING_FIELD_REASONS


#: Reason code of a reference of a list whose style is checked by DOI only
#: (:func:`citeproof.formats.reflist.gate.doi_only`). Defined here, with the style list below, so
#: that the report and the command line can name it without importing the reader.
DOI_ONLY_REASON: Final = "style_checked_by_doi_only"

#: Reference grammar styles (detected or chosen with ``read as``) whose lists are checked by
#: DOI only: every reference that would be read ``readable`` is capped to ``identifier_only``
#: (or ``unreadable`` without a clean DOI) by :func:`citeproof.formats.reflist.gate.doi_only`.
#:
#: The cap is the per-style release switch of EVALUATION.md section 2.17: a style is listed here,
#: by its grammar id, when the lists it reads failed the held-out scoring (corpus-v4 for 0.2.2,
#: section 13.32, rule written before the score). The website's accuracy page and the report then
#: say so for that style.
#:
#: Capped in CiteProof 0.2.2 (corpus-v4): every grammar except ``chicago`` (Chicago author-date),
#: ``harvard`` (Harvard) and ``mla`` (MLA 9 and Chicago notes-bibliography), the grammars of the
#: only benchmark styles that passed every hard gate and the target for readable references read
#: wrong. ``apa`` is capped because most Springer lists are read with it. Lists read with
#: ``chicago``, ``harvard`` or ``mla`` are checked in full.
DOI_ONLY_STYLES: Final[frozenset[str]] = frozenset(
    {
        "acl",
        "acm",
        "alpha",
        "apa",
        "biblatex-numeric",
        "elsevier-harv",
        "elsevier-num",
        "generic-author-year",
        "generic-numeric",
        "ieee",
        "lncs",
        "natbib",
        "plain",
        "siam",
        "vancouver",
    }
)


def checked_reasons(codes: Iterable[str]) -> tuple[str, ...]:
    """Sorted, de-duplicated ``codes`` after checking each is registered (``KeyError`` otherwise)."""
    out = sorted(set(codes))
    unknown = [c for c in out if c not in REASONS]
    if unknown:
        raise KeyError(f"unregistered uncertainty reason code(s): {', '.join(unknown)}")
    return tuple(out)
