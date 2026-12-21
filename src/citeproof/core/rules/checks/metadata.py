"""Metadata accuracy checks (CP-META): field differences against the matched record, author
families and count, entry type vs work kind, venue form (RULE_SPECIFICATION.md section 5.2).

Every check compares the entry with ``evidence.best``, the overall best candidate. The rules
that call these checks test ``evidence.best.decision = match`` in their preconditions and
declare ``required_evidence``, so an unreachable provider makes them *not evaluable* before a
check runs. The checks themselves are tri-state: a value they need that is null (no record
attribute, an undefined macro, an unparseable value) gives ``None``, never ``False``.

Checks:

* ``metadata.field_differs`` (detector): the entry field and the record attribute differ
  under a comparator (:data:`COMPARATORS`). With ``missing_counts``, an entry without the
  field (absent, blank, or extracted with confidence UNKNOWN, VERIFICATION_PROTOCOL.md
  section 3) also counts. ``expected`` is the record value.
* ``metadata.author_families_match`` (predicate): the family names agree with the record's
  in order. One sub-finding per differing, missing or extra author.
* ``metadata.author_count`` (detector): the number of authors differs from the record's
  and the entry list is not explicitly truncated (``and others``).
* ``metadata.type_compatible`` (predicate): the entry type is compatible with the record's
  work kind (:data:`TYPE_COMPATIBILITY`).
* ``metadata.venue_form_differs`` (detector): ``journal``/``booktitle`` is the same venue
  as the record's container but written in another form; one sub-finding per field. A
  registry container title without any capital letter has lost its display form and is not
  evaluated (1.1.0).

Comparators (each a fixed, versioned procedure; a change bumps the check's minor version):

``title``
    ``normalize.title_key@1`` on both sides, ``&`` and ``and`` counted as one word
    (``normalize.title_and@1``) (LaTeX decoded for the entry, markup stripped
    for the record, retraction stamps removed, case, diacritics, punctuation and whitespace
    folded). Any remaining token difference, a missing subtitle included, is a difference.
    One case is unknown rather than a difference: the entry title is the record title plus
    ``: <subtitle>`` and the record title has no colon, because registries that deliver the
    subtitle in a separate element (Crossref ``subtitle``) give only the main title here.
``venue``
    ``venue.equivalence@1`` (VERIFICATION_PROTOCOL.md section 8.3, with the record's
    ``short_container_titles`` as its abbreviation list), extended by the abbreviation-form
    test :func:`is_abbreviation_of`: every token of the abbreviated form, after dropping
    function words, starts with the first letter of the corresponding full token and is a
    subsequence of it (``J. Mach. Learn. Res.`` ~ ``Journal of Machine Learning Research``).
    Venues that still do not match are only *different* when nothing ties them together: a
    record that is a bare acronym (DBLP short names such as ``ICML``), one venue contained in
    the other, or names that differ only in word spacing are unknown, and an entry acronym the
    record contains or abbreviates is the same venue (:func:`_undecided_or_different`, 1.1.0).
``number``
    Dashes and quotes folded, whitespace removed, case folded and every digit run read as
    an integer (``05`` ~ ``5``, ``3--4`` ~ ``3-4``).
``pages``
    ``normalize.pages@1``: dash styles, ``pp.`` prefixes and abbreviated last pages are
    normalized; an article number compares with the entry's ``pages`` or its
    ``eid``/``articleno``.
``publisher``
    Folded like a venue key, then trailing legal-form tokens (:data:`LEGAL_FORMS`) removed.
    Two values are the same publisher when their keys are equal, when one key is a
    contiguous token run of the other that contains a distinctive token (``Springer`` ~
    ``Springer Science and Business Media``), or when one is the parenthesized acronym or
    the initials of the other (``ACM`` ~ ``Association for Computing Machinery``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Literal

from pydantic import Field

from citeproof.core.normalize.names import GERMAN_TRANSLITERATION, fold_name
from citeproof.core.normalize.pages import Pages, pages_equal, parse_pages
from citeproof.core.normalize.text import fold_dashes, fold_quotes
from citeproof.core.normalize.titles import (
    TitleSource,
    and_key,
    decode_title,
    fold_key,
    strip_markup,
    title_key,
)
from citeproof.core.normalize.venues import (
    SERIES_CONTAINER_FLAG,
    is_entry_series,
    normalize_venue,
    venues_core_subset,
    venues_equivalent,
)
from citeproof.core.rules.checks.common import NoParams, field_text, is_blank
from citeproof.core.rules.registry import CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.enums import Confidence, MatchDecision, RecordSourceFormat, WorkKind
from citeproof.model.rules_context import (
    CheckInput,
    CheckOutcome,
    EntryFacts,
    FieldFacts,
    ProviderFacts,
    SubFinding,
)

__all__ = [
    "CHECKS",
    "COMPARATORS",
    "LEGAL_FORMS",
    "TYPE_COMPATIBILITY",
    "Comparator",
    "FieldDiffersParams",
    "VenueFormParams",
    "families_compatible",
    "is_abbreviation_of",
    "numbers_equal",
    "publishers_equal",
    "titles_equal",
    "venues_same",
]

Comparator = Literal["title", "venue", "number", "pages", "publisher"]
COMPARATORS: Final[tuple[str, ...]] = ("number", "pages", "publisher", "title", "venue")

#: Function words dropped before the abbreviation-form test (ISO 4 omits them).
_FUNCTION_WORDS: Final = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "by",
        "de",
        "der",
        "des",
        "di",
        "die",
        "du",
        "et",
        "for",
        "from",
        "fur",
        "in",
        "la",
        "le",
        "les",
        "of",
        "on",
        "the",
        "to",
        "und",
        "with",
    }
)

#: Legal-form tokens removed from the end of a publisher key.
LEGAL_FORMS: Final = frozenset(
    {
        "ab",
        "ag",
        "as",
        "bv",
        "co",
        "company",
        "corp",
        "corporation",
        "gmbh",
        "inc",
        "incorporated",
        "kg",
        "kgaa",
        "kk",
        "llc",
        "llp",
        "lp",
        "ltd",
        "ltda",
        "limited",
        "nv",
        "oy",
        "plc",
        "pte",
        "pty",
        "sa",
        "sarl",
        "sas",
        "se",
        "spa",
        "srl",
    }
)

#: Publisher tokens too generic to identify a publisher on their own.
_GENERIC_PUBLISHER_TOKENS: Final = frozenset(
    {
        "and",
        "books",
        "business",
        "group",
        "international",
        "media",
        "of",
        "press",
        "publisher",
        "publishers",
        "publishing",
        "science",
        "sons",
        "the",
        "university",
        "verlag",
    }
)

#: Entry type (casefolded) -> record work kinds it is compatible with. ``notice`` records are
#: reported by CP-STAT-007 and ``other``/``unknown`` kinds cannot be judged; neither is in a row.
TYPE_COMPATIBILITY: Final[dict[str, frozenset[WorkKind]]] = {
    "article": frozenset({WorkKind.JOURNAL_ARTICLE, WorkKind.PREPRINT}),
    "inproceedings": frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}),
    "conference": frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}),
    "incollection": frozenset({WorkKind.BOOK_CHAPTER, WorkKind.PROCEEDINGS_ARTICLE}),
    "inbook": frozenset({WorkKind.BOOK_CHAPTER, WorkKind.PROCEEDINGS_ARTICLE}),
    "book": frozenset({WorkKind.BOOK, WorkKind.EDITED_BOOK}),
    "mvbook": frozenset({WorkKind.BOOK, WorkKind.EDITED_BOOK}),
    "booklet": frozenset({WorkKind.BOOK}),
    "proceedings": frozenset({WorkKind.EDITED_BOOK, WorkKind.BOOK}),
    "mvproceedings": frozenset({WorkKind.EDITED_BOOK, WorkKind.BOOK}),
    "collection": frozenset({WorkKind.EDITED_BOOK, WorkKind.BOOK}),
    "mvcollection": frozenset({WorkKind.EDITED_BOOK, WorkKind.BOOK}),
    "reference": frozenset({WorkKind.EDITED_BOOK, WorkKind.BOOK}),
    "inreference": frozenset({WorkKind.BOOK_CHAPTER}),
    "phdthesis": frozenset({WorkKind.THESIS}),
    "mastersthesis": frozenset({WorkKind.THESIS}),
    "thesis": frozenset({WorkKind.THESIS}),
    "techreport": frozenset({WorkKind.REPORT, WorkKind.PREPRINT}),
    "report": frozenset({WorkKind.REPORT, WorkKind.PREPRINT}),
    "manual": frozenset({WorkKind.REPORT, WorkKind.SOFTWARE, WorkKind.STANDARD}),
    "dataset": frozenset({WorkKind.DATASET}),
    "software": frozenset({WorkKind.SOFTWARE}),
    "standard": frozenset({WorkKind.STANDARD}),
    "online": frozenset({WorkKind.WEBPAGE, WorkKind.PREPRINT, WorkKind.DATASET, WorkKind.SOFTWARE}),
    "electronic": frozenset({WorkKind.WEBPAGE, WorkKind.PREPRINT, WorkKind.DATASET, WorkKind.SOFTWARE}),
    "www": frozenset({WorkKind.WEBPAGE, WorkKind.PREPRINT, WorkKind.DATASET, WorkKind.SOFTWARE}),
    "misc": frozenset({WorkKind.WEBPAGE, WorkKind.PREPRINT, WorkKind.DATASET, WorkKind.SOFTWARE}),
    "unpublished": frozenset({WorkKind.PREPRINT}),
}
_UNJUDGED_KINDS: Final = frozenset({WorkKind.NOTICE, WorkKind.OTHER, WorkKind.UNKNOWN})

_GERMAN_TABLE: Final = str.maketrans(GERMAN_TRANSLITERATION)


# --------------------------------------------------------------------------- params
class FieldDiffersParams(CPModel):
    field: str = Field(pattern=r"^[a-z][a-z0-9_\-]*$")
    attr: Literal["container_title", "doi", "issue", "pages", "publisher", "title", "volume"]
    comparator: Comparator
    missing_counts: bool = False


class VenueFormParams(CPModel):
    fields: tuple[str, ...] = Field(min_length=1)


# --------------------------------------------------------------------------- shared helpers
def _best(subject: CheckInput) -> ProviderFacts | None:
    """``evidence.best`` when it is a found MATCH, else ``None`` (nothing to compare with)."""
    evidence = subject.evidence or {}
    best = evidence.get("best")
    if best is None or best.decision is not MatchDecision.MATCH:
        return None
    return best


def _entry_value(ff: FieldFacts) -> tuple[str, TitleSource] | None:
    """The entry text a comparator reads and how it is encoded: the decoded ``value`` (plain
    text) when present, else the delimiter-stripped raw text (LaTeX)."""
    if ff.value is not None:
        return ff.value, TitleSource.PLAIN
    text = field_text(ff)
    return None if text is None else (text, TitleSource.LATEX)


def _missing(ff: FieldFacts | None) -> bool | None:
    """Whether an entry field counts as missing (absent, blank or confidence UNKNOWN);
    ``None`` when that cannot be told (an undefined macro)."""
    if ff is None:
        return True
    if ff.confidence is Confidence.UNKNOWN:
        return True
    return is_blank(ff)


# --------------------------------------------------------------------------- comparators
def titles_equal(entry: str, entry_source: TitleSource, record: str) -> bool | None:
    """``title`` comparator: equal ``normalize.title_key@1`` keys (record values are markup);
    ``&`` and the word ``and`` are one word written two ways (``normalize.title_and@1``)."""
    a = title_key(entry, entry_source)
    b = title_key(record, TitleSource.MARKUP)
    if not a or not b:
        return None
    return a == b or and_key(a) == and_key(b)


def _subtitle_only(entry: str, entry_source: TitleSource, record: str) -> bool:
    """True when the entry title is the record title plus a subtitle after ``:``. Registries
    such as Crossref deliver the subtitle separately and ``evidence.best.title`` carries the
    main title only, so the difference cannot be judged from the facts."""
    if ":" in strip_markup(record):
        return False
    main = decode_title(entry, entry_source).text.split(":", 1)
    return (
        len(main) == 2
        and bool(main[1].strip())
        and title_key(main[0], TitleSource.PLAIN) == title_key(record, TitleSource.MARKUP)
    )


def is_abbreviation_of(short: str, full: str) -> bool:
    """True when the folded venue key ``short`` is an abbreviated form of ``full``: after
    dropping function words both have the same number of tokens and each short token starts
    with the first letter of the full token and is a subsequence of it."""
    s = [t for t in short.split() if t not in _FUNCTION_WORDS]
    f = [t for t in full.split() if t not in _FUNCTION_WORDS]
    if not s or len(s) != len(f) or s == f:
        return False
    for a, b in zip(s, f, strict=True):
        if a[0] != b[0] or len(a) > len(b):
            return False
        it = iter(b)
        if not all(ch in it for ch in a):
            return False
    return True


def venues_same(
    entry: str,
    entry_source: TitleSource,
    record: str,
    short_titles: tuple[str, ...],
    *,
    extracted: bool = False,
) -> tuple[bool, bool] | None:
    """``venue`` comparator: ``(same venue, same written form)``; ``None`` when either side
    folds to nothing or the difference cannot be stated (:func:`_undecided_or_different`).
    ``extracted``: the entry value was read from a rendered reference (a ``.bbl`` item or a
    PDF), where a venue may have been cut."""
    va = normalize_venue(entry, entry_source)
    vb = normalize_venue(record, TitleSource.MARKUP)
    if not va.key or not vb.key:
        return None
    if va.key == vb.key:
        return True, True
    if venues_equivalent(va, vb, short_titles=short_titles).equivalent:
        return True, False
    if is_abbreviation_of(va.key, vb.key) or is_abbreviation_of(vb.key, va.key):
        return True, False
    for s in short_titles:
        sk = fold_key(decode_title(s, TitleSource.MARKUP).text)
        if sk and (is_abbreviation_of(va.key, sk) or is_abbreviation_of(sk, va.key)):
            return True, False
    if venues_core_subset(va, vb):
        return None  # one name inside the other: neither the same venue nor provably another
    return _undecided_or_different(entry, entry_source, record, extracted=extracted)


def _extracted(entry: EntryFacts) -> bool:
    """The entry's values were read from a rendered reference, not from a ``.bib`` entry."""
    return entry.source_format not in (RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY)


def _acronym_token(text: str, source: TitleSource) -> str | None:
    """The folded token of a venue written as one acronym in capitals (``ICML``, ``AISTATS``)."""
    words = decode_title(text, source).text.split()
    if len(words) != 1:
        return None
    word = words[0].strip(".,;:()")
    letters = [c for c in word if c.isalpha()]
    if len(letters) < 2 or not all(c.isupper() for c in letters):
        return None
    return fold_key(word) or None


def _undecided_or_different(
    entry: str, entry_source: TitleSource, record: str, *, extracted: bool
) -> tuple[bool, bool] | None:
    """The last tests of the ``venue`` comparator, for venues the equivalence tests did not
    match. A difference is only stated when nothing ties the two venues together:

    * the record is a short acronym (DBLP gives ``ICML`` for "International Conference on
      Machine Learning, ICML 2023, Honolulu"): an acronym the entry contains or abbreviates is
      the same venue, but the record offers no display form to propose; any other acronym
      cannot be judged against a spelled-out venue. Unknown either way;
    * the entry is an acronym the record contains or abbreviates (``ICLR`` ~ "International
      Conference on Learning Representations"): the same venue in another form;
    * one venue is a contiguous part of the other: in a value extracted from a rendered
      reference the venue may have been cut (``Informaticae`` read from "Fundam.
      Informaticae"), so the difference is unknown; in a ``.bib`` value it is a different
      venue (``Nature`` ~ ``Nature Communications``);
    * the venues differ only in word spacing (``Euro surveillance ...`` ~
      ``Eurosurveillance``): unknown.
    """
    ta = tuple(fold_key(decode_title(entry, entry_source).text).split())
    tb = tuple(fold_key(decode_title(record, TitleSource.MARKUP).text).split())
    if not ta or not tb:
        return None
    acr_record = _acronym_token(record, TitleSource.MARKUP)
    if acr_record is not None:
        return None
    acr_entry = _acronym_token(entry, entry_source)
    if acr_entry is not None:
        if acr_entry in tb or acr_entry == _initials(tb):
            return True, False
        return None
    if _contains_run(ta, tb) or _contains_run(tb, ta):
        return None if extracted else (False, False)
    ja, jb = "".join(ta), "".join(tb)
    if min(len(ja), len(jb)) >= 6 and (ja.startswith(jb) or jb.startswith(ja)):
        return None
    return False, False


def _number_key(text: str) -> str:
    folded = "".join(fold_quotes(fold_dashes(text.replace("{", "").replace("}", ""))).casefold().split())
    out: list[str] = []
    digits = ""
    for ch in folded:
        if ch.isdecimal():
            digits += ch
            continue
        if digits:
            out.append(str(int(digits)))
            digits = ""
        out.append(ch)
    if digits:
        out.append(str(int(digits)))
    key = "".join(out)
    while "--" in key:
        key = key.replace("--", "-")
    return key


def numbers_equal(entry: str, record: str) -> bool | None:
    """``number`` comparator: integer forms (``05`` ~ ``5``), dashes folded."""
    a, b = _number_key(entry), _number_key(record)
    if not a or not b:
        return None
    return a == b


def _entry_pages(entry: EntryFacts, text: str | None) -> Pages:
    art: str | None = None
    for name in ("eid", "articleno"):
        art = field_text(entry.fields.get(name))
        if art:
            break
    return parse_pages(text, article_number=art or None)


def _pages_equal(entry_pages: Pages, record: str) -> bool | None:
    rec = parse_pages(record)
    same = pages_equal(entry_pages, rec)
    # an article number delivered as the record's only "page" ('123' ~ eid = {123})
    if (
        same is not True
        and entry_pages.article_number is not None
        and rec.kind == "single"
        and rec.first is not None
        and rec.first.casefold() == entry_pages.article_number.casefold()
    ):
        return True
    return same


def _publisher_tokens(text: str, source: TitleSource) -> tuple[tuple[str, ...], tuple[str, ...]]:
    venue = normalize_venue(text, source)
    tokens = venue.key.split()
    while tokens and tokens[-1] in LEGAL_FORMS | {"and"}:
        tokens.pop()
    return tuple(tokens), venue.acronyms


def _initials(tokens: tuple[str, ...]) -> str:
    return "".join(t[0] for t in tokens if t not in _FUNCTION_WORDS)


def _contains_run(longer: tuple[str, ...], shorter: tuple[str, ...]) -> bool:
    n = len(shorter)
    return any(longer[i : i + n] == shorter for i in range(len(longer) - n + 1))


def publishers_equal(entry: str, entry_source: TitleSource, record: str) -> bool | None:
    """``publisher`` comparator (see the module docstring)."""
    ta, acr_a = _publisher_tokens(entry, entry_source)
    tb, acr_b = _publisher_tokens(record, TitleSource.MARKUP)
    if not ta or not tb:
        return None
    if ta == tb:
        return True
    shorter, longer = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if _contains_run(longer, shorter) and any(t not in _GENERIC_PUBLISHER_TOKENS for t in shorter):
        return True
    for single, other, acronyms in ((ta, tb, acr_b), (tb, ta, acr_a)):
        if len(single) == 1 and len(other) > 1:
            token = single[0]
            if token in acronyms or (len(token) >= 2 and token == _initials(other)):
                return True
    return False


# --------------------------------------------------------------------------- field_differs
def _field_differs(subject: CheckInput, params: FieldDiffersParams) -> CheckOutcome:
    entry = subject.entry
    best = _best(subject)
    if entry is None or best is None:
        return CheckOutcome(value=None)
    record = getattr(best, params.attr)
    if not isinstance(record, str) or not record.strip():
        return CheckOutcome(value=None)
    ff = entry.fields.get(params.field)
    missing = _missing(ff)
    if missing is None:
        return CheckOutcome(value=None)
    if missing and params.comparator == "pages":
        numbered = _entry_pages(entry, None)
        if numbered.kind == "article_number":  # no pages, but an eid/articleno
            return _differs(_pages_equal(numbered, record), record)
    if missing:
        if params.missing_counts:
            return CheckOutcome(value=True, expected=record)
        return CheckOutcome(value=None)
    assert ff is not None
    got = _entry_value(ff)
    if got is None:
        return CheckOutcome(value=None)
    text, source = got
    same: bool | None
    if params.comparator == "title":
        same = titles_equal(text, source, record)
        if same is False and _subtitle_only(text, source, record):
            same = None
    elif params.comparator == "venue":
        if _series_container(entry, best, record):
            return CheckOutcome(value=None)
        res = venues_same(text, source, record, best.short_container_titles, extracted=_extracted(entry))
        same = None if res is None else res[0]
    elif params.comparator == "number":
        if _aggregator_only(subject, best):
            # OpenAlex gives volumes without issues an issue "1" (JMLR numbers its articles):
            # an aggregator's issue alone is no evidence of a wrong number
            return CheckOutcome(value=None)
        same = numbers_equal(text, record)
    elif params.comparator == "pages":
        same = _pages_equal(_entry_pages(entry, text), record)
    else:
        same = publishers_equal(text, source, record)
    return _differs(same, record)


#: Providers that aggregate other sources' metadata (their values are not a registry's own).
AGGREGATOR_PROVIDERS: Final = frozenset({"openalex", "semanticscholar"})


def _aggregator_only(subject: CheckInput, best: ProviderFacts) -> bool:
    """The matched record is an aggregator's, and no registry of record holds the same facts."""
    evidence = subject.evidence or {}
    holders = {name for name, facts in evidence.items() if name != "best" and facts == best}
    return bool(holders) and holders <= AGGREGATOR_PROVIDERS


def _year_differs(subject: CheckInput, params: NoParams) -> CheckOutcome:
    """``metadata.year_differs``: the entry year is none of the matched record's years (issued,
    print, online, posted: the year set of ``year.distance@1``). An entry citing the print year
    of an article published online the year before is right."""
    entry = subject.entry
    best = _best(subject)
    if entry is None or best is None or entry.year is None or best.year is None:
        return CheckOutcome(value=None)
    years = best.years or (best.year,)
    if entry.year in years:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, expected=str(best.year))


def _series_container(entry: EntryFacts, best: ProviderFacts, record: str) -> bool:
    """``verdict.book_series@1`` for chapters: the record's container is the book series the
    entry names in its own ``series`` field, not the volume its ``booktitle`` names."""
    ff = entry.fields.get("series")
    if ff is None or _missing(ff) is not False:
        return False
    got = _entry_value(ff)
    return got is not None and is_entry_series(got[0], record, got[1])


def _differs(same: bool | None, record: str) -> CheckOutcome:
    if same is None:
        return CheckOutcome(value=None)
    return CheckOutcome(value=not same, expected=None if same else record)


# --------------------------------------------------------------------------- authors
def _family_keys(name: str) -> frozenset[str]:
    """Comparison keys of one family name: folded (anyascii), German transliteration, and
    without leading lower-case particles (``van der Waals`` -> ``waals``)."""
    keys = {fold_name(name), fold_name(name.translate(_GERMAN_TABLE))}
    tokens = name.split()
    i = 0
    while i < len(tokens) - 1 and tokens[i][:1].islower():
        i += 1
    if i:
        rest = " ".join(tokens[i:])
        keys.update({fold_name(rest), fold_name(rest.translate(_GERMAN_TABLE))})
    keys.discard("")
    return frozenset(keys)


def families_compatible(a: str, b: str) -> bool:
    """Two family names agree when any of their comparison keys are equal."""
    return bool(_family_keys(a) & _family_keys(b))


_WHOLE_BOOKS: Final = frozenset({WorkKind.BOOK, WorkKind.EDITED_BOOK})


def _reordered(mine: Sequence[str], theirs: Sequence[str]) -> bool:
    """The same family names in another order."""
    if len(mine) != len(theirs) or list(mine) == list(theirs):
        return False
    left = list(theirs)
    for name in mine:
        hit = next((i for i, other in enumerate(left) if families_compatible(name, other)), None)
        if hit is None:
            return False
        left.pop(hit)
    return True


def _group_against_people(entry: EntryFacts, best: ProviderFacts) -> bool:
    """``authors.corporate_vs_persons@1``: one side names only a group (a collaboration cited by
    its name) and the other lists people; the two lists cannot be compared name by name."""
    return entry.authors_corporate_only != best.authors_corporate_only


def _author_families_match(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    best = _best(subject)
    if entry is None or best is None or not entry.author_families or not best.author_families:
        return CheckOutcome(value=None)
    if _group_against_people(entry, best):
        return CheckOutcome(value=None)
    mine, theirs = entry.author_families, best.author_families
    if best.work_kind in _WHOLE_BOOKS and _reordered(mine, theirs):
        # verdict.book_author_order@1: editions of a book order their authors differently
        return CheckOutcome(value=None)
    findings: dict[str, SubFinding] = {}
    for i in range(max(len(mine), len(theirs))):
        e = mine[i] if i < len(mine) else None
        r = theirs[i] if i < len(theirs) else None
        if e is None:
            assert r is not None
            if entry.authors_truncated:
                continue  # 'and others': the tail is explained
            disc = f"missing:{fold_name(r)}"
            sf = SubFinding(discriminator=disc, expected=r, message_args={"author": r})
        elif r is None:
            disc = f"extra:{fold_name(e)}"
            sf = SubFinding(discriminator=disc, original=e, message_args={"author": e})
        elif families_compatible(e, r):
            continue
        else:
            disc = f"differs:{fold_name(e)}:{fold_name(r)}"
            sf = SubFinding(discriminator=disc, original=e, expected=r, message_args={"author": e})
        findings.setdefault(disc, sf)
    ordered = tuple(findings[d] for d in sorted(findings))
    return CheckOutcome(value=not ordered, findings=ordered)


def _author_count(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    best = _best(subject)
    if entry is None or best is None or entry.author_count == 0 or not best.author_families:
        return CheckOutcome(value=None)
    if _group_against_people(entry, best):
        return CheckOutcome(value=None)
    mine, theirs = entry.author_count, len(best.author_families)
    args = {"entry_count": str(mine), "record_count": str(theirs)}
    if mine == theirs or (entry.authors_truncated and mine < theirs):
        return CheckOutcome(value=False, message_args=args)
    return CheckOutcome(value=True, expected=str(theirs), message_args=args)


# --------------------------------------------------------------------------- type / venue form
def _kind_text(kind: WorkKind) -> str:
    return kind.value.replace("_", " ")


def _type_compatible(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    best = _best(subject)
    if entry is None or best is None or best.work_kind is None:
        return CheckOutcome(value=None)
    kind = best.work_kind
    args = {"work_kind": _kind_text(kind)}
    allowed = TYPE_COMPATIBILITY.get(entry.type.casefold())
    if allowed is None or kind in _UNJUDGED_KINDS:
        return CheckOutcome(value=None, message_args=args)
    return CheckOutcome(value=kind in allowed, message_args=args)


def _venue_form_differs(subject: CheckInput, params: VenueFormParams) -> CheckOutcome:
    entry = subject.entry
    best = _best(subject)
    if entry is None or best is None or not best.container_title:
        return CheckOutcome(value=None)
    record = best.container_title
    if _series_container(entry, best, record) or SERIES_CONTAINER_FLAG in best.flags:
        # a chapter of a series volume: a booktitle naming the series is no abbreviated form of
        # the volume title
        return CheckOutcome(value=None)
    if not any(ch.isupper() for ch in record):
        # The registry lost the capitalization (OpenAlex reports "neural information processing
        # systems"): it is no display form to propose.
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    compared = False
    unknown = False
    for name in sorted(set(params.fields)):
        ff = entry.fields.get(name)
        if ff is None or _missing(ff) is not False:
            continue
        got = _entry_value(ff)
        if got is None:
            unknown = True
            continue
        res = venues_same(got[0], got[1], record, best.short_container_titles, extracted=_extracted(entry))
        if res is None:
            unknown = True
            continue
        compared = True
        same_venue, same_form = res
        if same_venue and not same_form:
            findings.append(
                SubFinding(discriminator=name, field=name, original=ff.raw or got[0], expected=record)
            )
    if findings:
        return CheckOutcome(value=True, findings=tuple(findings))
    if not compared or unknown:
        return CheckOutcome(value=None)
    return CheckOutcome(value=False)


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec(
        name="metadata.author_count",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_author_count,
        message_args=("entry_count", "record_count"),
    ),
    CheckSpec(
        name="metadata.author_families_match",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_author_families_match,
        message_args=("author",),
    ),
    CheckSpec(
        name="metadata.field_differs",
        version="1.2.0",
        scope="entry",
        params_model=FieldDiffersParams,
        fn=_field_differs,
    ),
    CheckSpec(
        name="metadata.year_differs",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_year_differs,
    ),
    CheckSpec(
        name="metadata.type_compatible",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_type_compatible,
        message_args=("work_kind",),
    ),
    CheckSpec(
        name="metadata.venue_form_differs",
        version="1.3.0",
        scope="entry",
        params_model=VenueFormParams,
        fn=_venue_form_differs,
    ),
)
