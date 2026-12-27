"""Outputs for plain-text reference lists (pasted text, ``.txt``, ``.docx``, ``.odt``).

:func:`reference_lists` turns a report into one :class:`ReferenceList` per list input: every
reference in list order with its result in plain words, its rule ids, its evidence links and
the changes the corrected list makes to it. The files of the ``reflist`` report format are
built from it (:func:`export_files`); the HTML report and the web run page show the same rows.

**Changes** (:func:`plan_changes`). Only volume, issue (``number``), pages and, rarely, a title
are ever written into the corrected list, and only from the record of the reference's own DOI.
A detail of a reference is changed only when all of these hold, otherwise it is reported and
left as it is:

* the reference was read (tier ``readable``; a ``partly read`` reference, tier
  ``identifier_only``, and an ``unreadable`` one are copied as they are) and the registries found
  it (``VERIFIED_WITH_CORRECTIONS``);
* the registry record is anchored by the reference's own DOI (:func:`_anchor`): the DOI was read
  reliably and leads to the record, and the record agrees with the reference on title (a title
  that differs in its part number, ``Part I`` for ``Part II``, does not agree), first author and
  the exact year. Every field the anchor rests on was read at HIGH without a reason of
  :data:`~citeproof.core.refparse.reasons.READING_UNRELIABLE_REASONS`, and the reference carries
  no reason of ``READING_ENTRY_REASONS``. As the year must agree exactly, a year is never
  written; the guards on a year below are kept for a record that may one day anchor it;
* what a record found by a search holds is never written (``reflist.search_doi@1``, since
  0.2.2: not even the DOI), only reported, to compare by hand; a DOI for a reference that prints
  none is never added: a work can have several DOIs (a preprint, a reprint, a co-published
  version), and the one found may not be the version cited;
* a DOI that belongs to another work is never replaced (``reflist.doi_elsewhere@2``): when the
  record of the printed DOI disagrees with the reference on title or authors, the reference may
  cite the work its title names with a wrong DOI, or mix two works, and the text cannot tell
  which; a DOI that names one version of a work with several (``verdict.version_doi@1``) is
  never written either;
* author names, venues and publishers are written differently in every style, so they are only
  reported;
* the field was read at ``high`` (or ``exact``) confidence and its characters are known
  (``text_span``) and found in the text exactly as the user gave it;
* the difference is more than formatting (case, punctuation, dash forms, ``&`` for ``and``,
  leading zeros of a volume, issue or page number), and the registry value is not a part of
  the value read (a reading that ran past the field), nor a value of which the value read is a
  part (a reading that stopped short, such as the ``614`` of a printed volume ``613-614``); a
  volume or issue is changed only when both values are single numbers, without a range or list;
* the value read occurs once in the reference, so the corrected reference never holds two
  different values;
* a volume, issue or pages change is safe (:func:`_locator_doubt`): the printed pages and the
  record's share their first page or at least two pages (``reflist.pages_overlap@1``: a range
  that only touches the other at one page is the next item of the issue, an erratum or a
  supplement), the number is not part of a joined value and is not another locator's value;
  and the record's title differs from the printed one only in form (``reflist.title_doubt@1``:
  a record with another title may be another item with the same details);
* the record is the same version of the work: when its venue differs, or its year differs while
  its pages are missing or differ, it may be a preprint or an earlier version, so volume, issue
  and pages are only reported;
* a title that differs by one or two characters (a typing slip on either side) or in a part
  number is reported, not changed; a title is changed only when the registry title follows the
  same case convention (sentence or title case) as the reference;
* the DOI the reference prints was read reliably: a DOI read at a lower confidence (cut across
  lines, glued to a word) makes every difference of the reference a "review" item that is
  reported and never applied.

A change keeps the user's form: the dash of a page range (a shortened end page is shortened the
same way, ``reflist.page_abbreviation@1``) and the case convention of the title.

**Corrected list** (:func:`corrected_text`). Same references, same order. A reference without
an applied change is the user's text exactly as given; a changed reference is the user's text
with only the characters of the changed details replaced (right to left, by their
``text_span`` mapped back to the user's raw text, so line breaks, indents and web-link labels
stay). Nothing else of the reference changes: it
is never rewritten in a style, and a reference is never deleted, reordered or merged. The list
holds the references only; a heading or other text around them is not copied.

Every function is pure; the text the files show from the inputs passes through
:mod:`citeproof.report.textsafe` (the corrected list itself keeps the user's characters).
"""

from __future__ import annotations

import csv
import difflib
import itertools
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Final, Literal

from rapidfuzz.distance import Levenshtein

from citeproof.branding import FULL_CHECK_ADD
from citeproof.core.refparse.reasons import DOI_ONLY_REASON as DOI_ONLY_REASON
from citeproof.core.refparse.reasons import DOI_ONLY_STYLES as DOI_ONLY_STYLES
from citeproof.core.refparse.reasons import (
    IDENTITY_UNRELIABLE_REASONS,
    READING_ENTRY_REASONS,
    READING_UNRELIABLE_REASONS,
    REASONS,
)
from citeproof.core.verdict.crosscheck import (
    irregular_venue_reading,
    part_numbers_differ,
    titles_differ_only_in_form,
)
from citeproof.core.verdict.policy import (
    ENVELOPE_RULE,
    RECORD_KIND_RULE,
    TEXT_BASIS_RULE,
    TEXT_SEARCH_IDENTITY_RULE,
    VERSION_DOI_RULE,
)
from citeproof.model.base import canonical_dumps
from citeproof.model.correction import FieldDiff
from citeproof.model.enums import (
    Confidence,
    DiffBasis,
    DiffOp,
    MatchDecision,
    Outcome,
    ProvenanceKind,
    ReadTier,
    RecordSourceFormat,
    RetractionStatus,
    Severity,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.fields import Diagnostic, FieldValue, Provenance, Uncertainty
from citeproof.model.issue import Issue
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.verdict import VerificationResult
from citeproof.report.bib_exports import reference_list_bib
from citeproof.report.csv_report import formula_guard, manifest_header
from citeproof.report.labels import VERDICT_LABEL
from citeproof.report.textsafe import escape_controls, escape_json_bytes, has_controls

__all__ = [
    "ANNOTATED_FILE",
    "BIB_FILE",
    "CORRECTED_FILE",
    "CSV_FILE",
    "JSON_FILE",
    "PLAIN_LABEL",
    "PLAIN_TONE",
    "REGISTRY_NAMES",
    "STYLE_NAMES",
    "Change",
    "ListItem",
    "ReferenceList",
    "annotated_text",
    "corrected_text",
    "export_files",
    "high_identity_match",
    "list_file_names",
    "plan_changes",
    "printed_doi_names_other_work",
    "problems_text",
    "reference_list_csv",
    "reference_list_json",
    "reference_lists",
    "style_of_list",
]

CORRECTED_FILE: Final = "references.corrected.txt"
ANNOTATED_FILE: Final = "references.annotated.txt"
JSON_FILE: Final = "reference-list.json"
CSV_FILE: Final = "reference-list.csv"
BIB_FILE: Final = "references.bib"
#: File name a pasted list is stored under (formats.reflist.canonical.PASTED_FILE_NAME).
PASTED_NAME: Final = "pasted-references.txt"
JSON_FORMAT: Final = "citeproof-reference-list"
_EXPORT_VERSION: Final = 1

#: Reference grammar style -> the name shown to people.
STYLE_NAMES: Final[Mapping[str, str]] = {
    "apa": "APA",
    "mla": "MLA (or Chicago notes)",
    "chicago": "Chicago (author-date)",
    "harvard": "Harvard",
    "elsevier-harv": "Harvard (Elsevier)",
    "ieee": "IEEE",
    "acm": "ACM",
    "lncs": "Springer / LNCS",
    "vancouver": "Vancouver",
    "elsevier-num": "Elsevier (numbered)",
    "natbib": "Author-year (style not recognised)",
    "acl": "ACL",
    "siam": "SIAM",
    "plain": "Numbered (style not recognised)",
    "alpha": "Alphabetic labels",
    "biblatex-numeric": "Numbered (style not recognised)",
    "generic-author-year": "Author-year (style not recognised)",
    "generic-numeric": "Numbered (style not recognised)",
}

#: Label of every verdict for a listed reference: the names used on every other page.
PLAIN_LABEL: Final[Mapping[Verdict, str]] = VERDICT_LABEL
#: Badge tone of every plain label (the badge always shows its text).
PLAIN_TONE: Final[Mapping[Verdict, str]] = {
    Verdict.VERIFIED: "verified",
    Verdict.VERIFIED_WITH_CORRECTIONS: "corrected",
    Verdict.METADATA_MISMATCH: "warning",
    Verdict.ID_POINTS_ELSEWHERE: "error",
    Verdict.IDENTIFIER_CONFLICT: "warning",
    Verdict.HYBRID_SUSPECTED: "warning",
    Verdict.AMBIGUOUS: "warning",
    Verdict.UNVERIFIED: "neutral",
    Verdict.UNRESOLVED: "neutral",
    Verdict.LIKELY_FABRICATED: "error",
    Verdict.NOT_CHECKED: "neutral",
}
UNREADABLE_LABEL: Final = "Not checked: could not be read"
#: Added to the result of a reference whose DOI was read but whose other details were not
#: (``ReadTier.IDENTIFIER_ONLY``): it was looked up by that DOI, it is never accused, and
#: nothing found through it is written into the corrected list.
DOI_ONLY_NOTE: Final = "partly read: looked up by its DOI"
#: Added to the result of a reference of a list whose style is checked by DOI only
#: (DOI_ONLY_STYLES) that was looked up by its DOI: nothing found through it is written in.
BY_DOI_NOTE: Final = "by DOI only"
#: The result of a reference of a list checked by DOI only that has no DOI: it is readable, but
#: it is not looked up (not "could not be read").
NO_DOI_LABEL: Final = "Not checked: no DOI"
#: Said once, after the style, of a list whose style is checked by DOI only (DOI_ONLY_STYLES).
DOI_ONLY_STYLE_NOTE: Final = (
    "Lists in this style are checked by DOI only: each reference with a DOI is looked up by that "
    "DOI, a reference without one is not checked, and nothing is written into the corrected list."
)

#: Why a reference could not be read, by reason code (first match wins), in plain words.
_UNREADABLE_REASONS: Final[tuple[tuple[str, str], ...]] = (
    (
        DOI_ONLY_REASON,
        "lists in this style are checked by DOI only, and it has no DOI that could be read reliably",
    ),
    ("entry_merged_suspected", "it looks like two or more references run together"),
    ("segmentation_failed", "the list could not be split into references"),
    ("invisible_control_characters", "it holds invisible control characters"),
    ("text_encoding_damaged", "it holds characters that could not be decoded"),
    ("entry_too_long", "it is too long for one reference"),
    ("entry_too_short", "it is too short to be a reference"),
    ("no_year_no_identifier", "it has no year and no DOI"),
    ("entry_boundary_uncertain", "where it starts or ends is not clear"),
    ("unparseable", "its authors, title and year could not be told apart"),
)
_UNREADABLE_DEFAULT: Final = "its authors, title and year could not be told apart"

#: Registry names as people know them.
REGISTRY_NAMES: Final[Mapping[str, str]] = {
    "crossref": "Crossref",
    "datacite": "DataCite",
    "openalex": "OpenAlex",
    "dblp": "dblp",
    "semanticscholar": "Semantic Scholar",
    "arxiv": "arXiv",
    "pubmed": "PubMed",
    "europepmc": "Europe PMC",
    "doi_ra": "doi.org",
    "retraction_watch": "Retraction Watch",
}
_RETRACTION_NOTES: Final[Mapping[RetractionStatus, str]] = {
    RetractionStatus.RETRACTED: "Retracted",
    RetractionStatus.PARTIALLY_RETRACTED: "Partly retracted",
    RetractionStatus.WITHDRAWN: "Withdrawn",
    RetractionStatus.REMOVED: "Removed",
    RetractionStatus.EXPRESSION_OF_CONCERN: "Expression of concern",
    RetractionStatus.CORRECTED: "Correction published",
    RetractionStatus.REINSTATED: "Reinstated",
}

#: Fields whose value may be changed in the user's text.
PATCHABLE: Final[frozenset[str]] = frozenset({"doi", "year", "volume", "number", "pages", "title"})
_FIELD_NAMES: Final[Mapping[str, str]] = {
    "doi": "DOI",
    "year": "year",
    "volume": "volume",
    "number": "issue",
    "pages": "pages",
    "title": "title",
    "author": "authors",
    "journal": "journal",
    "booktitle": "book or proceedings title",
    "publisher": "publisher",
    "@type": "type",
}
_TITLE_LEVELS: Final = frozenset({"exact", "near"})
_AUTHOR_LEVELS: Final = frozenset({"all_family"})
_YEAR_LEVELS: Final = frozenset({"exact"})
#: Comparisons that must not disagree for a DOI of another work to be replaced.
_AGREE_FIELDS: Final = ("venue", "pages", "volume", "issue")
#: Fields never changed from a record found by a search (not through the reference's own DOI): a
#: search can find a sibling (another issue's column, another version) or a registry record with
#: an error, and the reading of pasted text cannot rule that out.
_SEARCH_NEVER: Final = frozenset({"volume", "number", "pages", "title", "year"})
#: Fields that may differ between versions of a work (preprint, online-first, print).
_VERSION_FIELDS: Final = frozenset({"year", "volume", "number", "pages"})
#: Providers that register DOIs (a replacement DOI must be confirmed by one of them).
_DOI_REGISTRIES: Final = frozenset({"crossref", "datacite", "doi_ra"})
_REGISTRY_VALUE: Final = Uncertainty(confidence=Confidence.HIGH)
#: How the corrected list is written (shown with it).
CORRECTED_NOTE: Final = (
    "Changed references keep your text: only the changed details are written in, and the formatting is "
    "not changed. Every other reference is your text exactly as given."
)
_DASHES: Final = re.compile(r"\s*(?:--|[\u2010-\u2015\u2212-])\s*")
_WORD_RE: Final = re.compile(r"\S+")


# --------------------------------------------------------------------------------- model
@dataclass(frozen=True, slots=True)
class Change:
    """One change of a reference's detail (or one difference that is only reported).

    ``start``/``end`` index :attr:`BibRecord.entry_text` (``None`` for an added DOI, written at
    the end). ``applied``: the change is in the corrected list; ``review``: it is in the list
    but must be looked at (it can be left out); a change that is neither is reported only and
    ``note`` says why."""

    field: str
    op: Literal["change", "add", "remove"]
    before: str | None
    after: str | None
    applied: bool
    review: bool
    note: str
    start: int | None = None
    end: int | None = None
    basis: str = ""
    evidence: tuple[str, ...] = ()
    refs: tuple[EvidenceRef, ...] = ()

    @property
    def field_name(self) -> str:
        return _FIELD_NAMES.get(self.field, self.field)

    def describe(self) -> str:
        """``year: 2017 -> 2018`` / ``DOI: add 10.x/y``."""
        if self.op == "add":
            return f"{self.field_name}: add {self.after}"
        if self.op == "remove":
            return f"{self.field_name}: remove {self.before}"
        return f"{self.field_name}: {self.before} -> {self.after}"


@dataclass(frozen=True, slots=True)
class ListItem:
    """One reference of a list with its result (module docstring)."""

    number: int
    record: BibRecord
    verification: VerificationResult | None
    label: str
    tone: str
    technical: str
    sentence: str
    changes: tuple[Change, ...]
    corrected: str | None
    rule_ids: tuple[str, ...]
    issues: tuple[Issue, ...]
    links: tuple[tuple[str, str], ...]
    status: str | None
    read_tier: ReadTier

    @property
    def text(self) -> str:
        """The reference as the user gave it."""
        return self.record.raw_text

    @property
    def applied(self) -> tuple[Change, ...]:
        return tuple(c for c in self.changes if c.applied)

    @property
    def reported(self) -> tuple[Change, ...]:
        return tuple(c for c in self.changes if not c.applied)

    @property
    def review(self) -> bool:
        """The corrected entry holds a change to look at (it can be left out)."""
        return any(c.applied and c.review for c in self.changes)

    @property
    def changed(self) -> bool:
        return self.corrected is not None

    @property
    def doi_only(self) -> bool:
        """The reference belongs to a list whose style is checked by DOI only (DOI_ONLY_STYLES)."""
        return DOI_ONLY_REASON in self.record.uncertainty.reasons

    @property
    def no_doi(self) -> bool:
        """A reference of a list checked by DOI only that was not looked up: it has no DOI."""
        return self.doi_only and self.read_tier is ReadTier.UNREADABLE and "doi" not in self.record.fields

    @property
    def needs_attention(self) -> bool:
        if self.read_tier is ReadTier.UNREADABLE or self.changes or self.status is not None:
            return True
        v = self.verification
        return v is None or v.verdict is not Verdict.VERIFIED

    @property
    def web_links(self) -> tuple[tuple[str, str], ...]:
        """The links to the matched work (``https://doi.org/...``)."""
        return tuple(link for link in self.links if link[0].startswith("http"))

    @property
    def evidence_links(self) -> tuple[tuple[str, str], ...]:
        """The links to the registry records behind the result (``evidence:<id>``)."""
        return tuple(link for link in self.links if link[0].startswith("evidence:"))

    #: The note of a reference kept as given that has no more specific advice.
    CHECK_BY_HAND: ClassVar[str] = "Kept as given: check it by hand."

    @property
    def kept_note(self) -> str | None:
        """What the corrected list does with a reference that needs attention and has no
        change (it is kept as given); ``None`` for one that needs nothing."""
        if self.corrected is not None:
            return None
        if self.read_tier is ReadTier.UNREADABLE:
            return self.CHECK_BY_HAND
        v = self.verification
        if v is not None and v.verdict is Verdict.LIKELY_FABRICATED:
            return "Kept as given: not found anywhere. Check it before citing, or remove it."
        if v is not None and v.verdict is Verdict.ID_POINTS_ELSEWHERE:
            return "Kept as given: correct the DOI by hand."
        if self.needs_attention and (v is None or v.verdict is not Verdict.VERIFIED):
            return self.CHECK_BY_HAND
        return None

    @property
    def lines(self) -> str:
        loc = self.record.location
        if loc.line is None:
            return ""
        end = loc.end_line or loc.line
        return f"{loc.line}" if end == loc.line else f"{loc.line}-{end}"


@dataclass(frozen=True, slots=True)
class ReferenceList:
    """The references of one list input, in list order, and how the list was read."""

    artifact_id: str
    path: str
    style: str | None
    style_name: str
    style_source: str
    style_confidence: str
    items: tuple[ListItem, ...] = field(default=())

    @property
    def counts(self) -> dict[str, int]:
        out = {
            "references": len(self.items),
            "checked": 0,
            "doi_only": 0,
            "by_doi": 0,
            "no_doi": 0,
            "unreadable": 0,
            "changed": 0,
        }
        for item in self.items:
            if item.no_doi:
                out["no_doi"] += 1
            elif item.read_tier is ReadTier.UNREADABLE:
                out["unreadable"] += 1
            else:
                out["checked"] += 1
                if item.doi_only:
                    out["by_doi"] += 1
                elif item.read_tier is ReadTier.IDENTIFIER_ONLY:
                    out["doi_only"] += 1
            if item.changed:
                out["changed"] += 1
        return out

    @property
    def summary(self) -> str:
        """``7 references: 6 checked (1 partly read), 1 not checked (could not be read); 2 references
        changed in the corrected list, and 2 with differences to compare by hand.`` In a list
        checked by DOI only: ``7 references: 5 checked by DOI, 2 not checked (no DOI); ...``."""
        c = self.counts
        n = c["references"]
        by_doi = " by DOI" if c["by_doi"] and c["by_doi"] == c["checked"] else ""
        parts = [f"{n} reference{'s' if n != 1 else ''}: {c['checked']} checked{by_doi}"]
        if c["doi_only"]:
            parts[0] += f" ({c['doi_only']} partly read)"
        if c["no_doi"]:
            parts.append(f"{c['no_doi']} not checked (no DOI)")
        if c["unreadable"]:
            parts.append(f"{c['unreadable']} not checked (could not be read)")
        text = ", ".join(parts)
        changed = c["changed"]
        text += f"; {changed} {'reference' if changed == 1 else 'references'} changed in the corrected list"
        # references whose registry differences were reported but not written in: said here, so
        # that the count of changed references is not read as the count of corrections found
        by_hand = sum(1 for item in self.items if item.corrected is None and item.reported)
        if by_hand:
            what = "a difference" if by_hand == 1 else "differences"
            text += f", and {by_hand} with {what} to compare by hand"
        return text + "."

    @property
    def corrected(self) -> str:
        """The corrected list with every change applied (:func:`corrected_text`)."""
        return corrected_text(self)

    @property
    def problems(self) -> str:
        """The references that need attention, one paragraph each (:func:`problems_text`)."""
        return problems_text(self)

    def separator_after(self, index: int) -> str:
        """The text after the ``index``-th (0-based) reference in the corrected list."""
        seps = _separators(self.items)
        return seps[index] if index < len(seps) else "\n"

    @property
    def pasted(self) -> bool:
        """The list was pasted (its file is the one CiteProof wrote, not the user's)."""
        return self.path.rsplit("/", 1)[-1] == PASTED_NAME

    @property
    def numbered(self) -> bool:
        """Every reference carries its own number or label."""
        return bool(self.items) and all(item.record.label for item in self.items)

    @property
    def labelled(self) -> bool:
        """Some reference carries its own number or label (``[3]``, ``12.``): the table then
        shows the user's labels in the text and adds no number of its own."""
        return any(item.record.label for item in self.items)

    @property
    def has_controls(self) -> bool:
        """A reference holds direction controls or control characters (shown as codes)."""
        return any(has_controls(item.text) for item in self.items)

    @property
    def attention(self) -> int:
        return sum(1 for item in self.items if item.needs_attention)

    @property
    def mode_note(self) -> str:
        """How the corrected list is written."""
        return CORRECTED_NOTE

    @property
    def doi_only(self) -> bool:
        """The list's style is checked by DOI only (DOI_ONLY_STYLES)."""
        return any(item.doi_only for item in self.items)

    @property
    def style_line(self) -> str:
        if self.style_source == "read as":
            line = f"Read as {self.style_name} (chosen)."
        elif self.style_confidence == "low" or self.style is None:
            line = "Style not recognised for certain. Choose it if references are read wrongly."
        else:
            line = f"Read as {self.style_name} (detected)."
        return f"{line} {DOI_ONLY_STYLE_NOTE}" if self.doi_only else line

    @property
    def full_check_hint(self) -> str:
        """For a list checked by DOI only, what a full check needs (shown on the HTML pages
        only: the exports keep :attr:`style_line`, which already says the style is checked by
        DOI only, so this adds only what to do)."""
        return FULL_CHECK_ADD if self.doi_only else ""


# --------------------------------------------------------------------------------- helpers
def _fold(text: str | None) -> str:
    """Letters and digits only, case-folded and without accents (formatting-only test)."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text.replace("&", " and "))
    return "".join(ch for ch in text.casefold() if ch.isalnum())


_LEADING_ZEROS: Final = re.compile(r"(?<![0-9])0+(?=[0-9])")


def _fold_number(text: str | None, *, roman: bool = False) -> str:
    """:func:`_fold` with the leading zeros of every digit run removed ("04" is "4"): a
    volume, issue or page number written with a leading zero is the same number. With
    ``roman`` (volume and issue), a value that is one Roman numeral is its number ("XII" is
    "12", "iii" is "3"): the numeral system is the list's style, not a difference."""
    value = text or ""
    if roman:
        number = _roman_value(value.strip())
        if number is not None:
            value = str(number)
    return _fold(_LEADING_ZEROS.sub("", value))


_ROMAN_RE: Final = re.compile(r"(?i)M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_ROMAN_DIGITS: Final = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _roman_value(text: str) -> int | None:
    """The value of ``text`` when it is one well-formed Roman numeral (any case), else ``None``."""
    if not text or not _ROMAN_RE.fullmatch(text):
        return None
    total, prev = 0, 0
    for ch in reversed(text.casefold()):
        n = _ROMAN_DIGITS[ch]
        total = total - n if n < prev else total + n
        prev = max(prev, n)
    return total


def _confident(fv: FieldValue | None) -> bool:
    """A field read at HIGH whose reading carries no reason of
    :data:`~citeproof.core.refparse.reasons.READING_UNRELIABLE_REASONS` (a guessed boundary,
    an irregular name list, numbers inside the title, ...): only such a span is ever changed."""
    return (
        fv is not None
        and fv.uncertainty.confidence.rank >= Confidence.HIGH.rank
        and not READING_UNRELIABLE_REASONS & set(fv.uncertainty.reasons)
    )


def _plain_registry_value(diff: FieldDiff) -> str | None:
    """``after`` without the BibTeX spellings the planner may use (``--`` for a range)."""
    after = diff.after
    if after is None:
        return None
    if diff.field == "pages":
        return after.replace("--", "-")
    return after


#: Pages of this many digits or more keep their last page in full when only one digit would be
#: dropped (``1299-1308``, not ``1299-308``).
_FULL_LAST_PAGE_DIGITS: Final = 4
#: Fewest digits of a first page whose last page may be shortened (``438-45``; ``10-15`` stays).
_SHORT_PAGES_MIN_DIGITS: Final = 3


def _pages_like(before: str, after: str) -> str:
    """``after`` with the dash of ``before`` (an en dash in ``before`` gives an en dash in the
    result), and with its end page shortened as ``before`` shortens its own (``441-5`` and
    ``438-445`` give ``438-45``: the digits that differ from the first page, at least as many as
    ``before`` prints). A shortened end page that would drop only one leading digit of a page of
    four or more digits (``1307-8`` and ``1299-1308`` would give ``1299-308``), or of a page of
    one or two digits, is written in full (``1299-1308``, ``10-15``)."""
    m = re.search(r"--|[\u2010-\u2015\u2212-]", before)
    dash = m.group(0) if m else "-"
    spaced = re.search(r"\s(?:--|[\u2010-\u2015\u2212-])\s", before) is not None
    parts = _DASHES.split(before.strip(), maxsplit=1)
    new = _DASHES.split(after.strip(), maxsplit=1)
    if (
        len(parts) == 2
        and len(new) == 2
        and parts[0].isdigit()
        and parts[1].isdigit()
        and new[0].isdigit()
        and new[1].isdigit()
        and len(parts[1]) < len(parts[0])
        and len(new[0]) == len(new[1])
    ):
        first, last = new
        same = 0
        while same < len(first) and first[same] == last[same]:
            same += 1
        keep = max(len(last) - same, len(parts[1]), 1)
        if len(first) < _SHORT_PAGES_MIN_DIGITS or (
            len(first) >= _FULL_LAST_PAGE_DIGITS and keep >= len(first) - 1
        ):
            # ``reflist.page_abbreviation@1``: dropping only the thousands digit when the
            # hundreds change (``1299-308``) reads as a range that ends before it starts; the
            # last page is written in full (``1299-1308``), as is a page of one or two digits
            # (``10-15``, never ``10-5``)
            keep = len(last)
        after = f"{first}-{last[-keep:]}"
    return _DASHES.sub(f" {dash} " if spaced else dash, after)


def _sentence_case(title: str) -> bool:
    """The title is written in sentence case: most words after the first start in lower case."""
    words = [w for w in _WORD_RE.findall(title)[1:] if len(w) > 3 and w[:1].isalpha()]
    if not words:
        return True
    lower = sum(1 for w in words if w[:1].islower())
    return lower * 2 >= len(words)


_EDGE_PUNCT: Final = re.compile(r"[\W_]+$")


def _with_edge(word: str, edge_from: str) -> str:
    """``word`` with the punctuation that ends ``edge_from`` in place of its own."""
    core = _EDGE_PUNCT.sub("", word) or word
    m = _EDGE_PUNCT.search(edge_from)
    return core + (m.group(0) if m is not None else "")


def _title_like(before: str, after: str) -> str | None:
    """A word-level edit of ``before`` towards ``after``, or ``None`` when the two titles are
    written in different case conventions (the change is then only reported). Only words that
    differ beyond case and punctuation are taken from the registry, as the registry writes
    them; a user's word next to an inserted run takes the registry word's end punctuation (the
    ``:`` before an added subtitle); the punctuation that ends the user's title (a final
    period) is kept."""
    a = _WORD_RE.findall(before)
    b = _WORD_RE.findall(after)
    if _sentence_case(before) != _sentence_case(after):
        return None
    out: list[str] = []
    sm = difflib.SequenceMatcher(a=[_fold(w) for w in a], b=[_fold(w) for w in b], autojunk=False)
    ops = sm.get_opcodes()
    for n, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            words = list(a[i1:i2])
            if n + 1 < len(ops) and words:
                # the registry inserts or replaces words after this run: its punctuation there
                words[-1] = _with_edge(words[-1], b[j2 - 1])
            out.extend(words)
            continue
        out.extend(b[j1:j2])
    text = " ".join(out)
    end = _EDGE_PUNCT.search(before)
    if end is not None and not text.endswith(end.group(0)):
        text = _EDGE_PUNCT.sub("", text) + end.group(0)
    return text


def _evidence_ids(diff: FieldDiff) -> tuple[str, ...]:
    return tuple(sorted({e.evidence_id for e in diff.evidence}))


def _levels(v: VerificationResult) -> dict[str, str]:
    best = v.best_match
    return {} if best is None else {c.field: c.level for c in best.comparisons}


def high_identity_match(v: VerificationResult) -> bool:
    """The matched work agrees with the reference on title, author family names and year,
    nothing of venue and pages disagrees, and the reference was read reliably (an editorial,
    erratum or another edition with the same title differs in its authors or pages)."""
    best = v.best_match
    if best is None or best.decision is not MatchDecision.MATCH or v.identity_fields_high is not True:
        return False
    levels = _levels(v)
    return (
        levels.get("title") in _TITLE_LEVELS
        and levels.get("authors") in _AUTHOR_LEVELS
        and levels.get("year") in _YEAR_LEVELS
        and not any(levels.get(name) == "diff" for name in _AGREE_FIELDS)
    )


#: Author agreement that anchors a change: the first author's family name at least.
_ANCHOR_AUTHOR_LEVELS: Final = frozenset({"all_family", "first_family"})
#: Venue and locator comparisons, one of which must agree for a match found by a search to anchor
#: a change (with title, first author and year).
_LOCATOR_FIELDS: Final = ("venue", "volume", "pages")
_LOCATOR_AGREE: Final = frozenset({"exact", "same"})
#: The fields of the reference each locator comparison reads.
_LOCATOR_READ: Final[Mapping[str, tuple[str, ...]]] = {
    "venue": ("journal", "booktitle"),
    "volume": ("volume",),
    "pages": ("pages",),
}


def _anchor(record: BibRecord, v: VerificationResult) -> Literal["identifier", "match"] | None:
    """What the registry record a change comes from is anchored by (since 0.2.0), or
    ``None`` (the difference is then only reported):

    * ``identifier``: the reference's own DOI, read reliably, resolves to the matched record,
      and that record agrees with the reference on title, first author and year;
    * ``match``: the record was found by a search and agrees at HIGH on title, the first
      author's family name and year, and on the venue, volume or pages, and nothing of venue,
      volume, issue and pages disagrees.

    Either way the reference was read reliably (``identity_fields_high``), carries no reason of
    :data:`~citeproof.core.refparse.reasons.READING_ENTRY_REASONS`, and its title, authors and
    year (for ``identifier`` its DOI, for ``match`` the venue, volume or pages that agree) were
    read at HIGH without a reason of
    :data:`~citeproof.core.refparse.reasons.READING_UNRELIABLE_REASONS`."""
    best = v.best_match
    if best is None or best.decision is not MatchDecision.MATCH or v.identity_fields_high is not True:
        return None
    if READING_ENTRY_REASONS & set(record.uncertainty.reasons):
        return None
    if irregular_venue_reading(record) is not None:
        # the venue starts like text of another field: the reading crossed a field boundary
        return None
    if any(d.field == "title" and part_numbers_differ(d.before, d.after) for d in v.field_differences):
        # ``verdict.text_other_part@1``: the record's title has another part number than the
        # printed one: it may be another part of a series, whatever else agrees
        return None
    if not all(_confident(record.fields.get(name)) for name in ("title", "author", "year")):
        return None
    levels = _levels(v)
    if not (
        levels.get("title") in _TITLE_LEVELS
        and levels.get("authors") in _ANCHOR_AUTHOR_LEVELS
        and levels.get("year") in _YEAR_LEVELS
    ):
        return None
    printed = record.fields.get("doi")
    matched = _matched_doi(v)
    by_identifier = bool(v.field_differences) and all(
        d.basis is DiffBasis.IDENTIFIER_LOOKUP for d in v.field_differences
    )
    if (
        by_identifier
        and _confident(printed)
        and printed is not None
        and matched is not None
        and (printed.value or "").strip().casefold() == matched.casefold()
    ):
        return "identifier"
    if any(levels.get(name) == "diff" for name in _AGREE_FIELDS):
        return None
    if not any(
        levels.get(name) in _LOCATOR_AGREE
        and any(_confident(record.fields.get(f)) for f in _LOCATOR_READ[name])
        for name in _LOCATOR_FIELDS
    ):
        return None
    if levels.get("authors") != "all_family":
        return None
    return "match"


#: Title and author levels at which a record agrees with a reference on its identity.
_SAME_TITLE_LEVELS: Final = frozenset({"exact", "near"})
_NO_AUTHOR_LEVELS: Final = frozenset({"none"})
_ELSEWHERE_SIGNAL: Final = "id.resolves_to_other_work"


def printed_doi_names_other_work(v: VerificationResult) -> bool:
    """``reflist.doi_elsewhere@2``: the DOI the reference prints leads to a record whose title or
    authors disagree with the reference (``id.resolves_to_other_work``, or a candidate retrieved
    by that DOI whose title compares below ``near`` or whose authors share no family name). Such
    a DOI is never replaced in the corrected list: the reference may cite the work its title
    names with a wrong DOI, or it may mix two works (a hybrid), and the text cannot tell which."""
    if any(s.code == _ELSEWHERE_SIGNAL for s in v.signals):
        return True
    for m in (v.best_match, *v.alternatives):
        if m is None:
            continue
        levels = {c.field: c.level for c in m.comparisons}
        if levels.get("identifier") != "same":
            continue
        title = levels.get("title")
        if (title is not None and title != "missing" and title not in _SAME_TITLE_LEVELS) or (
            levels.get("authors") in _NO_AUTHOR_LEVELS
        ):
            return True
    return False


def _version_dois(v: VerificationResult) -> dict[str, str]:
    """DOIs the policy found to name one version of a work with several
    (``verdict.version_doi@1``), lower case, with the reason."""
    out: dict[str, str] = {}
    for t in v.trace:
        if t.rule == VERSION_DOI_RULE:
            doi, _, why = t.detail.partition(": ")
            out[doi.strip().casefold()] = why
    return out


def _other_version(v: VerificationResult) -> bool:
    """The registry record may be another version of the work (a preprint, an online-first or
    earlier version): its venue differs, or its year differs while its pages are missing or
    differ."""
    levels = _levels(v)
    if levels.get("venue") == "diff":
        return True
    return levels.get("year", "exact") != "exact" and levels.get("pages") in ("missing", "diff")


def _from_doi_registry(diff: FieldDiff, v: VerificationResult) -> bool:
    """The DOI ``diff`` proposes was confirmed by a DOI registry: the matched record, whose
    work the new DOI names, is a Crossref, DataCite or doi.org record of that DOI. Evidence of
    the old (printed) DOI's record, which the diff also carries, does not count."""
    best = v.best_match
    if best is None or diff.after is None:
        return False
    provider, _, ident = best.candidate_id.partition(":")
    if provider not in _DOI_REGISTRIES:
        return False
    new = diff.after.strip().casefold()
    return ident.strip().casefold() == new or (_matched_doi(v) or "").casefold() == new


def _only_reported(diff: FieldDiff, note: str) -> Change:
    op: Literal["change", "add", "remove"] = (
        "add" if diff.op is DiffOp.ADD else "remove" if diff.op is DiffOp.REMOVE else "change"
    )
    return Change(
        field=diff.field,
        op=op,
        before=diff.before,
        after=_plain_registry_value(diff),
        applied=False,
        review=True,
        note=note,
        basis=diff.basis.value,
        evidence=_evidence_ids(diff),
        refs=tuple(diff.evidence),
    )


# --------------------------------------------------------------------------------- planning
_NOT_IN_TEXT: Final = (
    "Names and venues are written differently in each style, so they are not changed in your text."
)
_LOW_DOI: Final = (
    "The DOI in your text was not read reliably, so nothing found through it is changed. Compare by hand."
)
_SUSPECT_FIELD: Final = "This part of your text was not read reliably."
_STYLE_ONLY: Final = "The difference is only in formatting."
_OVERRUN: Final = "The registry value is part of your text (it was read past this detail)."
_MISMATCH: Final = "Compare with the registry record before changing."
_ELSEWHERE_BY_HAND: Final = (
    "The DOI in your text belongs to another work, whose title or authors differ from your reference. "
    "This DOI belongs to the work that matches the title and authors, but the reference may combine "
    "two works, so it is not written in. Compare by hand."
)
_ELSEWHERE_ONLY: Final = (
    "The DOI in your text belongs to another work, and no work matched the title, authors, year, venue "
    "and pages closely enough to replace it."
)
_ELSEWHERE_UNREGISTERED: Final = (
    "The DOI in your text belongs to another work. The work that matches the title, authors and year has "
    "no DOI confirmed by a DOI registry, so replace or remove the DOI by hand."
)
_OTHER_VERSION: Final = (
    "The registry record may be another version of this work (a preprint or an earlier version), whose "
    "year, volume, issue and pages can differ. Compare by hand."
)
_TITLE_REVIEW: Final = "Check the capitalisation of names in the title."
#: The note of every difference of a "partly read" reference (tier ``identifier_only``).
_PARTLY_READ: Final = (
    "Only the DOI of this reference was read reliably, so nothing found through it is written into "
    "the corrected list. Compare with the registry record by hand."
)
#: The sentence added to a "partly read" reference whose registry record differs from it.
_PARTLY_READ_SENTENCE: Final = (
    "Only its DOI was read reliably, so none of these details is written into the corrected list: "
    "compare by hand."
)
#: The note of every difference of a reference of a list checked by DOI only: the list's lead
#: (DOI_ONLY_STYLE_NOTE) says why, once.
_DOI_ONLY_STYLE_REPORTED: Final = "Compare by hand."
_UNANCHORED: Final = (
    "The registry record was not tied to this reference firmly enough (by its own DOI, or by its "
    "title, first author, year and venue) for this detail to be written in. Compare by hand."
)
_SEARCH_DOI: Final = (
    "Found by a search on the title and authors, not through the DOI in your text: a DOI from such a "
    "record is never written in. Compare by hand."
)
_SEARCH_LOCATOR: Final = (
    "Found by a search, not through the DOI in your text: title, year, volume, issue and pages are never "
    "changed from such a record. Compare by hand."
)
_DOI_VERSION: Final = (
    "Check this: another version of this work has the DOI {doi} (a repository version, a preprint "
    "or the published article). It is not written in, because it may not be the version you cited."
)
_DOI_ADD_ONLY: Final = (
    "A DOI was found for this work, but it is not added: a work can have more than one DOI (a preprint, "
    "a reprint or a co-published version). Check that it is the version you cited and add it by hand."
)
#: Numeric fields changed only as one token without a range (``613-614`` read as ``614``).
_SINGLE_NUMBER_FIELDS: Final = frozenset({"volume", "number"})
_RANGE_OR_LIST: Final = re.compile(r"[\s,/&]|--|[\u2010-\u2015\u2212-]")
#: What may stand right before a DOI that is replaced: a resolver, ``doi:`` / ``DOI``, or nothing.
_DOI_LEAD: Final = re.compile(r"(?:(?:https?://)?(?:dx\.)?doi\.org/|\bdoi:?\s*|^|[\s(<\[])$", re.IGNORECASE)
#: The year slot of a reference head, followed by the title: ``(2019). Title``, ``(2019a) Title``,
#: ``(2019) \u2018Title``, ``. 2019. Title`` (ACM, Chicago). A year inside the venue part
#: (``12, 3 (2019), 145``, ``(2019): 145``) is not one.
_YEAR_SLOT_RE: Final = re.compile(
    r"(?:\(\s*(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\s*\)[.:]?|(?<=\.\s)(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\.)"
    r"\s+[A-Z\u00c0-\u00de\u2018\u201c\"']"
)
_TWO_HEADS: Final = (
    "Your text holds two years where a reference gives one, so it may hold two references run "
    "together. Check which reference this DOI belongs to."
)
_SLIP: Final = (
    "The titles differ by one or two letters: a typing slip in your text or in the registry record. "
    "Check which spelling is right."
)
_OTHER_PART: Final = (
    "The titles differ in a part number: the registry record may be another part of the series. "
    "Compare by hand."
)
_TITLE_DOUBT: Final = (
    "The registry title differs from yours, so the record may be another item with these "
    "details (another part, an erratum, a reprint). Compare by hand."
)
_UNDERRUN: Final = "The rest of the registry value is already in your text next to this detail."
_REPEATED: Final = (
    "This value is printed more than once in your reference, so it is not changed. Compare by hand."
)
_CASE_CONVENTION: Final = (
    "The registry writes the title in another capitalisation, so it is not changed. Compare by hand."
)
_DOI_IN_LINK: Final = (
    "The DOI is part of a web address in your text, which may not work with another DOI. Replace it by hand."
)
_NOT_A_NUMBER: Final = (
    "The issue or volume is named, not numbered, in your text or in the registry record (a season, a "
    "month or a word), so it is not changed. Compare by hand."
)
_ARTICLE_NUMBER: Final = (
    "This may be an article number or an e-locator rather than a first page; the registry gives a page "
    "range. Compare by hand."
)
_REGISTRY_FIRST_PAGE: Final = (
    "The registry record gives a single page where your text gives a range; it may hold only the first "
    "page. Compare by hand."
)
_SUBTITLE_ONLY: Final = (
    "The registry title adds words after your title (a subtitle or a label). Your title is not changed; "
    "add them by hand if they belong to it."
)
_NOT_IN_RAW: Final = (
    "This detail is not written the same way in your text, so it is not changed. Compare by hand."
)


def _occurrences(haystack: str, needle: str) -> list[int]:
    """Start offsets of ``needle`` in ``haystack``, case-insensitive, not overlapping."""
    if not needle:
        return []
    low, sub = haystack.casefold(), needle.casefold()
    if len(low) != len(haystack):
        return []
    out: list[int] = []
    i = low.find(sub)
    while i >= 0:
        out.append(i)
        i = low.find(sub, i + len(sub))
    return out


def _raw_span(record: BibRecord, start: int, end: int) -> tuple[int, int] | None:
    """Where the characters ``entry_text[start:end]`` are in the user's own text
    (``raw_text``): the same occurrence of the same characters, found when the user's text holds
    them as often as the reading does. ``None`` when they cannot be found that way (a line break
    or a ligature inside them)."""
    text = record.entry_text or ""
    printed = text[start:end]
    in_entry = _occurrences(text, printed)
    in_raw = _occurrences(record.raw_text, printed)
    if start not in in_entry or len(in_raw) != len(in_entry):
        return None
    at = in_raw[in_entry.index(start)]
    return at, at + len(printed)


def _underrun(text: str, start: int, end: int, after: str, field: str) -> bool:
    """The registry value holds the printed value and the rest of it is already in the text right
    before or after the span (``2018;613-614`` read as volume ``614``; a subtitle printed
    after a title read without it): the reading stopped short, and patching would repeat text."""
    fold = _fold_number if field in _SINGLE_NUMBER_FIELDS | {"pages"} else _fold
    printed, value = fold(text[start:end]), fold(after)
    if not printed or len(value) <= len(printed) or printed not in value:
        return False
    head, _, tail = value.partition(printed)
    near_before = fold(text[max(0, start - len(after) - 8) : start])
    near_after = fold(text[end : end + len(after) + 8])
    return (not head or near_before.endswith(head)) and (not tail or near_after.startswith(tail))


def _year_elsewhere(text: str, start: int, year: str) -> bool:
    """The year is printed again in the reference outside a link or DOI (``Published 2017.``)."""
    for m in re.finditer(rf"(?<![0-9]){re.escape(year)}(?![0-9])", text):
        if m.start() == start:
            continue
        a = text.rfind(" ", 0, m.start()) + 1
        b = text.find(" ", m.end())
        token = text[a : b if b >= 0 else len(text)].casefold()
        if "/" not in token and "doi" not in token:
            return True
    return False


def _span_change(record: BibRecord, diff: FieldDiff, review: bool, note: str) -> Change:
    text = record.entry_text or ""
    fv = record.fields.get(diff.field)
    after = _plain_registry_value(diff)
    if fv is None or fv.text_span is None or after is None or not _confident(fv):
        return _only_reported(diff, _SUSPECT_FIELD)
    start, end = fv.text_span
    printed = text[start:end]
    if not printed or end > len(text):
        return _only_reported(diff, _SUSPECT_FIELD)
    numeric = diff.field in _SINGLE_NUMBER_FIELDS | {"pages"}
    roman = diff.field in _SINGLE_NUMBER_FIELDS

    def fold(value: str) -> str:
        return _fold_number(value, roman=roman) if numeric else _fold(value)

    if fold(printed) == fold(after):
        return _only_reported(diff, _STYLE_ONLY)
    if roman and not (fold(printed).isdigit() and fold(after).isdigit()):
        # a season, a month or a word in the issue ("12(Spring)"), or a registry value that is
        # not a number: another way of naming the issue, not a number to correct
        return _only_reported(diff, _NOT_A_NUMBER)
    folded_before, folded_after = fold(printed), fold(after)
    if diff.field == "title" and part_numbers_differ(printed, after):
        return _only_reported(diff, _OTHER_PART)
    if diff.field == "title" and Levenshtein.distance(folded_before, folded_after, score_cutoff=2) <= 2:
        return _only_reported(diff, _SLIP)
    if (
        folded_after
        and folded_after != folded_before
        and (folded_before.startswith(folded_after) or folded_before.endswith(folded_after))
    ):
        return _only_reported(diff, _OVERRUN)
    if _underrun(text, start, end, after, diff.field):
        return _only_reported(diff, _UNDERRUN)
    if diff.field in _SINGLE_NUMBER_FIELDS and (
        _RANGE_OR_LIST.search(printed.strip()) or _RANGE_OR_LIST.search(after.strip())
    ):
        return _only_reported(diff, _UNDERRUN)
    if diff.field == "doi":
        if len(_occurrences(text, printed)) > 1:
            return _only_reported(diff, _REPEATED)
        if len(_YEAR_SLOT_RE.findall(text[:start])) >= 2:
            # a second author-year head before the DOI: two references may have been read as
            # one, and the DOI may be the second one's
            return _only_reported(diff, _TWO_HEADS)
        if _DOI_LEAD.search(text[max(0, start - 24) : start]) is None:
            return _only_reported(diff, _DOI_IN_LINK)
        letters = [ch for ch in printed if ch.isalpha()]
        if letters and all(ch.isupper() for ch in letters):
            after = after.upper()
    if diff.field == "year" and (_year_elsewhere(text, start, printed) or text[end : end + 1].isalpha()):
        # "Published 2017." left behind, or "2017a" made "2018a"
        return _only_reported(diff, _REPEATED)
    if diff.field == "pages":
        if _DASHES.search(printed) is None:
            # one printed page (a first page): write only the registry's first page, so the
            # reference keeps its own form
            first = _DASHES.split(after, maxsplit=1)[0].strip()
            if not first or _fold_number(first) == _fold_number(printed):
                return _only_reported(diff, _STYLE_ONLY)
            if _article_number_like(text, start, printed, after):
                return _only_reported(diff, _ARTICLE_NUMBER)
            after = first
        elif _DASHES.search(after) is None:
            # a printed range against a single registry page: the registry may hold only the
            # first page, and nothing says the work is one page long
            return _only_reported(diff, _REGISTRY_FIRST_PAGE)
        else:
            after = _pages_like(printed, after)
    elif diff.field == "title":
        if _appended_only(printed, after):
            # the registry title is the printed title with words added after it (a subtitle,
            # a section label, a running head): the printed title is not wrong
            return _only_reported(diff, _SUBTITLE_ONLY)
        like = _title_like(printed, after)
        if like is None:
            return _only_reported(diff, _CASE_CONVENTION)
        if _inserted_in_capitals(printed, like):
            # words written in capitals inserted from the registry (a running head or a
            # product name in a deposit): not taken into the user's title
            return _only_reported(diff, _CASE_CONVENTION)
        after = like
        review, note = True, note or _TITLE_REVIEW
    if _raw_span(record, start, end) is None:
        return _only_reported(diff, _NOT_IN_RAW)
    return Change(
        field=diff.field,
        op="change",
        before=printed,
        after=after,
        applied=True,
        review=review,
        note=note,
        start=start,
        end=end,
        basis=diff.basis.value,
        evidence=_evidence_ids(diff),
        refs=tuple(diff.evidence),
    )


#: The locator fields whose values the reader may put in the wrong slot.
_LOCATORS: Final = ("volume", "number", "pages")
#: Characters right before a locator span that make it part of a longer token: a list or a
#: joined value (``7&8``, ``7/8``, ``11/13``, ``7,8``, ``3+4``) or a range (``7-8``).
_JOINED_BEFORE_RE: Final = re.compile(r"(?:[&/+,]|[0-9](?:--|[\u2010-\u2015\u2212-]))$")
#: Characters right after a volume or issue span that make it part of a longer token.
_JOINED_AFTER_RE: Final = re.compile(r"^(?:[&/+]|,[0-9]|(?:--|[\u2010-\u2015\u2212-])[0-9]|[0-9A-Za-z])")
#: What may follow a page span that makes it one part of a page list (``145-167, 170-175``,
#: ``146-167+e1``, ``1-5; 9-12``, ``12 & 14``).
#: A year after the pages (``pp. 145-176, 2019,`` in IEEE) is no second part of a page list.
_PAGES_AFTER_RE: Final = re.compile(
    r"^(?:\s*[,;&]\s*(?!(?:1[5-9][0-9]{2}|20[0-9]{2})\s*(?:[,.;)]|$))[A-Za-z]?[0-9]|\s*\+|[0-9A-Za-z])"
)
#: What may stand before a page span that makes it a later part of a page list.
_PAGES_BEFORE_RE: Final = re.compile(
    r"(?:[0-9]\s*(?:--|[\u2010-\u2015\u2212-])\s*[A-Za-z]?[0-9]+\s*[,;&]\s*|[0-9]\+|[&/+])$"
)
_LOCATOR_DOUBT: Final = (
    "This number may be printed in another place than the registry's (an article number, a "
    "joined issue such as 7&8, a page list, or the year), so it is not changed. Compare by hand."
)
_YEAR_LIKE_RE: Final = re.compile(r"(?:1[5-9][0-9]{2}|20[0-9]{2})")
_VENUE_UNCONFIRMED: Final = (
    "The registry record does not name the printed journal (it names none, or another name), so "
    "it may be another version of the work (a conference paper or a chapter); this number is "
    "not changed. Compare by hand."
)
_PART_VOLUME: Final = (
    "The registry record is a conference paper or a chapter, whose volume is often the series' "
    "volume rather than the book's own, so it is not changed. Compare by hand."
)


_LETTER_LOCATOR_RE: Final = re.compile(r"[A-Za-z]")
_ARTICLE_WORD_BEFORE_RE: Final = re.compile(r"(?i)(?:\barticle|\bart\.|\bno\.|\bpaper|\bid|#)\s*:?\s*$")


def _article_number_like(text: str, start: int, printed: str, after: str) -> bool:
    """A single printed locator that may be an article number or an e-locator rather than a
    first page (``reflist.article_number@1``): it holds a letter (``e1004512``, ``S12``), has
    five or more digits, follows an article word, lies outside the registry's page range, or
    the registry range starts at page 1 (a deposit that numbers an article's own pages)."""
    token = printed.strip()
    if _LETTER_LOCATOR_RE.search(token) or len(re.sub(r"[^0-9]", "", token)) >= 5:
        return True
    if _ARTICLE_WORD_BEFORE_RE.search(text[max(0, start - 12) : start]):
        return True
    parts = [p.strip() for p in _DASHES.split(after, maxsplit=1)]
    if not all(p.isdigit() for p in parts) or not token.isdigit():
        return True
    if int(parts[0]) == 1 and len(parts) == 2:
        return True
    if len(parts) == 2:
        return not int(parts[0]) <= int(token) <= int(parts[1])
    return False


_TITLE_WORDS_RE: Final = re.compile(r"[^\W_]+")


def _appended_only(printed: str, after: str) -> bool:
    """The registry title is the printed title followed by more words (a subtitle, a label)."""
    a = [w.casefold() for w in _TITLE_WORDS_RE.findall(printed)]
    b = [w.casefold() for w in _TITLE_WORDS_RE.findall(after)]
    return bool(a) and len(b) > len(a) and b[: len(a)] == a


def _inserted_in_capitals(printed: str, like: str) -> bool:
    """Every word of two or more letters that ``like`` holds and ``printed`` does not is
    written in capitals."""
    old = {w.casefold() for w in _TITLE_WORDS_RE.findall(printed)}
    new = [w for w in _TITLE_WORDS_RE.findall(like) if w.casefold() not in old and len(w) > 1]
    letters = [w for w in new if any(ch.isalpha() for ch in w)]
    return bool(letters) and all(w.isupper() for w in letters)


def _first_page(value: str | None) -> str:
    return _fold_number(re.split(r"--|[\u2010-\u2015\u2212-]", value or "", maxsplit=1)[0])


def _registry_pages(v: VerificationResult | None, diffs: Sequence[FieldDiff]) -> str | None:
    """The matched record's pages: a pages difference's value, else the pages comparison's."""
    for d in diffs:
        if d.field == "pages" and d.after is not None:
            return _plain_registry_value(d)
    best = None if v is None else v.best_match
    if best is None:
        return None
    return next((c.right for c in best.comparisons if c.field == "pages" and c.right), None)


def _page_bounds(value: str | None) -> tuple[int, int] | None:
    """First and last page of a plain numeric page or range (``145``, ``145-167``, ``441-5``)."""
    parts = [p.strip() for p in re.split(r"--|[\u2010-\u2015\u2212-]", value or "", maxsplit=1)]
    if not parts or not all(p.isdigit() for p in parts):
        return None
    first = int(parts[0])
    if len(parts) == 1:
        return first, first
    last_text = parts[1]
    if len(last_text) < len(parts[0]):
        last_text = parts[0][: len(parts[0]) - len(last_text)] + last_text
    last = int(last_text)
    return (first, last) if last >= first else None


#: Fewest pages two ranges with different first pages must share to agree
#: (``reflist.pages_overlap@1``): consecutive items of an issue often share their boundary page.
_PAGES_OVERLAP_MIN: Final = 2


def _pages_agree(printed: str | None, registry: str | None) -> bool:
    """Printed and registry pages are the same, share the first page, or share at least
    :data:`_PAGES_OVERLAP_MIN` pages; a range that only touches the other at its first or last
    page (``120-140`` and ``100-120``: the next item of the issue) does not agree."""
    a, b = _page_bounds(printed), _page_bounds(registry)
    if a is None or b is None:
        return False
    return a[0] == b[0] or min(a[1], b[1]) - max(a[0], b[0]) + 1 >= _PAGES_OVERLAP_MIN


def _pinpoint_or_span(printed: str | None, registry: str | None) -> bool:
    """``reflist.pages_inside@1``: the printed range lies strictly inside the registry's range,
    or strictly around it, with neither end page shared (``150-155`` against ``145-167``): a
    pinpoint citation of some pages of the article, or a range that holds more than the article.
    Either is what the author meant to print as often as a slip, so it is not changed."""
    a, b = _page_bounds(printed), _page_bounds(registry)
    if a is None or b is None or a[0] == b[0] or a[1] == b[1]:
        return False
    inside = b[0] < a[0] and a[1] < b[1]
    around = a[0] < b[0] and b[1] < a[1]
    return inside or around


def _record_kind(v: VerificationResult) -> str | None:
    """The kind of the record the locator differences come from (``verdict.record_kind@1``)."""
    return next((t.result for t in v.trace if t.rule == RECORD_KIND_RULE), None)


#: Record kinds whose volume and issue number the journal reference prints.
_VOLUME_KINDS: Final = frozenset({WorkKind.JOURNAL_ARTICLE.value})


def _locator_venue_doubt(record: BibRecord, diff: FieldDiff, v: VerificationResult) -> str | None:
    """``reflist.locator_venue@1``: why a volume, issue or pages change may not be written, or
    ``None``:

    * the record's venue is not the printed one: missing (a record with no container may be a
      conference or chapter version of the work), or not found to be the same name;
    * a volume or issue from a record that is not a journal article: a proceedings paper's or a
      chapter's record usually holds the series' volume (LNCS, SPIE), not the book's own."""
    printed_venue = any(name in record.fields for name in ("journal", "booktitle", "journaltitle"))
    level = _levels(v).get("venue")
    if printed_venue and level not in _LOCATOR_AGREE:
        return _VENUE_UNCONFIRMED
    if diff.field in ("volume", "number"):
        kind = _record_kind(v)
        if kind is not None and kind not in _VOLUME_KINDS:
            return _PART_VOLUME
    return None


def _locator_doubt(
    record: BibRecord, diff: FieldDiff, diffs: Sequence[FieldDiff], v: VerificationResult | None = None
) -> bool:
    """``reflist.locator_doubt@2``: is a change of volume, issue or pages unsafe because the
    reader may have put a value in the wrong field, the span is part of a longer printed
    token, or the identifier may name another item with the same title (an erratum, a
    supplement abstract or a reprint deposited with the article's title, authors and year)?
    True when:

    * (version 2) a pages change where the printed pages are one page (a first page, a pinpoint
      page or an article number: which one is not known) or a range that neither shares its
      first page with the registry's nor overlaps it;
    * (version 2) a volume or issue change while the printed pages and the registry's do not
      agree or overlap, or either is missing (the printed number may then be the page, or the
      record another item);

    * the span is one part of a joined value or a list (:data:`_JOINED_BEFORE_RE`,
      :data:`_JOINED_AFTER_RE`; for pages :data:`_PAGES_BEFORE_RE`, :data:`_PAGES_AFTER_RE`);
    * the registry has a locator the reading lacks (an ``add`` of volume, issue or pages): the
      printed number may be that one (an article number read as the issue);
    * the printed value is the registry's value of another locator, or the registry value is the
      printed value of another locator (a shifted pair: the year deposited as the volume and the
      volume as the issue);
    * a volume would become a year (within one of the reference's year)."""
    text = record.entry_text or ""
    fv = record.fields.get(diff.field)
    if fv is None or fv.text_span is None:
        return True
    printed_pages = record.fields["pages"].value if "pages" in record.fields else None
    registry_pages = _registry_pages(v, diffs)
    if diff.field == "pages":
        if _DASHES.search(printed_pages or "") is None:
            return True
        if not _pages_agree(printed_pages, registry_pages):
            return True
    elif not _pages_agree(printed_pages, registry_pages):
        return True
    start, end = fv.text_span
    before, after_text = text[max(0, start - 3) : start], text[end : end + 4]
    if diff.field == "pages":
        if _PAGES_BEFORE_RE.search(text[max(0, start - 24) : start]) or _PAGES_AFTER_RE.match(
            text[end : end + 12]
        ):
            return True
        if _pinpoint_or_span(printed_pages, registry_pages):
            return True
    elif _JOINED_BEFORE_RE.search(before) or _JOINED_AFTER_RE.match(after_text):
        return True
    if any(d.op is DiffOp.ADD and d.field in _LOCATORS for d in diffs):
        return True

    def norm(name: str, value: str | None) -> str:
        return _first_page(value) if name == "pages" else _fold_number(value)

    printed: dict[str, str] = {n: norm(n, record.fields[n].value) for n in _LOCATORS if n in record.fields}
    registry: dict[str, str] = dict(printed)
    for d in diffs:
        if d.field in _LOCATORS and d.after is not None:
            registry[d.field] = norm(d.field, _plain_registry_value(d))
    mine_printed = printed.get(diff.field, "")
    mine_registry = registry.get(diff.field, "")
    for other in _LOCATORS:
        if other == diff.field:
            continue
        if mine_printed and registry.get(other) == mine_printed:
            return True
        if mine_registry and printed.get(other) == mine_registry:
            return True
    year = record.fields.get("year")
    new = _plain_registry_value(diff) or ""
    if diff.field == "volume" and _YEAR_LIKE_RE.fullmatch(new.strip()) and year is not None:
        y = re.search(r"[0-9]{4}", year.value or "")
        if y is None or abs(int(y.group(0)) - int(new.strip())) <= 1:
            return True
    return False


_VENUE_ADD_FIELDS: Final = frozenset({"journal", "booktitle", "journaltitle"})
#: A web address or a DOI in the text (never a venue).
_LINK_RE: Final = re.compile(r"(?:https?://|www\.|doi:\s*|10\.[0-9]{4,9}/)\S*", re.IGNORECASE)
#: A capitalised word of three letters or more.
_VENUE_WORD_RE: Final = re.compile(r"(?<![\w'\u2019-])[A-Z\u00c0-\u00de][a-z\u00df-\u00ff]{2,}")


def _venue_unread(record: BibRecord) -> bool:
    """After the title, the reference text holds a capitalised word that no field was read from
    (outside web addresses and DOIs): a venue may be printed there."""
    text = record.entry_text or ""
    title = record.fields.get("title")
    if title is None or title.text_span is None:
        return False
    covered = sorted(f.text_span for f in record.fields.values() if f.text_span is not None)
    pos = title.text_span[1]
    for start, end in covered:
        if end <= pos:
            continue
        if start > pos and _VENUE_WORD_RE.search(_LINK_RE.sub(" ", text[pos:start])) is not None:
            return True
        pos = max(pos, end)
    return _VENUE_WORD_RE.search(_LINK_RE.sub(" ", text[pos:])) is not None


def _unread_text(record: BibRecord) -> str:
    """The reference text outside every field read from it, web addresses and DOIs removed."""
    text = record.entry_text or ""
    spans = sorted(f.text_span for f in record.fields.values() if f.text_span is not None)
    out: list[str] = []
    pos = 0
    for start, end in spans:
        if start > pos:
            out.append(text[pos:start])
        pos = max(pos, end)
    out.append(text[pos:])
    return _LINK_RE.sub(" ", " ".join(out))


def _printed_unread(record: BibRecord, diff: FieldDiff) -> bool:
    """``reflist.add_printed@1``: the number a registry would add as the volume or issue is
    printed in the text but was not read into any field (``J. Hydrol. 121, 68-87``): it is
    not missing, so it is not suggested."""
    if diff.op is not DiffOp.ADD or diff.field not in ("volume", "number") or not diff.after:
        return False
    value = _fold_number(_plain_registry_value(diff))
    if not value:
        return False
    return any(
        _fold_number(tok) == value for tok in re.findall(r"(?<![0-9])[0-9]+(?![0-9])", _unread_text(record))
    )


def plan_changes(record: BibRecord, v: VerificationResult | None) -> tuple[Change, ...]:
    """The changes of one reference (module docstring), applied ones and reported ones, in
    field order."""
    if (
        v is None
        or record.source_format is not RecordSourceFormat.TEXT_REFERENCE
        or record.read_tier in (None, ReadTier.UNREADABLE)
        or record.entry_text is None
    ):
        return ()
    diffs = sorted(v.field_differences, key=lambda d: (d.field, d.op.value, d.after or ""))
    if _venue_unread(record):
        # ``reflist.venue_unread@1``: the text prints words after the title that no field was
        # read from, so a venue the registry adds is most likely printed there, unread: it is
        # not suggested as missing
        diffs = [d for d in diffs if not (d.op is DiffOp.ADD and d.field in _VENUE_ADD_FIELDS)]
    diffs = [d for d in diffs if not _printed_unread(record, d)]
    if v.verdict is Verdict.METADATA_MISMATCH:
        return tuple(_only_reported(d, _MISMATCH) for d in diffs)
    if DOI_ONLY_REASON in record.uncertainty.reasons:
        return tuple(_only_reported(d, _DOI_ONLY_STYLE_REPORTED) for d in diffs)
    if record.read_tier is ReadTier.IDENTIFIER_ONLY:
        # partly read: looked up by its DOI, never changed
        return tuple(_only_reported(d, _PARTLY_READ) for d in diffs)
    printed_doi = record.fields.get("doi")
    low_doi = printed_doi is not None and not _confident(printed_doi)
    versions = _version_dois(v)
    if v.verdict is Verdict.ID_POINTS_ELSEWHERE:
        matched = high_identity_match(v) and _anchor(record, v) == "match"
        out: list[Change] = []
        for d in diffs:
            if d.field == "doi" and low_doi:
                out.append(_only_reported(d, _LOW_DOI))
            elif d.field == "doi" and d.after is not None and d.after.casefold() in versions:
                out.append(_only_reported(d, _DOI_VERSION.format(doi=d.after)))
            elif d.field == "doi" and matched and d.op is DiffOp.CHANGE and _from_doi_registry(d, v):
                # ``reflist.doi_elsewhere@2``: the printed DOI leads to a record that disagrees
                # with the reference on title or authors; whether the reference cites the work
                # its title names (a wrong DOI) or mixes two works cannot be told from the
                # text, so the DOI of the matching work is reported, never written in
                out.append(_only_reported(d, _ELSEWHERE_BY_HAND))
            elif d.field == "doi" and matched:
                out.append(_only_reported(d, _ELSEWHERE_UNREGISTERED))
            else:
                out.append(_only_reported(d, _ELSEWHERE_ONLY))
        return tuple(out)
    if v.verdict is not Verdict.VERIFIED_WITH_CORRECTIONS:
        return ()
    other_version = _other_version(v)
    anchor = _anchor(record, v)
    title_differs = any(
        d.field == "title"
        and d.op is DiffOp.CHANGE
        and not titles_differ_only_in_form(d.before, _plain_registry_value(d))
        for d in diffs
    )
    changes: list[Change] = []
    for d in diffs:
        if low_doi:
            changes.append(_only_reported(d, _LOW_DOI))
        elif d.field not in PATCHABLE:
            changes.append(_only_reported(d, _NOT_IN_TEXT))
        elif d.field == "doi" and d.after is not None and d.after.casefold() in versions:
            changes.append(_only_reported(d, _DOI_VERSION.format(doi=d.after)))
        elif other_version and d.field in _VERSION_FIELDS:
            changes.append(_only_reported(d, _OTHER_VERSION))
        elif d.op is DiffOp.ADD and d.field == "doi" and d.after is not None:
            changes.append(_only_reported(d, _DOI_ADD_ONLY))
        elif d.field == "doi" and d.op is not DiffOp.ADD and printed_doi_names_other_work(v):
            changes.append(_only_reported(d, _ELSEWHERE_BY_HAND))
        elif d.field == "doi" and d.basis is not DiffBasis.IDENTIFIER_LOOKUP:
            # ``reflist.search_doi@1``: a DOI found by a search is reported, never written in
            changes.append(_only_reported(d, _SEARCH_DOI))
        elif d.basis is not DiffBasis.IDENTIFIER_LOOKUP and d.field in _SEARCH_NEVER:
            changes.append(_only_reported(d, _SEARCH_LOCATOR))
        elif anchor is None:
            changes.append(_only_reported(d, _UNANCHORED))
        elif d.op is DiffOp.CHANGE and d.field in _LOCATORS and _locator_doubt(record, d, diffs, v):
            changes.append(_only_reported(d, _LOCATOR_DOUBT))
        elif d.op is DiffOp.CHANGE and d.field in _LOCATORS and (why := _locator_venue_doubt(record, d, v)):
            changes.append(_only_reported(d, why))
        elif d.op is DiffOp.CHANGE and d.field in _LOCATORS and title_differs:
            # ``reflist.title_doubt@1``: the record's title differs from the printed one beyond
            # form, so whether the record is the cited item is in doubt; its volume, issue and
            # pages are reported, never written
            changes.append(_only_reported(d, _TITLE_DOUBT))
        elif d.op is DiffOp.CHANGE:
            changes.append(_span_change(record, d, False, ""))
        else:
            changes.append(_only_reported(d, _SUSPECT_FIELD if d.op is DiffOp.ADD else _NOT_IN_TEXT))
    return tuple(changes)


def _doi_form(lists_text: Iterable[str]) -> str:
    """How the list writes DOIs: ``https://doi.org/``, ``doi:`` or ``DOI: ``."""
    joined = "\n".join(lists_text)
    for form in ("https://doi.org/", "http://dx.doi.org/", "https://dx.doi.org/", "doi:", "DOI: ", "DOI:"):
        if form in joined:
            return form
    return "https://doi.org/"


def _patched(record: BibRecord, changes: Sequence[Change], doi_form: str) -> str:
    """The user's own text (``raw_text``: its label, line breaks and every other character)
    with the characters of the applied changes replaced, right to left. A change is applied
    only when its characters were found in the user's text (:func:`_raw_span`)."""
    text = record.raw_text
    located: list[tuple[int, int, str]] = []
    for c in changes:
        if c.applied and c.start is not None and c.end is not None and c.after is not None:
            span = _raw_span(record, c.start, c.end)
            if span is not None:
                located.append((span[0], span[1], c.after))
    for a, b, after in sorted(located, reverse=True):
        text = text[:a] + after + text[b:]
    for c in changes:
        if c.applied and c.op == "add" and c.field == "doi" and c.after is not None:
            body = text.rstrip()
            sep = "" if body.endswith(" ") else " "
            text = f"{body}{sep}{doi_form}{c.after}" + text[len(body) :]
    return text


def _with_changes(record: BibRecord, changes: Sequence[Change]) -> BibRecord:
    """``record`` with the values of ``changes`` (BibTeX-ready: page ranges with ``--``). A
    changed or added field carries the registry evidence it came from (provenance
    ``provider``) at ``high`` confidence; the comment of the entry says which fields came from
    a registry and which are to be reviewed."""
    fields = dict(record.fields)
    identifiers = record.identifiers
    issued = record.issued
    for c in changes:
        value = c.after
        if value is None:
            continue
        stored = value if c.field != "pages" else _DASHES.sub("--", value)
        base = fields.get(c.field)
        provenance = (
            Provenance(kind=ProvenanceKind.PROVIDER, evidence=c.refs)
            if c.refs
            else Provenance(kind=ProvenanceKind.NORMALIZED)
        )
        if base is None:
            fields[c.field] = FieldValue(
                name=c.field, value=stored, raw=stored, provenance=provenance, uncertainty=_REGISTRY_VALUE
            )
        else:
            fields[c.field] = base.model_copy(
                update={
                    "value": stored,
                    "raw": stored,
                    "provenance": provenance,
                    "uncertainty": _REGISTRY_VALUE,
                }
            )
        if c.field == "doi":
            identifiers = identifiers.model_copy(update={"doi": value.casefold()})
        if c.field == "year" and value.isdigit() and issued is not None:
            issued = issued.model_copy(update={"year": int(value)})
    return record.model_copy(
        update={
            "fields": {k: fields[k] for k in sorted(fields)},
            "identifiers": identifiers,
            "issued": issued,
        }
    )


# --------------------------------------------------------------------------------- items
def _registry(candidate_id: str) -> str:
    provider = candidate_id.split(":", 1)[0]
    return REGISTRY_NAMES.get(provider, provider)


def _matched_doi(v: VerificationResult) -> str | None:
    best = v.best_match
    if best is None:
        return None
    cluster = best.work_cluster_id
    return cluster[4:] if cluster.startswith("doi:") else None


def _unreadable_reason(record: BibRecord) -> str:
    reasons = set(record.uncertainty.reasons)
    for code, text in _UNREADABLE_REASONS:
        if code in reasons:
            return text
    return _UNREADABLE_DEFAULT


def _searched(v: VerificationResult) -> str:
    names = sorted(
        {
            REGISTRY_NAMES.get(c.provider, c.provider)
            for c in v.coverage
            if c.requests and c.provider != "doi_ra"
        }
    )
    if not names:
        return "the registries"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _doi_found(v: VerificationResult) -> bool:
    """A registry answered a lookup of the reference's identifier with a record."""
    return any(c.outcome is Outcome.FOUND for c in v.coverage)


def _held_back(v: VerificationResult) -> bool:
    """The policy held back a verdict because the reference was not read reliably (the read-tier
    envelope of VERIFICATION_PROTOCOL.md section 7.3)."""
    return any(
        (t.rule == ENVELOPE_RULE and v.identity_fields_high is False) or t.rule == TEXT_BASIS_RULE
        for t in v.trace
        if "->" in t.result
    )


def _unreliable_reason(record: BibRecord) -> str:
    """The plain-language reason a readable reference was not read reliably."""
    codes = set(record.uncertainty.reasons)
    for name in ("title", "author", "year"):
        fv = record.fields.get(name)
        if fv is not None:
            codes.update(fv.uncertainty.reasons)
    for code in sorted(IDENTITY_UNRELIABLE_REASONS & codes):
        return REASONS[code]
    for fv in record.fields.values():
        codes.update(fv.uncertainty.reasons)
    for code in sorted(READING_UNRELIABLE_REASONS & codes):
        return REASONS[code]
    return "its title, authors, year or other details could not be read clearly"


def _sentence(record: BibRecord, v: VerificationResult | None, changes: Sequence[Change]) -> str:
    if DOI_ONLY_REASON not in record.uncertainty.reasons:
        sentence = _verdict_sentence(record, v, changes)
        if record.read_tier is ReadTier.IDENTIFIER_ONLY and changes:
            return f"{sentence} {_PARTLY_READ_SENTENCE}"
        return sentence
    # a list checked by DOI only: the list's lead says so once (DOI_ONLY_STYLE_NOTE), so each
    # reference says only what happened to it
    if record.read_tier is ReadTier.UNREADABLE:
        what = "It has no DOI" if "doi" not in record.fields else "Its DOI could not be read reliably"
        return f"{what}, so it was not looked up. Check it by hand, or add its DOI and check again."
    return _verdict_sentence(record, v, changes)


def _verdict_sentence(record: BibRecord, v: VerificationResult | None, changes: Sequence[Change]) -> str:
    if record.read_tier is ReadTier.UNREADABLE:
        return (
            f"This reference could not be read reliably ({_unreadable_reason(record)}), so it was not "
            "looked up. Check it by hand, or put it on its own line and check again."
        )
    if v is None:
        return "No result for this reference."
    doi = _matched_doi(v)
    where = _registry(v.best_match.candidate_id) if v.best_match is not None else "the registries"
    verdict = v.verdict
    if verdict is Verdict.VERIFIED:
        return f"Found in {where}" + (f" ({doi})." if doi else ".")
    if verdict is Verdict.VERIFIED_WITH_CORRECTIONS:
        n = len(v.field_differences)
        differ = "detail differs" if n == 1 else "details differ"
        return f"Found in {where}" + (f" ({doi})" if doi else "") + f"; {n} {differ}."
    if verdict is Verdict.METADATA_MISMATCH:
        fields = sorted({_FIELD_NAMES.get(d.field, d.field) for d in v.field_differences})
        what = (
            ", ".join(fields[:-1]) + " and " + fields[-1] if len(fields) > 1 else "".join(fields) or "details"
        )
        verb = "differs" if len(fields) == 1 else "differ"
        return f"A matching work exists in {where}, but its {what} {verb}. Compare before changing."
    if verdict is Verdict.ID_POINTS_ELSEWHERE:
        printed = record.field_value("doi")
        text = (
            f"The DOI {printed} belongs to another work."
            if printed
            else "Its identifier belongs to another work."
        )
        found = next(
            (
                c
                for c in changes
                if c.field == "doi" and c.op == "change" and c.after and c.note == _ELSEWHERE_BY_HAND
            ),
            None,
        )
        if found is not None:
            text += (
                f" The work that matches its title and authors has the DOI {found.after}, but the "
                "reference may combine two works, so its DOI is not changed: compare by hand."
            )
        return text
    if verdict is Verdict.IDENTIFIER_CONFLICT:
        return "Its identifiers point to different works."
    if verdict is Verdict.HYBRID_SUSPECTED:
        return "Its details match two different works."
    if verdict is Verdict.AMBIGUOUS:
        return "Several works match equally well; add the DOI or the full title to decide."
    unlinked = next((t for t in v.trace if t.rule == TEXT_SEARCH_IDENTITY_RULE), None)
    if verdict is Verdict.UNVERIFIED and unlinked is not None:
        fields = sorted({_FIELD_NAMES.get(f, f) for f in unlinked.detail.partition(": ")[2].split(",") if f})
        what = ", ".join(fields[:-1]) + " and " + fields[-1] if len(fields) > 1 else "".join(fields)
        return (
            f"A similar work was found in {_registry(unlinked.detail.partition(':')[0])}, but its {what} "
            f"{'differs' if len(fields) == 1 else 'differ'}: it may be another work or another version, "
            "so it was not used and nothing was changed. Check by hand, or add the DOI and check again."
        )
    if verdict is Verdict.UNVERIFIED and record.read_tier is ReadTier.READABLE and _held_back(v):
        return (
            f"This reference could not be read reliably ({_unreliable_reason(record)}), so it was not "
            "compared with the registry records found for it, and nothing in it was changed. "
            "Check it by hand."
        )
    if (
        verdict is Verdict.UNVERIFIED
        and record.read_tier is ReadTier.IDENTIFIER_ONLY
        and DOI_ONLY_REASON in record.uncertainty.reasons
    ):
        return "Check by hand that the DOI belongs to this reference."
    if verdict is Verdict.UNVERIFIED and record.read_tier is ReadTier.IDENTIFIER_ONLY and _doi_found(v):
        return (
            "Its DOI leads to a registry record, but this reference could not be read well enough to compare "
            "it with that record. Check by hand that the DOI belongs to this reference."
        )
    if verdict is Verdict.UNVERIFIED:
        return (
            f"Not found in {_searched(v)}. This alone does not mean it is not real: books, reports and very "
            "new papers are often missing."
        )
    if verdict is Verdict.UNRESOLVED:
        return "Not enough registries answered to decide. Run the check again later."
    if verdict is Verdict.LIKELY_FABRICATED:
        return (
            f"Not found in {_searched(v)}, and independent signals say it does not exist. "
            "Check where this reference came from."
        )
    return "Not checked: no registry was consulted for it."


def _status(v: VerificationResult | None) -> str | None:
    if v is None:
        return None
    note = _RETRACTION_NOTES.get(v.retraction.status)
    if note is None:
        return None
    years = sorted({n.date.year for n in v.retraction.notices if n.date is not None})
    links = sorted({n.notice_doi for n in v.retraction.notices if n.notice_doi})
    text = f"{note} ({years[0]})" if years else note
    return f"{text}, notice doi:{links[0]}" if links else text


def _links(
    v: VerificationResult | None, changes: Sequence[Change], issues: Sequence[Issue]
) -> tuple[tuple[str, str], ...]:
    out: dict[str, str] = {}
    if v is not None:
        doi = _matched_doi(v)
        if doi:
            out[f"https://doi.org/{doi}"] = f"doi:{doi}"
    evidence: set[str] = set()
    for c in changes:
        evidence.update(c.evidence)
    for issue in issues:
        evidence.update(e.evidence_id for e in issue.evidence)
    for eid in sorted(evidence):
        out[f"evidence:{eid}"] = f"evidence {eid[:12]}"
    return tuple(out.items())


def _style_diagnostic(diagnostics: Sequence[Diagnostic], artifact_id: str) -> Diagnostic | None:
    for d in diagnostics:
        if d.code == "reflist.style" and d.location is not None and d.location.artifact_id == artifact_id:
            return d
    return None


def style_of_list(diagnostics: Sequence[Diagnostic], artifact_id: str) -> tuple[str | None, str, str]:
    """``(grammar style, source, confidence)`` of a list from its ``reflist.style`` diagnostic."""
    d = _style_diagnostic(diagnostics, artifact_id)
    if d is None:
        return None, "detected", "low"
    return d.args.get("style"), d.args.get("source", "detected"), d.args.get("confidence", "low")


def reference_lists(report: Report) -> tuple[ReferenceList, ...]:
    """One :class:`ReferenceList` per list input of the run (module docstring)."""
    result = report.result
    records = sorted(
        (r for r in result.records if r.source_format is RecordSourceFormat.TEXT_REFERENCE),
        key=lambda r: record_sort_key(r.record_id),
    )
    if not records:
        return ()
    verifications = {v.record_id: v for v in result.verifications}
    issues: dict[str, list[Issue]] = {}
    for issue in result.issues:
        if issue.record_id is not None and not issue.suppressions and issue.severity is not Severity.OFF:
            issues.setdefault(issue.record_id, []).append(issue)
    paths = {a.artifact_id: a.path for a in report.manifest.inputs}
    by_artifact: dict[str, list[BibRecord]] = {}
    for r in records:
        by_artifact.setdefault(r.artifact_id, []).append(r)
    out: list[ReferenceList] = []
    for artifact_id in sorted(by_artifact, key=lambda a: (paths.get(a, ""), a)):
        recs = by_artifact[artifact_id]
        style, source, confidence = style_of_list(result.diagnostics, artifact_id)
        doi_form = _doi_form(r.raw_text for r in recs)
        items: list[ListItem] = []
        for number, record in enumerate(recs, start=1):
            v = verifications.get(record.record_id)
            changes = plan_changes(record, v)
            corrected = _patched(record, changes, doi_form) if any(c.applied for c in changes) else None
            own = sorted(issues.get(record.record_id, ()), key=lambda i: (i.rule_id, i.message))
            unreadable = record.read_tier is ReadTier.UNREADABLE
            verdict = v.verdict if v is not None else Verdict.NOT_CHECKED
            doi_only = DOI_ONLY_REASON in record.uncertainty.reasons
            if unreadable:
                label = NO_DOI_LABEL if doi_only and "doi" not in record.fields else UNREADABLE_LABEL
            else:
                label = PLAIN_LABEL[verdict]
            if record.read_tier is ReadTier.IDENTIFIER_ONLY and not unreadable:
                label = f"{label} ({BY_DOI_NOTE if doi_only else DOI_ONLY_NOTE})"
            items.append(
                ListItem(
                    number=number,
                    record=record,
                    verification=v,
                    label=label,
                    tone="neutral" if unreadable else PLAIN_TONE[verdict],
                    technical=verdict.value,
                    sentence=_sentence(record, v, changes),
                    changes=changes,
                    corrected=corrected,
                    rule_ids=tuple(sorted({i.rule_id for i in own})),
                    issues=tuple(own),
                    links=_links(v, changes, own),
                    status=_status(v),
                    read_tier=record.read_tier or ReadTier.UNREADABLE,
                )
            )
        name = STYLE_NAMES.get(style or "", "Not recognised") if style else "Not recognised"
        out.append(
            ReferenceList(
                artifact_id=artifact_id,
                path=paths.get(artifact_id, artifact_id[:16]),
                style=style,
                style_name=name,
                style_source=source,
                style_confidence=confidence,
                items=tuple(items),
            )
        )
    return tuple(out)


# --------------------------------------------------------------------------------- files
def _separators(items: Sequence[ListItem]) -> list[str]:
    """The text between references: a blank line where the list had one, else a line end."""
    seps: list[str] = []
    for prev, item in itertools.pairwise(items):
        a = prev.record.location.end_line or prev.record.location.line
        b = item.record.location.line
        seps.append("\n\n" if a is not None and b is not None and b > a + 1 else "\n")
    return seps


def corrected_text(rl: ReferenceList, skip: Iterable[str] = ()) -> str:
    """The corrected list (module docstring). References whose record id is in ``skip`` keep
    the user's text (a change left out). UTF-8 text with LF line ends, ending with one."""
    left_out = frozenset(skip)
    parts: list[str] = []
    seps = _separators(rl.items)
    for i, item in enumerate(rl.items):
        text = (
            item.corrected
            if item.corrected is not None and item.record.record_id not in left_out
            else item.text
        )
        parts.append(text.rstrip("\n"))
        if i < len(seps):
            parts.append(seps[i])
    out = "".join(parts)
    return out + "\n" if out else out


def problems_text(rl: ReferenceList) -> str:
    """The references that need attention with their result and changes (to send to a
    co-author): plain text, control characters shown as codes."""
    out: list[str] = []
    for item in rl.items:
        if not item.needs_attention:
            continue
        head = " ".join(item.text.split())
        if not item.record.label:
            head = f"{item.number}. {head}"
        lines = [escape_controls(head), f"   {item.label}: {item.sentence}"]
        if item.status:
            lines.append(f"   Status: {item.status}")
        lines += [f"   {'Review' if c.review else 'Changed'}: {c.describe()}" for c in item.applied]
        lines += [f"   Not changed: {c.describe()} ({c.note})" for c in item.reported]
        out.append("\n".join(lines))
    if not out:
        return "No reference of the list needs attention.\n"
    if rl.doi_only:
        out.insert(0, DOI_ONLY_STYLE_NOTE)
    return "\n\n".join(out) + "\n"


def _indent(lines: Iterable[str]) -> list[str]:
    return ["   " + escape_controls(line) for line in lines]


def annotated_text(lists: Sequence[ReferenceList], report: Report) -> str:
    """Every reference followed by its result, changes, findings and evidence (plain text)."""
    out = [
        "CiteProof reference list check",
        f"Run result {report.manifest.result_hash}, as of {report.manifest.as_of_date}.",
        "Results come from registry records; a reference marked 'Review' was changed and should be "
        "looked at.",
    ]
    for rl in lists:
        out += ["", f"List: {escape_controls(rl.path)}", rl.style_line, rl.summary, rl.mode_note]
        for item in rl.items:
            out.append("")
            first, *rest = item.text.split("\n")
            out.append(
                f"{item.number}. " + escape_controls(first)
                if not item.record.label
                else escape_controls(first)
            )
            out += _indent(rest)
            detail = [f"Result: {item.label} [{item.technical}]", item.sentence]
            if item.status:
                detail.append(f"Status: {item.status}")
            for c in item.applied:
                tag = "Review" if c.review else "Changed"
                detail.append(f"{tag}: {c.describe()}" + (f" ({c.note})" if c.note else ""))
            for c in item.reported:
                detail.append(f"Not changed: {c.describe()} ({c.note})")
            if item.corrected is not None:
                detail.append(f"Corrected: {item.corrected}")
            for issue in item.issues:
                detail.append(f"{issue.rule_id} ({issue.severity.value}): {issue.message}")
            for href, text in item.links:
                detail.append(f"Evidence: {href if href.startswith('http') else text}")
            out += _indent(detail)
    return "\n".join(out) + "\n"


def _change_json(c: Change) -> dict[str, object]:
    return {
        "field": c.field,
        "op": c.op,
        "before": c.before,
        "after": c.after,
        "applied": c.applied,
        "review": c.review,
        "note": c.note,
        "span": [c.start, c.end] if c.start is not None else None,
        "basis": c.basis,
        "evidence_ids": list(c.evidence),
    }


def reference_list_json(lists: Sequence[ReferenceList], report: Report) -> bytes:
    """``reference-list.json``: every list with its references, results and changes."""
    m = report.manifest
    doc = {
        "format": JSON_FORMAT,
        "version": _EXPORT_VERSION,
        "provenance": {"as_of_date": m.as_of_date, "result_hash": m.result_hash, "command": m.command},
        "lists": [
            {
                "path": rl.path,
                "artifact_id": rl.artifact_id,
                "style": {
                    "id": rl.style,
                    "name": rl.style_name,
                    "source": rl.style_source,
                    "confidence": rl.style_confidence,
                },
                "corrected_note": rl.mode_note,
                "counts": rl.counts,
                "references": [
                    {
                        "number": item.number,
                        "record_id": item.record.record_id,
                        "label": item.record.label,
                        "lines": [item.record.location.line, item.record.location.end_line],
                        "text": item.text,
                        "read_tier": item.read_tier.value,
                        "verdict": item.technical,
                        "result": item.label,
                        "sentence": item.sentence,
                        "status": item.status,
                        "rule_ids": list(item.rule_ids),
                        "links": [href for href, _ in item.links],
                        "corrected": item.corrected,
                        "review": item.review,
                        "changes": [_change_json(c) for c in item.changes],
                    }
                    for item in rl.items
                ],
            }
            for rl in lists
        ],
    }
    return escape_json_bytes(canonical_dumps(doc))


_CSV_COLUMNS: Final = (
    "list",
    "number",
    "lines",
    "record_id",
    "read_tier",
    "verdict",
    "result",
    "status",
    "rule_ids",
    "changes",
    "review",
    "evidence",
    "reference",
    "corrected",
)


class _Sink:
    """Text sink for ``csv.writer`` (the written pieces, in memory)."""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def write(self, text: str) -> int:
        self._parts.append(text)
        return len(text)

    def getvalue(self) -> str:
        return "".join(self._parts)


def reference_list_csv(lists: Sequence[ReferenceList], report: Report) -> bytes:
    """``reference-list.csv``: one row per reference (same header and cell rules as the CSV
    tables: formula guard, control characters shown as codes)."""
    buf = _Sink()
    buf.write("# citeproof reference-list layout 1\r\n")
    for key, value in manifest_header(report.manifest):
        buf.write(f"# {key}: {value}\r\n")
    writer = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL, strict=True)
    writer.writerow(_CSV_COLUMNS)

    def cell(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, int):
            return str(value)
        return formula_guard(escape_controls(str(value)))

    for rl in lists:
        for item in rl.items:
            row = (
                rl.path,
                item.number,
                item.lines,
                item.record.record_id,
                item.read_tier.value,
                item.technical,
                item.label,
                item.status,
                " ".join(item.rule_ids),
                "; ".join(c.describe() for c in item.applied),
                "yes" if item.review else "",
                " ".join(href for href, _ in item.links),
                item.text,
                item.corrected,
            )
            writer.writerow([cell(v) for v in row])
    return buf.getvalue().encode("utf-8")


def _bib_notes(rl: ReferenceList) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = {}
    for item in rl.items:
        lines = [f"result: {item.label} ({item.technical})"]
        if item.read_tier is ReadTier.UNREADABLE:
            lines.append(
                f"not read reliably: {_unreadable_reason(item.record)}; the fields are the text as read"
            )
        for c in item.applied:
            sources = sorted({REGISTRY_NAMES.get(r.provider, r.provider) for r in c.refs})
            origin = f" (value from {', '.join(sources)})" if sources else ""
            lines.append(("review " if c.review else "changed ") + c.describe() + origin)
        notes[item.record.record_id] = lines
    return notes


def export_files(report: Report) -> dict[str, bytes]:
    """The files of the ``reflist`` report format; none when the run read no list."""
    lists = reference_lists(report)
    if not lists:
        return {}
    files: dict[str, bytes] = {
        ANNOTATED_FILE: annotated_text(lists, report).encode("utf-8"),
        JSON_FILE: reference_list_json(lists, report),
        CSV_FILE: reference_list_csv(lists, report),
    }
    stems = _stems(lists)
    for rl, stem in zip(lists, stems, strict=True):
        files[_name(stem, CORRECTED_FILE)] = corrected_text(rl).encode("utf-8")
        records = []
        for item in rl.items:
            applied = item.applied
            records.append(_with_changes(item.record, applied) if applied else item.record)
        files[_name(stem, BIB_FILE)] = reference_list_bib(report, records, _bib_notes(rl))
    return dict(sorted(files.items()))


def list_file_names(lists: Sequence[ReferenceList]) -> list[tuple[str, str, str]]:
    """``(corrected list, annotated list, .bib)`` file names of each list, as :func:`export_files`
    writes them."""
    return [(_name(stem, CORRECTED_FILE), ANNOTATED_FILE, _name(stem, BIB_FILE)) for stem in _stems(lists)]


def _stems(lists: Sequence[ReferenceList]) -> list[str | None]:
    if len(lists) == 1:
        return [None]
    stems: list[str | None] = []
    used: set[str] = set()
    for rl in lists:
        base = re.sub(r"[^A-Za-z0-9_.-]+", "-", rl.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]) or "list"
        stem, n = base, 1
        while stem in used:
            n += 1
            stem = f"{base}-{n}"
        used.add(stem)
        stems.append(stem)
    return stems


def _name(stem: str | None, name: str) -> str:
    return name if stem is None else f"{stem}.{name}"
