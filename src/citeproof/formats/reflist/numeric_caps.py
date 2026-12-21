# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001, RUF002
"""Self-consistency caps for references of numbered lists read from plain text (lower only).

A numbered style (IEEE, ACM, Vancouver, Springer LNCS and numbered, Elsevier numbered, Nature,
Science, PNAS, AMA, ACS, APS, ...) prints no date right after the names, and many of them print
the title without quotation marks and separate the names, the title and the venue with the same
comma or full stop. A name list the grammar did not read to its end then leaves names in the
title, and a name list with an unusual shape is split at the wrong places, both at HIGH
confidence. The checks below compare the fields of such a reading with each other and with the
printed text, and lower the fields they put in doubt with the reason codes of :mod:`.caps`
(:func:`numeric_caps`); like every cap they **never change a value, a span or an alternative
reading, and never raise a confidence**. They apply to a reference read with a numbered grammar
(``parsed.family == "numeric"``) only.

* ``title_starts_with_name`` (title LOW, names MEDIUM): the title opens with what is left of the
  name list (``numeric.title_name_rest@1``):

  - an initial (``M.-. hwan . Oh, Combinatorial ...``, ``K.M Die Notwendigkeit ...``,
    ``W. A. karim . Abu-ain, Correction to ...``);
  - an editor marker (``eds: Nouvelles études ...``, ``(Ed.) Title``);
  - one to three capitals and a comma or semicolon (``J, The Philosophies ...``,
    ``A; Ghassem, M E Satellite ...``);
  - a name in Vancouver form, a family name of one to three words and its initials, followed by
    a comma, a full stop or the end of the title (``Van den Brande G, Velsmeer SCAT. Early
    ...``, ``don M. Commensal ...``, ``Ngomo A-CN. Enhancing ...``, ``Oh M-hwan``); a single
    capital is an initial only after a lower-case word or a name particle, two to four
    capitals that are not a Roman numeral, or a hyphenated block (``A-CN``, ``M-hwan``), so
    ``Vitamin D. ...``, ``Hepatitis B, ...`` and ``World War II. ...`` do not count;
  - an inverted name with initials of one to three words (``DE SOUSA, J.R., DE SOUZA, J.
    ...``);
  - a stray full stop after a word within its first words (``karim .: Correction to ...``);
  - a name word right after a name list that stopped at a plain comma, followed by a comma
    and the rest of the title (``Den Dikken, Marcel, Phase extension ...``, ``Hamlaoui,
    FatimaSzendrői, Kriszta, The syntax ...``): one capitalised word without digits as the
    whole first part of the title.

* ``author_list_shape_irregular`` (names MEDIUM) (``numeric.name_shape@1``):

  - names glued together: a word with a capital after two or more lower-case letters
    (``MaxAdorno``, ``DanielHarris``, ``Henriettede``) other than a known name prefix
    (``MacDonald``, ``VanDyke``, ``DeAngelis``), or two capitals and then lower-case letters
    (``WSorrel``, ``JTammann``, ``GHarlow``);
  - a word broken with a hyphen and a space (``Whea- don M``);
  - an inverted name whose family part is two or more capitalised words without a particle
    and whose given part holds a written-out word (``Yue Wu, Dexter A.``): two names run
    together;
  - names read in inverted form with a written-out given name (``Calabrese, Andrea,
    Morphophonological ...``) in a style that prints names in direct form, the list ended at a
    plain comma (``numeric.off_style_inverted@1``; title LOW as well): the given name may be the
    first word of the title. The same holds whatever ends the
    list, and in the Vancouver form as well (``Brodka, Valsenko. Title``, where the comma
    separates two persons; ``numeric.off_style_inverted@2``): a name list read against the
    style's own name form cannot be trusted at any terminator.
  - the title opens with a word broken by a hyphen and a space and then initials (``Whea-
    don M. Commensal ...``): the end of a broken name read into the title
    (``numeric.broken_name_title@1``; title LOW as well).

* ``title_starts_with_name`` (title LOW, names MEDIUM) (``numeric.title_name_list@1``): the
  whole title is a list of names: three or more parts separated by commas (the last after
  ``and`` or ``&``) or by two or more semicolons, each of one to five words without digits, two
  or more of them of two words or more, no function word (``the``, ``of``, ``in`` ...), and at
  least two thirds of the words capitalised.

* ``title_tail_ambiguous`` (title MEDIUM):

  - the whole title is a short run of name-like words, one to three capitals or a name in
    Vancouver form (``Oh M-hwan``, ``Choo K-KR``, ``J``) (``numeric.title_is_name@1``): the title
    went into the names;
  - the title was read between single quotation marks (``‘I’m not responsible ...!’.``)
    (``numeric.title_single_quotes@1``): the marks may belong to the title;
  - the title ends with a year set off by a comma while more text follows (``Ottilie Brennan,
    1797`` + ``. Pour une histoire ...``) (``numeric.title_year_tail@1``): a title with a full
    stop in it was cut there;
  - the last comma part of an unquoted title is a publisher (``..., Open Book Publishers``), a
    degree or report note (``..., PhD thesis``), or one capitalised word that an abbreviated
    journal name and a number (``..., Angew`` + ``. Inform. 31``) or a comma follows
    (``numeric.title_comma_tail@1``): the venue may have run into the title.

* ``title_contains_venue`` (title LOW), unquoted titles only:

  - the title ends with a volume (``..., vol. 14``, ``..., Bd. 3``)
    (``numeric.title_locator_tail@1``);
  - a quotation in the title closes after a full stop and more text follows (``... “Trackies
    2001.” In Lecture Notes ...``) (``numeric.title_stop_quote@1``);
  - a full stop follows a question mark, an exclamation mark or a bracket and a capital or a
    digit follows (``... the internet?. Proceedings of ...``) (``numeric.title_stop_after_mark@1``).
"""

from __future__ import annotations

import re
from typing import Final

from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.numeric import NUMERIC_GRAMMARS
from citeproof.model.enums import Confidence

__all__ = ["NUMERIC_CAP_RULES", "numeric_caps"]

#: Rule ids of the checks (documentation and tests).
NUMERIC_CAP_RULES: Final[tuple[str, ...]] = (
    "numeric.title_name_rest@1",
    "numeric.name_shape@1",
    "numeric.title_is_name@1",
    "numeric.title_name_list@1",
    "numeric.title_single_quotes@1",
    "numeric.title_year_tail@1",
    "numeric.title_comma_tail@1",
    "numeric.off_style_inverted@1",
    "numeric.off_style_inverted@2",
    "numeric.broken_name_title@1",
    "numeric.title_locator_tail@1",
    "numeric.title_stop_quote@1",
    "numeric.title_stop_after_mark@1",
)

_PARTICLES: Final = "van|von|de|da|das|del|della|der|den|des|di|do|dos|du|la|le|ten|ter|zu|y|e|bin|ibn|al|el"
_ROMAN_RE: Final = re.compile(r"^(?:X{0,3})(?:IX|IV|V?I{0,3})$")

#: An initial at the start of the title: ``M.-. hwan``, ``K.M Die``, ``W. A. karim``.
_INITIAL_START_RE: Final = re.compile(r"^[A-Z]\.(?:[\s\-]|[A-Z][.\s])")
#: An editor marker at the start of the title: ``eds: Title``, ``(Ed.) Title``.
_EDITOR_START_RE: Final = re.compile(r"^\(?(?:[Ee]ds?|[Ee]ditors?|[Hh]rsg)\.?\)?\s*[:.,]?\s")
#: One to three capitals and a comma or semicolon: ``J, The Philosophies``, ``A; Ghassem``.
_CAPITALS_SEP_RE: Final = re.compile(r"^(?:[A-Z](?:\s[A-Z]){0,2}\s*,|[A-Z]{1,3}\s*;)\s")
#: A family name of one to three words and a block of initials, then a comma, a full stop or the
#: end: ``Van den Brande G,``, ``don M.``, ``Ngomo A-CN.``, ``Oh M-hwan``.
_VANCOUVER_START_RE: Final = re.compile(
    r"^(?P<fam>(?:[\w'’\-]+\s+){0,2}[\w'’\-]+)\s+(?P<ini>[A-Z]{1,4}(?:-[A-Za-z]{1,6})?)\s*(?:[,.]\s|[,.]?$)"
)
#: An inverted name with initials, the family part of one to three words: ``DE SOUSA, J.R.,``.
_INVERTED_INITIALS_START_RE: Final = re.compile(
    r"^(?:[A-Z][\w'’\-]+\s+){0,2}[A-Z][\w'’\-]+,\s+(?:[A-Z]\.\s?-?){1,3}(?:,|\s+and\b|;)"
)
#: A family name set in capitals and a written-out given name (ISO 690: ``ROSS, Gordon``) at the
#: start of the title or after ``and``: ``Emiliano and ROSS, Gordon``, ``DE CRISTOFARO, Emiliano``.
_CAPS_INVERTED_RE: Final = re.compile(
    r"(?:^|\band\s+|&\s+)(?:[A-Z]{2,}[\w'’-]*\s+){0,2}[A-Z]{2,}[A-Z'’-]*,\s+[A-Z][a-z\u00df-\u024f'’-]+"
    r"(?:\s+[A-Z]\.?)?\s*(?:,|\.|;|$|\band\b|&)"
)
#: A stray full stop after a word near the start: ``karim .: Correction``.
_STRAY_STOP_RE: Final = re.compile(r"^(?:\S+\s+){0,3}\S*[^\W\d_]\s+\.(?:[\s:,;]|$)")
#: One capitalised word without digits as the first comma part of the title: ``Kriszta, The``.
_NAME_WORD_PART_RE: Final = re.compile(r"^[A-Z][^\W\d_]{1,30}(?:[-'’][A-Z]?[^\W\d_]+)?,\s+[A-Z“\"‘']")
#: Glued names: a capital after two or more lower-case letters (``MaxAdorno``), or two capitals
#: and lower-case letters (``WSchmid``).
_GLUED_LOWER_RE: Final = re.compile(r"[a-z\u00df-\u024f]{2}(?=[A-Z][a-z\u00df-\u024f])")
_GLUED_END_RE: Final = re.compile(r"[a-z\u00df-\u024f]{2}[A-Z]$")
_AND_LAST_RE: Final = re.compile(r"(?:,\s*|\s)(?:and|&)\s+[^\s,]+(?:\s+[^\s,]+){0,3}\s*\.?$")
#: Words of a title that a list of names does not hold.
_FUNCTION_WORDS: Final = frozenset(
    {
        "a",
        "an",
        "the",
        "of",
        "on",
        "in",
        "for",
        "with",
        "to",
        "from",
        "by",
        "at",
        "via",
        "into",
        "over",
        "under",
        "between",
        "about",
        "against",
        "among",
        "through",
        "without",
        "within",
        "is",
        "are",
        "was",
        "were",
        "its",
        "their",
        "our",
        "your",
        "how",
        "what",
        "why",
        "when",
        "where",
        "which",
    }
)
#: A title that ends with a year set off by a comma (``Ottilie Brennan, 1797``) while the
#: reference goes on with more text: a title with a full stop in it was cut there.
_YEAR_TAIL_RE: Final = re.compile(r",\s*(?:1[5-9]|20)\d\d$")
#: A title that ends with a volume or number (``Objekt-Orientiertheit ..., vol. 14``).
_LOCATOR_TAIL_RE: Final = re.compile(r",\s*(?:[Vv]ol|[Bb]d)\.\s*\d+[A-Za-z]?$")
#: A full stop after a question mark, an exclamation mark or a bracket inside the title, then a
#: capital: ``... the internet?. Proceedings of ...``, ``(TASI 2011). The Dark Secrets ...``.
_STOP_AFTER_MARK_RE: Final = re.compile(r"[?!)\]]\.\s+[A-Z0-9]")
#: An abbreviated journal name and its volume right after the title: ``. Inform. 31``.
_ABBREVIATED_VENUE_AFTER_RE: Final = re.compile(
    r"\.\s+(?:[A-Z][\w’'-]{0,14}\.?,?\s+(?:&\s+)?){0,4}(?:[A-Z][\w’'-]{0,14}\.?)?,?\s*\(?\d"
)
#: The last comma part of a title: one capitalised word, or a publisher or a degree note.
_LAST_PART_RE: Final = re.compile(r",\s+(?P<part>[^,]+)$")
_DEGREE_RE: Final = re.compile(
    r"(?:Ph\.?\s?D\.?|PhD|Doctoral|Master'?s|M\.?\s?Sc\.?|Diploma|Bachelor'?s)\s+(?:[Tt]hesis|[Dd]issertation)"
    r"|[Dd]issertation|[Tt]hesis|Technical\s+[Rr]eport|Tech\.\s+[Rr]ep\.?"
)
_PUBLISHER_PART_RE: Final = re.compile(
    r"(?:[A-Z][\w&.'’-]*\s+){0,4}(?:Press|Publishers?|Publishing|Verlag|Editor|Books|Media)"
    r"|(?:Springer|Elsevier|Wiley|Routledge|SIAM|IEEE|ACM|Addison-Wesley|Prentice\s+Hall|McGraw-Hill"
    r"|WORLD\s+SCIENTIFIC|World\s+Scientific|CRC|Pearson|Kluwer|Birkhäuser|De\s+Gruyter|Taylor\s+(?:&|and)\s+Francis)"
    r"(?:\s+[A-Z][\w&.-]*){0,3}"
)
#: A quotation inside an unquoted title that closes after a full stop and is followed by more
#: text: ``Osaka University “Trackies 2001.” In Lecture Notes ...``.
_STOP_QUOTE_RE: Final = re.compile(r"[.?!][”\"’]\s+\S")
_GLUED_UPPER_RE: Final = re.compile(r"(?<![^\W\d_])[A-Z][A-Z][a-zß-ɏ]{2,}")
#: Prefixes a family name may carry before an inner capital (``MacDonald``, ``VanDyke``).
_NAME_PREFIXES: Final = frozenset(
    {
        "mac",
        "mc",
        "van",
        "von",
        "del",
        "della",
        "des",
        "dos",
        "das",
        "fitz",
        "de",
        "di",
        "du",
        "la",
        "le",
        "lo",
        "st",
        "ten",
        "ter",
        "al",
        "el",
        "abu",
        "ben",
        "bin",
        "ibn",
        "ap",
        "da",
        "dal",
        "dela",
        "vander",
        "vanden",
        "vonder",
        "ver",
        "san",
        "santa",
        "o",
    }
)
#: A word broken by a hyphen and a space: ``Whea- don``.
_BROKEN_WORD_RE: Final = re.compile(r"[^\W\d_]-\s+[a-z]")
#: A title that opens with a word broken by a hyphen and a space, then initials: ``Whea- don M.``
_BROKEN_NAME_START_RE: Final = re.compile(r"^[^\W\d_]+-\s+[a-z\u00df-\u024f]+\s+[A-Z]{1,3}[.,]")
_WRITTEN_OUT_RE: Final = re.compile(r"^[A-ZÀ-Þ][a-zß-ɏ'’\-]{1,}$")
#: A title that is only one to three capitals: ``J``, ``C P``.
_CAPITALS_ONLY_RE: Final = re.compile(r"[A-Z](?:\.?\s?[A-Z]){0,2}\.?")


def _vancouver_start(title: str) -> bool:
    m = _VANCOUVER_START_RE.match(title)
    if m is None:
        return False
    fam = m.group("fam").split()
    ini = m.group("ini")
    if any(ch.isdigit() for w in fam for ch in w):
        return False
    if not (fam[-1][:1].isupper() or fam[-1] in _PARTICLES.split("|") or fam[0][:1].islower()):
        return False
    if "-" in ini:
        return True
    if len(ini) >= 2:
        return _ROMAN_RE.fullmatch(ini) is None
    # one capital: an initial only after a lower-case word or a name particle
    return fam[0][:1].islower() or any(w.lower() in _PARTICLES.split("|") for w in fam)


def _title_name_rest(title: str, parsed: ParsedReference, text: str) -> bool:
    """``numeric.title_name_rest@1`` (module docstring)."""
    if (
        _INITIAL_START_RE.match(title)
        or _EDITOR_START_RE.match(title)
        or _CAPITALS_SEP_RE.match(title)
        or _INVERTED_INITIALS_START_RE.match(title)
        or _STRAY_STOP_RE.match(title)
        or _CAPS_INVERTED_RE.search(title)
    ):
        return True
    if _vancouver_start(title):
        return True
    authors = parsed.authors
    return bool(
        authors is not None
        and authors.persons
        and authors.terminator == "weak"
        and _NAME_WORD_PART_RE.match(title) is not None
        and text[authors.end : authors.end + 3].lstrip().startswith(",")
    )


def _glued(word: str) -> bool:
    for m in _GLUED_LOWER_RE.finditer(word):
        prefix = "".join(ch for ch in word[: m.end()] if ch.isalpha())
        if prefix.casefold() not in _NAME_PREFIXES:
            return True
    return _GLUED_UPPER_RE.search(word) is not None or _GLUED_END_RE.search(word) is not None


#: A list of names read as the title: three or more parts separated by commas or semicolons,
#: each of one to five words without digits, at least two of them of two words or more, and
#: (with commas) the last one after ``and`` or ``&``: ``Zi -Wei Ye, Sin-Yee Fung, ..., and
#: Dong-Yan Jin``; ``Chet Hopp; Felix Halpaap; ...``.
_LIST_SPLIT_RE: Final = re.compile(r"\s*[,;]\s*(?:(?:and|&)\s+)?|\s+(?:and|&)\s+")


def _names_list_title(title: str) -> bool:
    """``numeric.title_name_list@1`` (module docstring)."""
    if any(ch.isdigit() for ch in title) or ":" in title or len(title) > 400:
        return False
    semi = title.count(";") >= 2
    if not semi and (title.count(",") < 2 or _AND_LAST_RE.search(title) is None):
        return False
    parts = [x for x in _LIST_SPLIT_RE.split(title.strip(" .")) if x]
    if len(parts) < 3:
        return False
    words = [x.split() for x in parts]
    if any(len(w) > 5 for w in words) or sum(1 for w in words if len(w) >= 2) < 2:
        return False
    if any(t.casefold() in _FUNCTION_WORDS for w in words for t in w):
        return False
    tokens = [t for w in words for t in w]
    capital = sum(1 for t in tokens if t[:1].isupper())
    return capital * 3 >= len(tokens) * 2


def _single_quoted(parsed: ParsedReference, text: str) -> bool:
    """``numeric.title_single_quotes@1``: the title was read between single quotation marks
    (``‘I’m not responsible ...!’.``); in a numbered style that sets titles in double quotation
    marks or none, the marks may belong to the title."""
    f = parsed.field("title")
    if f is None or f.span is None or not f.rule_id.endswith("title_quoted@1"):
        return False
    before = text[max(0, f.span[0] - 1) : f.span[0]]
    return before in ("‘", "'")


def _comma_tail(title: str, text: str, end: int) -> bool:
    """``numeric.title_comma_tail@1``: the last comma part of an unquoted title is a publisher
    (``..., Open Book Publishers``, ``..., RFC Editor``), a degree or report note (``..., PhD
    thesis``), or one capitalised word that a full stop follows (an abbreviated journal name:
    ``..., Angew`` + ``. Inform. 31``) or that a container follows (``..., Histoire`` +
    ``Médecine Et Santé 26``, ``..., Cyberpsychology`` + ``Behavior, and Social Networking``):
    the venue may have run into the title."""
    m = _LAST_PART_RE.search(title)
    if m is None:
        return False
    part = m.group("part").strip(" .")
    if _PUBLISHER_PART_RE.fullmatch(part) or _DEGREE_RE.fullmatch(part):
        return True
    if not part[:1].isupper() or any(ch.isdigit() for ch in part):
        return False
    if " " in part:
        # one to three short capitalised words (``..., Urban For`` + ``. Urban Green. 11``):
        # the first words of an abbreviated journal name
        return (
            _SHORT_CAPITALISED_TITLE_RE.fullmatch(part) is not None
            and _ABBREVIATED_VENUE_AFTER_RE.match(text, end) is not None
        )
    if _ABBREVIATED_VENUE_AFTER_RE.match(text, end) is not None:
        return True
    return text[end : end + 3].lstrip().startswith(",")


#: One to three capitalised words of at most ten letters (``Opt``, ``PLOS Imag``, ``Faraday
#: Discuss``).
_SHORT_CAPITALISED_TITLE_RE: Final = re.compile(r"(?:[A-Z][\w’'-]{0,9}\.?\s+){0,2}[A-Z][\w’'-]{0,9}")
#: A full stop right after the title, then a number within 25 characters.
_STOP_THEN_NUMBER_RE: Final = re.compile(r"\.[^0-9]{0,25}?[0-9]")


def _venue_word_title(title: str, text: str, end: int) -> bool:
    """``numeric.venue_word_title@1``: a title of one to three short capitalised words followed
    at once by a full stop and a number within 25 characters (``A. Castellanos, Opt. Express 15,
    135 (2012)``, ``..., PLOS Imag. Biol., 2013, 119``), while the journal read after it is one
    word or none (the rest of a cut name): physics and chemistry styles print no article title,
    and the first words of the abbreviated journal name were read as one."""
    if _SHORT_CAPITALISED_TITLE_RE.fullmatch(title.strip()) is None:
        return False
    return _STOP_THEN_NUMBER_RE.match(text, end) is not None


def _off_style_inverted(parsed: ParsedReference, text: str) -> bool:
    """``numeric.off_style_inverted@1``: names read in inverted form with a written-out given
    name (``Speedy, Colons, Créoles ...``, ``Calabrese, Andrea, Morphophonological ...``) in a
    style that prints names in direct form, the list ended at a plain comma: the given name
    may be the first word of the title."""
    authors = parsed.authors
    g = NUMERIC_GRAMMARS.get(parsed.style)
    if authors is None or not authors.persons or g is None or g.authors[0] not in ("direct", "vancouver"):
        return False
    # ``numeric.off_style_inverted@2``: any terminator, and the Vancouver form as well
    if authors.grammar not in ("inverted", "first_inverted"):
        return False
    return any(
        any(_WRITTEN_OUT_RE.match(w.strip(",.")) is not None for w in (p.person.given or "").split())
        for p in authors.persons
    )


def _name_shape(parsed: ParsedReference, text: str) -> bool:
    """``numeric.name_shape@1`` (module docstring)."""
    authors = parsed.authors
    if authors is None or not authors.persons:
        return False
    printed = text[authors.span[0] : authors.end]
    if any(_glued(w) for w in printed.split()) or _BROKEN_WORD_RE.search(printed):
        return True
    persons = [p.person for p in authors.persons]
    for p in persons:
        family = (p.family or "").split()
        given = (p.given or "").split()
        if (
            authors.grammar in ("inverted", "vancouver")
            and len(family) >= 2
            and not p.von
            and all(w[:1].isupper() for w in family)
            and any(_WRITTEN_OUT_RE.match(w.rstrip(",")) is not None for w in given)
        ):
            return True  # "Yue Wu, Dexter A.": two names run together
    return False


def _title_is_name(title: str) -> bool:
    """``numeric.title_is_name@1`` (module docstring)."""
    t = title.strip()
    return len(t) <= 40 and (_CAPITALS_ONLY_RE.fullmatch(t) is not None or _vancouver_start(t))


#: An abbreviated name: one or more capitalised words each closed by a full stop, then one more
#: capitalised word (``J. Hydro-Environ``, ``Comput. Stat. Lett``), any word length.
_ABBREVIATED_NAME_RE: Final = re.compile(r"(?:[A-Z][^\s.,;:()]*\.\s*)+[A-Z][^\s.,;:()]*\.?")
#: A part of a venue that reads like sentence text: a word of four or more lower-case letters.
_LOWER_WORD_RE: Final = re.compile(r"(?<![^\W\d_])[a-z\u00df-\u024f]{4,}(?![^\W\d_])")


def _abbreviation_split(parsed: ParsedReference, text: str) -> bool:
    """``numeric.abbreviation_split@1``: an unquoted title whose last comma part is an
    abbreviated name (``..., J. Hydro-Environ``), or a venue read as sentence words, a comma and
    an abbreviated name (``Policy-making in national health ministries, Comput. Stat. Lett``):
    the boundary between the title and the abbreviated journal name was not found, whatever
    the length of the abbreviated words."""
    f = parsed.field("title")
    if f is None or f.span is None or not f.value or f.rule_id.endswith("title_quoted@1"):
        return False
    m = _LAST_PART_RE.search(f.value.strip())
    if m is not None and _ABBREVIATED_NAME_RE.fullmatch(m.group("part").strip()) is not None:
        return True
    for name in ("journal", "booktitle"):
        venue = (parsed.value(name) or "").strip()
        head, sep, tail = venue.rpartition(", ")
        if (
            sep
            and _LOWER_WORD_RE.search(head) is not None
            and _ABBREVIATED_NAME_RE.fullmatch(tail.strip()) is not None
        ):
            return True
    return False


#: The author text read ends with a family name and its initials (``Laurent B``).
_FAMILY_INITIALS_END_RE: Final = re.compile(r"[^\W\d_][\w'\u2019\-]+\s+[A-Z]{1,3}\s*$")


def _authors_cut_at_comma(parsed: ParsedReference, text: str) -> bool:
    """``numeric.author_comma_gap@1``: an unquoted title that starts right after a comma that
    ends the author list read (``Laurent B, McAllister Fi, de Oliveira M. Title``, read as the
    author ``Laurent B`` and the title ``McAllister Fi, ...``). A numbered list of family
    names and initials (``Laurent B``) closes its names with a full stop; a
    comma after such a name means the author grammar stopped at a name it could not read,
    whatever that name's shape. Lists that print given names or initials first (IEEE, AMS:
    ``K. Brown, Title``) end the names with a comma by design and are left alone."""
    t = parsed.field("title")
    a = parsed.field("author")
    if t is None or a is None or t.span is None or a.span is None or t.rule_id.endswith("title_quoted@1"):
        return False
    if a.span[1] > t.span[0]:
        return False
    gap = text[a.span[1] : t.span[0]]
    if "," not in gap or any(ch in gap for ch in ".:;(\"\u201c\u2018'"):
        return False
    return _FAMILY_INITIALS_END_RE.search(text[a.span[0] : a.span[1]]) is not None


def numeric_caps(parsed: ParsedReference, text: str) -> list[tuple[str, dict[str, Confidence]]]:
    """The checks of the module docstring that apply to ``parsed`` (read from ``text``), as
    ``(reason, {field: highest confidence})`` pairs; none for a reference not read with a
    numbered grammar."""
    if parsed.family != "numeric":
        return []
    out: list[tuple[str, dict[str, Confidence]]] = []
    names = {"author": Confidence.MEDIUM, "editor": Confidence.MEDIUM}
    f = parsed.field("title")
    title = (f.value or "").strip() if f is not None else ""
    if title and _title_name_rest(title, parsed, text):
        out.append(("title_starts_with_name", {"title": Confidence.LOW, **names}))
    if _name_shape(parsed, text):
        out.append(("author_list_shape_irregular", dict(names)))
    if title and _title_is_name(title):
        out.append(("title_tail_ambiguous", {"title": Confidence.MEDIUM}))
    if title and _names_list_title(title):
        out.append(("title_starts_with_name", {"title": Confidence.LOW, **names}))
    if _single_quoted(parsed, text):
        out.append(("title_tail_ambiguous", {"title": Confidence.MEDIUM}))
    if title and f is not None and f.span is not None and _YEAR_TAIL_RE.search(title):
        rest = text[f.span[1] :].lstrip(" .,;:")
        if rest[:1].isalpha():
            out.append(("title_tail_ambiguous", {"title": Confidence.MEDIUM}))
    quoted = f is not None and f.rule_id.endswith("title_quoted@1")
    if title and not quoted and (_LOCATOR_TAIL_RE.search(title) or _STOP_QUOTE_RE.search(title)):
        out.append(("title_contains_venue", {"title": Confidence.LOW}))
    if title and not quoted and _STOP_AFTER_MARK_RE.search(title):
        out.append(("title_contains_venue", {"title": Confidence.LOW}))
    if title and not quoted and f is not None and f.span is not None and _comma_tail(title, text, f.span[1]):
        out.append(("title_tail_ambiguous", {"title": Confidence.MEDIUM}))
    if (
        title
        and not quoted
        and f is not None
        and f.span is not None
        and _venue_word_title(title, text, f.span[1])
        and len((parsed.value("journal") or "").split()) <= 1
    ):
        out.append(("title_contains_venue", {"title": Confidence.LOW}))
    if title and _BROKEN_NAME_START_RE.match(title) is not None:
        # ``numeric.broken_name_title@1``
        out.append(("title_starts_with_name", {"title": Confidence.LOW, **names}))
    if _authors_cut_at_comma(parsed, text):
        out.append(("title_starts_with_name", {"title": Confidence.LOW, **names}))
    if _abbreviation_split(parsed, text):
        out.append(("title_tail_ambiguous", {"title": Confidence.MEDIUM, "journal": Confidence.MEDIUM}))
    if _off_style_inverted(parsed, text):
        out.append(("author_list_shape_irregular", {"title": Confidence.LOW, **names}))
    return out
