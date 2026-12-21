"""Fixed message templates for :class:`~citeproof.model.fields.Diagnostic` codes.

Parsers and extractors never store exception text (it can contain object addresses or
temp paths and would break the result hash). They emit a code plus structured args; the
report layer renders the message from this table. Unknown codes are a programming error.

Registry rules:

* Codes are lower-case and dotted: ``<family>.<name>`` (optionally more dotted segments),
  each segment ``[a-z][a-z0-9_]*``. Families follow the producing area: ``bib``, ``tex``,
  ``aux``, ``bcf``, ``bbl``, ``pdf``, ``engine``, ``snapshot``, ``approval``,
  ``suppression``, ``config``, ``duplicates``, ``stats`` and ``reflist`` (plain-text
  reference lists).
* A template's documented arguments are exactly its ``${name}`` placeholders
  (:func:`template_args`). Bare ``$name`` placeholders are not used.
* The table is append-only since the first release: a code is never renamed, removed or re-purposed.
  ``tests/unit/registries`` scans ``src/`` for ``Diagnostic(code=...)`` literals and fails on
  codes missing here.

Diagnostic codes are distinct from the stage-finding codes of RULE_SPECIFICATION.md
section 4.1 (``DocumentFacts.stage_findings``), which feed rules rather than messages.
"""

from __future__ import annotations

from collections.abc import Mapping
from string import Template
from typing import Final

from citeproof.model.fields import Diagnostic
from citeproof.model.location import SourceLocation

__all__ = ["TEMPLATES", "UNREADABLE_CODES", "diagnostic", "render", "template_args"]

TEMPLATES: Final[dict[str, str]] = {
    # -- approvals (ARCHITECTURE.md sections 5.1 and 21) ------------------------------------
    "approval.orphaned": "Approval '${correction_id}' matches no current correction.",
    # -- .aux files (formats.latex.auxfile) ---------------------------------------------------------
    "aux.malformed_command": "Malformed ${command} command in the .aux file near line ${line}.",
    "aux.multiple_bibstyle": "The .aux file declares more than one bibliography style; '${style}' was used.",
    "aux.no_bibdata": "The .aux file has no \\bibdata command; no bibliography database is named.",
    "aux.unreadable_include": "Included .aux file '${path}' could not be read.",
    # -- .bbl files (formats.bbl; docs/research/09) -----------------------------------------------
    "bbl.backend_unknown": "The .bbl file could not be attributed to bibtex or biber.",
    "bbl.biblatex_version_unsupported": (
        "biblatex .bbl format version ${version} is not supported (supported: ${supported})."
    ),
    "bbl.encoding_fallback": "The file is not valid UTF-8; it was decoded as ${encoding}.",
    "bbl.unbalanced_braces": "Unbalanced braces in the .bbl file near line ${line}.",
    "bbl.unknown_macro": "Unknown macro ${macro} in item '${key}'; the decoded text is approximate.",
    "bbl.unparsed_item": "Bibliography item ${index} could not be parsed: ${reason}.",
    # -- .bcf files (formats.latex.bcf) -------------------------------------------------------
    "bcf.forbidden_construct": (
        "The .bcf file contains a forbidden XML construct (${construct}); it was not read."
    ),
    "bcf.malformed_xml": "The .bcf file is not well-formed XML near line ${line}.",
    "bcf.unsupported_version": "The .bcf format version ${version} is not supported.",
    # -- .bib files (formats.bibtex, core.normalize) ------------------------------------------------
    "bib.block_failed": "Block could not be parsed as an entry: ${reason}.",
    "bib.crossref_cycle": "Cross-references of '${key}' form a cycle: ${cycle}.",
    "bib.crossref_missing": "Cross-reference '${parent}' of '${key}' does not exist.",
    "bib.duplicate_field": "Field '${field}' occurs more than once in '${key}'.",
    "bib.duplicate_key": "Key '${key}' is defined ${count} times.",
    "bib.encoding_fallback": "The file is not valid UTF-8; it was decoded as ${encoding}.",
    "bib.entry_limit": "The file has more than ${limit} entries; entries after the limit were not read.",
    "bib.size_limit": "The file is ${size} bytes, above the limit of ${limit} bytes; it was not read.",
    "bib.unbalanced_braces": "Unbalanced braces in the entry starting near line ${line}.",
    "bib.undefined_macro": "Macro '${macro}' is not defined.",
    "bib.xdata_missing": "XDATA reference '${parent}' of '${key}' does not exist.",
    # -- configuration (config.loader; ARCHITECTURE.md sections 14 and 15) ---------------------------
    "config.deprecated_rule": "The configuration refers to deprecated rule ${rule}.",
    "config.sandbox_unisolated": (
        "sandbox.allow_unsandboxed_styles is true: user-supplied .bst styles and the citeproc-py "
        "fallback also run where no OS sandbox is available, with resource limits only."
    ),
    "config.secret_in_project_file": (
        "The project file '${file}' contains the secret '${key}'; "
        "keep secrets in the user config or environment."
    ),
    "config.unknown_rule_id": "Configuration key '${key}' refers to unknown rule id ${rule}.",
    # -- duplicates (core.duplicates; docs/research/11) -------------------------------------------
    "duplicates.identifier_conflict": (
        "'${key_a}' and '${key_b}' match on metadata (score ${score}) but their ${kind} identifiers "
        "differ (${value_a} vs ${value_b}); verify which one identifies this work."
    ),
    # -- rendering engines (render.*, adapters.sandbox; ARCHITECTURE.md section 12) ------------------
    "engine.error": "${engine} exited with status ${status}.",
    "engine.isolation_reduced": "${engine} ran without an OS sandbox (sandbox level ${level}).",
    "engine.message": "${engine}: ${text}",
    "engine.missing_entry": "${engine} found no database entry for '${key}'.",
    "engine.replay_differs": (
        "The recorded ${engine} (${recorded}) differs from the local one (${local}); "
        "the recorded output was used."
    ),
    "engine.resource_limit": "${engine} hit the ${limit} resource limit; its output was discarded.",
    "engine.timeout": "${engine} exceeded the wall timeout of ${seconds} s; its output was discarded.",
    "engine.unavailable": "${engine} is unavailable: ${reason}.",
    # -- PDF extraction (adapters.pdf, extract.pdf; docs/research/08) ------------------------------
    "pdf.anchor_mismatch": "hyperref anchors disagree with the extracted reference list: ${detail}.",
    "pdf.cid_glyph_unmapped": "${count} glyphs on page ${page} have no Unicode mapping.",
    "pdf.encrypted": "The PDF is encrypted and could not be read.",
    "pdf.no_reference_entries": (
        "The reference section starting on page ${page} holds no entries that could be split."
    ),
    "pdf.no_reference_section": "No reference section was found.",
    "pdf.no_text_layer": "The PDF has no text layer on ${pages} pages; it may be a scan.",
    "pdf.numbering_gap": "Reference numbers are not 1..${count}: expected ${expected}, found ${found}.",
    "pdf.outside_page_box": "Text on page ${page} lies outside the visible page box.",
    "pdf.page_limit": "The PDF has ${pages} pages; only the first ${limit} were read.",
    "pdf.page_time_budget": "Page ${page} exceeded the extraction time budget.",
    "pdf.reference_heading_rejected": (
        "The heading-like line '${text}' on page ${page} was not taken as the reference heading "
        "(a figure label, or no reference-like lines follow it)."
    ),
    "pdf.selfcheck.anchor_count": (
        "The reference list has ${count} entries but the PDF has ${anchors} hyperref cite destinations."
    ),
    "pdf.selfcheck.citation_out_of_range": (
        "Citation number ${number} on page ${page} is outside the ${count} references."
    ),
    "pdf.selfcheck.dehyphenation_ambiguous": (
        "${count} line-end hyphenations in the reference section are ambiguous."
    ),
    "pdf.selfcheck.entry_too_long": (
        "Reference ${label} has ${length} characters (limit ${limit}); it may contain body text."
    ),
    "pdf.selfcheck.excluded_lines": "${count} lines inside the reference section were excluded.",
    "pdf.selfcheck.superscript_ambiguous": (
        "Superscript ${number} on page ${page} may be a citation or a footnote mark."
    ),
    "pdf.selfcheck.uncited_not_checkable": (
        "${count} references (${labels}) could not be checked for in-text citations: no first author "
        "or year was read from them."
    ),
    "pdf.selfcheck.uncited_reference": "Reference ${label} is never cited in the text.",
    "pdf.size_limit": "The PDF is ${size} bytes, above the limit of ${limit} bytes; it was not read.",
    "pdf.unreadable": "The PDF could not be read: ${reason}.",
    # -- plain-text reference lists (formats.reflist) -----------------------------------------------
    "reflist.content_ignored": "Text that was not read as references: ${detail}.",
    "reflist.document_unreadable": "The document could not be read: ${reason}.",
    "reflist.no_references": "No references were found in the list.",
    "reflist.segmentation_uncertain": "The references of the list could not all be told apart: ${detail}.",
    "reflist.style": "The list was read in the ${style} style (${source}, confidence ${confidence}).",
    # -- snapshots and replay (snapshot.*; ARCHITECTURE.md section 10) ------------------------------
    "snapshot.dataset_version_differs": (
        "Dataset ${dataset} version ${local} differs from the recorded version ${recorded}; "
        "the recorded lookups were used."
    ),
    "snapshot.miss": (
        "The snapshot has no recorded ${kind} entry for ${subject}; it is reported as unavailable."
    ),
    "snapshot.style_differs": (
        "The local style ${style} (sha256 ${local}) differs from the recorded one (${recorded}); "
        "the recorded output was used."
    ),
    # -- statistics (core.stats; docs/STATISTICS.md) ----------------------------------------------
    "stats.citation_source": "Citation metrics count the occurrences found by ${via}.",
    "stats.duplicates_not_run": (
        "Duplicate detection did not run; unique publications equal the original entries."
    ),
    "stats.manuscript_authors_unknown": (
        "Metric ${metric} is not applicable: the manuscript authors are unknown."
    ),
    "stats.no_citation_data": "Metric ${metric} is omitted: the inputs contain no citation data.",
    "stats.style_not_evaluated": ("Metric ${metric} is omitted: no citation style rendering was evaluated."),
    # -- suppressions (core.rules.suppressions; ARCHITECTURE.md section 22) -------------------------
    "suppression.expired": "Suppression of ${rules} expired on ${expires}.",
    "suppression.malformed_directive": "Malformed suppression directive: ${reason}.",
    "suppression.missing_justification": "Suppression of ${rules} has no justification.",
    "suppression.unknown_rule": "Suppression refers to unknown rule id ${rule}.",
    "suppression.unused": "Suppression of ${rules} matched no finding.",
    # -- LaTeX sources (formats.latex.scanner; docs/research/05 and 11) --------------------------
    "tex.encoding_fallback": "The file is not valid UTF-8; it was decoded as ${encoding}.",
    "tex.include_cycle": "Include cycle through '${path}'; the file was read once.",
    "tex.include_limit": (
        "The project expands to more than ${value} ${limit}; reading stopped there and later "
        "citations were not collected."
    ),
    "tex.macro_cite_command": (
        "${command} is defined as a wrapper of ${target} near line ${line}; it is read as a citation command."
    ),
    "tex.malformed_cite_command": (
        "Malformed ${command} command near line ${line} (${reason}); no keys were read from it."
    ),
    "tex.migration_bibitem_key": (
        "Key '${key}' is defined by \\bibitem near line ${line}; the definition was not renamed."
    ),
    "tex.migration_repeated_key": (
        "After migration, ${command} near line ${line} cites '${key}' more than once."
    ),
    "tex.migration_repeated_key_dropped": (
        "The repeated key '${key}' in ${command} near line ${line} was removed with its separating comma."
    ),
    "tex.migration_skipped_disagreement": (
        "Key '${key}' in ${command} near line ${line} was not rewritten: the LaTeX parser and the "
        "regex fallback disagree about this command."
    ),
    "tex.migration_unencodable_key": (
        "Key '${key}' cannot be written to a file decoded as ${encoding}; ${command} near line ${line} "
        "was left unchanged."
    ),
    "tex.scanner_disagreement": (
        "The LaTeX parser and the regex fallback disagree near line ${line}: ${detail}."
    ),
    "tex.unbalanced_braces": "Unbalanced braces near line ${line}.",
    "tex.unknown_cite_command": (
        "Unknown citation-like command ${command} near line ${line}; its arguments were not read as keys."
    ),
    "tex.unreadable_include": "Included file '${path}' could not be read.",
    "tex.unterminated_environment": (
        "The ${environment} environment opened near line ${line} is never closed; "
        "the rest of the file was read as its verbatim content."
    ),
}


#: Diagnostics that mean part of an input could not be read (an entry, an included file, a
#: PDF): the summaries list them under "Could not read" so a run with them never looks clean.
UNREADABLE_CODES: Final[frozenset[str]] = frozenset(
    {
        "aux.unreadable_include",
        "bbl.unbalanced_braces",
        "bbl.unparsed_item",
        "bcf.forbidden_construct",
        "bcf.malformed_xml",
        "bcf.unsupported_version",
        "bib.block_failed",
        "bib.entry_limit",
        "bib.size_limit",
        "bib.unbalanced_braces",
        "pdf.encrypted",
        "pdf.no_reference_entries",
        "pdf.no_reference_section",
        "pdf.no_text_layer",
        "pdf.size_limit",
        "pdf.unreadable",
        "reflist.document_unreadable",
        "reflist.no_references",
        "tex.include_limit",
        "tex.malformed_cite_command",
        "tex.unbalanced_braces",
        "tex.unreadable_include",
    }
)


def template_args(code: str) -> tuple[str, ...]:
    """The documented argument names of ``code`` (its ``${name}`` placeholders), sorted."""
    return tuple(sorted(set(Template(TEMPLATES[code]).get_identifiers())))


def diagnostic(
    code: str,
    args: Mapping[str, str] | None = None,
    location: SourceLocation | None = None,
) -> Diagnostic:
    """Build a :class:`Diagnostic` after checking ``code`` and ``args`` against the registry.

    Raises ``KeyError`` for an unregistered code and ``ValueError`` when ``args`` does not
    supply exactly the template's documented arguments. Argument values are validated as
    ``DeterministicText`` by the model (no host paths, no object reprs).
    """
    if code not in TEMPLATES:
        raise KeyError(f"unregistered diagnostic code {code!r}")
    given_args = dict(args or {})
    expected = template_args(code)
    given = tuple(sorted(given_args))
    if given != expected:
        raise ValueError(f"diagnostic {code!r} takes args {expected}, got {given}")
    return Diagnostic(code=code, args=given_args, location=location)


def render(d: Diagnostic) -> str:
    """Message text for a diagnostic (missing args render as '${name}' for visibility)."""
    return Template(TEMPLATES[d.code]).safe_substitute(d.args)
