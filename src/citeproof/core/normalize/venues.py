# Unicode dashes and quotes are the subject matter here.
# ruff: noqa: RUF001
"""Venue normalization and abbreviation lookup against vendored lists (JabRef CC0 subsets, NLM
J_Medline) supplied as data by the caller; ISO-4 style checks only if the user fetched the LTWA.

Implements VERIFICATION_PROTOCOL.md section 8.3 (``normalize.venue@1``, ``venue.equivalence@1``)
and the venue-list design of docs/research/11 section 4:

* :func:`normalize_venue` decodes and folds a venue exactly like the title key (section 8.1
  steps 1 and 3-6, :func:`citeproof.core.normalize.titles.fold_key`), and derives the *core
  tokens* (boilerplate words, ordinals, years and apostrophe years removed), the
  parenthesized acronyms and the preprint-venue flag (:data:`PREPRINT_VENUE_RE`).
* :class:`VenueIndex` is the abbreviation index built from the vendored lists in
  ``citeproof/data/venues`` (listed with their SHA-256 in ``SOURCES.toml``). This module is
  pure: the caller reads the files and passes their text (:meth:`VenueIndex.from_files`).
* :func:`venues_equivalent` is the equivalence test of section 8.3 step 3 (a)-(d).
* :class:`LtwaTable` and :func:`iso4_abbreviate` implement the ISO 4 word abbreviation check
  against the ISSN LTWA. The LTWA is never vendored (its terms are unclear, docs/research/11 section
  4): it is fetched only by the user (``citeproof data fetch ltwa``) and is never used for
  equivalence.
"""

from __future__ import annotations

import csv
import re
import tomllib
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal

from citeproof.core.normalize.text import collapse_whitespace, scrub_surrogates
from citeproof.core.normalize.titles import TitleSource, decode_title, fold_key

__all__ = [
    "BOILERPLATE_TOKENS",
    "EQUIVALENCE",
    "EVENT_TOKENS",
    "ORDINAL_WORDS",
    "PLATFORM_VENUE_FLAG",
    "PREPRINT_VENUE_RE",
    "SERIES_CONTAINER_FLAG",
    "SOURCE_FORMATS",
    "TRANSFORM_IDS",
    "VENUE",
    "AbbreviationRow",
    "LtwaTable",
    "NormalizedVenue",
    "SourceFile",
    "VenueEquivalence",
    "VenueIndex",
    "core_tokens",
    "is_entry_series",
    "is_preprint_venue",
    "iso4_abbreviate",
    "normalize_venue",
    "parse_aliases",
    "parse_jabref_csv",
    "parse_ltwa",
    "parse_medline",
    "parse_sources_manifest",
    "venue_key",
    "venues_core_subset",
    "venues_equivalent",
]

VENUE: Final = "normalize.venue@1"
EQUIVALENCE: Final = "venue.equivalence@1"
TRANSFORM_IDS: Final[tuple[str, ...]] = (VENUE,)

#: Section 8.3 step 4, applied to the venue key.
PREPRINT_VENUE_RE: Final = re.compile(
    r"^(arxiv(\s+preprint)?|corr|biorxiv|medrxiv|ssrn|research\s+square|techrxiv|chemrxiv"
    r"|osf\s+preprints|preprints\.org)\b"
)
# The key has no punctuation: "preprints.org" folds to "preprints org".
_PREPRINT_KEY_RE: Final = re.compile(
    r"^(arxiv(\s+preprint)?|corr|biorxiv|medrxiv|ssrn|research\s+square|techrxiv|chemrxiv"
    r"|osf\s+preprints|preprints\s+org)\b"
)

#: Section 8.3 step 2: boilerplate tokens removed from the core tokens.
BOILERPLATE_TOKENS: Final = frozenset(
    {
        "proceedings",
        "proc",
        "of",
        "the",
        "in",
        "on",
        "annual",
        "conference",
        "conf",
        "international",
        "intl",
        "int",
    }
)
_UNITS: Final = (
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
)
#: English ordinal words up to ``fiftieth`` (compounds such as ``twenty-first`` fold to two
#: tokens, ``twenty first``; both are removed).
ORDINAL_WORDS: Final = frozenset(
    {
        *_UNITS,
        "tenth",
        "eleventh",
        "twelfth",
        "thirteenth",
        "fourteenth",
        "fifteenth",
        "sixteenth",
        "seventeenth",
        "eighteenth",
        "nineteenth",
        "twentieth",
        "thirtieth",
        "fortieth",
        "fiftieth",
        *(f"{tens}{unit}" for tens in ("twenty", "thirty", "forty") for unit in _UNITS),
    }
)
_TENS: Final = frozenset({"twenty", "thirty", "forty"})
_ORDINAL_NUMBER_RE: Final = re.compile(r"^\d+(st|nd|rd|th)$")
_YEAR_TOKEN_RE: Final = re.compile(r"^(19|20)\d\d$")
_APOSTROPHE_YEAR_RE: Final = re.compile(r"['‘’ʼ]\d\d(?!\d)")
_PAREN_RE: Final = re.compile(r"\(([^()]*)\)")


# -- normalization ---------------------------------------------------------------------------


def venue_key(raw: str, source: TitleSource = TitleSource.LATEX) -> str:
    """The venue key: decode (step 1 of section 8.1), then :func:`fold_key`."""
    return fold_key(decode_title(raw, source).text)


def _core_from_text(decoded: str) -> tuple[str, ...]:
    tokens = fold_key(_APOSTROPHE_YEAR_RE.sub(" ", decoded)).split()
    out: list[str] = []
    for i, token in enumerate(tokens):
        if token in BOILERPLATE_TOKENS or token in ORDINAL_WORDS:
            continue
        if _ORDINAL_NUMBER_RE.match(token) or _YEAR_TOKEN_RE.match(token):
            continue
        if token in _TENS and i + 1 < len(tokens) and tokens[i + 1] in _UNITS:
            continue
        out.append(token)
    return tuple(out)


def core_tokens(raw: str, source: TitleSource = TitleSource.LATEX) -> tuple[str, ...]:
    """Section 8.3 step 2: the key's tokens, in order, without boilerplate (``proceedings``,
    ``of``, ``the``, ``conference``, ...), ordinals (``12th``, ``twelfth``), four-digit years and
    apostrophe years (``'19``)."""
    return _core_from_text(decode_title(raw, source).text)


@dataclass(frozen=True, slots=True)
class NormalizedVenue:
    """A normalized venue value: ``key`` for equality, ``core`` tokens for the subset test,
    ``acronyms`` (folded parenthesized single tokens, ``(CVPR)`` -> ``cvpr``), and whether the
    venue is a preprint server (section 1.1 rule 2)."""

    decoded: str
    key: str
    core: tuple[str, ...]
    acronyms: tuple[str, ...] = ()
    is_preprint: bool = False
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (VENUE,)


def normalize_venue(raw: str, source: TitleSource = TitleSource.LATEX) -> NormalizedVenue:
    """Normalize one venue value (``journal``, ``booktitle``, a provider container title)."""
    decoded = decode_title(raw, source)
    text = decoded.text
    key = fold_key(text)
    acronyms: list[str] = []
    for group in _PAREN_RE.findall(text):
        tokens = _core_from_text(group)
        if len(tokens) == 1 and tokens[0] not in acronyms:
            acronyms.append(tokens[0])
    return NormalizedVenue(
        decoded=text,
        key=key,
        core=_core_from_text(text),
        acronyms=tuple(acronyms),
        is_preprint=_PREPRINT_KEY_RE.match(key) is not None,
        reasons=decoded.reasons,
        transforms=(*decoded.transforms, VENUE),
    )


#: A leading "Preprint" word, as reference styles print it before the server (Chicago
#: "Preprint, arXiv"), or the word alone.
_PREPRINT_MARKER_RE: Final = re.compile(r"^preprint(?:\s+|$)")


def is_preprint_venue(raw: str, source: TitleSource = TitleSource.LATEX) -> bool:
    """True when the venue matches the preprint-venue grammar (``arXiv preprint``, ``CoRR``,
    ``bioRxiv``, ``SSRN``, ...). A leading ``Preprint`` (``Preprint, arXiv``) is a preprint
    marker: the rest is tested, and ``Preprint`` alone is a preprint venue."""
    key = venue_key(raw, source)
    marker = _PREPRINT_MARKER_RE.match(key)
    if marker is not None:
        rest = key[marker.end() :]
        return not rest or _PREPRINT_KEY_RE.match(rest) is not None
    return _PREPRINT_KEY_RE.match(key) is not None


# -- vendored abbreviation lists -------------------------------------------------------------

SourceFormat = Literal["jabref-csv", "nlm-medline", "aliases-toml"]
#: The formats :meth:`VenueIndex.from_files` understands (``format`` in ``SOURCES.toml``).
SOURCE_FORMATS: Final[tuple[str, ...]] = ("aliases-toml", "jabref-csv", "nlm-medline")


@dataclass(frozen=True, slots=True)
class AbbreviationRow:
    """One journal or venue: its full title and the abbreviations listed for it. ``source``
    names the list (the file path in ``SOURCES.toml``)."""

    full: str
    abbreviations: tuple[str, ...]
    source: str
    issns: tuple[str, ...] = ()


def parse_jabref_csv(text: str, source: str) -> tuple[AbbreviationRow, ...]:
    """Parse a JabRef ``journal_abbreviations_*.csv`` (``"Full","Abbrev"[,"Shortest"[,...]]``).
    The third column, when present, is the shortest unique abbreviation; further columns are
    ignored. Blank lines are skipped."""
    rows: list[AbbreviationRow] = []
    for record in csv.reader(scrub_surrogates(text).splitlines()):
        cells = [collapse_whitespace(c) for c in record]
        if len(cells) < 2 or not cells[0] or not cells[1]:
            continue
        abbrevs = [cells[1]]
        if len(cells) >= 3 and cells[2] and cells[2] not in abbrevs:
            abbrevs.append(cells[2])
        rows.append(AbbreviationRow(full=cells[0], abbreviations=tuple(abbrevs), source=source))
    return tuple(rows)


#: The ``J_Medline.txt`` fields that :func:`parse_medline` uses.
_MEDLINE_FIELDS: Final = frozenset({"JournalTitle", "IsoAbbr", "MedAbbr", "ISSN (Print)", "ISSN (Online)"})


def parse_medline(text: str, source: str) -> tuple[AbbreviationRow, ...]:
    """Parse NLM ``J_Medline.txt``: records separated by dashed lines, with ``JournalTitle``,
    ``MedAbbr``, ``IsoAbbr``, ``ISSN (Print)`` and ``ISSN (Online)``."""
    rows: list[AbbreviationRow] = []
    record: dict[str, str] = {}

    def flush() -> None:
        title = record.get("JournalTitle", "")
        abbrevs: list[str] = []
        for name in ("IsoAbbr", "MedAbbr"):
            value = record.get(name, "")
            if value and value not in abbrevs:
                abbrevs.append(value)
        issns = tuple(
            sorted({v for v in (record.get("ISSN (Print)", ""), record.get("ISSN (Online)", "")) if v})
        )
        if title and abbrevs:
            rows.append(AbbreviationRow(full=title, abbreviations=tuple(abbrevs), source=source, issns=issns))
        record.clear()

    for line in scrub_surrogates(text).splitlines():
        if line.startswith("-----"):
            flush()
            continue
        name, sep, value = line.partition(":")
        if sep:
            key = name.strip()
            # Only the fields that flush() reads are normalized (the file has many more).
            if key in _MEDLINE_FIELDS:
                record[key] = collapse_whitespace(value)
    flush()
    return tuple(rows)


def parse_aliases(text: str, source: str) -> tuple[AbbreviationRow, ...]:
    """Parse the packaged venue alias list (``aliases.toml``): ``[[venue]]`` tables with a
    ``names`` array whose first element is the full name."""
    data = tomllib.loads(text)
    rows: list[AbbreviationRow] = []
    for entry in data.get("venue", []):
        names = [collapse_whitespace(str(n)) for n in entry.get("names", []) if str(n).strip()]
        if len(names) >= 2:
            rows.append(AbbreviationRow(full=names[0], abbreviations=tuple(names[1:]), source=source))
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class SourceFile:
    """One vendored file as declared in ``SOURCES.toml``."""

    path: str
    format: str
    sha256: str
    url: str
    license: str
    source: str
    retrieved: str
    bytes: int
    upstream_revision: str | None = None
    note: str | None = None


def parse_sources_manifest(text: str) -> tuple[SourceFile, ...]:
    """Parse ``data/venues/SOURCES.toml`` (``[[file]]`` tables), sorted by path."""
    data = tomllib.loads(text)
    files: list[SourceFile] = []
    for entry in data.get("file", []):
        files.append(
            SourceFile(
                path=str(entry["path"]),
                format=str(entry["format"]),
                sha256=str(entry["sha256"]),
                url=str(entry["url"]),
                license=str(entry["license"]),
                source=str(entry["source"]),
                retrieved=str(entry["retrieved"]),
                bytes=int(entry["bytes"]),
                upstream_revision=str(entry["upstream_revision"]) if "upstream_revision" in entry else None,
                note=str(entry["note"]) if "note" in entry else None,
            )
        )
    return tuple(sorted(files, key=lambda f: f.path))


_PARSERS: Final = MappingProxyType(
    {"jabref-csv": parse_jabref_csv, "nlm-medline": parse_medline, "aliases-toml": parse_aliases}
)


@dataclass(frozen=True, slots=True)
class VenueIndex:
    """Abbreviation index: venue key -> the rows (by number) that list that key as a full
    title or an abbreviation. Two keys are an abbreviation pair when they share a row, so the
    relation is never transitive across rows (an ambiguous abbreviation cannot chain two
    journals together)."""

    rows: tuple[AbbreviationRow, ...]
    by_key: Mapping[str, tuple[int, ...]] = field(default_factory=dict)
    sources: tuple[str, ...] = ()

    @classmethod
    def build(cls, rows: Iterable[AbbreviationRow]) -> VenueIndex:
        """Build the index. Row order is the input order (deterministic for a fixed input)."""
        row_tuple = tuple(rows)
        by_key: dict[str, list[int]] = {}
        for i, row in enumerate(row_tuple):
            for name in (row.full, *row.abbreviations):
                key = fold_key(unicodedata.normalize("NFC", name))
                if not key:
                    continue
                bucket = by_key.setdefault(key, [])
                if not bucket or bucket[-1] != i:
                    bucket.append(i)
        return cls(
            rows=row_tuple,
            by_key=MappingProxyType({k: tuple(v) for k, v in by_key.items()}),
            sources=tuple(sorted({r.source for r in row_tuple})),
        )

    @classmethod
    def from_files(cls, manifest: Sequence[SourceFile], files: Mapping[str, str]) -> VenueIndex:
        """Build the index from the manifest and the decoded text of each file (keyed by
        manifest path). Files are read in manifest (path) order. A manifest entry whose file
        is missing raises ``KeyError``; an unknown format raises ``ValueError``."""
        rows: list[AbbreviationRow] = []
        for entry in sorted(manifest, key=lambda f: f.path):
            parser = _PARSERS.get(entry.format)
            if parser is None:
                raise ValueError(f"unknown venue list format {entry.format!r} for {entry.path}")
            rows.extend(parser(files[entry.path], entry.path))
        return cls.build(rows)

    def rows_for(self, raw: str, source: TitleSource = TitleSource.PLAIN) -> tuple[AbbreviationRow, ...]:
        """The rows that list ``raw`` (compared by venue key)."""
        return tuple(self.rows[i] for i in self.by_key.get(venue_key(raw, source), ()))

    def abbreviations_of(self, raw: str, source: TitleSource = TitleSource.PLAIN) -> tuple[str, ...]:
        """Abbreviations listed for the full title ``raw``, sorted and de-duplicated."""
        key = venue_key(raw, source)
        out = {
            a for row in self.rows_for(raw, source) if fold_key(row.full) == key for a in row.abbreviations
        }
        return tuple(sorted(out))

    def full_titles_of(self, raw: str, source: TitleSource = TitleSource.PLAIN) -> tuple[str, ...]:
        """Full titles for which ``raw`` is a listed abbreviation, sorted and de-duplicated."""
        key = venue_key(raw, source)
        out = {
            row.full
            for row in self.rows_for(raw, source)
            if any(fold_key(a) == key for a in row.abbreviations)
        }
        return tuple(sorted(out))

    def is_known_abbreviation(self, raw: str, source: TitleSource = TitleSource.PLAIN) -> bool:
        """True when ``raw`` is listed as an abbreviation (and not only as a full title)."""
        return bool(self.full_titles_of(raw, source))

    def titles_for_issn(self, issn: str) -> tuple[str, ...]:
        """Full titles listed with this ISSN (NLM list), sorted."""
        return tuple(sorted({r.full for r in self.rows if issn in r.issns}))

    def share_row(self, key_a: str, key_b: str) -> bool:
        """True when the two venue keys are listed in the same row."""
        rows_a = self.by_key.get(key_a, ())
        if not rows_a:
            return False
        rows_b = set(self.by_key.get(key_b, ()))
        return any(i in rows_b for i in rows_a)


# -- equivalence -----------------------------------------------------------------------------

EquivalenceVia = Literal["key", "abbreviation", "core_equal", "event_head", "acronym"]


@dataclass(frozen=True, slots=True)
class VenueEquivalence:
    """Result of :func:`venues_equivalent`: ``via`` names the first rule of section 8.3 step 3
    that holds (``key`` (a), ``abbreviation`` (b), ``core_equal`` (c), ``acronym`` (d))."""

    equivalent: bool
    via: EquivalenceVia | None = None
    comparator: str = EQUIVALENCE


def _as_venue(value: str | NormalizedVenue, source: TitleSource) -> NormalizedVenue:
    return value if isinstance(value, NormalizedVenue) else normalize_venue(value, source)


#: Words that make a venue name an event (a meeting and its proceedings) rather than a
#: periodical. "Machine Learning" (a journal) and "International Conference on Machine Learning"
#: have the same core words, but one names a journal and the other a conference.
EVENT_TOKENS: Final = frozenset(
    {"proceedings", "proc", "conference", "conf", "symposium", "symp", "workshop", "congress", "meeting"}
)


def _name_core(v: NormalizedVenue) -> frozenset[str]:
    """The core tokens of a venue without its parenthesized acronyms and bare numbers (the
    volume of a numbered series, "Advances in Neural Information Processing Systems 30")."""
    core = frozenset(t for t in v.core if not t.isdigit())
    rest = core - frozenset(v.acronyms)
    return rest if rest else core


def _numberless_key(v: NormalizedVenue) -> str:
    """The venue key without bare numbers and four-digit years."""
    return " ".join(t for t in v.key.split() if not t.isdigit())


def _series_head(v: NormalizedVenue) -> str:
    """The key words before the first bare number, when a number follows them: the series name
    of "Advances in Neural Information Processing Systems 33: Annual Conference on ..."
    (empty when the key has no such number or the head has fewer than two words)."""
    tokens = v.key.split()
    for i, t in enumerate(tokens):
        if t.isdigit():
            return " ".join(tokens[:i]) if i >= 2 else ""
    return ""


_LEADING_WORDS: Final = frozenset({"proceedings", "proc", "of", "the", "in"})
_HEAD_CUT_RE: Final = re.compile(r"\s*(?:[:,;(]|\s[-\u2013\u2014]\s)\s*")


def _event_head(v: NormalizedVenue) -> NormalizedVenue | None:
    """The name of a conference or a numbered proceedings series without what a booktitle
    appends after it: the acronym, edition, dates and place after the first ``:``, ``,``,
    ``;``, ``(`` or spaced dash ("Forty-first International Conference on Machine Learning,
    ICML 2024, Vienna, Austria" -> "Forty-first International Conference on Machine
    Learning"). A leading "ACRONYM YEAR -" part is skipped ("COLT 2013 - The 26th Annual
    Conference on Learning Theory"). ``None`` for a venue that names no event and has no bare
    number (a journal: "Biochimica et Biophysica Acta: Molecular Basis of Disease" is not cut),
    or when nothing would be cut."""
    tokens = v.key.split()
    if not (_is_event(v) or any(t.isdigit() for t in tokens)):
        return None
    parts = [p for p in _HEAD_CUT_RE.split(v.decoded) if p.strip()]
    if len(parts) < 2:
        return None
    head = parts[0]
    first = fold_key(head).split()
    if len(first) <= 2 and any(_YEAR_TOKEN_RE.match(t) for t in first):
        head = parts[1]
    out = normalize_venue(head, TitleSource.MARKUP)
    if not out.key or out.key == v.key or len(_name_core(out)) < 2:
        return None
    return out


def _alias_keys(v: NormalizedVenue) -> tuple[str, ...]:
    """The keys under which a venue is looked up in the packaged list: its key, without bare
    numbers, the series name before a volume number, and the event name a booktitle starts
    with, without a leading "Proceedings of the 7th" (sorted, unique)."""
    out = {v.key, _numberless_key(v), _series_head(v)}
    head = _event_head(v)
    if head is not None:
        tokens = _numberless_key(head).split()
        while tokens and (
            tokens[0] in _LEADING_WORDS
            or tokens[0] in ORDINAL_WORDS
            or tokens[0] in _TENS
            or _ORDINAL_NUMBER_RE.match(tokens[0])
            or _YEAR_TOKEN_RE.match(tokens[0])
        ):
            tokens = tokens[1:]
        out.update({head.key, " ".join(tokens)})
    out.discard("")
    return tuple(sorted(out))


def _names_event(v: NormalizedVenue) -> bool:
    """:func:`_is_event` after a leading "Proceedings of the": "Proceedings of the Advances in
    Neural Information Processing Systems 35" names the series, not an event."""
    tokens = v.key.split()
    while tokens and tokens[0] in _LEADING_WORDS:
        tokens = tokens[1:]
    return any(t in EVENT_TOKENS for t in tokens)


def _is_event(v: NormalizedVenue) -> bool:
    return any(t in EVENT_TOKENS for t in v.key.split())


#: Provider-record flag (set by the Crossref mapping): the record's ``container-title`` listed a
#: book series and the volume title, and the volume title was kept as the container.
SERIES_CONTAINER_FLAG: Final = "crossref.series_container"
#: Provider-record flag (set by the OpenAlex mapping): the record's container title is an e-book
#: platform's name ("Springer eBooks"), a catalogue and never the venue.
PLATFORM_VENUE_FLAG: Final = "openalex.platform_venue"


def is_entry_series(series: str | None, container: str, source: TitleSource = TitleSource.LATEX) -> bool:
    """The record's container is the book series the entry itself names in ``series``
    (``verdict.book_series@1`` for chapters): it is not the volume the entry's ``booktitle``
    names, so the two are never compared."""
    if not series or not container:
        return False
    a, b = normalize_venue(series, source), normalize_venue(container, TitleSource.MARKUP)
    return bool(a.key) and (a.key == b.key or venues_equivalent(a, b).equivalent)


def venues_core_subset(
    a: str | NormalizedVenue,
    b: str | NormalizedVenue,
    *,
    source_a: TitleSource = TitleSource.LATEX,
    source_b: TitleSource = TitleSource.LATEX,
) -> bool:
    """One venue's core words are a strict subset (of at least two words) of the other's, or
    the core words are equal but only one side names an event (a conference or its proceedings).

    This is *not* equivalence: "Machine Learning" ~ "Journal of Machine Learning Research" and
    "Physical Review" ~ "Physical Review Letters" are different venues. It only marks a pair the
    comparators cannot call different with certainty either (a name cut short, or a series and
    one of its members), so they abstain on it."""
    va, vb = _as_venue(a, source_a), _as_venue(b, source_b)
    set_a, set_b = _name_core(va), _name_core(vb)
    if set_a and set_a == set_b:
        return _is_event(va) != _is_event(vb)
    smaller, larger = (set_a, set_b) if len(set_a) <= len(set_b) else (set_b, set_a)
    return len(smaller) >= 2 and smaller < larger


def venues_equivalent(
    a: str | NormalizedVenue,
    b: str | NormalizedVenue,
    *,
    source_a: TitleSource = TitleSource.LATEX,
    source_b: TitleSource = TitleSource.LATEX,
    short_titles: Iterable[str] = (),
    index: VenueIndex | None = None,
) -> VenueEquivalence:
    """``venue.equivalence@1`` (section 8.3 step 3). ``short_titles`` are the record's
    ``short_container_titles`` (provider abbreviations of ``b``, never of ``a``); ``index`` is
    the packaged abbreviation index. Either value may be empty: an empty venue is never
    equivalent. For a symmetric comparison, call it in both directions with each side's own
    short titles (as ``core.matching.comparators.compare_venue`` does)."""
    va, vb = _as_venue(a, source_a), _as_venue(b, source_b)
    if not va.key or not vb.key:
        return VenueEquivalence(False)
    if va.key == vb.key:
        return VenueEquivalence(True, "key")
    # The short titles abbreviate ``b`` itself, so only ``a`` may match one of them. (``b``'s
    # own key is often among them: Crossref lists "Nature" as a short title of Nature.)
    shorts = {fold_key(decode_title(s, TitleSource.MARKUP).text) for s in short_titles}
    shorts.discard("")
    if va.key in shorts:
        return VenueEquivalence(True, "abbreviation")
    # a short title written with "Proceedings of the" (a series named as the volume of a chapter:
    # "Proceedings of the Lecture Notes in Computer Science")
    for short in short_titles:
        vs = normalize_venue(short, TitleSource.MARKUP)
        core = _name_core(vs)
        if len(core) >= 2 and core == _name_core(va) and _names_event(vs) == _names_event(va):
            return VenueEquivalence(True, "abbreviation")
    if index is not None and index.share_row(va.key, vb.key):
        return VenueEquivalence(True, "abbreviation")
    # the same lookup without the volume number of a numbered series ("Advances in Neural
    # Information Processing Systems 25") or a year
    ka, kb = _numberless_key(va), _numberless_key(vb)
    if index is not None and (ka, kb) != (va.key, vb.key) and ka and kb and index.share_row(ka, kb):
        return VenueEquivalence(True, "abbreviation")
    # the series name before a volume number, when the packaged list names it ("Advances in
    # Neural Information Processing Systems 33: Annual Conference on ..." ~ "Neural Information
    # Processing Systems"); only a listed row counts, never shared words
    if index is not None:
        keys_a, keys_b = _alias_keys(va), _alias_keys(vb)
        if any(index.share_row(x, y) for x in keys_a for y in keys_b if (x, y) != (va.key, vb.key)):
            return VenueEquivalence(True, "abbreviation")
    # (c) equal core-token sets. The parenthesized acronym of a side is not part of its name
    # ("Conference on Learning Theory (COLT)" ~ "Proceedings of the 2019 Conference on Learning
    # Theory"). A strict subset is never enough: "Machine Learning" is a word subset of "Journal
    # of Machine Learning Research" and of the ICML proceedings, and "Physical Review" of
    # "Physical Review Letters", yet each is a different venue (:func:`venues_core_subset`).
    # Equal cores must also agree on naming an event: the journal "Machine Learning" is not
    # the "International Conference on Machine Learning".
    set_a, set_b = _name_core(va), _name_core(vb)
    if set_a and set_a == set_b and _is_event(va) == _is_event(vb):
        return VenueEquivalence(True, "core_equal")
    # (c') the same for the event name a booktitle starts with (section 8.3 step 3 (c'))
    ea, eb = _event_head(va), _event_head(vb)
    if ea is not None or eb is not None:
        ha, hb = ea or va, eb or vb
        core_a, core_b = _name_core(ha), _name_core(hb)
        if core_a and core_a == core_b and _names_event(ha) == _names_event(hb):
            return VenueEquivalence(True, "event_head")
    for single, other in ((va, vb), (vb, va)):
        tokens = single.key.split()
        token = tokens[0] if len(tokens) == 1 else (single.core[0] if len(single.core) == 1 else None)
        if token is not None and token in other.acronyms:
            return VenueEquivalence(True, "acronym")
    return VenueEquivalence(False)


# -- ISO 4 / LTWA (user-fetched only) --------------------------------------------------------

#: Words ISO 4 omits from abbreviated titles (articles, prepositions, conjunctions) in the
#: languages most common in reference lists. Not exhaustive; a word missing here is kept.
_ISO4_OMIT: Final = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "from",
        "in",
        "of",
        "on",
        "the",
        "to",
        "with",
        "de",
        "des",
        "du",
        "et",
        "la",
        "le",
        "les",
        "und",
        "der",
        "die",
        "das",
        "fur",
        "für",
        "y",
        "del",
        "di",
        "e",
    }
)


@dataclass(frozen=True, slots=True)
class LtwaTable:
    """The ISSN List of Title Word Abbreviations: whole words, prefixes (``abbreviat-``) and
    suffixes (``-logy``) with their abbreviation; ``None`` means "not abbreviated" (``n.a.``)."""

    words: Mapping[str, str | None]
    prefixes: tuple[tuple[str, str | None], ...]
    suffixes: tuple[tuple[str, str | None], ...] = ()

    def abbreviate_word(self, word: str) -> str | None:
        """The LTWA abbreviation of one word (casefolded, diacritics kept), or ``None`` if the
        word is not abbreviated. The longest matching prefix wins; ties break on the pattern."""
        lowered = word.casefold()
        if lowered in self.words:
            return self.words[lowered]
        best: tuple[str, str | None] | None = None
        for pattern, abbrev in self.prefixes:
            if lowered.startswith(pattern) and (best is None or len(pattern) > len(best[0])):
                best = (pattern, abbrev)
        if best is None:
            for pattern, abbrev in self.suffixes:
                if lowered.endswith(pattern) and (best is None or len(pattern) > len(best[0])):
                    best = (pattern, abbrev)
        return None if best is None else best[1]


def parse_ltwa(text: str) -> LtwaTable:
    """Parse the LTWA CSV as published by the ISSN centre (``"WORDS";"ABBREVIATIONS";
    "LANGUAGES"``, ``;``-separated, ``n.a.`` = not abbreviated). A word ending in ``-`` is a
    prefix, one starting with ``-`` a suffix. The first occurrence of a pattern wins."""
    words: dict[str, str | None] = {}
    prefixes: dict[str, str | None] = {}
    suffixes: dict[str, str | None] = {}
    reader = csv.reader(scrub_surrogates(text).lstrip("﻿").splitlines(), delimiter=";")
    for i, record in enumerate(reader):
        if len(record) < 2:
            continue
        word = unicodedata.normalize("NFC", record[0].strip()).casefold()
        abbrev_text = unicodedata.normalize("NFC", record[1].strip())
        if i == 0 and word == "words":
            continue
        if not word:
            continue
        abbrev: str | None = None if abbrev_text.casefold() in ("n.a.", "n. a.", "") else abbrev_text
        if word.endswith("-") and not word.startswith("-"):
            prefixes.setdefault(word.rstrip("-"), abbrev)
        elif word.startswith("-") and not word.endswith("-"):
            suffixes.setdefault(word.lstrip("-"), abbrev)
        else:
            words.setdefault(word.strip("-"), abbrev)
    return LtwaTable(
        words=MappingProxyType(words),
        prefixes=tuple(sorted(prefixes.items())),
        suffixes=tuple(sorted(suffixes.items())),
    )


def _match_case(abbrev: str, word: str) -> str:
    if word[:1].isupper():
        return abbrev[:1].upper() + abbrev[1:]
    return abbrev


def iso4_abbreviate(title: str, ltwa: LtwaTable) -> str:
    """An ISO 4 style abbreviation of ``title`` using the LTWA: articles, prepositions and
    conjunctions are dropped, each other word is replaced by its LTWA abbreviation (kept when
    not listed or ``n.a.``), and a single-word title is never abbreviated. Punctuation other
    than hyphens inside words is removed. Used only to *check* a user's abbreviation."""
    words = [w for w in re.split(r"[\s,:;]+", collapse_whitespace(title)) if w]
    if len(words) <= 1:
        return collapse_whitespace(title)
    out: list[str] = []
    for i, word in enumerate(words):
        bare = word.strip(".()[]'\"")
        if not bare:
            continue
        if bare.casefold() in _ISO4_OMIT and i > 0:
            continue
        if bare.casefold() in {"a", "an", "the"}:
            continue
        abbrev = ltwa.abbreviate_word(bare)
        out.append(_match_case(abbrev, bare) if abbrev else bare)
    return " ".join(out)
