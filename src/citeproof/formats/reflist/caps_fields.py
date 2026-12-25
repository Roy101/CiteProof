# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001, RUF002
"""Field-boundary self-consistency checks for references read from plain text (lower only).

A grammar ends the author list and the title where the shapes it knows stop. Two tests catch
the cases where it stopped in the wrong place, whatever the house style:

* the title must not **begin** with what the name grammar would read as a name of the list:
  the author list then ran on into the title;
* the title must not **end** with what the container or imprint grammar would read as a
  container, an imprint or a locator, and the text right after the title must not be what a
  title goes on with: the title boundary was then guessed.

Each check lowers the fields it puts in doubt with an existing reason code of :mod:`.caps`;
like every cap it **never changes a value, a span or an alternative reading, and never raises a
confidence**. A title lowered to MEDIUM or LOW makes the reference ``identifier_only`` or
``unreadable`` (:mod:`.gate`), so it is never accused and never corrected.

* ``title_starts_with_name`` (title LOW, names MEDIUM):

  - ``fields.name_head@1``: the title opens with a personal name followed by a separator
    (``,``, ``;``, ``&``, ``and``) or, for a name in inverted form, by a full stop or a colon:
    initials (with or without full stops, ``JL``, ``J.-L.``), lower-case particles (``von``,
    ``van der``) and a capitalised family name in direct order (``P von Hagen, H Vasquez,
    Title``), or a family name, a comma and initials with full stops (``Ó Briain, F. Title``;
    a family name may be one capital and a capitalised word, ``Ó Briain``, ``Da Silva``). In
    direct order, a single capital without a full stop and no particle (``A Study, ...``) counts
    only when the names read are printed the same way;
  - ``fields.group_head@1``: the first comma-delimited part of the title is the name of a group
    of authors (it ends in ``Consortium``, ``Collaborators``, ``Study Group``, ...), followed by
    more of the title;
  - ``fields.name_word@1``: a family name read is an English article or link word (``The``,
    ``Of``, ``And``): the name grammar took the first word of the title as a name;
  - ``fields.name_head@1`` also takes an editor's role word at the start of the title (``eds:
    Title``, ``(Hrsg.) Title``) and a family name broken at a line end (``Quor- van, K. Title``).

* ``title_tail_ambiguous`` (title LOW), ``fields.imprint_tail@1``: the title ends with a comma
  and a pair of capitalised names joined by a colon (``Title, North Shore Press: Boston``,
  ``Title, Boston: North Shore Press``), or with the same pair in brackets (``Title (Cambridge,
  MA: North Shore Press)``): a place and a publisher ran into the title.

* ``title_boundary_guessed`` (title MEDIUM):

  - ``fields.part_numeral_boundary@1``: the title ends with a part number (``... Ceramics. II``,
    ``... Flows. Part 2``) and what follows it before the first digit is not one capitalised name
    (a comma, a colon or a word in lower case: ``II. Temperature dependence, ...``): the part
    number may as well open a subtitle;
  - ``fields.work_note@1``: the title holds a note on the kind of work after a comma or a full
    stop (``Title, PhD thesis``, ``Title, PhD thesis, Zeltport Library``), or a year that ends a
    sentence followed by a word in lower case (``Title 1981-1986. on-line edition``);
  - ``fields.quoted_venue@1``: the title is a title in double quotes that goes on after its
    closing quote with ``in`` and more (``“Title” in Advances in ...``): the venue ran into it;
  - ``fields.unread_between@1``: between the journal (or the year after it) and the volume,
    issue or pages read, an unread stretch holds a capitalised word and a year (``Title. A
    Reply to Quorvan (2017). Journal of Zeltic Rivers 2017, 58``, ``Title, Zeltia, 2014–2017,
    Rivers 11``): the journal read is not the one the locators belong to;
  - ``fields.quote_apostrophe@1``: a title read between quotation marks is one word and the
    closing mark is followed by a word (``‘Workers’ Distress and Burnout.’``): the closing mark
    was an apostrophe;
  - ``fields.locator_prose@1``: right after the title, ``vol. 2`` or ``no. 3`` goes on with words
    in lower case (``Title, vol. 2 of a panel study``): a locator does not go on as prose, so
    the title went on past it;
  - ``fields.unread_prose@1``: the reference has no container, and between the title and the
    next field read (or the end) stands a sentence nothing was read from that holds a word in
    lower case (``Rethinking Proceedings. Courts and clerks in the 1840s. Lowland University
    Press.``): the title may go on into it.

* ``title_starts_with_name`` (title LOW, names MEDIUM), ``fields.initials_tail@1``: the title
  ends with a separator and bare initials (``Task Force on Urban Heat, and K.-U``, ``... & C``):
  the name grammar stopped at a name it did not know (a group in the middle of the list) and the
  rest of the names ran into the title.

* ``title_tail_ambiguous`` (title LOW):

  - ``fields.label_tail@1``: the title ends with a comma and a locator label (``..., v``, ``,
    p``, ``, n``, ``, Bd``): the container and its label ran into it. A container read with no letter or
    ending with such a label (``76, n``) is lowered to LOW as well;
  - ``fields.volume_before_venue@1``: the title ends with a comma, a number and capitalised
    words (``Title, 46 Early Mus``), or the container read starts with a number and a
    capitalised word (``56 Ann. Démogr. Rur``): a volume printed before an abbreviated journal
    (law and some science styles), whose full stops cut the title or the container short.

* ``title_boundary_guessed`` (title MEDIUM), further:

  - ``fields.locators_without_container@1``: a volume or an issue was read right after the
    title, with no word between them, and no container and no publisher was read: the container
    was read into the title (``Title, Lingua, 99(6)``);
  - ``fields.abbreviation_cut@1``: the last comma-delimited part of the title is one to four
    capitalised words cut at a full stop, and the text after that stop goes on with a comma
    (``Title, Insect Migr., 51(2)``) or with a container read of a few capitalised words and a
    number (``Title, Mediev. Towns, 60``) or of one abbreviated word (``Title, Biotechnol.
    Prog., 2012``): an abbreviated journal whose first full stop ended the title;
  - ``fields.role_note@1``: the title holds a sentence that starts with a translator's or
    editor's note (``Title. Translated by Name``, ``Edited by``, ``Trans.``, ``Hrsg. von``,
    ``Übers. von``, ``Trad.``);
  - ``fields.part_numeral_after@1``: the text right after the title is a part number (``. II,``,
    ``. Part 2:``) followed by a comma, a colon or a full stop: whether it ends the title or
    opens the container is a guess, whichever way the grammar read it;
  - ``fields.broken_word@1``: the title holds a word broken at a line end and joined with a
    space (``pho- tovoltaic``): the comparison with a registry title would see two words (a
    suspended hyphen, ``pre- and post-war``, is not one);
  - ``fields.unread_before_year@1``: a year read after the title is preceded by an unread
    volume, abbreviated journal and page (``Title, Ca. 1600-1900, 12 Mediev. Towns 1714
    (2014)``), or the stretch between the container and its locators holds a year and a
    sentence in lower case (``Name. 1999. On the convergence of a method. Journal 3:15``): the
    fields read are not the ones the year and the locators belong to.

* ``title_starts_with_name`` (title LOW, names MEDIUM), ``fields.name_list_title@1``: the title
  follows names printed without initials after a comma and is itself names joined by ``and``
  or ``&`` (``Name, Ulrike and Jarkko Van Damme. Title``: capitalised words and particles only,
  nothing in lower case): the end of the author list read as the title.

* ``title_boundary_guessed`` (title MEDIUM), further:

  - ``fields.abbreviation_end@1``: the title ends with a lower-case abbreviation with an inner
    full stop (``... hoverflies, e.g``): the abbreviation's full stop was taken for the end of
    the title;
  - ``fields.unread_between_locators@1``: the volume was read after the pages, with an unread
    capitalised word between them (``Ca. 1600-1900, 4 Brain 447``): they belong to different
    groups of the reference;
  - ``fields.serial_tail@1``: the last comma part of the title opens like a serial's name
    (``..., Zeltic Transactions on Rivers``): a container whose own name holds a comma may have
    ended the title at that comma;
  - ``fields.number_after@1``: no container was read and a report or series number follows the
    title (``Bulletin, No. 412, ...``);
  - ``fields.in_venue_tail@1``: the title ends with a capitalised ``In`` and capitalised words,
    or with ``in``, an acronym and a volume in brackets (``... in ICML (3)``), or with a comma,
    ``in`` and capitalised words (``Title, in Simulated Fen Studies``): a venue run into the
    title;
  - ``fields.empty_or_edition@1``: the title holds an empty segment or ends with an edition
    (``Life. . 2nd``);
  - ``fields.count_note@1``: the title ends with a bracket that holds a count and a word, a
    note on the work (``Title (5 volumes.)``).

* ``field_boundary_ambiguous`` (the venue MEDIUM):

  - ``fields.container_tail@1``: the venue read holds an editor's note (``Book title, ed. Name``)
    or ends with a number that is not a year or a range of years, maybe with an issue in
    brackets or a supplement (``Zelt Health Rev 106, Suppl``), with a number of two or more
    digits in brackets (``Fen Management (42)``, not ``ICML (3)``) or with a hyphen
    (``Transactions on Fens IT-``): a volume or the editors ran into the venue. A venue of one
    word is left (``F1000Research``), and so is a year after an apostrophe (``FEN '12``).

* ``title_starts_with_name`` (title LOW, names MEDIUM), further:

  - ``fields.given_colon_head@1``: names printed without initials end with a comma, and the
    title starts with one capitalised word and a colon (``Family, Given: Title``): the given name
    of an inverted name read as the start of the title;
  - ``fields.inner_names@1``: the title holds an inverted name with initials between
    semicolons, starts with a family that begins with an abbreviation (``St. Name, H.``), or
    starts with a family in capitals, a given name and a conjunction before another family in
    capitals (``NAME, Given et NAME``).

* ``author_list_shape_irregular`` (names MEDIUM), ``fields.particle_inside_family@1``: the
  first name is inverted with a particle inside its family (``Ruiz de Alarcón, Given``) and the
  first person read does not start with the word before the particle: that word was taken for
  a given name.

Pure and deterministic; no list of names or titles is consulted. The group nouns of
``fields.group_head@1`` come from :mod:`citeproof.core.normalize.groups` and only ever add a
doubt.
"""

from __future__ import annotations

import re
from typing import Final

from citeproof.core.normalize.groups import GROUP_LINK_WORDS, GROUP_NOUNS, GROUP_ONLY_NOUNS, GROUP_QUALIFIERS
from citeproof.core.refparse.authors import ParsedReference
from citeproof.model.enums import Confidence

__all__ = ["FIELD_CAP_RULES", "field_boundary_checks"]

#: Rule ids of the checks (documentation and tests).
FIELD_CAP_RULES: Final[tuple[str, ...]] = (
    "fields.name_head@1",
    "fields.group_head@1",
    "fields.name_word@1",
    "fields.imprint_tail@1",
    "fields.part_numeral_boundary@1",
    "fields.work_note@1",
    "fields.quoted_venue@1",
    "fields.locator_prose@1",
    "fields.unread_between@1",
    "fields.quote_apostrophe@1",
    "fields.unread_prose@1",
    "fields.label_tail@1",
    "fields.locators_without_container@1",
    "fields.abbreviation_cut@1",
    "fields.volume_before_venue@1",
    "fields.initials_tail@1",
    "fields.role_note@1",
    "fields.part_numeral_after@1",
    "fields.broken_word@1",
    "fields.unread_before_year@1",
    "fields.unread_between_locators@1",
    "fields.abbreviation_end@1",
    "fields.name_list_title@1",
    "fields.serial_tail@1",
    "fields.number_after@1",
    "fields.in_venue_tail@1",
    "fields.empty_or_edition@1",
    "fields.given_colon_head@1",
    "fields.inner_names@1",
    "fields.particle_inside_family@1",
    "fields.container_tail@1",
    "fields.count_note@1",
)

_M: Final = Confidence.MEDIUM
_L: Final = Confidence.LOW

_LOWER: Final = "a-zß-öø-ÿāăąćĉċčďđēĕėęěĝğġģĥħĩīĭįıĵķĺļľŀłńņňŉŋōŏőœŕŗřśŝşšţťŧũūŭůűųŵŷźżž"
_UPPER: Final = "A-ZÀ-ÖØ-ÞĀĂĄĆĈĊČĎĐĒĔĖĘĚĜĞĠĢĤĦĨĪĬĮİĴĶĹĻĽĿŁŃŅŇŊŌŎŐŒŔŖŘŚŜŞŠŢŤŦŨŪŬŮŰŲŴŶŸŹŻŽ"
#: Lower-case particles of a family name.
_PARTICLE: Final = (
    r"(?:van|von|vom|zu|zur|de|der|den|des|del|della|di|da|das|dos|do|du|la|le|lo|ten|ter|"
    r"al|el|bin|ibn|ben|af|av|op|het)"
)
#: Initials with full stops (``J.``, ``J.-L.``, ``L. T.``).
_INI_DOT: Final = rf"[{_UPPER}]\.(?:\s?-?[{_UPPER}]\.){{0,2}}"
#: Initials without full stops (``J``, ``JL``, ``J-L``).
_INI_BARE: Final = rf"[{_UPPER}](?:-?[{_UPPER}]){{0,2}}"
#: A capitalised family name: one word, possibly hyphenated or with an apostrophe (``O'Connor``,
#: ``Müller-Schmidt``, ``Al-Farsi``).
_FAM_WORD: Final = (
    rf"[{_UPPER}][{_LOWER}'’]*(?:[{_UPPER}][{_LOWER}'’]+)?(?:-[{_UPPER}{_LOWER}][{_LOWER}'’]+)*"
)
#: A family name of one capital and a capitalised word (``Ó Briain``, ``Da Silva``).
_FAM_SPLIT: Final = rf"[{_UPPER}]\s[{_UPPER}][{_LOWER}'’]+"
#: A family name broken at the end of a line and joined with its hyphen (``Quor- van``).
_FAM_BROKEN: Final = rf"[{_UPPER}][{_LOWER}]+-\s[{_LOWER}]{{2,}}"
_SEP: Final = r"\s*(?:[,;&]|\band\b)\s*"

#: A name in direct order at the start of the title, then a separator: ``P von Hagen,``,
#: ``LT van der Berg,``, ``J.-L. Ng and``. Group ``ini``: the initials; ``part``: the particles.
_DIRECT_HEAD_RE: Final = re.compile(
    rf"^(?P<ini>{_INI_DOT}|{_INI_BARE})\s+(?P<part>(?:{_PARTICLE}\s+){{0,3}})(?:{_FAM_SPLIT}|{_FAM_WORD})"
    rf"(?={_SEP}\S)"
)
#: A name in inverted form at the start of the title: a family name (particles first, or one
#: capital and a word), a comma and initials with full stops, then a separator, a full stop, a
#: colon or a capitalised word: ``Ó Briain, F. The ...``, ``van der Berg, P.: Title``.
_INVERTED_HEAD_RE: Final = re.compile(
    rf"^(?:{_PARTICLE}\s+){{0,3}}(?:{_FAM_BROKEN}|{_FAM_SPLIT}|{_FAM_WORD}),\s+{_INI_DOT}"
    rf"(?=\s*(?:[,;&:]|\band\b)|\s+[{_UPPER}0-9“\"‘'])"
)
#: A title that is nothing but a name in inverted form (``Ó Briain, J.-L``, ``von Hagen, P``).
_INVERTED_ONLY_RE: Final = re.compile(
    rf"^(?:{_PARTICLE}\s+){{0,3}}(?:{_FAM_SPLIT}|{_FAM_WORD}),\s+[{_UPPER}]\.?(?:\s?-?[{_UPPER}]\.?){{0,2}}$"
)
#: More inverted names inside the title: a name with initials between semicolons (``...
#: Collaborators; von Hagen, E.; van der Berg, D. A note``), a family that starts with an
#: abbreviation (``St. John, H. Mt. Etna``), or a family in capitals with a given name and a
#: conjunction before the next family in capitals (``VON HAGEN, Dmitri et HADDAD``).
_INNER_NAMES_RE: Final = re.compile(
    rf";\s*(?:{_PARTICLE}\s+){{0,3}}[{_UPPER}][\w'’-]+,\s+{_INI_DOT}\s*;"
    rf"|^[{_UPPER}][{_LOWER}]{{0,2}}\.\s+[{_UPPER}][\w'’-]+,\s+{_INI_DOT}\s+[{_UPPER}]"
    rf"|^(?:[{_UPPER}]{{2,}}\s+){{0,2}}[{_UPPER}]{{2,}},\s+[{_UPPER}][{_LOWER}]+\s+(?:et|and|und|y|e|&)\s+[{_UPPER}]{{2,}}"
)
#: A name in direct order printed with initials without full stops (``B Albrecht``, ``JL Ng``)
#: in the names read.
_BARE_DIRECT_NAME_RE: Final = re.compile(rf"(?:^|[,;&]\s*|\band\s+){_INI_BARE}\s+[{_UPPER}]")

#: An editor's role word at the start of the title (``eds: Title``, ``(Hrsg.) Title``): the end
#: of a list of editors.
_ROLE_HEAD_RE: Final = re.compile(
    r"^(?:\((?:[Ee]ds?|[Hh]rsg|[Dd]ir|[Cc]oord|[Éé]d|[Ee]dd)\.?\)|(?:eds?|edd|hrsg|Hrsg|dir)\.?(?=[\s:,]))"
)
#: A title in double quotes that goes on after its closing quote with ``in`` and more: the
#: venue ran into the title (``“Title” in Advances in ...``).
_QUOTED_THEN_VENUE_RE: Final = re.compile(rf"^[“\"][^”\"]{{3,}}[”\"],?\s+in:?\s+[{_UPPER}]")
#: Words that open a title or link its words and are never a family name (``An`` and ``In`` are
#: left out: both are family names).
_NOT_FAMILY_WORDS: Final = frozenset({"The", "Of", "And", "For", "With", "From", "About", "Towards"})

#: A comma, then a place and a publisher (either order) joined by a colon, at the end of the
#: title: ``, North Shore Press: Boston``, ``, Boston: North Shore Press``.
_CAP_WORDS: Final = rf"[{_UPPER}][\w'’.&-]*(?:\s+(?:[{_UPPER}][\w'’.&-]*|of|and|&|de|du|und)){{0,5}}"
_IMPRINT_TAIL_RE: Final = re.compile(rf",\s+{_CAP_WORDS}\s*:\s*{_CAP_WORDS}\s*\.?$")
#: The same pair in brackets at the end of the title, the place possibly with its region
#: (``Title (Cambridge, MA: North Shore Press)``); a place with its region or a publisher of more
#: than one word, so that a pair of terms (``(Amphibia: Anura)``) is not taken for one.
_IMPRINT_BRACKET_RE: Final = re.compile(
    r"\((?!\s*(?:Part|Pt|Vol|Volume|Book|Chapter|Section|Teil|Band|Series)\b)"
    rf"\s*(?P<place>{_CAP_WORDS}(?:,\s*{_CAP_WORDS}){{0,3}})\s*:\s*(?P<pub>{_CAP_WORDS})\s*\)\.?$"
)
#: A part number ending the words before the colon (``Part I``, ``Book 2``): no place.
_NUMBER_WORD_END_RE: Final = re.compile(r"(?:\b[IVXL]{1,5}|[0-9]+)$")
#: A note on the kind of work at the end of the title (``Title, PhD thesis``).
_WORK_NOTE_TAIL_RE: Final = re.compile(
    r"[,.]\s*(?:Ph\.?\s?D\.?|Doctoral|Master'?s|M\.?Sc\.?|M\.?A\.|Diploma|Habilitation)\s+"
    r"(?:thesis|dissertation)\b",
    re.IGNORECASE,
)
#: A year that ends a sentence, then a word in lower case (``Uganda 1981-1986. on-line``): the
#: title went on past its end.
_YEAR_SENTENCE_END_RE: Final = re.compile(rf"(?<![0-9])(?:1[5-9]|20)[0-9]{{2}}\.\s+[{_LOWER}]")

#: A part number at the end of a title (``. II``, ``. Part 2``, ``. Pt. IV``).
_PART_END_RE: Final = re.compile(
    r"[.?!]\s+(?:(?:Part|Pt\.?|Teil)\s+(?:[IVXL]{1,6}|[0-9]{1,3})|(?:X{0,3}(?:IX|IV|V?I{1,3}|V|X)))\.?$"
)
#: ``vol. 2`` or ``no. 3`` right after the title, then a word in lower case.
_LOCATOR_PROSE_RE: Final = re.compile(
    rf"[\s,.;:]*(?:[Vv]ol(?:ume)?|[Nn]o|[Nn]r|[Bb]d|[Pp]art)\.?\s*(?:[0-9]{{1,4}}|[IVXL]{{1,6}})\s+[{_LOWER}]{{2,}}"
)
#: A word in lower case of three letters or more (prose, not a name or an imprint).
_PROSE_WORD_RE: Final = re.compile(rf"(?<![\w'’-])[{_LOWER}]{{3,}}(?![\w'’-])")
#: Lower-case words of the notes that may follow a title and are not part of it.
_NOTE_WORDS: Final = frozenset(
    {
        *("and", "the", "for", "from", "with", "edited", "translated", "trans", "transl", "eds"),
        *("edn", "edition", "reprint", "reprinted", "available", "accessed", "retrieved", "online"),
        *("press", "series", "vol", "vols", "pp", "unpublished", "manuscript", "thesis", "dissertation"),
        *("doi", "http", "https", "www", "org", "com", "html", "pdf", "url", "isbn", "issn", "cited"),
    }
)
#: A web address or the start of one (``https://doi.org/``).
_URL_RE: Final = re.compile(r"(?:https?://|www\.|(?<![\w.])doi(?:\.org|:))\S*", re.IGNORECASE)
#: How much of the end of a title the tail checks look at (keeps them linear on long text).
_TAIL_CHARS: Final = 240
_LINK_WORDS: Final = frozenset(
    {"of", "and", "the", "for", "in", "on", "de", "der", "des", "du", "für", "und", "et"}
)
#: A part that ends with a number (a volume or an issue).
_ENDS_WITH_NUMBER_RE: Final = re.compile(r"(?<![\w-])[0-9]{1,4}\s*[:,.]?\s*$")
#: A year right after the title (``, 1995.``, ``. 2019``, ``(2001)``).
_YEAR_NEXT_RE: Final = re.compile(r"[\s,.;]*\(?(?:1[5-9]|20)[0-9]{2}[a-z]?\b")
_CONTAINER_FIELDS: Final = ("journal", "booktitle", "journaltitle", "series")


def _quoted(rule_id: str, text: str, start: int) -> bool:
    """The title was read between quotation marks: the marks settle where it ends."""
    before = text[max(0, start - 1) : start]
    return (before != "" and before in "“\"‘'«„") or rule_id.endswith("title_quoted@1")


def _names_text(parsed: ParsedReference, text: str) -> str:
    f = parsed.field("author") or parsed.field("editor")
    if f is None or f.span is None:
        return ""
    return text[f.span[0] : f.span[1]]


def _name_head(parsed: ParsedReference, text: str, title: str) -> bool:
    """``fields.name_head@1`` (module docstring)."""
    if _ROLE_HEAD_RE.match(title) is not None:
        return True
    if _INVERTED_HEAD_RE.match(title) is not None or _INVERTED_ONLY_RE.match(title.rstrip(" .")) is not None:
        return True
    m = _DIRECT_HEAD_RE.match(title)
    if m is None:
        return False
    if "." in m.group("ini"):
        return True
    # initials without full stops ("A Study, ...", "C-T Inheritance and ..."): a name only when
    # the names read are printed the same way and a comma or semicolon follows
    return (
        title[m.end() :].lstrip()[:1] in (",", ";")
        and _BARE_DIRECT_NAME_RE.search(_names_text(parsed, text)) is not None
    )


def _group_head(parsed: ParsedReference, text: str, title: str) -> bool:
    """``fields.group_head@1`` (module docstring)."""
    head, comma, rest = title.partition(",")
    if not comma or len(rest.split()) < 1:
        return False
    words = [w.strip(".;:()") for w in head.split()]
    words = [w for w in words if w]
    if not 2 <= len(words) <= 10 or words[-1].casefold() not in GROUP_NOUNS:
        return False
    if not all(w[:1].isupper() or w.casefold() in GROUP_LINK_WORDS for w in words):
        return False
    if words[-1].casefold() in GROUP_ONLY_NOUNS or words[-2].casefold() in GROUP_QUALIFIERS:
        return len(rest.split()) >= 2
    # another group noun ("Northern Sea Monitoring Group"): a group author when a name of the
    # list follows it ("..., and T. Ó Briain, Title", "..., von Hagen, J.-L., Title")
    after = re.sub(r"^\s*(?:and|&)\s+", "", rest.lstrip())
    return _name_head(parsed, text, after)


_LOCATOR_NAMES: Final = ("volume", "number", "pages")
#: A closing quotation mark (or apostrophe) followed by a space and a word.
_QUOTE_THEN_WORD_RE: Final = re.compile(r"[’'”\"]\s+\w")
_A_YEAR_RE: Final = re.compile(r"(?<![0-9])(?:1[6-9]|20)[0-9]{2}(?![0-9])")
#: A capitalised word of three letters or more: the start of a name of a venue.
_CAPITAL_WORD_RE: Final = re.compile(rf"(?<![\w'’-])[{_UPPER}][{_LOWER}]{{2,}}")


def _unread_between(parsed: ParsedReference, text: str) -> bool:
    """``fields.unread_between@1`` (module docstring)."""
    container = parsed.field("journal")
    if container is None or container.span is None:
        return False
    spans = sorted(f.span for f in parsed.fields if f.span is not None and f.name in _LOCATOR_NAMES)
    after = [sp for sp in spans if sp[0] >= container.span[1]]
    if not after:
        return False
    start = container.span[1]
    year = parsed.field("year")
    if year is not None and year.span is not None and start <= year.span[0] < after[0][0]:
        start = year.span[1]
    gap = _URL_RE.sub(" ", text[start : after[0][0]])
    return _CAPITAL_WORD_RE.search(gap) is not None and _A_YEAR_RE.search(gap) is not None


def _imprint_in_brackets(tail: str) -> bool:
    m = _IMPRINT_BRACKET_RE.search(tail)
    # a place and a publisher, not a pair of terms (``(Amphibia: Anura)``): the place has its
    # region after a comma, or the publisher is more than one word
    return (
        m is not None
        and _NUMBER_WORD_END_RE.search(m.group("place")) is None
        and ("," in m.group("place") or len(m.group("pub").split()) > 1)
    )


def _name_word(parsed: ParsedReference) -> bool:
    for name in ("author", "editor"):
        f = parsed.field(name)
        if f is None or not f.value:
            continue
        for person in f.value.split(" and "):
            if person.split(",", 1)[0].strip() in _NOT_FAMILY_WORDS:
                return True
    return False


def _prose(words: list[str]) -> bool:
    """A word in lower case of three letters or more that is not a link word: sentence-case
    prose (a title's words), not a name in title case."""
    return any(w[:1].islower() and len(w) >= 3 and w.casefold() not in _LINK_WORDS for w in words)


def _part_numeral_boundary(text: str, title: str, title_end: int) -> bool:
    """``fields.part_numeral_boundary@1`` (module docstring)."""
    if _PART_END_RE.search(title[-_TAIL_CHARS:]) is None:
        return False
    rest = _URL_RE.sub(" ", text[title_end:]).lstrip(" .")
    digit = re.search(r"[0-9]", rest)
    head = rest[: digit.start()] if digit is not None else rest
    if re.search(r",\s+[^\W\d_]|:\s+\S", head) is not None:
        return True  # "II. Temperature Dependence, North Shore Press: Boston, 1986"
    first = re.split(r"(?:(?<=\w\w)|(?<=\s\w))[.?!]\s|,", head, maxsplit=1)[0].split()
    return len(first) >= 2 and _prose(first)


def _next_field_start(parsed: ParsedReference, after: int) -> int | None:
    starts = [f.span[0] for f in parsed.fields if f.span is not None and f.span[0] >= after]
    return min(starts) if starts else None


def _unread_prose(parsed: ParsedReference, text: str, title_end: int) -> bool:
    """``fields.unread_prose@1`` (module docstring)."""
    if any(parsed.field(name) is not None for name in _CONTAINER_FIELDS):
        return False
    nxt = _next_field_start(parsed, title_end)
    gap = _URL_RE.sub(" ", text[title_end : nxt if nxt is not None else len(text)])
    for sentence in re.split(r"(?:(?<=\w\w)|(?<=\s\d))[.?!]\s+", gap.strip(" .,;:")):
        if _ENDS_WITH_NUMBER_RE.search(sentence) is not None:
            continue  # a container and its volume ("Name of a journal 2")
        words = [w.casefold() for w in _PROSE_WORD_RE.findall(sentence)]
        if any(w not in _NOTE_WORDS and w not in _LINK_WORDS for w in words) and sentence[:1].isupper():
            return True
    return False


#: A locator label after a comma at the end of a title or a container: ``, v``, ``, p``, ``, n``.
_LABEL_TAIL_RE: Final = re.compile(
    r"[,;:]\s*(?:v|vol|n|no|nr|p|pp|t|bd|s|h|heft|tome|tomo|fasc|iss)\.?$", re.IGNORECASE
)
#: A comma, a number and capitalised words at the end of a title: ``, 46 Early Mus``.
_VOLUME_VENUE_TAIL_RE: Final = re.compile(
    rf",\s+[0-9]{{1,4}}\s+[{_UPPER}][\w'’.&-]*(?:\s+[{_UPPER}][\w'’.&-]*){{0,5}}$"
)
#: A container read that starts with a number and an abbreviated capitalised word: ``56 Ann.
#: Démogr. Rur`` (not ``50 Years of ...``).
_VOLUME_VENUE_HEAD_RE: Final = re.compile(rf"^[0-9]{{1,3}}\s+[{_UPPER}][\w'’-]*\.")
#: A separator and bare initials at the end of a title: ``, and K.-U``, ``& C``, ``; J.L``.
_INITIALS_TAIL_RE: Final = re.compile(
    rf"(?:[,;&]|\band)\s*(?:[{_UPPER}]\.(?:\s?-?[{_UPPER}]\.?){{0,2}}|[{_UPPER}](?:-[{_UPPER}])?)$"
)
#: A sentence of the title that opens with a translator's or editor's note.
_ROLE_NOTE_RE: Final = re.compile(
    r"[.?!]\s+(?:Translated|Edited|Introduced|Compiled|Revised|Trans\.|Transl\.|Tr\.|Eds?\.\s|"
    r"Übers\.|Übersetzt|Hrsg\.|Herausgegeben|Trad\.|Traduit|Traducción|Traduzione|Tradução|Pod\s+red\.)"
)
#: A part number right after the title, then a comma, a colon, a semicolon or a full stop.
_PART_AFTER_RE: Final = re.compile(
    r"[\s.,]*(?:(?:Part|Pt\.?|Teil)\s+(?:[IVXL]{1,6}|[0-9]{1,3})|X{0,3}(?:IX|IV|V?I{1,3}|V|X))\s*[,:;.](?:\s|$)"
)
#: One to three capitalised words, then a number: ``Towns, 60``.
_WORDS_THEN_NUMBER_RE: Final = re.compile(
    rf"[{_UPPER}][\w'’.-]*(?:\s+[{_UPPER}][\w'’.-]*){{0,2}},?\s+[0-9]{{1,4}}"
)
#: A word broken at a line end and joined with a space: ``pho- tovoltaic``.
_BROKEN_WORD_RE: Final = re.compile(rf"[{_LOWER}]-\s+(?P<w>[{_LOWER}][{_LOWER}-]*)")
#: Words after a suspended hyphen (``pre- and post-war``, ``Ein- und Ausfuhr``).
_SUSPENDED_NEXT: Final = frozenset(
    {"and", "or", "nor", "to", "und", "oder", "bis", "et", "ou", "y", "e", "o", "i"}
)
#: A volume, an abbreviated journal and a page: ``12 Mediev. Towns 1714``.
_VOLUME_JOURNAL_PAGE_RE: Final = re.compile(
    rf"(?<![\w.])[0-9]{{1,4}}\s+[{_UPPER}][\w'’-]*\.(?:\s+[{_UPPER}][\w'’.-]*){{0,5}}\s+[0-9]{{1,5}}(?![\w])"
)
_PUBLISHER_FIELDS: Final = ("publisher", "address")


def _label_tail(title: str) -> bool:
    """``fields.label_tail@1`` (module docstring)."""
    return _LABEL_TAIL_RE.search(title.rstrip(" .")) is not None


def _container_unnamed(parsed: ParsedReference) -> str | None:
    """The container field read with no letter or ending with a locator label (``76, n``)."""
    for name in _CONTAINER_FIELDS:
        f = parsed.field(name)
        if f is None or not f.value:
            continue
        value = f.value.strip()
        if not any(ch.isalpha() for ch in value) or _LABEL_TAIL_RE.search(value.rstrip(" .")) is not None:
            return name
    return None


def _locators_without_container(parsed: ParsedReference, text: str, title_end: int) -> bool:
    """``fields.locators_without_container@1`` (module docstring)."""
    if any(parsed.field(name) is not None for name in (*_CONTAINER_FIELDS, *_PUBLISHER_FIELDS)):
        return False
    starts = [f.span[0] for f in parsed.fields if f.span is not None and f.name in ("volume", "number")]
    if not starts or min(starts) < title_end:
        return False
    # the title ran up to the locators: no word and no year stands between them (``Title. 2020,
    # 22(9): 999`` prints no container at all)
    return not any(ch.isalnum() for ch in text[title_end : min(starts)])


def _abbreviation_cut(parsed: ParsedReference, text: str, title: str, title_end: int) -> bool:
    """``fields.abbreviation_cut@1`` (module docstring)."""
    _, comma, last = title.rpartition(",")
    if not comma:
        return False
    words = last.split()
    if not 1 <= len(words) <= 4 or not all(w[:1].isupper() or w in GROUP_LINK_WORDS for w in words):
        return False
    if not any(ch.islower() for ch in words[-1]) or text[title_end : title_end + 1] != ".":
        return False  # "..., Part I", "..., USA": no abbreviation cut short
    after = text[title_end + 1 :].lstrip()
    if after[:1] == ",":
        return True  # "Title, Insect Migr., 51(2)": a sentence never ends before a comma
    container = parsed.field("journal")
    if container is None or container.span is None or not container.value:
        return False
    # "Title, Mediev. Towns, 60": what was read as the container is the rest of the abbreviation
    # and the volume
    if container.span[0] - title_end > 3:
        return False
    if _WORDS_THEN_NUMBER_RE.fullmatch(container.value.strip()) is not None:
        return True
    # "Title, Biotechnol. Prog., 2012": the container read is one abbreviated word, the end of an
    # abbreviated name whose first word stayed in the title
    value = container.value.strip()
    return len(value.split()) == 1 and text[container.span[1] : container.span[1] + 1] == "."


def _volume_before_venue(parsed: ParsedReference, title: str) -> bool:
    """``fields.volume_before_venue@1`` (module docstring)."""
    if _VOLUME_VENUE_TAIL_RE.search(title.rstrip(" .")) is not None:
        return True
    container = parsed.field("journal")
    value = container.value if container is not None else None
    return bool(value) and _VOLUME_VENUE_HEAD_RE.match(value or "") is not None


def _broken_word(title: str) -> bool:
    """``fields.broken_word@1`` (module docstring)."""
    return any(m.group("w").casefold() not in _SUSPENDED_NEXT for m in _BROKEN_WORD_RE.finditer(title))


def _unread_before_year(parsed: ParsedReference, text: str, title_end: int) -> bool:
    """``fields.unread_before_year@1`` (module docstring)."""
    year = parsed.field("year")
    if year is not None and year.span is not None and year.span[0] >= title_end:
        ends = [
            f.span[1] for f in parsed.fields if f.span is not None and title_end <= f.span[1] <= year.span[0]
        ]
        start = max(ends, default=title_end)
        gap = _URL_RE.sub(" ", text[start : year.span[0]])
        if _VOLUME_JOURNAL_PAGE_RE.search(gap) is not None:
            return True
    container = parsed.field("journal")
    if container is None or container.span is None or year is None or year.span is None:
        return False
    spans = sorted(f.span for f in parsed.fields if f.span is not None and f.name in _LOCATOR_NAMES)
    after = [sp for sp in spans if sp[0] >= container.span[1]]
    if not after or not container.span[1] <= year.span[0] < after[0][0]:
        return False
    gap = _URL_RE.sub(" ", text[year.span[1] : after[0][0]])
    words = [w.casefold() for w in _PROSE_WORD_RE.findall(gap)]
    return len([w for w in words if w not in _LINK_WORDS and w not in _NOTE_WORDS]) >= 2


#: A lower-case abbreviation with an inner full stop at the end of a title: ``e.g``, ``i.e``.
_ABBREVIATION_END_RE: Final = re.compile(rf"(?<![\w.])[{_LOWER}]{{1,3}}\.[{_LOWER}]{{1,3}}$")
#: Words of a personal name list: capitalised words, particles and ``and`` or ``&``.
_NAME_LIST_WORD_RE: Final = re.compile(
    rf"[{_UPPER}][{_LOWER}'’]+(?:[{_UPPER}][{_LOWER}'’]+)?(?:-[{_UPPER}][{_LOWER}'’]+)*|{_PARTICLE}|and|&"
)


def _name_list_title(parsed: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``fields.name_list_title@1`` (module docstring)."""
    if text[:title_start].rstrip()[-1:] != ",":
        return False
    names = _names_text(parsed, text)
    if not names or re.search(rf"\b[{_UPPER}]\.", names) is not None:
        return False  # "S. S. Muchnick, Title and Title.": names with initials end before a comma
    words = title.rstrip(" .").split()
    if not 3 <= len(words) <= 8 or not any(w in ("and", "&") for w in words):
        return False
    if words[0] in ("and", "&") or words[-1] in ("and", "&"):
        return False
    caps = [w for w in words if w[:1].isupper()]
    return (
        len(caps) >= 2
        and all(_NAME_LIST_WORD_RE.fullmatch(w) is not None for w in words)
        and all(w not in _NOT_FAMILY_WORDS for w in caps)
    )


#: The last comma part of a title that opens like a serial's name (``..., IEEE Transactions on
#: Systems``, ``..., Scandinavian Journal of Work``): the container's own comma may have ended
#: the title.
_SERIAL_TAIL_RE: Final = re.compile(
    rf",\s+(?:[{_UPPER}][\w&.'’-]*\s+){{0,3}}"
    r"(?:Journal|Transactions|Proceedings|Annals|Bulletin|Letters|Reviews?|Archives)\b[^,]*$"
)
#: A given name alone, then a colon, at the head of a title read after a comma (``Marcel:
#: Phase extension``): the end of an inverted name in a style whose names end with a colon.
_GIVEN_COLON_HEAD_RE: Final = re.compile(rf"^[{_UPPER}][{_LOWER}]+(?:-[{_UPPER}][{_LOWER}]+)?:\s")
#: An empty segment (``Life. . 2nd``) or an edition at the end of a title (``..., 2nd``).
_EMPTY_OR_EDITION_RE: Final = re.compile(r"\.\s+\.|\b\d{1,2}(?:st|nd|rd|th)\.?$")
#: A bracket at the end of the title that holds a count and a word (``(5 volumes.)``, ``(2 Bde)``).
_COUNT_NOTE_RE: Final = re.compile(r"\(\s*[0-9]{1,3}\s+[^\W\d_]+\.?\s*\)\.?$")
#: An editor's note inside a venue (``Title of the book, ed. Name``, ``..., edited by Name``).
_CONTAINER_EDITOR_RE: Final = re.compile(r"(?:,|\s)\s*(?:eds?\.|edited\s+by|hrsg\.|hg\.)\s", re.IGNORECASE)
#: A venue that ends with a number that is not a year, maybe with an issue in brackets or a
#: supplement (``Zelt Health Rev 106, Suppl``, ``Zeltic Studies s8-I (18)``).
_CONTAINER_NUMBER_TAIL_RE: Final = re.compile(
    r"(?<![\w'’-])(?!(?:1[5-9]|20)[0-9]{2}(?:-(?:1[5-9]|20)?[0-9]{2})?(?![\w-]))[\w-]*[0-9][\w-]*"
    r"(?:\s*\([0-9]{1,4}\))?(?:,?\s*Suppl?\.?(?:\s*[0-9]+)?)?\.?$"
    r"|\s\([0-9]{2,4}\)\.?$|[\w]-$"
)


def _container_tail(parsed: ParsedReference) -> str | None:
    """``fields.container_tail@1`` (module docstring): the venue field whose value holds an
    editor's note or ends with a number that is not a year."""
    for name in ("journal", "booktitle"):
        f = parsed.field(name)
        if f is None or not f.value:
            continue
        value = f.value.strip()
        if len(value.split()) < 2:
            continue
        if (
            _CONTAINER_EDITOR_RE.search(value) is not None
            or _CONTAINER_NUMBER_TAIL_RE.search(value) is not None
        ):
            return name
    return None


def _given_colon_head(parsed: ParsedReference, text: str, title: str, title_start: int) -> bool:
    """``fields.given_colon_head@1`` (module docstring)."""
    if text[:title_start].rstrip()[-1:] != "," or _GIVEN_COLON_HEAD_RE.match(title) is None:
        return False
    names = _names_text(parsed, text)
    return bool(names) and re.search(rf"\b[{_UPPER}]\.", names) is None


#: An inverted first name whose family has a particle inside it (``Ruiz de Alarcón, José``):
#: the word before the particle belongs to the family, not to the given names.
_PARTICLE_INSIDE_HEAD_RE: Final = re.compile(
    rf"^\s*(?P<first>[{_UPPER}][{_LOWER}'’-]+)\s+{_PARTICLE}\s+[{_UPPER}][\w'’-]*,"
)


def _particle_inside_family(parsed: ParsedReference, text: str) -> bool:
    """``fields.particle_inside_family@1`` (module docstring)."""
    m = _PARTICLE_INSIDE_HEAD_RE.match(_names_text(parsed, text))
    if m is None or parsed.authors is None or not parsed.authors.persons:
        return False
    first = parsed.authors.persons[0].person
    return not (first.family or "").startswith(m.group("first"))


#: A report or series number right after the title (``Bulletin, No. 658, ...``).
_NUMBER_AFTER_RE: Final = re.compile(r"\s*,\s*(?:No|Nr|Rep|Report)\.?\s*\d")
#: The end of a title that reads like a venue introduced by "in": a capitalised ``In`` inside
#: the title, or ``in``, an acronym and a volume in brackets (``... Event-B In Lecture Notes in
#: Computer Science``, ``... One Example in ICML (3)``).
_IN_VENUE_TAIL_RE: Final = re.compile(
    rf"(?:\s+In\s+[{_UPPER}][\w-]*(?:\s+(?:[{_UPPER}][\w-]*|in|of|on|and|for|the))*"
    rf"|\s+in\s+[{_UPPER}]{{2,}}[\w-]*\s*\(\d+\)"
    rf"|,\s+in\s+[{_UPPER}][\w-]*(?:\s+(?:[{_UPPER}][\w-]*|in|of|on|and|for|the))*)$"
)


def _number_after(parsed: ParsedReference, text: str, end: int) -> bool:
    """``fields.number_after@1`` (module docstring)."""
    return (
        parsed.field("journal") is None
        and parsed.field("booktitle") is None
        and _NUMBER_AFTER_RE.match(text, end) is not None
    )


def _unread_between_locators(parsed: ParsedReference, text: str) -> bool:
    """``fields.unread_between_locators@1`` (module docstring)."""
    pages, volume = parsed.field("pages"), parsed.field("volume")
    if pages is None or volume is None or pages.span is None or volume.span is None:
        return False
    if pages.span[1] > volume.span[0]:
        return False
    return _CAPITAL_WORD_RE.search(_URL_RE.sub(" ", text[pages.span[1] : volume.span[0]])) is not None


def field_boundary_checks(parsed: ParsedReference, text: str) -> list[tuple[str, dict[str, Confidence]]]:
    """The checks of the module docstring that apply to ``parsed`` (read from ``text``), as
    ``(reason, {field: highest confidence})`` pairs."""
    out: list[tuple[str, dict[str, Confidence]]] = []
    f = parsed.field("title")
    if f is None or f.span is None or not f.value:
        return out
    title = f.value.strip()
    names = {"author": _M, "editor": _M}
    end = f.span[1]
    if (
        _name_head(parsed, text, title)
        or _group_head(parsed, text, title)
        or _name_word(parsed)
        or _INITIALS_TAIL_RE.search(title.rstrip(" ")) is not None
        or _name_list_title(parsed, text, title, f.span[0])
        or _given_colon_head(parsed, text, title, f.span[0])
        or _INNER_NAMES_RE.search(title) is not None
    ):
        out.append(("title_starts_with_name", {"title": _L, **names}))
    if _particle_inside_family(parsed, text):
        out.append(("author_list_shape_irregular", dict(names)))
    tailed = _container_tail(parsed)
    if tailed is not None:
        out.append(("field_boundary_ambiguous", {tailed: _M}))
    unnamed = _container_unnamed(parsed)
    if unnamed is not None:
        out.append(("title_tail_ambiguous", {"title": _M, unnamed: _L}))
    if _QUOTED_THEN_VENUE_RE.match(title) is not None:
        out.append(("title_boundary_guessed", {"title": _M}))
    if _quoted(f.rule_id, text, f.span[0]):
        if len(title.split()) == 1 and _QUOTE_THEN_WORD_RE.match(text, end) is not None:
            out.append(("title_boundary_guessed", {"title": _M}))
        return out
    tail = title[-_TAIL_CHARS:]
    if _label_tail(title) or _volume_before_venue(parsed, title):
        out.append(("title_tail_ambiguous", {"title": _L, "journal": _L}))
    if (
        _IMPRINT_TAIL_RE.search(tail) is not None and _YEAR_NEXT_RE.match(text, end) is not None
    ) or _imprint_in_brackets(tail):
        out.append(("title_tail_ambiguous", {"title": _L}))
    if (
        _part_numeral_boundary(text, title, end)
        or _WORK_NOTE_TAIL_RE.search(tail) is not None
        or _YEAR_SENTENCE_END_RE.search(tail) is not None
        or _LOCATOR_PROSE_RE.match(text, end) is not None
        or _unread_prose(parsed, text, end)
        or _unread_between(parsed, text)
        or _locators_without_container(parsed, text, end)
        or _abbreviation_cut(parsed, text, title, end)
        or _ROLE_NOTE_RE.search(title) is not None
        or _PART_AFTER_RE.match(text, end) is not None
        or _broken_word(title)
        or _unread_before_year(parsed, text, end)
        or _unread_between_locators(parsed, text)
        or _ABBREVIATION_END_RE.search(title) is not None
        or _SERIAL_TAIL_RE.search(title) is not None
        or _number_after(parsed, text, end)
        or _IN_VENUE_TAIL_RE.search(title.rstrip(" .")) is not None
        or _EMPTY_OR_EDITION_RE.search(title.rstrip(" ")) is not None
        or _COUNT_NOTE_RE.search(title.rstrip(" ")) is not None
    ):
        out.append(("title_boundary_guessed", {"title": _M}))
    return out
