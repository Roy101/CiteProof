# Typographic apostrophes are part of the venue grammar here.
# ruff: noqa: RUF001
"""Inconsistent venue abbreviation usage across the bibliography (full vs abbreviated forms of the
same venue).

The venue of an entry is its ``journal`` (``journaltitle``) when the entry is a journal
article, or its ``booktitle`` when the entry is a part of a book or proceedings (inherited
values included), decoded. Other entry types have no venue here: a ``journal`` field of a
``@misc``, ``@book`` or ``@techreport`` is not printed by the standard styles, and a printed
reference of such a type whose venue was read from the printed text names a publisher or an
institution, not a venue (``WORLD SCIENTIFIC``, ``RFC Editor, Tech. Rep.``). A venue read
from a printed reference with less than high confidence is not used either: the field
boundary is uncertain, so the text may hold the authors or the title of a neighbouring
reference; nor is the venue of a printed reference that is itself read with low confidence
(text of two references interleaved, numbering gaps). The one exception is the abbreviation
mix, which also takes a venue whose only
uncertainty is a hyphen at a line break (``dehyphenation_ambiguous``): that does not change
whether the venue is abbreviated, while it can create a spurious written variant.
Preprint servers (``arXiv``, ``CoRR``, ``bioRxiv``, ...) are not venues here.

**Form of a venue** (:func:`venue_form`):

* ``abbreviated`` when the packaged abbreviation lists name it as an abbreviation (and not as
  a full title), when a capitalized word ends in a full stop (``J.``, ``Trans.``, ``Proc.``),
  when a word is shortened with an apostrophe (``Int'l``; an elision such as ``L'annuaire`` is
  not), or when every remaining word is an acronym written in capitals only (``CVPR 2020``,
  ``IEEE TPAMI``; ``NeuroImage`` is a name, not an acronym);
* ``full`` when the lists name it as a full title with a different abbreviation, or when it
  has at least two words and none of the marks above;
* undetermined (``None``) for a single ordinary word (``Nature``, ``Lingua``), which reads
  the same in both forms, even when a list names it as the abbreviation of a longer title.

**Abbreviation mix** (``DocumentFacts.venue_abbreviation_mix``, rule CP-CONS-001): distinct
venues (by venue key) are counted per form; when both forms occur, the more frequent one
prevails and every venue written in the other form is reported. On a tie no form prevails and
nothing is reported. The fact items are ``'<venue>|<form>|<prevailing>'``
(:func:`abbreviation_mix_item`), so the check can state all three.

**Name variants** (stage finding ``consistency.venue_name_variants``, CP-CONS-007): the same
venue written in different ways. Two written venues are the same venue when the entries share
an ISSN, or when :func:`citeproof.core.normalize.venues.venues_equivalent` holds (same key,
an abbreviation pair of the packaged lists, the same core words, or an acronym of the other).
Venues are clustered only when every pair of the cluster is equivalent, so an acronym never
chains two different venues together. Forms that differ only in years, ordinals, volume
numbers, LaTeX markup or white space are the same form.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.consistency.coverage import display_key
from citeproof.core.normalize.titles import TitleSource
from citeproof.core.normalize.venues import (
    BOILERPLATE_TOKENS,
    ORDINAL_WORDS,
    VenueIndex,
    is_preprint_venue,
    venue_key,
    venues_equivalent,
)
from citeproof.model.enums import Confidence
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import SubFinding

__all__ = [
    "VENUE_FIELDS",
    "VENUE_NAME_VARIANTS",
    "VenueForm",
    "abbreviation_mix_item",
    "split_abbreviation_mix_item",
    "venue_abbreviation_mix",
    "venue_form",
    "venue_name_variants",
    "venue_of",
    "written_venue_form",
]

#: Stage-finding code of CP-CONS-007.
VENUE_NAME_VARIANTS: Final = "consistency.venue_name_variants"
#: Fields holding the venue, in order of preference.
VENUE_FIELDS: Final[tuple[str, ...]] = ("journal", "journaltitle", "booktitle")

#: Entry types whose venue is the journal, and the fields holding it.
_JOURNAL_TYPES: Final = frozenset({"article", "periodical", "suppperiodical"})
_JOURNAL_FIELDS: Final[tuple[str, ...]] = ("journal", "journaltitle")
#: Entry types whose venue is the containing book or proceedings, and the field holding it.
_CONTAINER_TYPES: Final = frozenset(
    {"inproceedings", "conference", "incollection", "inbook", "inreference", "suppbook", "suppcollection"}
)
_CONTAINER_FIELDS: Final[tuple[str, ...]] = ("booktitle",)

VenueForm = Literal["abbreviated", "full"]
_FORM_TEXT: Final[dict[str, str]] = {"abbreviated": "abbreviated", "full": "in full"}

_WORD_RE: Final = re.compile(r"[^\s/]+")
#: A shortened word: a capitalized stem of at most 12 letters and a full stop (``J.``,
#: ``Trans.``). A lower-case word before a full stop ends a sentence (``... fiction. sho``).
_DOTTED_RE: Final = re.compile(r"^[^\W\d_]{1,12}\.$")
#: A contraction with an apostrophe: at least two letters, the apostrophe and at most two
#: letters (``Int'l``, ``Nat'l``, ``Ass'n``). An elided article or preposition (``L'annuaire``,
#: ``d'Informatique``, ``dell'Università``) is not an abbreviation.
_APOSTROPHE_RE: Final = re.compile(r"^[^\W\d_]{2,}['’][^\W\d_]{1,2}$")
_NUMBER_RE: Final = re.compile(r"^(?:\d+(?:st|nd|rd|th)?|['’]\d\d)$", re.IGNORECASE)
_DETAIL_LIMIT: Final = 6


def _plain_word(text: str) -> bool:
    """A single ordinary word: a capital and lower-case letters (``Lingua``, ``Nature``). It
    reads the same in both forms, whatever the abbreviation lists say."""
    return text.isalpha() and text[:1].isupper() and (len(text) == 1 or text[1:].islower())


def _dotted(word: str) -> bool:
    return _DOTTED_RE.match(word) is not None and word[:1].isupper()


def venue_of(record: BibRecord, *, line_break_hyphen_ok: bool = False) -> str | None:
    """The decoded venue of an entry (whitespace collapsed, NFC), or ``None`` (see the module
    docstring: only journal articles and parts of books or proceedings have one, and only when
    the field was read with at least high confidence; with ``line_break_hyphen_ok`` also a
    venue whose only uncertainty is a hyphen at a line break)."""
    if record.uncertainty.confidence.rank < Confidence.MEDIUM.rank:
        return None  # the record itself is unreliable (interleaved or mis-split text)
    if record.entry_type in _JOURNAL_TYPES:
        names: tuple[str, ...] = _JOURNAL_FIELDS
    elif record.entry_type in _CONTAINER_TYPES:
        names = _CONTAINER_FIELDS
    else:
        return None
    for name in names:
        fv = record.fields.get(name) or record.inherited.get(name)
        if fv is None or not fv.value or not fv.value.strip():
            continue
        unc = fv.uncertainty
        hyphen_only = (
            line_break_hyphen_ok
            and unc.confidence is Confidence.MEDIUM
            and set(unc.reasons) == {"dehyphenation_ambiguous"}
        )
        if unc.confidence.rank < Confidence.HIGH.rank and not hyphen_only:
            return None
        return unicodedata.normalize("NFC", " ".join(fv.value.split()))
    return None


def _is_acronym(word: str) -> bool:
    """At least two letters, all upper case (``IEEE``, ``TPAMI``, ``CVPR``). A word with
    capitals inside lower-case letters (``NeuroImage``, ``NeurIPS``) is a name, not an
    acronym."""
    letters = [c for c in word if c.isalpha()]
    return len(letters) >= 2 and all(c.isupper() for c in letters)


def venue_form(text: str, index: VenueIndex | None = None) -> VenueForm | None:
    """The form a venue is written in (see the module docstring)."""
    if _plain_word(text.strip()):
        return None
    if index is not None:
        if index.is_known_abbreviation(text) and not index.abbreviations_of(text):
            return "abbreviated"
        if any(
            fold != venue_key(text, TitleSource.PLAIN) for fold in map(_key, index.abbreviations_of(text))
        ):
            return "full"
    words = [w.strip("(),;:") for w in _WORD_RE.findall(text)]
    words = [w for w in words if w and not _NUMBER_RE.match(w)]
    if any(_dotted(w) or _APOSTROPHE_RE.match(w) for w in words):
        return "abbreviated"
    content = [
        w for w in words if w.casefold() not in BOILERPLATE_TOKENS and w.casefold() not in ORDINAL_WORDS
    ]
    if content and all(_is_acronym(w) for w in content):
        return "abbreviated"
    if len(content) >= 2:
        return "full"
    return None


def _key(text: str) -> str:
    return venue_key(text, TitleSource.PLAIN)


def abbreviation_mix_item(venue: str, form: str, prevailing: str) -> str:
    """The fact item ``'<venue>|<form>|<prevailing>'`` (forms as worded in messages)."""
    return f"{venue}|{form}|{prevailing}"


def split_abbreviation_mix_item(item: str) -> tuple[str, str, str]:
    """``(venue, form, prevailing)`` of a fact item (the venue may contain ``|``)."""
    parts = item.rsplit("|", 2)
    if len(parts) != 3:
        return item, "", ""
    return parts[0], parts[1], parts[2]


@dataclass(frozen=True, slots=True)
class _Venue:
    text: str
    key: str
    entries: list[str]
    issns: set[str]


def _venues(records: Sequence[BibRecord], *, line_break_hyphen_ok: bool = False) -> list[_Venue]:
    """Distinct written venues (by decoded text), in first-use order."""
    out: dict[str, _Venue] = {}
    for r in records:
        text = venue_of(r, line_break_hyphen_ok=line_break_hyphen_ok)
        if text is None or is_preprint_venue(text, TitleSource.PLAIN):
            continue
        key = _key(text)
        if not key:
            continue
        v = out.setdefault(text, _Venue(text=text, key=key, entries=[], issns=set()))
        entry = display_key(r)
        if entry not in v.entries:
            v.entries.append(entry)
        v.issns.update(r.identifiers.issn)
    return list(out.values())


def venue_abbreviation_mix(records: Sequence[BibRecord], index: VenueIndex | None = None) -> tuple[str, ...]:
    """CP-CONS-001 fact items (sorted), empty when the bibliography is consistent."""
    by_key: dict[str, tuple[str, VenueForm]] = {}
    for v in _venues(records, line_break_hyphen_ok=True):
        form = venue_form(v.text, index)
        if form is not None and v.key not in by_key:
            by_key[v.key] = (v.text, form)
    forms = list(by_key.values())
    n_abbr = sum(1 for _, f in forms if f == "abbreviated")
    n_full = len(forms) - n_abbr
    if not n_abbr or not n_full:
        return ()
    if n_abbr == n_full:
        return ()  # no form prevails: neither side is the inconsistent one
    prevailing: VenueForm = "abbreviated" if n_abbr > n_full else "full"
    return tuple(
        sorted(
            abbreviation_mix_item(text, _FORM_TEXT[form], _FORM_TEXT[prevailing])
            for text, form in forms
            if form != prevailing
        )
    )


# -- name variants ------------------------------------------------------------------------------------


def written_venue_form(text: str) -> str:
    """The written form of a venue for comparison: years, ordinals, numbers and apostrophe years
    removed, white space collapsed (case and punctuation kept)."""
    words = [w for w in text.split() if not _NUMBER_RE.match(w.strip("(),;:"))]
    words = [w for w in words if w.casefold().strip("(),;:") not in ORDINAL_WORDS]
    return " ".join(words).strip(" ,;:")


def _same_venue(a: _Venue, b: _Venue, index: VenueIndex | None) -> bool:
    if a.issns & b.issns:
        return True
    if a.issns and b.issns:
        return False  # both state their ISSNs and none is shared: different venues
    return venues_equivalent(
        a.text, b.text, source_a=TitleSource.PLAIN, source_b=TitleSource.PLAIN, index=index
    ).equivalent


def venue_name_variants(
    records: Sequence[BibRecord], index: VenueIndex | None = None
) -> tuple[SubFinding, ...]:
    """CP-CONS-007 findings (sorted by discriminator)."""
    # merge written venues that share a comparison form
    by_form: dict[str, _Venue] = {}
    for v in _venues(records):
        form = written_venue_form(v.text) or v.text
        if form in by_form:
            target = by_form[form]
            target.entries.extend(e for e in v.entries if e not in target.entries)
            target.issns.update(v.issns)
        else:
            by_form[form] = _Venue(text=form, key=v.key, entries=list(v.entries), issns=set(v.issns))
    venues = list(by_form.values())
    n = len(venues)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    same: dict[tuple[int, int], bool] = {}
    for i in range(n):
        for j in range(i + 1, n):
            eq = _same_venue(venues[i], venues[j], index)
            same[(i, j)] = eq
            if eq:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    clusters: dict[int, list[int]] = {}
    for i in range(n):
        clusters.setdefault(find(i), []).append(i)
    findings: dict[str, SubFinding] = {}
    for members in clusters.values():
        if len(members) < 2:
            continue
        if not all(same[(a, b)] for k, a in enumerate(members) for b in members[k + 1 :]):
            continue  # not every pair is the same venue: ambiguous, never chained
        texts = sorted(members, key=lambda i: venues[i].text)
        identity = min(_key(venues[i].text) or venues[i].key for i in members)
        detail = "; ".join(
            f"'{venues[i].text}' ({', '.join(venues[i].entries[:_DETAIL_LIMIT])}"
            f"{', ...' if len(venues[i].entries) > _DETAIL_LIMIT else ''})"
            for i in texts
        )
        findings.setdefault(
            identity,
            SubFinding(
                discriminator=identity, original=venues[texts[0]].text, message_args={"detail": detail}
            ),
        )
    return tuple(findings[k] for k in sorted(findings))
