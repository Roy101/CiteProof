# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001
"""Author-list checks for references read from plain text, every grammar (lower only).

A name grammar reads names until it meets a shape it does not know; the title is then taken
from what follows. When the shape it stopped at is still part of the author list, the title
starts inside the names and is read confidently and wrongly. The checks below look for the
rest of an author list at the start of the title (or between the names read and the title)
and lower the fields they put in doubt with the reason codes of :mod:`.caps`. Like every cap
they **never change a value, a span or an alternative reading, and never raise a
confidence**; a title lowered to LOW makes the reference ``identifier_only`` or
``unreadable`` (:mod:`.gate`), so it is never accused and never corrected.

* ``author_list_shape_irregular`` (title LOW, names MEDIUM), ``authors.glued_names@1``: names
  printed without separators (``Quorvan, TessaBrenhaus Lindqvist van der Ekk``): a word
  made of two or more capitalised name parts glued together (``TessaBrenhaus``,
  ``OrvantoIlse``) stands between the names read and the title, or opens the title while
  the last name read has no given name, or stands in a first title part that is a run of
  capitalised words. Name prefixes that carry an inner capital (``MacDonald``, ``DeAngelis``,
  ``VanDyke``) are not glued names.
* ``title_starts_with_name`` (title LOW, names MEDIUM):

  - ``authors.initials_after_family@1``: the last name read is a family name without given
    names and the title opens with one to three initials (``Brenn, K Stille ...``, ``Frost,
    C P. The Two Rivers ...``, ``Lark, AM. Fatigue ...``): the initials of that name were
    printed without full stops and read as the first word of the title;
  - ``authors.name_in_title_head@1``: the first part of the title holds a name of the list
    form: a family name, a comma and initials followed by a separator (``..., Brennvik, A.,
    Ochterlo ...``, ``Kurata, M; Abeki, H.;``, ``ÅSLUND, J. and NORVIK ...``), initials with
    full stops and a family name between separators (``Mandel, and B. C. Venkat, Moving
    ...``), or, right after a separator that ended the names read, a family name, a comma
    and one capital (``Yue Lin; Dexmoor, A Modelling ...``);
  - ``authors.group_title@1``: the title is only the name of a group or collaboration
    (``Lowland Lichen Study Group``, ``ZeltHIV Study Group``) and the reference goes
    on after it: a group author printed after the names, read as the title;
  - ``authors.word_initial_comma@1``: the only name read is a given name, one initial and a
    family name in direct order followed by a comma (``Obiora C. Weather, maps ...``): the
    same words are a family name with its initial and the first word of the title, and the
    reading cannot tell the two apart;
  - ``authors.initial_before_title@1``: the names read end with a name of two or more words
    in direct order, a comma and one initial with a full stop, and the title opens with a
    family name and a comma (``Mei Tan, B. Orvanto, Modelling ...``): the initial belongs
    to that family name;
  - ``authors.title_before_year@1``: the title read is only personal names joined by ``&``,
    followed by the year (``Obiora, Chidi & Mei-ling Tan. 2010. Weather ...``): the rest of
    the author list of an author-date reference, read as the title;
  - ``authors.translator_note@1`` (title LOW only): the title ends with a translator's or
    editor's note in brackets (``(K. Ito, Trans.)``, ``(trans. K. Ito)``, ``(Hrsg. K. Ito)``,
    ``(K. Ito, Translator)``): the title was read past its end into the names of the people
    who translated or edited the work;
  - ``authors.quoted_nickname_stop@1``: the title read is a single quoted name of one or two
    capitalised words with the full stop inside the quotation marks, right after a name
    (``Lau S “Stewie.” Cellular Strain ...``): a nickname, not the title;
  - ``authors.title_head_name@1``: the only name read is printed without a comma and without
    a full stop after an initial (``Vitamin D``, ``Formula I``) and a colon follows it, or,
    in an author-date list whose year was found only after the title, it is a word and one
    capital or a two-letter abbreviation (``Vitamin D``, ``Dr.``; a family name alone,
    ``Aschheim. Title. 1982.``, is a common form and is left): the reference has no author and opens
    with its title (APA's form for a work with no author, ``Vitamin D: A review. (1932).``),
    and the first words of the title were read as a name;
  - ``authors.semicolon_segment@1``: the names read end at a semicolon and the title starts
    right after it (``Teague K, Orvik T; Atlantic Seabird Monitoring Network. Title ...``): a
    semicolon separates names, not the names from the title, so what was read as the title is
    most likely a group author or the rest of the list;
  - ``authors.caps_family_run@1``: the title opens with names in the ISO 690 form, one or two
    given names and a family name in capitals (``Lars BANDA och Ana Clara TEAGUE.``), one or more joined by
    commas or by one short lower-case word (a joiner in any language), and the first sentence
    of the title is nothing else: the rest of the author list after the first, inverted name.

Pure and deterministic; no list of names or titles is consulted.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Final

from citeproof.core.normalize.groups import GROUP_LINK_WORDS, GROUP_NOUNS, GROUP_ONLY_NOUNS, GROUP_QUALIFIERS
from citeproof.core.refparse.authors import ParsedReference
from citeproof.model.enums import Confidence

__all__ = ["AUTHOR_CAP_RULES", "author_list_checks"]

#: Rule ids of the checks (documentation and tests).
AUTHOR_CAP_RULES: Final[tuple[str, ...]] = (
    "authors.glued_names@1",
    "authors.initials_after_family@1",
    "authors.name_in_title_head@1",
    "authors.group_title@1",
    "authors.translator_note@1",
    "authors.quoted_nickname_stop@1",
    "authors.word_initial_comma@1",
    "authors.initial_before_title@1",
    "authors.title_before_year@1",
    "authors.title_head_name@1",
    "authors.semicolon_segment@1",
    "authors.caps_family_run@1",
)

_M: Final = Confidence.MEDIUM
_L: Final = Confidence.LOW

#: Prefixes of a family name that carry an inner capital (``MacDonald``, ``DeAngelis``,
#: ``VanDyke``, ``BouJaoude``, ``DiGioia``, ``LeCun``, ``FitzGerald``, ``OuYang``).
_INNER_CAPITAL_PREFIXES: Final = frozenset(
    {
        *("mac", "mc", "van", "von", "vom", "vander", "vanden", "vonder", "ver", "der", "den"),
        *("del", "della", "dela", "des", "dos", "das", "da", "dal", "de", "di", "du", "la", "le"),
        *("lo", "st", "ste", "ten", "ter", "al", "el", "abu", "ben", "bin", "ibn", "ap", "fitz"),
        *("san", "santa", "o", "bou", "ou", "ab", "ag", "ul", "un", "ra", "ka", "ma"),
    }
)
_LOWER: Final = "a-zß-öø-ÿāăąćĉċčďđēĕėęěĝğġģĥħĩīĭįıĵķĺļľŀłńņňŉŋōŏőœŕŗřśŝşšţťŧũūŭůűųŵŷźżž"
_UPPER: Final = "A-ZÀ-ÖØ-ÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽ"
#: One capitalised name part: a capital and two or more lower-case letters.
_PART_RE: Final = re.compile(rf"[{_UPPER}][{_LOWER}'’]{{2,}}")
#: A word that is two or more capitalised name parts glued together, possibly hyphenated.
_GLUED_WORD_RE: Final = re.compile(
    rf"(?<![\w'’])(?:[{_UPPER}][{_LOWER}'’]+-?){{1,6}}[{_UPPER}][{_LOWER}'’]{{2,}}(?:-[{_UPPER}][{_LOWER}'’]+)*"
    rf"(?![\w'’])"
)
#: Lower-case words that may stand inside a run of names (particles, joiners).
_NAME_RUN_WORDS: Final = frozenset(
    {
        *("van", "von", "vom", "de", "da", "das", "del", "della", "der", "den", "des", "di"),
        *("do", "dos", "du", "la", "le", "ten", "ter", "zu", "y", "e", "bin", "ibn", "al", "el"),
        *("and", "&"),
    }
)
#: Initials at the start of a title: one to three blocks of one or two capitals, each with or
#: without a full stop, then a space and a capitalised word or a quotation mark.
_TITLE_INITIALS_RE: Final = re.compile(
    rf"^(?:[{_UPPER}]{{1,2}}\.?(?:-[{_UPPER}]\.?)?\s+){{1,3}}(?=[{_UPPER}0-9“\"‘'])"
)
_INI: Final = rf"[{_UPPER}](?:\.|\b)(?:\s?-?[{_UPPER}](?:\.|\b)){{0,2}}"
_INI_DOT: Final = rf"[{_UPPER}]\.(?:\s?-?[{_UPPER}]\.){{0,2}}"
_FAM: Final = rf"[{_UPPER}][\w'’\-]*[\w](?:\s(?:van|von|de|der|den|da|di|du|la|le)\s[{_UPPER}][\w'’\-]+)?"
_SEP_AHEAD: Final = r"(?=\s*(?:[,;&:]|\band\b|$))"
#: A family name, a comma and initials, then a separator or the end: ``Brennvik, A.,``,
#: ``Kurata, M;``, ``ÅSLUND, J. and``.
_INVERTED_IN_HEAD_RE: Final = re.compile(rf"(?:^|[,;&]\s*|\band\s+)({_FAM}),\s+{_INI}{_SEP_AHEAD}")
#: After a separator, a family name, a comma and initials with full stops, then the next
#: capitalised word (the end of the names): ``; El-Sayed, M. A. Electron ...``.
_INVERTED_LAST_IN_HEAD_RE: Final = re.compile(rf"(?:[,;&]\s*|\band\s+){_FAM},\s+{_INI_DOT}(?=\s+[{_UPPER}])")
#: One to three single capitals (initials, not an acronym) and a comma or semicolon at the start
#: of the title: ``L; El-Sayed``, ``Z. L;``, ``C P,``.
_CAPITALS_SEP_START_RE: Final = re.compile(rf"^[{_UPPER}](?:(?:\.\s?-?|\s)[{_UPPER}]){{0,2}}\.?\s*[;,]\s")
#: Initials with full stops and a family name between separators: ``and B. C. Venkat,``.
_DIRECT_IN_HEAD_RE: Final = re.compile(rf"(?:^|[,;&]\s*|\band\s+){_INI_DOT}\s?{_FAM}\s*(?:,|;|&|\band\b)")
#: A family name, a comma and one capital, then a capitalised word: ``Dexmoor, A Modelling``.
_INVERTED_BARE_START_RE: Final = re.compile(rf"^{_FAM},\s+[{_UPPER}]\s+[{_UPPER}]")
#: A given name and one initial, read as the given names of a single person printed in direct
#: order (``Obiora C.`` of ``Obiora C. Weather, maps ...``).
_WORD_INITIAL_GIVEN_RE: Final = re.compile(rf"[{_UPPER}][{_LOWER}]+\s[{_UPPER}]\.?")
#: A name of two or more capitalised words in direct order, a comma and one initial with a full
#: stop at the end of the names read (``Mei Tan, B.``).
_ENDS_WITH_INITIAL_RE: Final = re.compile(
    rf"(?:^|[,;&]\s*|\band\s+)[{_UPPER}][\w'’\-]*(?:\s[{_UPPER}][\w'’\-]*)+,\s*[{_UPPER}]\.$"
)
#: A family name and a comma at the start of the title: ``Dexmoor, Modelling ...``.
_FAMILY_COMMA_START_RE: Final = re.compile(rf"^{_FAM},\s")
#: A word of a personal name (``Yu-mei``, ``Wen``, ``M.F.M.``).
_NAME_WORD_RE: Final = re.compile(
    rf"[{_UPPER}][{_LOWER}'’]*(?:[\-‐][{_UPPER}{_LOWER}][{_LOWER}'’]*)*|(?:[{_UPPER}]\.)+"
)
#: A year right after the title: ``. 2011.``, ``, (2011)``.
_YEAR_AFTER_RE: Final = re.compile(r"^\s*[.,]?\s*\(?(?:1[5-9]|20)\d\d[a-z]?\)?\s*[.,:;]")
#: An acronym or a word with an inner capital (``ZeltHIV``, ``ADNI``) in a group name.
_ACRONYM_RE: Final = re.compile(r"[A-Za-z]*[A-Z][A-Za-z]*[A-Z][A-Za-z]*")
#: A translator's or editor's note in brackets at the end of the title.
_TRANSLATOR_NOTE_RE: Final = re.compile(
    r"\((?:[^()]*,\s*)?(?:[Tt]rans(?:l(?:ated)?)?\.?|[Tt]ranslat(?:or|ors|ion)|[Üü]bers\.?|[Hh]rsg\.?|"
    r"[Tt]rad\.?|[Ee]ds?\.)(?:\s+(?:by\s+)?[^()]*)?\)\s*\.?$"
)
_NICKNAME_STOP_RE: Final = re.compile(r"[“\"‘«]\s*[^\W\d_][\w'’\-]*(?:\s+[^\W\d_][\w'’\-]*)?[.,]\s*[”\"’»]")
#: The end of a sentence (a full stop after a word of two or more letters, not after an
#: initial), a question or exclamation mark, or a colon.
_SENTENCE_END_RE: Final = re.compile(r"(?<=[^\W\d_][^\W\d_])\.\s|[?!:]\s")


def _glued(word: str) -> bool:
    """Two or more capitalised name parts glued together (``TessaBrenhaus``), not a name
    prefix with an inner capital (``MacDonald``, ``DeAngelis``)."""
    if _GLUED_WORD_RE.fullmatch(word) is None:
        return False
    for piece in word.split("-"):
        caps = [i for i, ch in enumerate(piece) if ch.isupper()]
        for a, b in pairwise(caps):
            head = piece[a:b]
            if (
                b - a >= 3
                and head.casefold().strip("'’") not in _INNER_CAPITAL_PREFIXES
                and _PART_RE.match(piece, b) is not None
            ):
                return True
    return False


def _glued_words(text: str) -> list[str]:
    return [w.strip(",.;:") for w in text.split() if _glued(w.strip(",.;:()"))]


def _name_run(part: str) -> bool:
    """Every word of ``part`` is capitalised or a particle, and it holds two or more words."""
    words = [w.strip(",.;:") for w in part.split()]
    words = [w for w in words if w]
    if len(words) < 2:
        return False
    return all(w[:1].isupper() or w.casefold() in _NAME_RUN_WORDS for w in words)


def _first_part(title: str) -> str:
    m = re.search(r"[,.;:?!(]", title)
    return title if m is None else title[: m.start()]


def _head(title: str) -> str:
    """The title up to its first sentence end or colon (at most 160 code points)."""
    m = _SENTENCE_END_RE.search(title)
    head = title if m is None else title[: m.start() + 1]
    return head[:160]


def _given_less_last(p: ParsedReference) -> bool:
    authors = p.authors
    if authors is None or not authors.persons:
        return False
    last = authors.persons[-1].person
    return not last.given and not last.literal and bool(last.family) and " " not in (last.family or "")


def _quoted(p: ParsedReference, text: str) -> bool:
    f = p.field("title")
    if f is None or f.span is None:
        return False
    before = text[max(0, f.span[0] - 1) : f.span[0]]
    return (before != "" and before in "“\"‘'«„") or f.rule_id.endswith("title_quoted@1")


def _names_end(p: ParsedReference) -> int | None:
    f = p.field("author") or p.field("editor")
    if f is None or f.span is None:
        return None
    return f.span[1]


def _glued_names(p: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``authors.glued_names@1`` (module docstring)."""
    end = _names_end(p)
    if end is not None and end <= title_start and _glued_words(text[end:title_start]):
        return True
    first = _first_part(title)
    words = first.split()
    if not words:
        return False
    if _given_less_last(p) and _glued(words[0].strip(",.;:")):
        return True
    return _name_run(first) and bool(_glued_words(first))


def _initials_after_family(p: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``authors.initials_after_family@1`` (module docstring)."""
    end = _names_end(p)
    if end is None or end > title_start or text[end:title_start].strip() not in ("", ","):
        return False
    return _given_less_last(p) and _TITLE_INITIALS_RE.match(title) is not None


def _name_in_title_head(p: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``authors.name_in_title_head@1`` (module docstring)."""
    head = _head(title)
    if (
        _INVERTED_IN_HEAD_RE.search(head) is not None
        or _INVERTED_LAST_IN_HEAD_RE.search(head) is not None
        or _DIRECT_IN_HEAD_RE.search(head) is not None
        or _CAPITALS_SEP_START_RE.match(title) is not None
    ):
        return True
    end = _names_end(p)
    if end is None or end > title_start:
        return False
    gap = text[end:title_start]
    return any(ch in gap for ch in ",;&") and _INVERTED_BARE_START_RE.match(title) is not None


def _word_initial_comma(p: ParsedReference, text: str) -> bool:
    """``authors.word_initial_comma@1`` (module docstring)."""
    authors = p.authors
    f = p.field("author")
    if authors is None or len(authors.persons) != 1 or f is None or f.span is None:
        return False
    if not f.rule_id.endswith("direct@1"):
        return False
    person = authors.persons[0].person
    family = person.family or ""
    if person.literal or not family or " " in family or not person.given:
        return False
    if _WORD_INITIAL_GIVEN_RE.fullmatch(person.given.strip()) is None:
        return False
    return text[f.span[1] :].lstrip(" ").startswith(",")


def _initial_before_family_comma(p: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``authors.initial_before_title@1`` (module docstring)."""
    f = p.field("author") or p.field("editor")
    if f is None or f.span is None:
        return False
    begin, end = f.span
    if end > title_start or text[end:title_start].strip() not in ("", ","):
        return False
    return (
        _ENDS_WITH_INITIAL_RE.search(text[begin:end].rstrip()) is not None
        and _FAMILY_COMMA_START_RE.match(title) is not None
    )


def _names_before_year(title: str, text: str, title_end: int) -> bool:
    """``authors.title_before_year@1`` (module docstring)."""
    words = [w.strip(",") for w in title.strip(" .").split()]
    words = [w for w in words if w]
    if not 2 <= len(words) <= 8 or "&" not in words:
        return False
    if not all(w == "&" or _NAME_WORD_RE.fullmatch(w) for w in words):
        return False
    return _YEAR_AFTER_RE.match(text[title_end:]) is not None


def _group_title(p: ParsedReference, text: str, title: str, title_end: int) -> bool:
    """``authors.group_title@1`` (module docstring)."""
    words = [w.strip(",.;:()") for w in title.split()]
    words = [w for w in words if w]
    if not 2 <= len(words) <= 10 or words[-1].casefold() not in GROUP_NOUNS:
        return False
    if not all(w[:1].isupper() or w.isupper() or w.casefold() in GROUP_LINK_WORDS for w in words):
        return False
    truncated = p.authors is not None and p.authors.truncated
    if not (
        truncated
        or words[-1].casefold() in GROUP_ONLY_NOUNS
        or words[-2].casefold() in GROUP_QUALIFIERS
        or any(_ACRONYM_RE.fullmatch(w) for w in words[:-1])
    ):
        return False
    rest = text[title_end:].lstrip(" .,;:")
    return bool(rest[:1]) and rest[:1].isupper() and len(rest.split()) >= 3


def _quoted_nickname_stop(p: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``authors.quoted_nickname_stop@1`` (module docstring)."""
    words = title.strip(" .,").split()
    if not 1 <= len(words) <= 2 or not all(w[:1].isupper() for w in words):
        return False
    lo = max(0, title_start - 2)
    m = _NICKNAME_STOP_RE.match(text, lo) or _NICKNAME_STOP_RE.match(text, max(0, title_start - 1))
    if m is None:
        return False
    end = _names_end(p)
    if end is None or not 0 <= m.start() - end <= 2:
        return False
    before = text[: m.start()].rstrip()
    return bool(before) and before[-1].isalpha()


#: A name printed as one capitalised word, optionally followed by one capital with no full stop.
_BARE_NAME_RE: Final = re.compile(rf"[{_UPPER}][{_LOWER}'’\-]+(?:\s[{_UPPER}])?\.?")
#: One capitalised word of three letters or more and a full stop, with no capital after it.
_BARE_WORD_RE: Final = re.compile(rf"[{_UPPER}][{_LOWER}'’\-]{{2,}}\.?")


def _title_head_name(p: ParsedReference, text: str) -> bool:
    """``authors.title_head_name@1`` (module docstring)."""
    authors = p.authors
    f = p.field("author")
    if authors is None or len(authors.persons) != 1 or authors.truncated or f is None or f.span is None:
        return False
    printed = text[f.span[0] : f.span[1]].strip()
    if "," in printed or _BARE_NAME_RE.fullmatch(printed) is None:
        return False
    after = text[f.span[1] :].lstrip(" ")
    if after.startswith(":") and not printed.endswith("."):
        return True
    if _BARE_WORD_RE.fullmatch(printed) is not None:
        # a family name alone before a full stop (``Aschheim. Title. 1982.``) is a common way to
        # print a single author; only a word with one capital after it, or an abbreviation of
        # two letters (``Dr.``), opens a title more often than it names a person
        return False
    year = p.field("year")
    return (
        p.family == "author-year"
        and year is not None
        and year.rule_id.endswith("year_late@1")
        and (year.span is None or year.span[0] > f.span[1])
    )


_CAPS_PERSON: Final = (
    rf"[{_UPPER}][{_LOWER}]+(?:[\-‐][{_UPPER}][{_LOWER}]+)?(?:\s[{_UPPER}][{_LOWER}]+)?(?:\s[{_UPPER}]\.)?"
    rf"\s(?:[{_UPPER}]{{1,14}}['’]?\s){{0,3}}[{_UPPER}]['’{_UPPER}]+(?:[\-‐][{_UPPER}]{{2,}})?"
)
#: A run of ``Given FAMILY`` names joined by commas or one short lower-case word, then the end
#: of the sentence.
_CAPS_FAMILY_RUN_RE: Final = re.compile(
    rf"^{_CAPS_PERSON}(?:(?:,\s|,?\s[{_LOWER}]{{1,3}}\s|\s&\s){_CAPS_PERSON})*\s*(?:\.\s|:\s|$)"
)


def _caps_family_run(p: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``authors.caps_family_run@1`` (module docstring)."""
    m = _CAPS_FAMILY_RUN_RE.match(title)
    if m is None:
        return False
    head = title[: m.end()].strip(" .:")
    if re.search(rf",\s|\s[{_LOWER}]{{1,3}}\s[{_UPPER}]|\s&\s", head) is not None:
        return True
    end = _names_end(p)
    return end is not None and end <= title_start and "," in text[end:title_start]


def _semicolon_segment(p: ParsedReference, text: str, title_start: int) -> bool:
    """``authors.semicolon_segment@1`` (module docstring)."""
    end = _names_end(p)
    if end is None or end > title_start:
        return False
    return ";" in text[end:title_start]


def author_list_checks(parsed: ParsedReference, text: str) -> list[tuple[str, dict[str, Confidence]]]:
    """The checks of the module docstring that apply to ``parsed`` (read from ``text``), as
    ``(reason, {field: highest confidence})`` pairs."""
    out: list[tuple[str, dict[str, Confidence]]] = []
    f = parsed.field("title")
    if f is None or f.span is None or not f.value:
        return out
    title = f.value.strip()
    names = {"author": _M, "editor": _M}
    start, end = f.span
    if _glued_names(parsed, text, title, start):
        out.append(("author_list_shape_irregular", {"title": _L, **names}))
    if _quoted_nickname_stop(parsed, text, title, start):
        out.append(("title_starts_with_name", {"title": _L, **names}))
    if _quoted(parsed, text):
        return out
    if _TRANSLATOR_NOTE_RE.search(title) is not None:
        out.append(("title_tail_ambiguous", {"title": _L}))
    if (
        _initials_after_family(parsed, text, title, start)
        or _name_in_title_head(parsed, text, title, start)
        or _group_title(parsed, text, title, end)
        or _word_initial_comma(parsed, text)
        or _initial_before_family_comma(parsed, text, title, start)
        or _names_before_year(title, text, end)
        or _title_head_name(parsed, text)
        or _semicolon_segment(parsed, text, start)
        or _caps_family_run(parsed, text, title, start)
    ):
        out.append(("title_starts_with_name", {"title": _L, **names}))
    return out
