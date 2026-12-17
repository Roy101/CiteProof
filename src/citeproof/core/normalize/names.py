# Unicode dashes and quotes are the subject matter here.
# ruff: noqa: RUF001
"""Person-name handling: BibTeX First/von/Last/Jr split (pybtex/bibtexparser parity), 'and others',
corporate names, family keys with particles, initials, ASCII-folded comparison keys, DBLP
homonym suffix stripping, CJK/transliteration alternate keys.

Implements VERIFICATION_PROTOCOL.md section 8.2 (``normalize.names@1``), the measured
name-key policy of research note 11 section 1.4, and ADR-021 (pybtex is the single name
splitter: ``pybtex.bibtex.utils.split_name_list`` for the list, ``pybtex.database.Person``
for First/von/Last/Jr with brace levels).

* :func:`parse_name_list` splits a BibTeX ``author``/``editor`` value into
  :class:`~citeproof.model.person.Person` models. ``others`` (and ``et al.``) sets the
  truncation flag and is not a person. A fully braced name (``{ATLAS Collaboration}``) is a
  ``literal`` (corporate) name. Name parts are LaTeX-decoded (``M{\\"u}ller`` -> ``Müller``);
  ``Person.raw`` keeps the source text.
* :func:`name_keys` derives the comparison keys: the family key (``von + last`` folded with
  NFKC, ``anyascii``, casefold, non-word characters removed; CJK names kept unromanized), the
  initials, and the alternate keys (German transliteration, family without particles, the
  swapped order of an unsplit two-token name).
* :func:`compatible` and :func:`overlap_count` are the comparison rules of section 8.2
  steps 6 and 7.
* Provider names: :func:`person_from_parts` (Crossref, DataCite), :func:`person_from_display`
  (OpenAlex, arXiv) and :func:`person_from_dblp` (DBLP, homonym suffix stripped).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from anyascii import anyascii
from pybtex.bibtex.utils import split_name_list
from pybtex.database import InvalidNameString
from pybtex.database import Person as PybtexPerson

from citeproof.core.normalize.latex import LatexProfile, decode_latex, outer_group_span
from citeproof.core.normalize.text import clean, fixpoint, scrub_surrogates
from citeproof.model.person import Person

__all__ = [
    "GERMAN_TRANSLITERATION",
    "NAMES",
    "TRANSFORM_IDS",
    "KeyKind",
    "NameKey",
    "NameKeys",
    "NameList",
    "NameMatch",
    "authors_comparable",
    "compatible",
    "corporate_only",
    "family_key",
    "fold_name",
    "initials",
    "is_cjk",
    "match_persons",
    "name_keys",
    "overlap_count",
    "parse_name",
    "parse_name_list",
    "person_from_dblp",
    "person_from_display",
    "person_from_parts",
    "strip_dblp_homonym",
]

NAMES: Final = "normalize.names@1"
TRANSFORM_IDS: Final[tuple[str, ...]] = (NAMES,)

_UNPARSEABLE: Final = "name_unparseable"
_TRUNCATED: Final = "author_list_truncated"

#: Section 8.2 step 5(a): German transliteration applied before folding.
GERMAN_TRANSLITERATION: Final = {
    "ä": "ae",
    "ö": "oe",
    "ü": "ue",
    "ß": "ss",
    "Ä": "Ae",
    "Ö": "Oe",
    "Ü": "Ue",
    "ẞ": "SS",
}
_GERMAN_TABLE: Final = str.maketrans(GERMAN_TRANSLITERATION)
_TRUNCATION_MARKERS: Final = frozenset({"others", "et al", "et al.", "et. al.", "et.al.", "etal"})
_NON_WORD_RE: Final = re.compile(r"\W+")
_INITIAL_SPLIT_RE: Final = re.compile(r"[\s.\-‐‑]+")
_DBLP_HOMONYM_RE: Final = re.compile(r"\s+(\d{4})$")
_CJK_PREFIXES: Final = (
    "CJK UNIFIED IDEOGRAPH",
    "CJK COMPATIBILITY IDEOGRAPH",
    "HIRAGANA",
    "KATAKANA",
    "HANGUL",
)


# -- parsing ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NameList:
    """A parsed name list. ``persons`` excludes the ``others`` marker; ``truncated`` is set when
    the list ended in ``and others``/``et al.``. ``reasons`` are uncertainty reason codes
    (``author_list_truncated``, ``name_unparseable``)."""

    persons: tuple[Person, ...]
    truncated: bool = False
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (NAMES,)

    def with_marker(self) -> tuple[Person, ...]:
        """The persons followed by the ``others`` marker when the list is truncated."""
        if not self.truncated:
            return self.persons
        return (*self.persons, Person(raw="others", is_others=True))


def _decode(raw: str) -> str:
    return decode_latex(raw, profile=LatexProfile.FIELD).text


def _join(parts: Sequence[str]) -> str | None:
    text = clean(_decode(" ".join(parts))) if parts else ""
    return text or None


def _is_truncation(name: str) -> bool:
    return " ".join(name.casefold().split()) in _TRUNCATION_MARKERS


def _literal(name: str) -> str | None:
    """The content of a fully braced name (``{ATLAS Collaboration}``), else ``None``."""
    stripped = name.strip()
    if outer_group_span(stripped) is not None:
        return clean(_decode(stripped)) or None
    return None


def parse_name(raw: str) -> tuple[Person | None, tuple[str, ...]]:
    """Parse one name into a :class:`Person` with pybtex ``Person`` semantics.

    Returns ``(person, reasons)``. A name pybtex rejects (too many commas) is kept whole as a
    ``literal`` with the reason ``name_unparseable``; an empty name gives ``None``."""
    text = " ".join(scrub_surrogates(raw).split())
    if not text:
        return None, ()
    literal = _literal(text)
    if literal is not None:
        return Person(raw=text, literal=literal), ()
    try:
        parsed = PybtexPerson(text)
    except InvalidNameString:
        return Person(raw=text, literal=clean(_decode(text)) or text), (_UNPARSEABLE,)
    given = _join([*parsed.first_names, *parsed.middle_names])
    von = _join(parsed.prelast_names)
    family = _join(parsed.last_names)
    suffix = _join(parsed.lineage_names)
    if family is None:
        # e.g. "von" alone or "{}": nothing usable as a family name
        whole = clean(_decode(text))
        if not whole:
            return None, (_UNPARSEABLE,)
        return Person(raw=text, literal=whole), (_UNPARSEABLE,)
    return Person(raw=text, given=given, von=von, family=family, suffix=suffix), ()


def parse_name_list(raw: str) -> NameList:
    """Split a BibTeX name list at top-level ``and`` (pybtex) and parse each name.

    ``others`` (any case) and ``et al.`` set :attr:`NameList.truncated`. Names that are empty
    after decoding (``{}``) are skipped with ``name_unparseable``. Like BibTeX, ``A and and B``
    splits into ``A`` and ``and B``."""
    # BibTeX collapses white space when it reads a value; pybtex only splits at `` and ``
    # with literal spaces, so a line break next to ``and`` must not merge two names.
    text = " ".join(scrub_surrogates(raw).split())
    persons: list[Person] = []
    reasons: set[str] = set()
    truncated = False
    for name in split_name_list(text):
        if _is_truncation(name):
            truncated = True
            continue
        person, why = parse_name(name)
        reasons.update(why)
        if person is not None:
            persons.append(person)
    if truncated:
        reasons.add(_TRUNCATED)
    return NameList(persons=tuple(persons), truncated=truncated, reasons=tuple(sorted(reasons)))


# -- provider names --------------------------------------------------------------------------


def strip_dblp_homonym(name: str) -> tuple[str, str | None]:
    """Section 8.2 step 5(d): remove DBLP's four-digit homonym suffix (``Wei Wang 0001``)."""
    text = " ".join(scrub_surrogates(name).split())
    match = _DBLP_HOMONYM_RE.search(text)
    if match is None:
        return text, None
    return text[: match.start()], match.group(1)


def person_from_display(name: str) -> Person | None:
    """A provider display name (OpenAlex ``raw_author_name``/``display_name``, arXiv
    ``author/name``) split by pybtex. Provider names are plain Unicode: LaTeX special
    characters are protected so that a ``\\`` or ``~`` is never interpreted."""
    text = clean(scrub_surrogates(name))
    if not text:
        return None
    if _is_truncation(text):
        return Person(raw=text, is_others=True)
    try:
        parsed = PybtexPerson(_protect_plain(_split_glued_initial(text)))
    except InvalidNameString:
        return Person(raw=text, literal=text)
    given = _plain_join([*parsed.first_names, *parsed.middle_names])
    family = _plain_join(parsed.last_names)
    if family is None:
        return Person(raw=text, literal=text)
    return Person(
        raw=text,
        given=given,
        von=_plain_join(parsed.prelast_names),
        family=family,
        suffix=_plain_join(parsed.lineage_names),
    )


#: An initial glued to the next name part ("Aidan N.Gomez", seen in OpenAlex): one upper-case
#: letter and a period, directly followed by an upper-case letter and a lower-case letter.
_GLUED_INITIAL_RE: Final = re.compile(r"(?<![^\W\d_])([^\W\d_])\.(?=[^\W\d_][^\W\d_])")


def _split_glued_initial(text: str) -> str:
    """Insert the missing space after a glued initial so that pybtex sees two name parts."""

    def fix(match: re.Match[str]) -> str:
        nxt = text[match.end() : match.end() + 2]
        if match.group(1).isupper() and nxt[0].isupper() and nxt[1].islower():
            return match.group(0) + " "
        return match.group(0)

    return _GLUED_INITIAL_RE.sub(fix, text)


def _protect_plain(text: str) -> str:
    # Braces would change pybtex's split; a literal brace in a provider name is dropped.
    return text.replace("{", "").replace("}", "")


def _plain_join(parts: Sequence[str]) -> str | None:
    text = clean(" ".join(parts))
    return text or None


def person_from_dblp(name: str) -> Person | None:
    """A DBLP ``author.text``: homonym suffix stripped (kept in ``dblp_homonym_suffix``),
    then split by pybtex. ``raw`` keeps the name as DBLP printed it."""
    stripped, suffix = strip_dblp_homonym(name)
    person = person_from_display(stripped)
    if person is None:
        return None
    return person.model_copy(update={"raw": " ".join(name.split()), "dblp_homonym_suffix": suffix})


def person_from_parts(
    given: str | None,
    family: str | None,
    *,
    name: str | None = None,
    orcid: str | None = None,
    suffix: str | None = None,
) -> Person | None:
    """A structured provider name (Crossref ``given``/``family``/``name``, DataCite
    ``givenName``/``familyName``/``name``). Without a family name, ``name`` is used: split at
    its first comma when it has one (DataCite ``"Family, Given"``), else kept as a literal
    (organisations). The family part keeps its particles (``van Beethoven``) as written."""
    fam = clean(scrub_surrogates(family or ""))
    giv = clean(scrub_surrogates(given or "")) or None
    sfx = clean(scrub_surrogates(suffix or "")) or None
    if fam:
        raw = f"{fam}, {giv}" if giv else fam
        return Person(raw=raw, given=giv, family=fam, suffix=sfx, orcid=orcid)
    whole = clean(scrub_surrogates(name or ""))
    if not whole:
        return None
    if "," in whole:
        head, _, tail = whole.partition(",")
        if head.strip():
            return Person(raw=whole, given=clean(tail) or None, family=clean(head), suffix=sfx, orcid=orcid)
    return Person(raw=whole, literal=whole, orcid=orcid)


# -- comparison keys -------------------------------------------------------------------------


def is_cjk(text: str) -> bool:
    """True when ``text`` has letters and every letter is Han, Hiragana, Katakana or Hangul."""
    letters = [ch for ch in text if unicodedata.category(ch).startswith("L")]
    return bool(letters) and all(unicodedata.name(ch, "").startswith(_CJK_PREFIXES) for ch in letters)


def fold_name(text: str) -> str:
    """Section 8.2 step 3 folding: NFKC, ``anyascii``, casefold, non-word characters removed.
    A CJK-only value is returned as NFKC with whitespace removed (no romanization)."""
    nfkc = unicodedata.normalize("NFKC", scrub_surrogates(text))
    if is_cjk(nfkc):
        return "".join(nfkc.split())

    def step(value: str) -> str:
        return _NON_WORD_RE.sub("", anyascii(unicodedata.normalize("NFKC", value)).casefold()).replace(
            "_", ""
        )

    return fixpoint(step, nfkc)


def _family_text(person: Person) -> str:
    if person.literal is not None:
        return person.literal
    return " ".join(p for p in (person.von, person.family) if p)


def family_key(person: Person) -> str:
    """The primary family key: ``fold(von + last)`` (``vanbeethoven``, ``oneil``); a literal
    (corporate) name folds whole. The ``others`` marker has the empty key."""
    if person.is_others:
        return ""
    return fold_name(_family_text(person))


def initials(person: Person) -> str:
    """First letter of each given-name token, splitting on whitespace, ``.`` and ``-``, after
    the same folding (``Jean-Pierre`` -> ``jp``, ``J.-P.`` -> ``jp``). Literal names have none."""
    if person.literal is not None or not person.given:
        return ""
    return _initials_of(person.given)


def _initials_of(text: str) -> str:
    out: list[str] = []
    for token in _INITIAL_SPLIT_RE.split(unicodedata.normalize("NFKC", text)):
        folded = fold_name(token)
        if folded:
            out.append(folded[0])
    return "".join(out)


class KeyKind(StrEnum):
    """Which rule produced a :class:`NameKey`. ``swapped`` is the weakest level."""

    PRIMARY = "primary"
    GERMAN = "german"
    NO_PARTICLE = "no_particle"
    SWAPPED = "swapped"


@dataclass(frozen=True, slots=True, order=True)
class NameKey:
    """One comparison key of a person: a family key and the initials that go with it."""

    family: str
    initials: str
    kind: KeyKind


@dataclass(frozen=True, slots=True)
class NameKeys:
    """All keys of one person, primary first, then the alternates in :class:`KeyKind` order
    (duplicates of an earlier key removed)."""

    primary: NameKey
    alternates: tuple[NameKey, ...] = ()

    @property
    def all(self) -> tuple[NameKey, ...]:
        return (self.primary, *self.alternates)


def name_keys(person: Person) -> NameKeys:
    """Section 8.2 steps 3-5: the primary key and the alternate keys of one person.

    Alternates: (a) German transliteration before folding (``Müller`` -> ``mueller``); (b) the
    family key without particles (``beethoven``); (c) for an unsplit two-token name without a
    comma (``Zhang Wei``), the swapped order (family ``zhang``, initials ``w``). DBLP's homonym
    suffix (d) is stripped when the person is built (:func:`person_from_dblp`)."""
    fam = family_key(person)
    ini = initials(person)
    primary = NameKey(fam, ini, KeyKind.PRIMARY)
    seen = {(fam, ini)}
    alternates: list[NameKey] = []

    def add(key: NameKey) -> None:
        if key.family and (key.family, key.initials) not in seen:
            seen.add((key.family, key.initials))
            alternates.append(key)

    if not person.is_others:
        family_text = _family_text(person)
        german = family_text.translate(_GERMAN_TABLE)
        if german != family_text:
            add(NameKey(fold_name(german), ini, KeyKind.GERMAN))
        if person.von and person.family and person.literal is None:
            add(NameKey(fold_name(person.family), ini, KeyKind.NO_PARTICLE))
        if _is_unsplit_two_token(person):
            assert person.given is not None and person.family is not None
            add(NameKey(fold_name(person.given), _initials_of(person.family), KeyKind.SWAPPED))
    return NameKeys(primary=primary, alternates=tuple(alternates))


def _is_unsplit_two_token(person: Person) -> bool:
    if person.literal is not None or person.von or person.suffix or not person.given or not person.family:
        return False
    if "," in person.raw:
        return False
    return len(person.given.split()) == 1 and len(person.family.split()) == 1


def _initials_compatible(a: str, b: str) -> bool:
    shorter, longer = sorted((a, b), key=len)
    return longer.startswith(shorter)


@dataclass(frozen=True, slots=True)
class NameMatch:
    """How two persons are compatible: through which keys (the weaker of the two kinds)."""

    left: NameKey
    right: NameKey

    @property
    def swapped(self) -> bool:
        return KeyKind.SWAPPED in (self.left.kind, self.right.kind)

    @property
    def exact(self) -> bool:
        return self.left.kind is KeyKind.PRIMARY and self.right.kind is KeyKind.PRIMARY


def match_persons(a: Person, b: Person) -> NameMatch | None:
    """Section 8.2 step 6: the first compatible key pair (primary pairs first, then in key
    order), or ``None``. Family keys must be equal and the shorter initials a prefix of the
    longer (empty initials are compatible with anything). The ``others`` marker matches
    nothing."""
    if a.is_others or b.is_others:
        return None
    left = name_keys(a).all
    right = name_keys(b).all
    pairs = sorted(
        ((ka, kb) for ka in left for kb in right),
        key=lambda p: (_KIND_RANK[p[0].kind] + _KIND_RANK[p[1].kind], _KIND_RANK[p[0].kind], p[0], p[1]),
    )
    for ka, kb in pairs:
        if ka.family and ka.family == kb.family and _initials_compatible(ka.initials, kb.initials):
            return NameMatch(ka, kb)
    return None


_KIND_RANK: Final = {kind: rank for rank, kind in enumerate(KeyKind)}


def compatible(a: Person, b: Person) -> bool:
    """True when the two persons are compatible (section 8.2 step 6)."""
    return match_persons(a, b) is not None


def overlap_count(first: Sequence[Person], second: Sequence[Person]) -> int:
    """Section 8.2 step 7: walk ``first`` in order and pair each person with the first not yet
    used compatible person of ``second``; return the number of pairs. ``others`` markers are
    ignored. Deterministic (greedy, in list order)."""
    used = [False] * len(second)
    count = 0
    for person in first:
        if person.is_others:
            continue
        for j, other in enumerate(second):
            if not used[j] and compatible(person, other):
                used[j] = True
                count += 1
                break
    return count


def corporate_only(persons: Sequence[Person]) -> bool:
    """The list names only groups: every name (``others`` aside) is a literal (corporate) name,
    such as ``{LIGO Scientific Collaboration and Virgo Collaboration}``."""
    kept = [p for p in persons if not p.is_others]
    return bool(kept) and all(p.literal is not None for p in kept)


def authors_comparable(first: Sequence[Person], second: Sequence[Person]) -> bool:
    """``authors.corporate_vs_persons@1``: two author lists can be compared name by name unless
    one names only a group and the other names people. A collaboration cited by its name and
    the registry's list of its 1000 members are not a disagreement: nothing can be said about
    the authors either way."""
    a, b = [p for p in first if not p.is_others], [p for p in second if not p.is_others]
    if not a or not b:
        return True
    return corporate_only(a) == corporate_only(b)
