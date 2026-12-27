"""Versioned field comparators (VERIFICATION_PROTOCOL.md section 10.2) over normalized work views.

A :class:`WorkView` is the comparison view of one side: the entry (built from a
:class:`~citeproof.model.record.BibRecord` by :func:`entry_view`) or a provider record (built by
:func:`record_view`). Both sides use the same normalization (section 8), so every comparator is
a pure function of two views and is symmetric where its definition is symmetric.

Comparators and their agreement levels:

* ``identifier.same@1``: ``same`` when a DOI reading or the arXiv base id of one side equals one
  of the other's (a ``10.48550/arxiv.<id>`` DOI and the arXiv id ``<id>`` are one identifier),
  otherwise ``missing``. A *different* identifier is never a weight (it is the constraint
  ``identifier.conflict@1``).
* ``title.indel_ratio@1``: ``rapidfuzz.fuzz.ratio`` (normalized Indel similarity, no processor)
  on the title keys, divided by 100, rounded to 6 decimals, maximized over the title variants.
  ``exact`` when two keys are equal; ``near`` / ``similar`` at the inclusive thresholds
  ``title_near`` / ``title_similar``; else ``diff``. ``token_set_ratio`` and Jaro-Winkler are
  never used for titles (docs/research/11 section 1.3).
* ``authors.family_sequence@2``: over the family keys (section 8.2, :class:`FamilyKeys`). Two
  families are compatible when a family key of one (primary or alternate) equals a family key
  of the other, or when the swapped-order key of one equals a family key of the other and the
  initials of the name's other word fit the other person's given initials (section 8.2 step
  6); two swapped-order keys never make a match (they are the two given names). ``all_family``: the
  lists are compatible family by family over their full length (equal lengths), or over the
  shorter length when either list is truncated; ``first_family``: the first families are
  compatible; ``some_overlap``: the greedy overlap count (section 8.2 step 7, on families) is at
  least 1; ``none`` otherwise.
* ``year.distance@1``: ``exact`` / ``pm1`` / ``diff`` on ``min |x - y|`` over both year sets
  (section 8.6).
* ``venue.equivalence@1``: ``same`` when the venues are equivalent (section 8.3), else ``diff``.
* ``pages.first_last@1``: ``same`` when the first pages are equal and the last pages are equal
  or one is absent, or the article numbers are equal; ``diff`` otherwise.

A value missing on either side gives the level ``missing`` (weight 0, rule A9): a provider value
that is absent or malformed never counts as a disagreement.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from typing import Final

from rapidfuzz import fuzz

from citeproof.config.models import MatchingConfig
from citeproof.core.normalize.dates import entry_issued
from citeproof.core.normalize.identifiers import arxiv_from_doi, extract_identifiers
from citeproof.core.normalize.names import (
    KeyKind,
    authors_comparable,
    fold_name,
    initials,
    name_keys,
    parse_name_list,
)
from citeproof.core.normalize.pages import Pages, pages_equal, parse_pages
from citeproof.core.normalize.records import expand_raw
from citeproof.core.normalize.titles import TitleSource, and_key, normalize_title
from citeproof.core.normalize.venues import (
    NormalizedVenue,
    VenueIndex,
    normalize_venue,
    venues_core_subset,
    venues_equivalent,
)
from citeproof.model.base import Millibits
from citeproof.model.enums import Confidence, IdentifierType, ReadTier, WorkKind
from citeproof.model.fields import Alternative, FieldValue
from citeproof.model.identifiers import PATTERNS, Identifier
from citeproof.model.matching import FieldComparison
from citeproof.model.person import Person
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord

__all__ = [
    "AUTHORS_COMPARATOR",
    "COMPARATOR_IDS",
    "FIELD_ORDER",
    "FRAGMENT_FLAG",
    "IDENTIFIER_COMPARATOR",
    "MISSING",
    "PAGES_COMPARATOR",
    "TITLE_COMPARATOR",
    "UNCERTAIN",
    "VENUE_COMPARATOR",
    "YEAR_COMPARATOR",
    "FamilyKeys",
    "Level",
    "WorkView",
    "compare_all",
    "compare_authors",
    "compare_identifier",
    "compare_pages",
    "compare_title",
    "compare_venue",
    "compare_year",
    "entry_view",
    "families_compatible",
    "families_may_agree",
    "family_overlap",
    "first_author_similarity",
    "identifier_key",
    "level_of_title",
    "names_comparable_views",
    "person_family_keys",
    "record_view",
    "swapped_name_fits",
    "swapped_name_view",
    "text_script",
    "title_similarity",
    "titles_comparable",
    "unsplit_name_view",
    "view_identifiers",
    "year_gap",
]

IDENTIFIER_COMPARATOR: Final = "identifier.same@1"
TITLE_COMPARATOR: Final = "title.indel_ratio@1"
AUTHORS_COMPARATOR: Final = "authors.family_sequence@2"
YEAR_COMPARATOR: Final = "year.distance@1"
VENUE_COMPARATOR: Final = "venue.equivalence@1"
PAGES_COMPARATOR: Final = "pages.first_last@1"

#: Field -> comparator id, in the fixed order comparisons are emitted.
COMPARATOR_IDS: Final[Mapping[str, str]] = {
    "identifier": IDENTIFIER_COMPARATOR,
    "title": TITLE_COMPARATOR,
    "authors": AUTHORS_COMPARATOR,
    "year": YEAR_COMPARATOR,
    "venue": VENUE_COMPARATOR,
    "pages": PAGES_COMPARATOR,
}
FIELD_ORDER: Final[tuple[str, ...]] = tuple(COMPARATOR_IDS)

#: ProviderRecord flag of records that are fragments or containers (section 8.7).
FRAGMENT_FLAG: Final = "fragment_or_container"

#: Agreement level names (``missing`` = not computable, weight 0).
Level = str
MISSING: Final = "missing"
#: A level that carries no weight, like ``missing``: the values exist but the comparator cannot
#: tell agreement from disagreement (``venue.equivalence@1`` on a strict word subset).
UNCERTAIN: Final = "uncertain"

#: Identifier types that are looked up but never define work clusters (section 1.3).
_LOOKUP_ONLY_TYPES: Final = (
    IdentifierType.PMCID,
    IdentifierType.OPENALEX,
    IdentifierType.S2,
    IdentifierType.S2_CORPUS,
)

#: Entry fields that hold the container title, in priority order.
_VENUE_FIELDS: Final = ("journaltitle", "journal", "booktitle")
_DOI_RE: Final = re.compile(PATTERNS[IdentifierType.DOI])


# -- views -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FamilyKeys:
    """The family keys of one person (section 8.2 steps 3-6), in two kinds.

    * ``family``: the keys of the family name as written, the primary key first (the key
      shown in traces), then its alternates in section 8.2 order (German transliteration,
      without particles) and the comparison-only keys (``authors.unsplit_name@1``,
      ``authors.corporate_split@1``, ``authors.swapped_name@1``, the parts of a compound
      family).
    * ``swapped``: the swapped-order key of an unsplit two-token name written without a comma
      (section 8.2 step 5 (c)): the *given* name read as a family name, so that ``Zhang Wei``
      and ``Wei Zhang`` agree. A key that is also a ``family`` key is not repeated here.

    A swapped key agrees only with the other person's ``family`` keys, and only when the other
    word of the name agrees too (:func:`families_compatible`, section 8.2 step 6): the initials
    of the word read as given name in the swapped order (``swapped_initials``) and the other
    person's ``given_initials`` are one a prefix of the other. Two swapped keys never agree:
    they are two given names, and ``Ashish Smith`` is not ``Ashish Vaswani``; nor does
    ``Smith Ashish`` (given ``Smith``, family ``Ashish``) agree with ``Ashish Vaswani``.

    ``loose`` holds keys that may name the family under a reading the agreement rule does not
    accept: the swapped keys and the first word of a name of three or more words written
    without a comma (``Zhang Wei Ming``). They are used only by :func:`families_may_agree`,
    to keep two author lists from being called disjoint."""

    family: tuple[str, ...] = ()
    swapped: tuple[str, ...] = ()
    given_initials: str = dc_field(default="", compare=False, repr=False)
    swapped_initials: str = dc_field(default="", compare=False, repr=False)
    loose: tuple[str, ...] = dc_field(default=(), compare=False, repr=False)

    def __bool__(self) -> bool:
        return bool(self.family)

    @property
    def primary(self) -> str | None:
        """The primary family key (the first ``family`` key), ``None`` for a person without
        one."""
        return self.family[0] if self.family else None

    def with_family(self, *keys: str) -> FamilyKeys:
        """These keys plus further ``family`` keys (appended, empty and repeated keys skipped);
        a key that was only a swapped key becomes a family key."""
        added = tuple(k for k in dict.fromkeys(keys) if k and k not in self.family)
        if not added:
            return self
        return replace(
            self, family=(*self.family, *added), swapped=tuple(k for k in self.swapped if k not in added)
        )


@dataclass(frozen=True, slots=True)
class WorkView:
    """The normalized comparison view of one side (entry or provider record).

    * ``title_keys``: comparison keys of the title variants (the entry has its full title only;
      a record its title, title + subtitle and alternate titles), de-duplicated in order.
    * ``title_search``: the search form of the title (section 8.1), entries only.
    * ``authors``: persons without ``others`` markers; ``author_families`` holds, per person,
      its :class:`FamilyKeys`.
    * ``years``: the year set (sorted, unique); for an entry its year.
    * ``doi_readings``: per distinct DOI identifier, its readings (base reading first).
    * ``id_keys``: ``doi:<doi>`` / ``arxiv:<id>`` keys of every DOI reading and the arXiv id
      (a ``10.48550/arxiv.<id>`` DOI becomes ``arxiv:<id>``), sorted.
    * ``pmid``, ``dblp`` (cluster identifiers, section 1.3) and ``pmcid``, ``openalex``, ``s2``,
      ``s2_corpus`` (lookup identifiers only: an OpenAlex or Semantic Scholar work may hold
      several versions, so these never define work clusters).
    """

    work_kind: WorkKind
    title_keys: tuple[str, ...] = ()
    title_search: str | None = None
    title_confidence: Confidence = Confidence.EXACT
    title_reasons: tuple[str, ...] = ()
    title_stamps: tuple[str, ...] = ()
    authors: tuple[Person, ...] = ()
    author_families: tuple[FamilyKeys, ...] = ()
    authors_truncated: bool = False
    authors_confidence: Confidence = Confidence.EXACT
    years: tuple[int, ...] = ()
    year_confidence: Confidence = Confidence.EXACT
    venue: NormalizedVenue | None = None
    venue_short_titles: tuple[str, ...] = ()
    volume: str | None = None
    issue: str | None = None
    pages: Pages | None = None
    doi_readings: tuple[tuple[str, ...], ...] = ()
    arxiv: str | None = None
    pmid: str | None = None
    dblp: str | None = None
    flags: tuple[str, ...] = ()
    pmcid: str | None = None
    openalex: str | None = None
    s2: str | None = None
    s2_corpus: str | None = None
    #: How reliably a plain-text reference was read (``None`` for other sources and for
    #: provider records); an unreadable one is never looked up (section 9).
    read_tier: ReadTier | None = None
    #: The script the title and the author names are written in (:func:`text_script`).
    title_script: str | None = None
    names_script: str | None = None

    @property
    def dois(self) -> tuple[str, ...]:
        """Every DOI reading, sorted and unique."""
        return tuple(sorted({d for group in self.doi_readings for d in group}))

    @property
    def id_keys(self) -> tuple[str, ...]:
        keys = {identifier_key(IdentifierType.DOI, d) for d in self.dois}
        if self.arxiv:
            keys.add(f"arxiv:{self.arxiv}")
        return tuple(sorted(keys))

    @property
    def cluster_keys(self) -> tuple[str, ...]:
        """Identifiers that define work clusters (section 1.3): DOI, arXiv, PMID, DBLP key."""
        keys = set(self.id_keys)
        if self.pmid:
            keys.add(f"pmid:{self.pmid}")
        if self.dblp:
            keys.add(f"dblp:{self.dblp}")
        return tuple(sorted(keys))

    @property
    def lookup_keys(self) -> tuple[str, ...]:
        """Every identifier key of the view that an identifier lookup may use: the cluster keys
        plus ``pmcid:``, ``openalex:``, ``s2:`` and ``s2_corpus:`` keys (section 9.1)."""
        keys = set(self.cluster_keys)
        for id_type in _LOOKUP_ONLY_TYPES:
            value = self.identifier(id_type)
            if value:
                keys.add(identifier_key(id_type, value))
        return tuple(sorted(keys))

    def identifier(self, id_type: IdentifierType) -> str | None:
        """The view's single identifier of ``id_type`` (arXiv, PMID, PMCID, DBLP, OpenAlex, S2,
        CorpusId), or None. DOIs have readings (:attr:`dois`); ISBN and ISSN are not held."""
        return {
            IdentifierType.ARXIV: self.arxiv,
            IdentifierType.PMID: self.pmid,
            IdentifierType.PMCID: self.pmcid,
            IdentifierType.DBLP: self.dblp,
            IdentifierType.OPENALEX: self.openalex,
            IdentifierType.S2: self.s2,
            IdentifierType.S2_CORPUS: self.s2_corpus,
        }.get(id_type)

    @property
    def has_corporate_author(self) -> bool:
        return any(p.literal is not None for p in self.authors)

    @property
    def is_fragment(self) -> bool:
        return FRAGMENT_FLAG in self.flags


def identifier_key(id_type: IdentifierType, value: str) -> str:
    """The clustering key of one identifier: ``<type>:<value>``; an arXiv DOI maps to
    ``arxiv:<base id>`` because it is the same identifier as the arXiv id."""
    if id_type is IdentifierType.DOI:
        arxiv = arxiv_from_doi(value)
        if arxiv is not None:
            return f"arxiv:{arxiv.base}"
    return f"{id_type.value}:{value}"


#: Words that make a "family name" the end of a group's name: a corporate author written as
#: ``Collaboration, Atlas`` (a person-name parse of "Atlas Collaboration") also has the key of
#: the whole name (``authors.corporate_split@1``).
CORPORATE_WORDS: Final = frozenset(
    {
        "collaboration", "consortium", "group", "team", "committee", "council", "network",
        "investigators", "association", "society", "project", "initiative", "organization",
        "organisation", "taskforce", "alliance",
    }
)  # fmt: skip


def person_family_keys(person: Person, *, record: bool = False) -> FamilyKeys:
    """The :class:`FamilyKeys` of one person (section 8.2 steps 3-5): the keys of
    :func:`~citeproof.core.normalize.names.name_keys`, the swapped-order key kept apart, plus
    the comparison-only keys. ``record`` is set for a provider record's person
    (``authors.unsplit_name@1``). Duplicate consolidation uses the same keys."""
    keys = [k for k in name_keys(person).all if k.family]
    family = tuple(dict.fromkeys(k.family for k in keys if k.kind is not KeyKind.SWAPPED))
    swapped = tuple(dict.fromkeys(k.family for k in keys if k.kind is KeyKind.SWAPPED))
    swapped = tuple(k for k in swapped if k not in family)
    swapped_ini = next((k.initials for k in keys if k.kind is KeyKind.SWAPPED), "") if swapped else ""
    out = FamilyKeys(family, swapped, initials(person), swapped_ini, (*swapped, *_leading_word(person)))
    if (
        record
        and person.literal is None
        and person.family
        and not person.given
        and not person.von
        and len(person.family.split()) >= 2
    ):
        # ``authors.unsplit_name@1`` (:func:`unsplit_name_view`): a registry record whose family
        # name holds the whole name and no given name (DataCite ``familyName: "Ada Lovelace"``)
        # also has the key of its last word. Appended: the primary key is unchanged.
        out = out.with_family(fold_name(person.family.split()[-1]))
    if (
        person.literal is None
        and person.given
        and person.family
        and not person.von
        and fold_name(person.family) in CORPORATE_WORDS
    ):
        # appended: the primary key (used for display) is unchanged
        out = out.with_family(fold_name(f"{person.given} {person.family}"))
    return out


def _leading_word(person: Person) -> tuple[str, ...]:
    """The key of the first word of a name of three or more words written without a comma
    (``Zhang Wei Ming``, read as given ``Zhang Wei`` and family ``Ming``): the family of a
    family-first name whose given name has two words. A loose key only (:class:`FamilyKeys`)."""
    if person.literal is not None or person.von or person.suffix or not person.given or not person.family:
        return ()
    if "," in person.raw:
        return ()
    words = [*person.given.split(), *person.family.split()]
    if len(words) < 3:
        return ()
    key = fold_name(words[0])
    return (key,) if len(key) >= 2 else ()


def _authors(
    persons: Sequence[Person], *, record: bool = False
) -> tuple[tuple[Person, ...], tuple[FamilyKeys, ...], bool]:
    kept = tuple(p for p in persons if not p.is_others)
    truncated = len(kept) != len(persons)
    return kept, tuple(person_family_keys(p, record=record) for p in kept), truncated


def text_script(text: str | None) -> str | None:
    """``"latin"`` when most letters of ``text`` are Latin letters, ``"other"`` when most are of
    another script (Chinese, Japanese, Korean, Cyrillic, Greek, Arabic, ...), ``None`` without
    letters (``match.script@1``)."""
    latin = other = 0
    for ch in text or "":
        if not ch.isalpha():
            continue
        if unicodedata.name(ch, "").startswith("LATIN"):
            latin += 1
        else:
            other += 1
    if latin == other == 0:
        return None
    return "other" if other > latin else "latin"


def _names_script(persons: Sequence[Person]) -> str | None:
    return text_script(" ".join(p.literal or p.family or p.raw or "" for p in persons))


def titles_comparable(a: WorkView, b: WorkView) -> bool:
    """``match.script@1``: two titles written in different scripts (a translated title against
    the original) cannot be compared: their similarity says nothing about the work."""
    return a.title_script is None or b.title_script is None or a.title_script == b.title_script


def names_comparable_views(a: WorkView, b: WorkView) -> bool:
    """``match.script@1`` for the author names (``Wang W`` against ``王伟``, ``Schukin``
    against ``Щукин``): names in different scripts are not compared."""
    return a.names_script is None or b.names_script is None or a.names_script == b.names_script


def unsplit_name_view(record: ProviderRecord) -> WorkView:
    """``authors.unsplit_name@1``: :func:`record_view` of ``record`` in which a personal name
    whose family part holds the whole name and no given name (DataCite ``familyName: "Ada
    Lovelace"``) also has the family key of its last word. Matching never uses it; the verdict
    policy uses it only to withdraw a "family names differ" statement on a pasted reference."""
    view = record_view(record)
    _, families, _ = _authors(record.authors, record=True)
    return replace(view, author_families=families)


def _name_words(text: str | None) -> list[str]:
    return [w for w in (fold_name(x) for x in re.split(r"[\s\-\u2010\u2011.,]+", text or "")) if w]


def _initials(given: str | None) -> list[str]:
    """First letters of the given names; a run of two or three capitals with no dots
    (Vancouver ``TL``) is that many initials."""
    out: list[str] = []
    for tok in re.split(r"[\s\-\u2010\u2011.,]+", given or ""):
        if 2 <= len(tok) <= 3 and tok.isalpha() and tok.isupper():
            out.extend(fold_name(ch) for ch in tok)
        elif w := fold_name(tok):
            out.append(w[0])
    return [w for w in out if w]


def swapped_name_fits(entry_person: Person, record_person: Person) -> bool:
    """``authors.swapped_name@1``: a printed name (``Nguyen, T. L.``) and a registry name that
    holds the same words in another split (given ``Nguyen`` and family ``Thi Lan``; given
    ``Nguyen Thi`` and family ``Lan``, as a display name split at its last word; the family
    ``Nguyen Thi Lan`` or the literal ``Thi Lan Nguyen`` alone) are one person: the printed
    family's words are the first or the last words of the registry's whole name (given, particle
    and family in order, or the literal), and the printed initials are the first letters of
    exactly its other words, in any order. The whole name has three or more words: a swapped
    two-word name is as likely the reference's slip. A compound family printed in part from its inside
    (``Asadi`` of ``Ali Akbar Asadi-Pooya``) does not fit. Only a registry's way of storing a
    name; the same family on both sides is left to :func:`families_compatible`."""
    if entry_person.is_others or record_person.is_others:
        return False
    fam = _name_words(entry_person.family)
    initials = sorted(_initials(entry_person.given))
    if not fam or not initials:
        return False
    whole = _name_words(record_person.literal) or [
        *_name_words(record_person.given),
        *_name_words(record_person.von),
        *_name_words(record_person.family),
    ]
    n = len(fam)
    if len(whole) < 3 or len(whole) - n != len(initials):
        # a two-word name (``Haijun, Y.`` against given ``Haijun``, family ``Yu``) swapped is as
        # likely the reference's slip as the registry's: left as a difference
        return False
    rests = []
    if whole[:n] == fam:
        rests.append(whole[n:])
    if whole[-n:] == fam:
        rests.append(whole[:-n])
    return any(initials == sorted(w[0] for w in rest) for rest in rests)


def swapped_name_view(entry: WorkView, record: ProviderRecord) -> WorkView:
    """:func:`record_view` of ``record`` in which a person that :func:`swapped_name_fits` the
    entry's person at the same place also has that person's family key
    (``authors.swapped_name@1``). The verdict policy and the hybrid signal use it on both tracks
    only to withdraw a "family names differ" statement; matching uses it for pasted references
    only (:func:`~citeproof.core.matching.resolver.resolve`, ``swapped_names``)."""
    view = record_view(record)
    kept = [p for p in record.authors if not p.is_others]
    fams = list(view.author_families)
    changed = False
    for i, (ep, rp) in enumerate(zip(entry.authors, kept, strict=False)):
        if i >= len(fams) or not swapped_name_fits(ep, rp):
            continue
        key = fold_name(ep.family or "")
        if key and key not in fams[i].family:
            fams[i] = fams[i].with_family(key)
            changed = True
    return replace(view, author_families=tuple(fams)) if changed else view


def _title_parts(raw: str, source: TitleSource) -> tuple[str, str, tuple[str, ...]]:
    nt = normalize_title(raw, source)
    return nt.key, nt.search, nt.stamps


def _value(fv: FieldValue | None) -> str | None:
    if fv is None:
        return None
    text = fv.value if fv.value is not None else fv.raw
    if text is None or not text.strip():
        return None
    return text


def _min_conf(*values: Confidence) -> Confidence:
    return min(values, key=lambda c: c.rank)


def _valid_doi(value: str) -> bool:
    return _DOI_RE.fullmatch(value) is not None


def entry_view(record: BibRecord, work_kind: WorkKind) -> WorkView:
    """The comparison view of an entry (effective fields: own over inherited).

    ``work_kind`` is the entry's work kind (section 1.1, :mod:`citeproof.core.normalize.records`).
    Structured views (``authors``, ``issued``, ``identifiers``) are used when present; otherwise
    the raw fields are parsed with the same normalizers. Confidences come from the fields'
    and views' :class:`~citeproof.model.fields.Uncertainty`."""
    fields = record.effective_fields()

    title_fv = fields.get("title")
    title_keys: tuple[str, ...] = ()
    title_search: str | None = None
    stamps: tuple[str, ...] = ()
    title_conf = Confidence.UNKNOWN
    title_reasons: tuple[str, ...] = ()
    if title_fv is not None:
        if title_fv.value is not None and title_fv.value.strip():
            key, search, stamps = _title_parts(title_fv.value, TitleSource.PLAIN)
        elif title_fv.raw is not None and title_fv.raw.strip():
            key, search, stamps = _title_parts(title_fv.raw, TitleSource.LATEX)
        else:
            key, search = "", ""
        if key:
            title_keys = (key,)
            title_search = search or None
            title_conf = title_fv.uncertainty.confidence
            title_reasons = tuple(title_fv.uncertainty.reasons)

    persons: tuple[Person, ...] = record.authors
    author_conf = Confidence.EXACT
    truncated_by_reason = False
    if "authors" in record.view_uncertainty:
        u = record.view_uncertainty["authors"]
        author_conf = u.confidence
        truncated_by_reason = "author_list_truncated" in u.reasons
    author_fv = fields.get("author")
    if not persons and author_fv is not None and "authors" not in record.view_uncertainty:
        # Only a record that was never normalized falls back to parsing the field here. The
        # raw ``.bib`` source is expanded first (delimiters, ``#`` concatenation, whitespace);
        # a value that needs an ``@string`` macro this function cannot see stays unknown.
        text: str | None = None
        if author_fv.raw is not None:
            text = expand_raw(author_fv.raw, {}).latex
        elif author_fv.value is not None:
            text = author_fv.value
        if text:
            parsed = parse_name_list(text)
            persons = parsed.persons + ((Person(raw="others", is_others=True),) if parsed.truncated else ())
    if author_fv is not None:
        author_conf = _min_conf(author_conf, author_fv.uncertainty.confidence)
    kept, families, truncated = _authors(persons)

    years: tuple[int, ...] = ()
    year_conf = Confidence.EXACT
    if record.issued is not None:
        years = (record.issued.year,)
    else:
        plain = {n: v for n in ("date", "year") if (v := _value(fields.get(n))) is not None}
        issued = entry_issued(plain).issued
        if issued is not None:
            years = (issued.year,)
    if "issued" in record.view_uncertainty:
        year_conf = record.view_uncertainty["issued"].confidence
    for name in ("date", "year"):
        if name in fields:
            year_conf = _min_conf(year_conf, fields[name].uncertainty.confidence)
            break

    venue: NormalizedVenue | None = None
    for name in _VENUE_FIELDS:
        text = _value(fields.get(name))
        if text is not None:
            nv = normalize_venue(text, TitleSource.PLAIN)
            if nv.key:
                venue = nv
                break

    article_number = _value(fields.get("eid")) or _value(fields.get("articleno"))
    pages_raw = _value(fields.get("pages"))
    pages = (
        parse_pages(pages_raw, article_number=article_number)
        if pages_raw is not None or article_number is not None
        else None
    )

    plain_fields = {n: v for n, fv in fields.items() if (v := _value(fv)) is not None}
    reasons = {n: tuple(fv.uncertainty.reasons) for n, fv in fields.items()}
    alternatives: dict[str, tuple[Alternative, ...]] = {
        n: fv.uncertainty.alternatives for n, fv in fields.items() if fv.uncertainty.alternatives
    }
    extraction = extract_identifiers(plain_fields, field_reasons=reasons, field_alternatives=alternatives)
    groups: list[tuple[str, ...]] = []
    for occ in extraction.dois:
        readings = occ.result.readings or ((occ.result.doi,) if occ.result.doi else ())
        group = tuple(r for r in readings if _valid_doi(r))
        if group and group not in groups:
            groups.append(group)
    view_doi = record.identifiers.doi
    if view_doi is not None and not any(view_doi in g for g in groups):
        groups.append((view_doi,))
    arxiv = record.identifiers.arxiv or extraction.identifiers.arxiv
    ids, found = record.identifiers, extraction.identifiers
    pmid = ids.pmid or found.pmid
    dblp = ids.dblp or found.dblp

    return WorkView(
        work_kind=work_kind,
        title_keys=title_keys,
        title_search=title_search,
        title_confidence=title_conf,
        title_reasons=title_reasons,
        title_stamps=stamps,
        authors=kept,
        author_families=families,
        authors_truncated=truncated or truncated_by_reason,
        authors_confidence=author_conf,
        years=years,
        year_confidence=year_conf,
        venue=venue,
        volume=_value(fields.get("volume")),
        issue=_value(fields.get("number")) or _value(fields.get("issue")),
        pages=pages,
        doi_readings=tuple(groups),
        arxiv=arxiv,
        pmid=pmid,
        dblp=dblp,
        pmcid=ids.pmcid or found.pmcid,
        openalex=ids.openalex or found.openalex,
        s2=ids.s2 or found.s2,
        s2_corpus=ids.s2_corpus or found.s2_corpus,
        read_tier=record.read_tier,
        title_script=text_script(title_fv.value if title_fv is not None else None),
        names_script=_names_script(kept),
    )


def record_view(record: ProviderRecord) -> WorkView:
    """The comparison view of a provider record. Titles are provider markup (HTML entities,
    JATS/MathML tags); the variants are the title, title + ``": "`` + subtitle and every
    alternate title. The year set is ``year_set`` plus ``issued.year``."""
    keys: list[str] = []
    stamps: tuple[str, ...] = ()
    variants: list[str] = []
    if record.title:
        variants.append(record.title)
        if record.subtitle:
            variants.append(f"{record.title}: {record.subtitle}")
    variants.extend(record.alternate_titles)
    for i, raw in enumerate(variants):
        key, _, st = _title_parts(raw, TitleSource.MARKUP)
        if i == 0:
            stamps = st
        if key and key not in keys:
            keys.append(key)
    kept, families, truncated = _authors(record.authors)
    years = set(record.year_set)
    if record.issued is not None:
        years.add(record.issued.year)
    venue = normalize_venue(record.container_title, TitleSource.MARKUP) if record.container_title else None
    pages = (
        parse_pages(record.pages, article_number=record.article_number)
        if record.pages or record.article_number
        else None
    )
    ids = record.identifiers
    return WorkView(
        work_kind=record.work_kind,
        title_keys=tuple(keys),
        title_stamps=stamps,
        authors=kept,
        author_families=families,
        authors_truncated=truncated or record.authors_truncated,
        years=tuple(sorted(years)),
        venue=venue if venue is not None and venue.key else None,
        venue_short_titles=tuple(record.short_container_titles),
        volume=record.volume,
        issue=record.issue,
        pages=pages,
        doi_readings=((ids.doi,),) if ids.doi else (),
        arxiv=ids.arxiv,
        pmid=ids.pmid,
        dblp=ids.dblp,
        flags=tuple(record.flags),
        pmcid=ids.pmcid,
        openalex=ids.openalex,
        s2=ids.s2,
        s2_corpus=ids.s2_corpus,
        title_script=text_script(record.title),
        names_script=_names_script(kept),
    )


def view_identifiers(view: WorkView) -> tuple[Identifier, ...]:
    """The typed identifiers of a view (DOI readings, arXiv, PMID, PMCID, DBLP, OpenAlex, S2,
    CorpusId), sorted."""
    out = [Identifier(type=IdentifierType.DOI, value=d) for d in view.dois]
    for id_type in (IdentifierType.ARXIV, IdentifierType.PMID, IdentifierType.DBLP, *_LOOKUP_ONLY_TYPES):
        value = view.identifier(id_type)
        if value:
            out.append(Identifier(type=id_type, value=value))
    return tuple(sorted(out, key=lambda i: (i.type.value, i.value)))


# -- primitive similarities ------------------------------------------------------------------


def _ratio(a: str, b: str) -> float:
    return round(fuzz.ratio(a, b, processor=None) / 100.0, 6)


def title_similarity(a: WorkView, b: WorkView) -> tuple[float, str, str] | None:
    """Best ``(score, key_a, key_b)`` over the title variants (exact keys score 1.0), or
    ``None`` when either side has no title. Ties: the lexicographically smallest key pair."""
    if not a.title_keys or not b.title_keys:
        return None
    best: tuple[float, str, str] | None = None
    for ka in a.title_keys:
        for kb in b.title_keys:
            s = 1.0 if ka == kb or and_key(ka) == and_key(kb) else _ratio(ka, kb)
            cand = (s, ka, kb)
            if best is None or (-cand[0], cand[1], cand[2]) < (-best[0], best[1], best[2]):
                best = cand
    return best


def level_of_title(score: float, exact: bool, cfg: MatchingConfig) -> Level:
    if exact:
        return "exact"
    if score >= cfg.title_near:
        return "near"
    if score >= cfg.title_similar:
        return "similar"
    return "diff"


#: Shortest family key treated as a corporate name by :func:`families_compatible`.
CORPORATE_KEY_MIN: Final = 20


def families_compatible(a: FamilyKeys, b: FamilyKeys) -> bool:
    """Two persons' family keys agree (section 8.2 step 6, family part): a family key of one
    equals a family key of the other, or the swapped-order key of one (``Zhang Wei`` read
    family-first) equals a family key of the other. Two swapped-order keys never agree: they
    are the persons' given names, and an equal given name says nothing about the family
    (``Ashish Smith`` is not ``Ashish Vaswani``). A corporate name (a family key of at least
    :data:`CORPORATE_KEY_MIN` characters) is also compatible with a longer key it begins:
    "Deutsche Gesellschaft fur Psychiatrie und Psychotherapie" and the same body followed by a
    garbled acronym are one author."""
    if any(k in b.family for k in a.family):
        return True
    if any(k in b.family for k in a.swapped) and _swap_fits(a, b):
        return True
    if any(k in a.family for k in b.swapped) and _swap_fits(b, a):
        return True
    return any(
        len(short) >= CORPORATE_KEY_MIN and long.startswith(short)
        for x in a.family
        for y in b.family
        for short, long in ((x, y) if len(x) <= len(y) else (y, x),)
    )


def _swap_fits(swapped: FamilyKeys, other: FamilyKeys) -> bool:
    """The swapped reading of ``swapped`` holds against ``other`` only when the other word
    agrees too: the initials of the word that reading takes as given name and ``other``'s
    given initials are both known and one is a prefix of the other (section 8.2 step 6)."""
    x, y = swapped.swapped_initials, other.given_initials
    if not x or not y:
        return False
    return x.startswith(y) or y.startswith(x)


def families_may_agree(a: FamilyKeys, b: FamilyKeys) -> bool:
    """Whether two persons may be one author under some reading of their names: they are
    compatible (:func:`families_compatible`), or any of their family, swapped-order and loose
    keys are equal (an equal given name, ``Zhang Wei Ming`` against ``Wei-Ming Zhang``).

    Never used for agreement. It is used where author lists must be *disjoint* to count as
    evidence against a reference (the hybrid test H2, ``id.resolves_to_other_work``, the
    identifier-conflict test): a pair that may be one author is no such evidence, so a
    reference whose names are romanized or ordered differently abstains instead."""
    if families_compatible(a, b):
        return True
    keys = {*a.family, *a.swapped, *a.loose}
    return any(k in keys for k in (*b.family, *b.swapped, *b.loose))


def family_overlap(
    a: Sequence[FamilyKeys],
    b: Sequence[FamilyKeys],
    agree: Callable[[FamilyKeys, FamilyKeys], bool] = families_compatible,
) -> int:
    """Greedy overlap count over families (section 8.2 step 7): walk ``a`` in order, pair each
    family with the first not yet used family of ``b`` that ``agree`` accepts
    (:func:`families_compatible`; :func:`families_may_agree` for a disjointness test)."""
    used = [False] * len(b)
    count = 0
    for fa in a:
        for j, fb in enumerate(b):
            if not used[j] and agree(fa, fb):
                used[j] = True
                count += 1
                break
    return count


def first_author_similarity(a: WorkView, b: WorkView) -> float | None:
    """SBMV ``first_author`` value: 1.0 when the first authors' families are compatible
    (:func:`families_compatible`), else ``fuzz.ratio`` of their family keys / 100, maximized
    over the family keys (a swapped-order key, a given name, is never compared by similarity);
    ``None`` when ``a`` has no first author, 0.0 when only ``b`` lacks one."""
    if not a.author_families:
        return None
    if not b.author_families:
        return 0.0
    fa, fb = a.author_families[0], b.author_families[0]
    if not fa:
        return None
    if not fb:
        return 0.0
    if families_compatible(fa, fb):
        return 1.0
    return max(_ratio(x, y) for x in fa.family for y in fb.family)


def year_gap(a: WorkView, b: WorkView) -> int | None:
    """``min |x - y|`` over both year sets (section 8.6); ``None`` when either has no year."""
    if not a.years or not b.years:
        return None
    return min(abs(x - y) for x in a.years for y in b.years)


# -- comparators -----------------------------------------------------------------------------


def _comparison(
    field: str, left: str | None, right: str | None, level: Level, score: float | None, weight: Millibits
) -> FieldComparison:
    return FieldComparison(
        field=field,
        comparator=COMPARATOR_IDS[field],
        left=left,
        right=right,
        score=score,
        level=level,
        weight=weight,
    )


def compare_identifier(a: WorkView, b: WorkView) -> tuple[Level, str | None, str | None]:
    """``identifier.same@1``: ``(level, left, right)``."""
    shared = sorted(set(a.id_keys) & set(b.id_keys))
    if shared:
        return "same", shared[0], shared[0]
    left = a.id_keys[0] if a.id_keys else None
    right = b.id_keys[0] if b.id_keys else None
    return MISSING, left, right


def compare_title(
    a: WorkView, b: WorkView, cfg: MatchingConfig
) -> tuple[Level, str | None, str | None, float | None]:
    """``title.indel_ratio@1``: ``(level, left key, right key, score)``."""
    best = title_similarity(a, b)
    if best is None:
        return (
            MISSING,
            (a.title_keys[0] if a.title_keys else None),
            (b.title_keys[0] if b.title_keys else None),
            None,
        )
    score, ka, kb = best
    exact = any(x == y or and_key(x) == and_key(y) for x in a.title_keys for y in b.title_keys)
    return level_of_title(score, exact, cfg), ka, kb, score


def _families_text(view: WorkView) -> str | None:
    """The trace form of an author list: each person's primary family key."""
    if not view.author_families:
        return None
    return "; ".join(fams.primary or "" for fams in view.author_families)


def compare_authors(a: WorkView, b: WorkView) -> tuple[Level, str | None, str | None]:
    """``authors.family_sequence@2``: ``(level, left families, right families)``.

    ``@2`` (was ``@1``): an equal given name no longer makes two families compatible
    (:func:`families_compatible`): two equal swapped-order keys never agree, and a swapped-order
    key agrees with a family key only when the initials of the name's other word fit. The trace
    shows each person's primary family key."""
    left, right = _families_text(a), _families_text(b)
    fa, fb = a.author_families, b.author_families
    if not fa or not fb:
        return MISSING, left, right
    truncated = a.authors_truncated or b.authors_truncated
    if truncated or len(fa) == len(fb):
        n = min(len(fa), len(fb))
        if all(families_compatible(fa[i], fb[i]) for i in range(n)):
            return "all_family", left, right
    if not authors_comparable(a.authors, b.authors):
        # a group's name against a list of people that does not agree with it name for name
        # (``authors.corporate_vs_persons@1``): neither agreement nor disagreement
        return UNCERTAIN, left, right
    if families_compatible(fa[0], fb[0]):
        return "first_family", left, right
    if family_overlap(fa, fb) >= 1:
        return "some_overlap", left, right
    return "none", left, right


def compare_year(a: WorkView, b: WorkView) -> tuple[Level, str | None, str | None]:
    """``year.distance@1``: ``(level, left years, right years)``."""
    left = ",".join(str(y) for y in a.years) or None
    right = ",".join(str(y) for y in b.years) or None
    gap = year_gap(a, b)
    if gap is None:
        return MISSING, left, right
    return ("exact" if gap == 0 else "pm1" if gap == 1 else "diff"), left, right


def compare_venue(
    a: WorkView, b: WorkView, index: VenueIndex | None = None
) -> tuple[Level, str | None, str | None]:
    """``venue.equivalence@1``: ``(level, left key, right key)``. Both sides' short titles are
    used, so the comparator is symmetric."""
    left = a.venue.key if a.venue is not None else None
    right = b.venue.key if b.venue is not None else None
    if a.venue is None or b.venue is None:
        return MISSING, left, right
    # Each side's short titles abbreviate that side only; checking both directions keeps the
    # comparator symmetric without letting a record's own short title match any venue.
    equivalent = (
        venues_equivalent(a.venue, b.venue, short_titles=b.venue_short_titles, index=index).equivalent
        or venues_equivalent(b.venue, a.venue, short_titles=a.venue_short_titles, index=index).equivalent
    )
    if equivalent:
        return "same", left, right
    # One name's words inside the other's ("Physical Review" / "Physical Review Letters") is
    # neither proof of the same venue nor of a different one: no weight either way.
    if venues_core_subset(a.venue, b.venue):
        return UNCERTAIN, left, right
    return "diff", left, right


def _pages_text(p: Pages | None) -> str | None:
    return None if p is None else p.bibtex()


def compare_pages(a: WorkView, b: WorkView) -> tuple[Level, str | None, str | None]:
    """``pages.first_last@1``: ``(level, left, right)``."""
    pa, pb = a.pages, b.pages
    left, right = _pages_text(pa), _pages_text(pb)
    if pa is None or pb is None or pa.kind is None or pb.kind is None:
        return MISSING, left, right
    if pa.kind == "article_number" or pb.kind == "article_number":
        eq = pages_equal(pa, pb)
        if eq is None:
            return MISSING, left, right
        return ("same" if eq else "diff"), left, right
    if pa.first is None or pb.first is None:
        return MISSING, left, right
    la = pa.segments[-1].last if pa.kind == "range" else None
    lb = pb.segments[-1].last if pb.kind == "range" else None
    same = pa.first == pb.first and (la is None or lb is None or la == lb)
    return ("same" if same else "diff"), left, right


def compare_all(
    a: WorkView,
    b: WorkView,
    cfg: MatchingConfig,
    weights: Mapping[str, Mapping[str, int]] | None = None,
    *,
    index: VenueIndex | None = None,
) -> tuple[FieldComparison, ...]:
    """All six comparisons in :data:`FIELD_ORDER`, each with its configured weight (``missing``
    is always 0). ``weights`` defaults to ``cfg.weights``; an unconfigured level raises
    ``KeyError`` naming the field and level."""
    table = weights if weights is not None else cfg.weights

    def w(field: str, level: Level) -> int:
        if level in (MISSING, UNCERTAIN):
            return 0
        try:
            return int(table[field][level])
        except KeyError as exc:
            raise KeyError(f"matching.weights.{field}.{level} is not configured") from exc

    lvl, left, right = compare_identifier(a, b)
    out = [_comparison("identifier", left, right, lvl, 1.0 if lvl == "same" else None, w("identifier", lvl))]
    tl, tleft, tright, tscore = compare_title(a, b, cfg)
    out.append(_comparison("title", tleft, tright, tl, tscore, w("title", tl)))
    for field, (level, l_val, r_val) in (
        ("authors", compare_authors(a, b)),
        ("year", compare_year(a, b)),
        ("venue", compare_venue(a, b, index)),
        ("pages", compare_pages(a, b)),
    ):
        out.append(_comparison(field, l_val, r_val, level, None, w(field, level)))
    return tuple(out)
