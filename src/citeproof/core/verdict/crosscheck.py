"""Cross-checks an accusation against a plain-text reference must pass (``verdict.text_cross_check@1``).

A reference read from pasted text, ``.txt``, ``.docx`` or ``.odt`` is a reading, not a record:
even when every field was read without a doubt flag, a difference between the reading and a
registry record may come from the registry (an affiliation deposited as an author, a name with
its parts in the wrong slots, an encoding fault, a conference name where the series is meant) or
from a name written in another of its usual forms. Before such a reference is charged with an
identity difference (``METADATA_MISMATCH``) or said to mix two works (``HYBRID_SUSPECTED``), the
difference must be confirmed by something independent of the single comparison that found it:

* **names**: printed family names that are a part of the record's family name (a compound name
  cited by one part, a particle or a generational suffix run into the name), that stand in the
  record's given names (family and given exchanged), or that differ from a record name by one
  letter (a typing slip on either side) are *near* that name. Authors are charged as different
  only when the printed list is not, name by name and in order, near the record's; two lists
  are disjoint (a hybrid side) only when no printed name is near any record name. A record list
  holding an entry that is not a person's name (digits, an e-mail address, a long phrase such
  as an affiliation, text decoded with the wrong character set) proves nothing about names, and
  neither does a record list of group names only (``REMEDY Investigators``, ``ATLAS
  Collaboration``: a reference may print the writing committee in full where the registry lists
  only the group; ``verdict.group_record@1``, :func:`record_names_group`);
* **venue**: the printed venue must be a clean name: a venue read starting with a lone Roman or
  Arabic numeral and a stop (``I. The Zeltic Journal``, ``2. Journal of``), with a part label
  (``Part I.``), with ``In`` or with a person's name (``A. Smith,``, ``Smith, J.``) is a reading
  that ran over a field boundary. It is charged as another venue only when it is not an
  abbreviation of any name the record or the shipped venue lists give the work's venue (each
  printed word the start of a later word of the name, in order, words of the name may be left
  out; a word of six or more letters may differ by one letter).

Everything here is pure and deterministic; nothing is looked up.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Final

from anyascii import anyascii
from rapidfuzz.distance import OSA

from citeproof.core.normalize.groups import is_group_name
from citeproof.core.normalize.names import fold_name
from citeproof.model.person import Person
from citeproof.model.record import BibRecord

__all__ = [
    "CROSS_CHECK_RULE",
    "author_difference_unconfirmed",
    "authors_near_in_order",
    "container_start_irregular",
    "irregular_venue_reading",
    "name_near",
    "names_disjoint",
    "part_numbers_differ",
    "record_names_group",
    "record_names_irregular",
    "romanised_key",
    "short_name",
    "title_repeats_itself",
    "titles_differ_only_in_form",
    "venue_consistent",
    "venue_place_tail",
]

CROSS_CHECK_RULE: Final = "verdict.text_cross_check@1"

#: Shortest name part that may stand for a whole name by containment (``garcia`` in
#: ``morenogarcia``); shorter parts (``li``, ``wu``) are too common to say anything.
_PART_MIN: Final = 4
#: Shortest name that may differ from another by one letter and still be the same name.
_SLIP_MIN: Final = 5
#: More words than a person's family name has: an affiliation or a phrase.
_PHRASE_WORDS: Final = 5
#: UTF-8 bytes decoded as Latin-1: a capital A with circumflex or tilde before a byte of the upper half.
_MOJIBAKE_RE: Final = re.compile("[\u00c2\u00c3][\u0080-\u00bf]")
_NOT_NAME_RE: Final = re.compile(r"[0-9@{}]")

#: Starts of a container reading that ran over a field boundary (``verdict.text_cross_check@1``):
#: a lone Roman or Arabic numeral with a stop (the end of a title's part number, ``... LATTICES. I.``),
#: a part label, the ``In`` of an edited book, or a person's name (an editor list).
_CONTAINER_START_RES: Final = (
    re.compile(r"^\s*(?:[IVX]{1,4}|[0-9]{1,3})\s*[.)]\s"),
    re.compile(
        r"^\s*(?:Part|Pt|Section|Sect|Teil|Tome|Vol)\.?\s+(?:[IVXLC]{1,4}|[0-9]{1,3})\b", re.IGNORECASE
    ),
    re.compile(r"^\s*In\s"),
    re.compile("^\\s*(?:[A-Z]\\.\\s*){1,3}[A-Z][a-z\u00e0-\u00ff]+\\s*,"),
    re.compile("^\\s*[A-Z][a-z\u00e0-\u00ff]+,\\s+[A-Z]\\.(?:[\\s,;]|$)"),
)


def _keys(person: Person) -> tuple[str, ...]:
    """Folded family keys of ``person``: the whole family (with particles) and each of its
    words."""
    text = (
        person.literal
        if person.literal is not None
        else " ".join(p for p in (person.von, person.family) if p)
    )
    if not text:
        return ()
    words = [fold_name(w) for w in re.split("[\\s\\-\u2010\u2011]+", text)]
    whole = fold_name(text)
    return tuple(dict.fromkeys(k for k in (whole, *words) if k))


def _given_keys(person: Person) -> tuple[str, ...]:
    if not person.given:
        return ()
    return tuple(
        k for k in (fold_name(w) for w in re.split("[\\s\\-.\u2010\u2011]+", person.given)) if len(k) >= 3
    )


#: Spelling variants of the usual romanisations of one sound (Korean, Chinese, Japanese, Russian
#: and others), folded in this order:
#:
#: * the Korean family name written ``Jeong``, ``Jung``, ``Chung`` or ``Chong``;
#: * ``tsch``/``tch``/``ts``/``tz``/``c`` for one sound (``Tschaikowsky``, ``Tchaikovsky``;
#:   ``Kuznetsov``/``Kuznecov``);
#: * Hepburn against Kunrei-shiki Japanese: ``tsu``/``tu``, ``chi``/``ti``, ``shi``/``si``,
#:   ``fu``/``hu``, ``ji``/``zi`` (``Tsuchiya``/``Tutiya``, ``Fujita``/``Huzita``);
#: * ``yo``/``jo`` after a consonant for the Russian ``ё``, also written ``e``
#:   (``Zhuravlyov``/``Zhuravlev``);
#: * ``shch``/``sch``/``sh``/``sc`` (``Shcherbakov``, ``Sherbakov``, ``Ščerbakov``);
#: * ``ee``/``y``/``j``/``i`` (``Lee``, ``Yi``, ``Li``; ``Yuryev``/``Jurjev``), ``oo``/``u``
#:   (``Woo``, ``Wu``), ``w``/``v`` and a final ``-off`` for ``-ov`` (``Rachmaninow``,
#:   ``Rachmaninoff``);
#: * an ``h`` after a consonant (``Choe``/``Coe``, ``Khan``/``Kan``, ``Zh``/``Z``) and a doubled letter.
_ROMAN_FOLDS: Final = (
    (re.compile(r"^(?:ch|j)(?:eo|u|o)ng$"), "jung"),
    (re.compile("tsch|tch|ts|tz"), "c"),
    (re.compile("tu"), "cu"),
    (re.compile("chi"), "ti"),
    (re.compile("shi"), "si"),
    (re.compile("fu"), "hu"),
    (re.compile("ji"), "zi"),
    (re.compile("(?<=[bcdfgklmnpqrstvwxz])[yj]o"), "e"),
    (re.compile("shch|sch|sh|sc"), "s"),
    (re.compile("ee|y|j"), "i"),
    (re.compile("oo"), "u"),
    (re.compile("w"), "v"),
    (re.compile("(?<=o)ff?$"), "v"),
    (re.compile("(?<=[bcdfgjklmnpqrstvwxz])h"), ""),
    (re.compile(r"(.)\1+"), r"\1"),
)


def romanised_key(key: str) -> str:
    """A folded family key with the spelling variants of the usual romanisations folded
    together (``verdict.name_romanisation@1``): two keys equal here, or one letter apart when
    both have five letters or more, may be one name written in two systems."""
    for pattern, repl in _ROMAN_FOLDS:
        key = pattern.sub(repl, key)
    return key


def _close(a: str, b: str) -> bool:
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= _PART_MIN and short in long_:
        return True
    if min(len(a), len(b)) >= _SLIP_MIN and OSA.distance(a, b) <= 1:
        return True
    ra, rb = romanised_key(a), romanised_key(b)
    return ra == rb or (min(len(ra), len(rb)) >= _SLIP_MIN and OSA.distance(ra, rb) <= 1)


#: A family name this short (``Li``, ``Wu``, ``Pak``, ``Choe``) is written in more than one
#: romanisation and shared by very many people: a difference in it says nothing either way.
SHORT_NAME_MAX: Final = 4


def _short(person: Person) -> bool:
    keys = _keys(person)
    return bool(keys) and len(keys[0]) <= SHORT_NAME_MAX


def short_name(person: Person) -> bool:
    """Whether ``person``'s family name has at most :data:`SHORT_NAME_MAX` letters (``Lee``,
    ``Wu``): such a name is shared by very many people and has several romanisations."""
    return _short(person)


def name_near(printed: Person, person: Person) -> bool:
    """A printed name is near a record ``person``: one of its family keys (the whole family or
    one of its words) equals or is a part of one of the record's family keys, is one letter from
    it, or is one of the record's given names."""
    keys = _keys(person)
    givens = _given_keys(person)
    for p in _keys(printed):
        if any(_close(p, k) for k in keys):
            return True
        if len(p) >= 3 and p in givens:
            return True
    return False


def _people(names: Sequence[Person]) -> list[Person]:
    return [p for p in names if not p.is_others]


def authors_near_in_order(printed: Sequence[Person], record: Sequence[Person]) -> bool:
    """Every printed person is near a record person, the printed persons in the record's order
    (the record may hold more names: the reference left co-authors out)."""
    mine, people = _people(printed), _people(record)
    if not mine or not people:
        return False
    pos = 0
    for person in mine:
        while pos < len(people) and not name_near(person, people[pos]):
            pos += 1
        if pos == len(people):
            return False
        pos += 1
    return True


def names_disjoint(printed: Sequence[Person], record: Sequence[Person]) -> bool:
    """No printed name is near any record name, and at least one printed name is longer than
    :data:`SHORT_NAME_MAX` letters: the two author lists are truly disjoint. Short names
    (``Wu``, ``Li``) are spelled in several romanisations, so lists of them are not compared."""
    people, mine = _people(record), _people(printed)
    if all(_short(p) for p in mine):
        return False
    return not any(name_near(m, person) for m in mine for person in people)


def _matched(printed: Sequence[Person], record: Sequence[Person]) -> list[Person]:
    """The printed persons that are near a distinct record person, in any order (a maximum
    matching, so that one record name is never used twice)."""
    taken_by: dict[int, int] = {}

    def assign(i: int, seen: set[int]) -> bool:
        for j, person in enumerate(record):
            if j in seen or not name_near(printed[i], person):
                continue
            seen.add(j)
            if j not in taken_by or assign(taken_by[j], seen):
                taken_by[j] = i
                return True
        return False

    done = {i for i in range(len(printed)) if assign(i, set())}
    return [printed[i] for i in sorted(done)]


def author_difference_unconfirmed(printed: Sequence[Person], record: Sequence[Person]) -> str | None:
    """Why a printed author list that differs from a record's is not shown to name other
    people, or ``None`` when it is:

    * every printed name is near a record name in the record's order (a form of the name);
    * every printed name is near a distinct record name in another order (a registry often
      deposits the corresponding author first; the order is reported, never charged);
    * the printed names with no near record name are all short (``Wu``, ``Yi``, ``Pak``):
      another romanisation of a short name cannot be told from another person.
    """
    mine, people = _people(printed), _people(record)
    if not mine or not people:
        return None
    if authors_near_in_order(mine, people):
        return "every printed name is a form of a record name, in the record's order"
    matched = _matched(mine, people)
    unmatched = [p for p in mine if not any(p is m for m in matched)]
    if not unmatched:
        return "the printed names are the record's names in another order"
    if all(_short(p) for p in unmatched):
        return "the printed names without a record match are short names written in another romanisation"
    return None


def record_names_irregular(record: Sequence[Person]) -> str | None:
    """Why a registry's author list cannot be relied on to state a name difference, or ``None``:
    an entry with digits, an e-mail address or braces, a phrase of five or more words (an
    affiliation), or characters decoded with the wrong character set."""
    for p in record:
        if p.is_others:
            continue
        text = " ".join(x for x in (p.literal, p.given, p.von, p.family) if x)
        if _NOT_NAME_RE.search(text):
            return f"record name {text[:40]!r} holds digits or symbols"
        if _MOJIBAKE_RE.search(text):
            return f"record name {text[:40]!r} is decoded with the wrong character set"
        family = p.literal if p.literal is not None else (p.family or "")
        if len(family.split()) >= _PHRASE_WORDS or "," in family:
            return f"record name {family[:40]!r} is a phrase, not a name"
    return record_names_group(record)


def record_names_group(record: Sequence[Person]) -> str | None:
    """``verdict.group_record@1``: why a registry's author list is not compared name by name with
    a printed list, or ``None``: every name of the record is the name of a group
    (:func:`~citeproof.core.normalize.groups.is_group_name`), whether the registry sent it as a
    name literal, as a family name alone or split into given and family (``REMEDY`` and
    ``Investigators``). A reference may print the members of the writing committee where the
    registry lists only the group, so a list of groups says nothing about the persons named."""
    people = _people(record)
    if not people:
        return None
    texts = [" ".join(x for x in (p.literal, p.given, p.von, p.family) if x) for p in people]
    if all(is_group_name(t) for t in texts):
        return f"the record lists only group names ({texts[0][:40]!r})"
    return None


def container_start_irregular(text: str | None) -> str | None:
    """Why a venue read from a reference starts like text of another field, or ``None``."""
    if not text:
        return None
    for pattern in _CONTAINER_START_RES:
        if pattern.search(text):
            return f"venue {text[:40]!r} starts like another field"
    return None


#: Venue fields of a reference read from plain text.
VENUE_FIELDS: Final = ("journal", "booktitle", "journaltitle")


def irregular_venue_reading(record: BibRecord) -> str | None:
    """Why the venue a plain-text reference was read with shows that the reading crossed a field
    boundary (:func:`container_start_irregular`), or ``None``. The title next to such a venue
    may have lost its last words to it (``... BRAIDED LATTICES. I. The Zeltic Journal``),
    so neither the reference's title nor its venue can be relied on."""
    fields = record.effective_fields()
    for name in VENUE_FIELDS:
        fv = fields.get(name)
        if fv is None:
            continue
        why = container_start_irregular(fv.raw if fv.raw is not None else fv.value)
        if why is not None:
            return f"{name}: {why}"
    return None


_STOP: Final = frozenset(
    {"of", "the", "and", "for", "in", "on", "to", "de", "der", "des", "la", "le", "et", "und", "a", "an"}
)


def _all_tokens(text: str) -> list[str]:
    return "".join(ch if ch.isalnum() else " " for ch in anyascii(text).casefold()).split()


def _tokens(text: str) -> list[str]:
    return [t for t in _all_tokens(text) if t not in _STOP]


def _abbreviates(word: str, target: str) -> bool:
    if target.startswith(word) and (len(word) >= 3 or len(word) == len(target) or len(word) == 1):
        return True
    return len(word) >= 6 and len(target) >= 6 and OSA.distance(word, target) <= 1


def _acronym(word: str, name: list[str], all_words: list[str]) -> bool:
    """``word`` (two to eight letters) is made of the first letters of the name's words, with
    or without its short words (``SEAL`` for "Simulated Evolution and Learning")."""
    if not (2 <= len(word) <= 8 and word.isalpha()):
        return False
    return word in ("".join(w[0] for w in name), "".join(w[0] for w in all_words))


#: Words a proceedings name may carry or leave out on either side (``Proc.``, ``Proceedings of
#: the``), an ordinal (``12th``, ``Second``) and a year: not part of the venue's name.
_PROCEEDINGS_WORDS: Final = frozenset({"proc", "procs", "proceedings", "conf", "conference"})
_ORDINAL_RE: Final = re.compile(
    r"^(?:[0-9]+(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)$"
)
_YEAR_RE: Final = re.compile(r"^(?:1[89]|20)[0-9]{2}$")


def _without_edition(tokens: list[str]) -> list[str]:
    return [t for t in tokens if not (_YEAR_RE.match(t) or _ORDINAL_RE.match(t))]


def _without_proceedings(tokens: list[str]) -> list[str]:
    return [t for t in _without_edition(tokens) if t not in _PROCEEDINGS_WORDS]


def _initials_run(word: str, theirs: list[str], pos: int) -> int:
    """``word`` (two to six letters) spells the first letters of the record words from ``pos``
    on (``TGRS`` for "Transactions on Geoscience and Remote Sensing", ``JGR`` for "Journal of
    Geophysical Research"): the index after the run, else ``-1``."""
    if not (2 <= len(word) <= 6 and word.isalpha()):
        return -1
    for start in range(pos, len(theirs) - len(word) + 1):
        if "".join(t[0] for t in theirs[start : start + len(word)]) == word:
            return start + len(word)
    return -1


def _in_order(mine: list[str], theirs: list[str]) -> bool:
    pos = 0
    for w in mine:
        while pos < len(theirs) and not _abbreviates(w, theirs[pos]):
            pos += 1
        if pos == len(theirs):
            return False
        pos += 1
    return True


def _in_order_with_runs(mine: list[str], theirs: list[str]) -> bool:
    """Like :func:`_in_order`, trying each printed word first as a run of initials."""
    pos = 0
    for w in mine:
        after = _initials_run(w, theirs, pos)
        if after >= 0 and not (pos < len(theirs) and _abbreviates(w, theirs[pos])):
            pos = after
            continue
        while pos < len(theirs) and not _abbreviates(w, theirs[pos]):
            pos += 1
        if pos == len(theirs):
            return False
        pos += 1
    return True


def _ampersand_acronym(printed: str, name: str) -> bool:
    """``A&A`` for "Astronomy & Astrophysics", ``P&S`` for "Physics and Society": capitals
    joined by ``&`` or ``/`` that spell the first letters of the name's words."""
    compact = re.sub(r"\s+", "", printed)
    if not re.fullmatch(r"[A-Z]{1,4}(?:[&/][A-Z]{1,4})+", compact):
        return False
    letters = re.sub("[&/]", "", compact).casefold()
    return letters in ("".join(w[0] for w in _tokens(name)), "".join(w[0] for w in _all_tokens(name)))


#: A trailing parenthesised qualifier of a printed venue: a place (``(Paris)``, ``(London,
#: England)``) or an edition note (``(Clinical Research Ed.)``), as NLM and older abbreviations
#: print it. A group with a digit, a lone letter or a section word (``(A)``, ``(Section B)``)
#: names a part of the venue and is kept.
_VENUE_QUALIFIER_RE: Final = re.compile(r"\s*\(([^()]*)\)\s*\.?\s*$")
_SECTION_WORDS: Final = frozenset({"section", "sect", "series", "ser", "part", "pt", "sec"})


def _without_qualifier(printed: str) -> str | None:
    """``printed`` without a trailing place or edition qualifier in brackets, or ``None`` when
    it has none (``verdict.venue_qualifier@1``)."""
    m = _VENUE_QUALIFIER_RE.search(printed)
    if m is None or not printed[: m.start()].strip():
        return None
    words = _all_tokens(m.group(1))
    if not words or any(any(ch.isdigit() for ch in w) for w in words):
        return None
    if any(len(w) == 1 or w in _SECTION_WORDS for w in words) or not any(len(w) >= 3 for w in words):
        return None
    return printed[: m.start()]


def venue_consistent(printed: str, names: Iterable[str]) -> bool:
    """:func:`_venue_consistent` for ``printed`` as it stands or without a trailing place or
    edition qualifier in brackets (``Lancet (London, England)``, ``J. Phys. (Paris)``)."""
    names = list(names)
    if _venue_consistent(printed, names):
        return True
    bare = _without_qualifier(printed)
    return bare is not None and _venue_consistent(bare, names)


#: A full stop after a word: an abbreviated word of a venue name.
_ABBREVIATED_WORD_RE: Final = re.compile(r"[A-Za-z\u00c0-\u024f]\.(?:\s|$)")


def venue_place_tail(printed: str, names: Iterable[str]) -> bool:
    """``verdict.venue_qualifier@1``: ``printed`` is an abbreviated venue name (two or more
    abbreviated words) whose words all abbreviate a name of the record's venue except a last,
    capitalised word: a place or series word after the abbreviation (``C. R. Acad. Sci. Paris``).
    Such a venue is neither confirmed nor charged as another venue."""
    words = printed.split()
    if len(words) < 3:
        return False
    last = words[-1].strip(".,;:")
    head = " ".join(words[:-1])
    if not last[:1].isupper() or not last.isalpha() or len(_ABBREVIATED_WORD_RE.findall(head)) < 2:
        return False
    return _venue_consistent(head, list(names))


def _venue_consistent(printed: str, names: Iterable[str]) -> bool:
    """``printed`` is a word-by-word abbreviation of one of ``names``: each printed word starts a
    later word of the name, in order, and words of the name may be left out ("Proc Biol Sci" for
    "Proceedings of the Royal Society B: Biological Sciences"), or the two are equal once
    spaces are removed. At least one printed word has three or more letters. A printed word may
    also spell the first letters of a run of the name's words (``IEEE TGRS``, ``JGR Earth
    Surface``); capitals joined by ``&`` may spell the whole name (``A&A``); and the words of a
    proceedings name (``Proc.``, ``Conference``), ordinals and years may be on one side only
    (``verdict.venue_forms@1``)."""
    names = list(names)
    if any(_ampersand_acronym(printed, name) for name in names):
        return True
    mine = _tokens(printed)
    if not mine or not any(len(w) >= 3 for w in mine):
        return False
    for name in names:
        theirs = _tokens(name)
        if not theirs:
            continue
        if "".join(mine) == "".join(theirs):
            return True
        if len(mine) == 1 and _acronym(mine[0], theirs, _all_tokens(name)):
            return True
        for a, b in ((mine, theirs), (_without_edition(mine), _without_edition(theirs)),
                     (_without_proceedings(mine), _without_proceedings(theirs))):  # fmt: skip
            if a and b and (_in_order(a, b) or _in_order_with_runs(a, b)):
                return True
    return False


def title_repeats_itself(title: str | None) -> bool:
    """A registry title that repeats its own main title after a colon (``A study of X: A study
    of X``): a deposit fault, not a title to compare."""
    if not title or ":" not in title:
        return False
    head, _, rest = title.partition(":")
    a, b = _tokens(head), _tokens(rest)
    if len(a) < 3:
        return False
    return any(b[i : i + len(a)] == a for i in range(len(b) - len(a) + 1))


#: Number words a title may print where the registry has digits, or the reverse.
_NUMBER_WORDS: Final = {
    w: str(i)
    for i, w in enumerate(
        (
            *("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"),
            *("eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen"),
            *("eighteen", "nineteen", "twenty"),
        )
    )
}


def _numbers_as_digits(tokens: list[str]) -> list[str]:
    return [_NUMBER_WORDS.get(t, t) for t in tokens]


def titles_differ_only_in_form(printed: str | None, registry: str | None) -> bool:
    """The printed title and the registry's differ only in spacing, punctuation, case, letters
    written with or without accents or in another script's transcription (``Directon-resin``
    for ``Direct On-Resin``, ``Y3Al5O12`` for ``Y 3 Al 5 O 12``), or in short words (an
    article or preposition added or left out), or in a number written as a word or in digits
    (``three`` for ``3``)."""
    if not printed or not registry:
        return False
    a, b = _all_tokens(printed), _all_tokens(registry)
    if not a or not b:
        return False
    if "".join(a) == "".join(b):
        return True
    if [w for w in a if w not in _STOP] == [w for w in b if w not in _STOP]:
        return True
    a, b = _numbers_as_digits(a), _numbers_as_digits(b)
    return [w for w in a if w not in _STOP] == [w for w in b if w not in _STOP]


#: A part number of a title: after a part word (``Part II``, ``Pt. 2``, ``Teil 3``, ``Vol. 1``,
#: ``Book 2``) or right after a stop or a comma (``... floods. II``, ``..., III``), then a stop, a
#: comma, a colon, a closing bracket or the end.
_PART_TOKEN_RE: Final = re.compile(
    r"(?:\b(?:part|pt|teil|vol|volume|book|tome)\.?\s*|(?<=[.,:;])\s*)"
    r"(?P<n>(?=[ivx])x{0,3}(?:ix|iv|v?i{0,3})|[0-9]{1,3})(?=\s*(?:[.,:;)]|$))",
    re.IGNORECASE,
)


def _part_tokens(title: str) -> tuple[list[str], str]:
    numbers = [m.group("n").casefold() for m in _PART_TOKEN_RE.finditer(title)]
    stem = _PART_TOKEN_RE.sub(" ", title)
    return numbers, " ".join(_all_tokens(stem))


def part_numbers_differ(printed: str | None, registry: str | None, *, both: bool = False) -> bool:
    """``verdict.text_other_part@1``: the two titles are the same apart from their part numbers,
    and those differ (``... floods. Part II`` against ``... floods. Part I``): the record is
    another part of a series, not the cited work with a slip in its title. With ``both`` the
    two titles must each print a part number; otherwise one may print none (``Rivers`` against
    ``Rivers, part I``)."""
    if not printed or not registry:
        return False
    a, stem_a = _part_tokens(printed)
    b, stem_b = _part_tokens(registry)
    if a == b or not stem_a or stem_a != stem_b:
        return False
    return bool(a and b) if both else True
