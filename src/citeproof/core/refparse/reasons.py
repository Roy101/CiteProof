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

__all__ = ["REASONS", "checked_reasons"]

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
}


def checked_reasons(codes: Iterable[str]) -> tuple[str, ...]:
    """Sorted, de-duplicated ``codes`` after checking each is registered (``KeyError`` otherwise)."""
    out = sorted(set(codes))
    unknown = [c for c in out if c not in REASONS]
    if unknown:
        raise KeyError(f"unregistered uncertainty reason code(s): {', '.join(unknown)}")
    return tuple(out)
