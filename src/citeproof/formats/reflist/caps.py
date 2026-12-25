# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001, RUF002, RUF003
"""Confidence caps for references read from plain text (lower only).

The reference grammars were written for typeset bibliographies, where italics and layout mark
where a title ends. Pasted text has lost both, and some printed shapes make the grammars read a
field confidently and wrongly (parser-quality measurements, "worst failure patterns"). Each cap
below recognises one such shape in the printed text around a parsed field and lowers the
confidence of the fields it puts in doubt, with a reason code. A cap **never changes a value,
a span or an alternative reading, and never raises a confidence**; the read tier
(:mod:`.gate`) then decides what the reference may be used for.

Caps and what they lower (``MEDIUM`` unless the shape proves an overrun, then ``LOW``). The
title caps that look for a misplaced title end apply only to a title not printed between
quotation marks, whose quotes mark the end.

* ``title_tail_ambiguous``: the end of an unquoted title is not marked clearly. The title ends
  with a repository name (``... figshare.``), a page note, an edition number
  (``Computersystemen, 2``), or with ``?`` or ``!`` in a reference without volume or pages
  (``Who Holds the Lamp? Quiet Disclosure ...``); or the part read after the title starts
  with a bracket (a translated title), ends with a repository after other text
  (``Part I. arXiv``), ends in a cut page note without ``In`` before it (``Auflage (pp``),
  holds a parenthesized year when the reference prints two (``A response to Fisher (2017)``),
  holds a second sentence (``Part I: Discrete time analysis. arXiv``), or is followed by words
  no field covers; or the title ends with a chapter's editor or page note (``(J. T. Cacioppo,
  eds.; pp. 200–223)``), a thesis designator (``[PhD thesis]``) or a journal name after a comma
  (``..., Journal of Toxicology ...``). Title.
* ``title_contains_venue``: the title holds a volume/issue/pages group (``22, 3 (2004),
  72–94``, ``2018(8), 160``, ``22:bbaa290``, ``22, bbaa290``) or, unquoted, a sentence break
  that is not after an initial or a common abbreviation: it ran on into the venue. Title LOW.
* ``title_internal_abbreviation``: an abbreviation inside an unquoted title (``2nd Ed.``,
  ``& Co.``, ``Vol.``, ``No.``, ``Inc.``, ``Auflage``), or at its end when a container
  follows, may have ended or extended it wrongly. Title.
* ``title_starts_with_name``: the title opens like the rest of an author list (``Bashir I-ul,
  et al (2015) ...``, ``Della‐Fera MA. Effect ...``, ``Pin-Han Ho, Shen XS. SS-trees``,
  ``de Alecrim Jr. AA, ...``, ``( ., Croft, J.``, ``Chen, Y.-. bei``, ``Sarah E.Atle``) or holds ``et al`` or
  the reference's year in parentheses near its start. Title LOW, authors.
* ``author_list_shape_irregular``: the printed author list has a shape the name grammar may
  have misread: lower-case initials after a hyphen (``I-ul``, ``C-jian``; ``R-G`` is
  regular), a U+2010 hyphen (``Della‐Fera``), a stray bracket or a lone full stop, ``Y.-.``,
  an initial left after a family name (``Shakouri G. H``), a lower-case word as a given name,
  or ``and`` inside one name. Authors.
* ``corporate_author_suspected``: an author holds a word of an organisation (``World Health
  Organization``, ``Institute``, ``Consortium``, ``Collaboration``): the name grammar has split
  it into a family and a given name. Authors.
* ``numbers_inside_title``: a citation in brackets (``Erratum to ... [NeuroImage 38 (2007)
  43–56]``) or a supplement anywhere, or an ``S``-issue or quoted digits in the title: the
  volume, issue and pages may come from it. Volume, issue, pages (never the identity fields).
* ``nested_quotes``: the title holds an unbalanced double quotation mark (``Correction to “A
  Compact ...``): the end of an inner quotation was taken for the end of the title, or the
  reverse. Title.
* ``quoted_name_in_authors``: a quoted name of one or two capitalised words, with no punctuation
  inside the quotation marks, stands right after a name or an initial of the author list and is
  followed by a full stop, a comma, a bracket or another name (a nickname: ``Oru T “Danny”.``,
  ``Oru, T. “Danny” .``, ``Talia “Danny” Oru.``), at or before the title: the quoted name
  may have been read as the title, or the title as part of the names. Title LOW, authors.
* ``title_starts_with_name`` also when the title opens with the rest of a name list (DIN 1505
  ``u. a.:``, ``TEN BRINK, Ingrid:``, names separated by `` ; ``; ``caps.name_list_rest@1``) or
  is a comma list of four or more short items ending in ``and Word Word``
  (``caps.name_list_title@1``), or starts right after a family name in capitals and a comma
  (``VELMONT, Arek: Title``; ``caps.caps_family_given@1``). Title LOW, authors.
* ``author_list_shape_irregular`` also for a person read with the family or given name ``St``,
  ``Ste``, ``Sto`` or ``Sta`` (``B. St. John`` cut at its full stop; ``caps.dotted_particle@1``).
  Title LOW, authors.
* ``author_grammar_ambiguous``: the name list opens ``Family Family, Given Given,``
  (``caps.two_word_inverted@1``; also title MEDIUM), or is the two words ``Word, Word`` followed
  at once by the year group (``Brodka, Valsenko (2012)``; ``caps.two_families@1``): one person
  or two, the grammar cannot tell. Authors.
* ``title_boundary_guessed``: the last person has three or more initials while the others have
  at most two and the title opens ``Capitalised lower-case`` (initials of a name at the start
  of the title, ``J. S. Mill on ...``; ``caps.long_initials@1``), or the field read as the place
  of publication holds a digit or a lower-case word that is not a place particle (a subtitle:
  ``Title. Le temps de Mai 68: Paris, Publisher``; ``caps.address_shape@1``). Title MEDIUM.
* ``title_tail_ambiguous`` also when the journal opens with ``A``/``An`` and no volume, issue or
  pages follow (a book subtitle read as the journal; ``caps.article_venue@1``). Title, journal
  MEDIUM.
* ``title_contains_venue`` also when the title holds, after a full stop of any kind, ``In``
  and a capitalised word or ``Journal``/``Proceedings``/``Transactions``/``Annals``/``Bulletin``
  ``of`` (``... by LC/MS/MS. In Journal of ...``: an acronym's full stop is not read as a
  sentence end, so the venue ran into the title; ``caps.venue_inside_title@1``). Title LOW.
* ``style_detection_weak``: the list's style was not detected reliably. Entry.
* ``glued_label``: the printed number is glued to text that does not open like a reference
  (``[3]-R. Smith``; ``[3]R. Smith`` is cleanly separable and not capped). Entry.

The entry confidence is lowered to the lowest confidence of the title, author and year after
the caps (the grammars' own rule for the entry). Pure and deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from citeproof.core.refparse.authors import ParsedField, ParsedReference, make_uncertainty
from citeproof.formats.reflist.caps_author_year import author_year_checks
from citeproof.formats.reflist.caps_authors import author_list_checks
from citeproof.formats.reflist.caps_fields import field_boundary_checks
from citeproof.formats.reflist.numeric_caps import numeric_caps
from citeproof.model.enums import Confidence
from citeproof.model.fields import Uncertainty

__all__ = ["CAP_REASONS", "Cap", "apply_caps", "cap_reference", "find_caps"]

CAP_REASONS: Final[tuple[str, ...]] = (
    "author_grammar_ambiguous",
    "author_list_shape_irregular",
    "corporate_author_suspected",
    "field_boundary_ambiguous",
    "glued_label",
    "name_form_differs",
    "nested_quotes",
    "numbers_inside_title",
    "quoted_name_in_authors",
    "running_header_suspected",
    "style_detection_weak",
    "title_boundary_guessed",
    "title_contains_venue",
    "title_internal_abbreviation",
    "title_starts_with_name",
    "title_tail_ambiguous",
)

_NAME_FIELDS: Final = ("author", "editor")
_VENUE_FIELDS: Final = ("journal", "booktitle", "publisher", "address", "series", "school", "institution")
_NUMBER_FIELDS: Final = ("volume", "number", "pages")
_QUOTES: Final = '"“”„‟«»'
_OPEN_QUOTES: Final = '"“„‟«'

#: Repositories and preprint servers printed where a container would be (``... figshare.``).
_REPOSITORIES: Final = (
    "arxiv",
    "biorxiv",
    "chemrxiv",
    "dryad",
    "figshare",
    "github",
    "medrxiv",
    "osf",
    "psyarxiv",
    "research square",
    "researchgate",
    "socarxiv",
    "software heritage",
    "ssrn",
    "techrxiv",
    "zenodo",
)
_REPOSITORY_TAIL_RE: Final = re.compile(
    r"[.,:;]\s+(?:" + "|".join(re.escape(r) for r in _REPOSITORIES) + r")\.?$", re.IGNORECASE
)
#: A page note cut at its full stop (``Auflage (pp``) or left in the title (``(p. 132)``).
_PAGE_NOTE_RE: Final = re.compile(r"\(\s*pp?\.?\s*(?:[0-9][^)]*\)?)?\.?$", re.IGNORECASE)
#: A page or edition note in brackets inside a title ("(pp. I–IX, 1–401)", "(2. ed.)",
#: "(3. Aufl.)"): the title was read past its end.
_BRACKET_NOTE_RE: Final = re.compile(
    r"\(\s*(?:pp?\.\s*[IVXLCDMivxlcdm0-9]|[0-9]{1,2}(?:\.|st|nd|rd|th)?\s*(?:ed|edn|Aufl|éd|uppl)\b\.?)"
)
#: An editor or page note of a chapter left in the title ("(J. T. Cacioppo & G. G. Berntson,
#: eds.; pp. 200–223)", "(A. D. Hornkohl & G. Khan, Eds.)"): the title was read past its end.
_EDITOR_NOTE_RE: Final = re.compile(r"\([^()]*(?:\b[Ee]ds?\.|;\s*pp?\.\s*[0-9IVXivx])[^()]*\)?")
#: A thesis designator printed after the title ("[PhD thesis]", "[Doctoral dissertation]").
_THESIS_NOTE_RE: Final = re.compile(
    r"\[\s*(?:[\w.'’]+\s+){0,2}(?:thesis|dissertation|Dissertation|Thesis)\s*\]\s*\.?$"
)
#: A journal or proceedings name after a comma at the end of the title ("..., Journal of
#: Toxicology and Environmental Health, Part A."): the title ran on into the venue.
_VENUE_TAIL_RE: Final = re.compile(
    r",\s+(?:The\s+)?(?:Journal|Proceedings|Transactions|Annals|Bulletin|Archives)\s+of\s+[A-Z]"
)
_PAREN_YEAR_RE: Final = re.compile(r"\(\s*(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\s*\)")
#: A sentence break: a word of two or more letters ending in a lower-case letter or a digit,
#: a full stop, then a capital or a digit (``analysis. arXiv`` counts: ``a``-``z`` after).
_SENTENCE_RE: Final = re.compile(r"(?<![\w.])([^\W_]*[a-z0-9])\.\s+(?=[A-Z0-9\"“‘(\[]|[a-z]+[A-Z])")
#: Words that end with a full stop inside titles and venues without ending a sentence.
_ABBREVIATIONS: Final = frozenset(
    {
        "al",
        "approx",
        "ca",
        "cf",
        "chap",
        "co",
        "corp",
        "dept",
        "dr",
        "ed",
        "eds",
        "edn",
        "eg",
        "eq",
        "et",
        "etc",
        "fig",
        "ft",
        "ie",
        "inc",
        "jr",
        "messrs",
        "ltd",
        "mr",
        "mrs",
        "ms",
        "mt",
        "no",
        "nos",
        "pp",
        "prof",
        "pt",
        "rev",
        "sr",
        "st",
        "suppl",
        "vol",
        "vols",
        "vs",
    }
)
#: Abbreviations that may end or extend a title wrongly (``2nd Ed. Addison-Wesley``).
_TITLE_ABBREVIATION_RE: Final = re.compile(
    r"(?:\b(?:Ed|Eds|Edn|ed|eds|edn|Co|Corp|Inc|Ltd|Vol|Vols|No|Nos|Pt|Suppl|Aufl|Bd|Hrsg)\.(?=\s|$)"
    r"|\bAuflage\b|\b[0-9]+(?:st|nd|rd|th)\s+(?:[Ee]d|[Ee]dn|[Ee]dition)\b)"
)
#: A volume/issue/pages group or a parenthesized year with pages, as printed after a title.
_VENUE_NUMBERS_RE: Final = re.compile(
    r"\b[0-9]{1,5}\s*,\s*[0-9]{1,4}\s*\((?:1[5-9]|20)[0-9]{2}\)"  # 22, 3 (2004)
    r"|\b[0-9]{1,5}\s*\([0-9A-Za-z\-–]{1,9}\)\s*[,:]\s*[A-Za-z]{0,6}[0-9]+"  # 2018(8), 160 / 22(4), bbaa290
    r"|\b[0-9]{1,5}\s*:\s*[A-Za-z]{0,6}[0-9]{1,7}\b"  # 22:72 / 22:bbaa290
    r"|\b[0-9]{1,5}\s*,\s*[a-z]{1,6}[0-9]{2,}\b"  # 22, bbaa290
    r"|\b[0-9]{1,5}\s*,\s*(?:pp?\.\s*)?[0-9]{1,6}\s*[-–—]\s*[0-9]{1,6}\b"  # 22, 72–94
    r"|\((?:1[5-9]|20)[0-9]{2}\)\s*,?\s*[0-9]{1,6}\s*[-–—]\s*[0-9]{1,6}"  # (2015), 377–379
)
#: A supplement, an S-issue or quoted digits inside the title.
_TITLE_NUMBERS_RE: Final = re.compile(
    r"\bSuppl\b|\bSupplement\b|\bS[0-9]{1,3}\b|[\"“‘][^\"”’]*[0-9]{2,}[^\"”’]*[\"”’]",
)
#: A citation in brackets (``[NeuroImage 38 (2007) 43–56]``) or a supplement anywhere.
#: A bracketed citation holding a number (``[NeuroImage 38 (2007) 43–56]``) or a supplement.
#: The bracket content is bounded and holds no other bracket, so a long run of ``[`` is scanned
#: in linear time.
_CITATION_RE: Final = re.compile(r"\[[^\[\]]{0,400}?[0-9][^\[\]]{0,400}\]|\bSuppl\.?\s")
#: The opening of a title that is really the rest of an author list.
_NAME_PARTICLES: Final = "van|von|de|da|das|del|della|der|den|des|di|do|dos|du|la|le|ten|ter|zu"
_PARTICLES: Final = frozenset(_NAME_PARTICLES.split("|"))
_NAME_START_RE: Final = re.compile(
    r"^(?:[(\[&,;]"  # a stray bracket or separator
    r"|and\s|&"
    r"|(?:" + _NAME_PARTICLES + r")\s+[A-Z]"  # de Alecrim
    r"|[A-Z][\w'’‐-]+\s+[A-Z]{1,3}(?:-[A-Za-z]{1,4})?\s*(?:,|\(|\bet al\b)"  # Bashir I-ul, / Shen XS (
    r"|[A-Z][\w'’‐-]+\s+[A-Z]{1,3}\.\s+[A-Z]"  # Della‐Fera MA. Effect
    r"|[A-Z][\w'’‐-]+\s+[A-Z][\w'’‐-]+\s+(?:and|&)\s+[A-Z][\w'’‐-]+\.?$"  # Pin-Han Ho and Shen
    r"|[A-Z][\w'’‐-]+,\s+[A-Z]\."  # Croft, J. / Chen, Y.-
    r"|[A-Z][a-z'’‐-]+\s+[A-Z]\.[A-Z][a-z]"  # Sarah E.Atle Grønn (an initial glued to a name)
    r"|[^.:]{0,60}?,\s[A-Z][\w'’‐-]+\s[A-Z]{1,3}\.\s"  # Pin-Han Ho, Shen XS. Title
    r")"
)
_ET_AL_RE: Final = re.compile(r"\bet\s+al\b", re.IGNORECASE)
#: Initials that the name grammar may cut short or misread.
_IRREGULAR_INITIALS_RE: Final = re.compile(
    r"\b[A-Z]{1,3}-[a-z]{1,6}\b"  # I-ul, C-jian
    r"|[A-Z]\.-\."  # Y.-.
    r"|\s\.\s|\s\.$|\(\s*\.|[()]"  # stray full stop or bracket
    r"|\b[A-Z]\.\s[A-Z](?=\s|,|$)"  # Shakouri G. H
)
_ORGANISATION_WORDS: Final = frozenset(
    {
        "academy",
        "administration",
        "agency",
        "alliance",
        "association",
        "authority",
        "board",
        "bureau",
        "center",
        "centre",
        "collaboration",
        "commission",
        "committee",
        "company",
        "consortium",
        "corporation",
        "council",
        "department",
        "foundation",
        "group",
        "inc",
        "institute",
        "institution",
        "laboratory",
        "league",
        "limited",
        "ltd",
        "ministry",
        "network",
        "office",
        "organisation",
        "organization",
        "panel",
        "programme",
        "project",
        "service",
        "services",
        "society",
        "team",
        "university",
        "working",
    }
)
_WORD_RE: Final = re.compile(r"[^\W\d_]+")
#: A printed reference number at the start of the text, and how the text after it opens when
#: the number is cleanly separable from it (a capital, a quote or bracket, a name particle).
_LABEL_RE: Final = re.compile(r"^\s*(?:\[[0-9]{1,4}\]|\([0-9]{1,4}\)|[0-9]{1,4}[.)])\s*")
_REFERENCE_OPENING_RE: Final = re.compile(r"[^\W\d_](?<=[^a-z])|[\"“‘'(\[]|(?:" + _NAME_PARTICLES + r")\s")
#: Words that may stand between two fields without being part of either.
_GAP_STOPWORDS: Final = frozenset(
    {
        "and",
        "available",
        "doi",
        "edn",
        "eds",
        "from",
        "http",
        "https",
        "org",
        "pages",
        "retrieved",
        "the",
        "vol",
    }
)
_GAP_WORDS: Final = 2
#: An edition number left at the end of a title (``Computersystemen, 2``).
_EDITION_TAIL_RE: Final = re.compile(r",\s*[0-9]{1,2}\.?$")
#: A capitalised word of at most this many letters before a full stop in a venue is taken
#: as an abbreviation (``Eur. Phys. J.``, ``Proc. Natl. Acad.``).
_VENUE_ABBREVIATION_MAX: Final = 6
#: The next part of a title after a full stop, with its own subtitle (``Part I: Discrete time
#: analysis``); not ``Part II, Lecture Notes ...`` or ``Part 2 of Collected Works``.
_PART_RE: Final = re.compile(r"Part\s+(?:[IVXLC]{1,6}|[0-9]{1,3})\s*:\s")
#: A longer capitalised word before a full stop in a venue is an abbreviation too when an
#: abbreviated word stands right before it (``Inf. Process.``).
_VENUE_ABBREVIATION_LONG: Final = 10
_ABBREVIATION_BEFORE_RE: Final = re.compile(r"(?<![\w.])[A-Z][a-z]{0,5}\.\s+$")


#: A nickname set in quotation marks inside an author list (``quoted_name_in_authors``): a name
#: word or an initial without a comma after it, the quoted name (one or two capitalised words, no
#: punctuation inside the marks), then a full stop, comma, semicolon or bracket, or a further name
#: that ends with one (``Talia “Danny” Oru.``). ``“Losers” and “Winners”: ...`` (a quoted word
#: that the title goes on after) does not match.
_NICKNAME_RE: Final = re.compile(
    r"(?<![\w])(?:[^\W\d_][^\W\d_'’\-]*\.?)\s*[“\"‘«]\s*"
    r"((?:[^\W\d_][\w'’\-]*)(?:\s+[^\W\d_][\w'’\-]*)?)"
    r"\s*[”\"’»]\s*(?=[.,;()]|[^\W\d_][\w'’\-]*\s*[.,])"
)


@dataclass(frozen=True, slots=True)
class Cap:
    """One cap: its reason code, the highest confidence each named field may keep, and the
    highest confidence of the entry (``None``: the entry follows its core fields only)."""

    reason: str
    fields: Mapping[str, Confidence]
    entry: Confidence | None = None


#: What is left of a name list at the start of a title (DIN 1505 and other lists that end the
#: names with a colon): ``u. a.:``, ``et al.:``, ``and others.``, a name in capitals and its
#: given name (``TEN BRINK, Ingrid:``), or names separated by `` ; `` before a colon.
_NAME_LIST_REST_RE: Final = re.compile(
    r"^(?:(?:u\.\s?a\.|et\s+al\.?|and\s+others|und\s+andere)\s*[:.]"
    r"|(?:[A-Z\u00c0-\u00de][A-Z\u00c0-\u00de'\u2019\-]+\s){0,2}[A-Z\u00c0-\u00de][A-Z\u00c0-\u00de'\u2019\-]+,\s+"
    r"[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]+(?:\s[A-Z][a-z\u00df-\u024f'\u2019\-.]*)*\s*[:;])"
)
_SEMICOLON_NAMES_RE: Final = re.compile(r"^[^:]{0,120}\s;\s[^:]{0,120}:")


def _names_left_in_title(title: str) -> bool:
    """``caps.name_list_rest@1``: the title opens with the rest of a name list (DIN 1505 ``u.
    a.:``, a name in capitals with its given name and a colon, names separated by ``;``)."""
    return _NAME_LIST_REST_RE.match(title) is not None or _SEMICOLON_NAMES_RE.match(title) is not None


#: Name particles printed with a full stop (``St. John``, ``Ste. Marie``).
_DOTTED_PARTICLES: Final = frozenset({"st", "ste", "sto", "sta"})


def _cut_particle_name(p: ParsedReference) -> bool:
    """``caps.dotted_particle@1``: a person read with the family name ``St``, ``Ste`` or
    ``Sto``: the name ``St. John`` was cut at its full stop, and the rest of it may be in the
    title or in the next name."""
    authors = p.authors
    if authors is None:
        return False
    return any(
        (ap.person.family or "").strip(". ").casefold() in _DOTTED_PARTICLES
        or (ap.person.given or "").strip(". ").casefold() in _DOTTED_PARTICLES
        for ap in authors.persons
    )


#: Capitalised particles that open a compound family name (``Els Van Damme``, ``Séamus Ó
#: Briain``, ``S. Abu Bakar``, ``Ana Da Silva``): a name printed given name first whose given
#: part ends with one of them was split at its last word (``Damme, Els Van``).
_FAMILY_PARTICLES: Final = frozenset(
    {
        "abu", "al", "bin", "da", "das", "de", "del", "della", "der", "di", "do", "dos", "du", "el",
        "ibn", "la", "le", "o", "ó", "ten", "ter", "van", "von", "zu",
    }
)  # fmt: skip


def _particle_left_in_given(p: ParsedReference) -> bool:
    """``caps.given_particle@1``: a person whose given name, as read, ends with a capitalised
    particle of :data:`_FAMILY_PARTICLES` (``Damme, Els Van`` read from ``Els Van Damme``): the
    particle belongs to the family name."""
    authors = p.authors
    if authors is None:
        return False
    for ap in authors.persons:
        words = (ap.person.given or "").split()
        if (
            len(words) >= 2
            and words[-1][:1].isupper()
            # an initial (``Y. O.``) is no particle: only a word printed without a full stop
            and words[-1].casefold() in _FAMILY_PARTICLES
        ):
            return True
    return False


def _fold_space(text: str) -> str:
    return " ".join(text.split()).casefold()


def _part_label_outside_title(text: str, title: str | None) -> bool:
    """``caps.title_part_label@2``: a numbered-part label (``No. 2: field data``, ``Part I:
    Methods``) printed in the reference but not inside the title as read. A label inside the
    title read (``... Part I: Discrete time analysis``) is where it belongs."""
    inside = _fold_space(title or "")
    return any(_fold_space(m.group(0)) not in inside for m in _TITLE_PART_LABEL_RE.finditer(text))


def _given_first_compound(p: ParsedReference) -> bool:
    """``caps.given_first_compound@1``: a name printed given name first (no comma in it) whose
    given part, as read, ends with a written-out capitalised word after another word (``Helen
    Bonham Carter``, ``H. Bonham Carter``, ``Inés Rodríguez de la Fuente``, ``Áine Nic
    Giolla``): whether that word is a middle name or the first part of a compound family name
    cannot be told from the text, so the family name is not certain."""
    authors = p.authors
    if authors is None:
        return False
    for ap in authors.persons:
        person = ap.person
        if person.literal or person.is_others or "," in (person.raw or ""):
            continue
        words = (person.given or "").split()
        if len(words) < 2:
            continue
        last = words[-1]
        if len(last) >= 2 and last[0].isupper() and last.isalpha() and not last.isupper():
            return True
    return False


#: An editor or edition clause inside a container name (``The economics of urban transport,
#: edited by Greta Bergström``, ``..., 2nd ed., edited by``, ``..., eds.``):
#: ``caps.container_editor_clause@1``.
_CONTAINER_EDITOR_RE: Final = re.compile(
    r",\s*(?:edited|ed\.|eds\.|hrsg\.|herausgegeben)(?:\s+by)?\b|\b[0-9]{1,2}(?:st|nd|rd|th)\s+ed(?:ition|n)?\b",
    re.IGNORECASE,
)
#: A patent number with grouped thousands (``U.S. Patent No. 8,236,310``, ``US Patent 7,412,881``):
#: ``caps.patent_number@1``.
_PATENT_RE: Final = re.compile(
    r"\bPat(?:ent|\.)\s*(?:No\.?|Number|Nr\.?)?\s*[0-9]{1,3}(?:[,.\u2009 ][0-9]{3})+\b", re.IGNORECASE
)

#: A numbered-part label inside a title (``Sediment transport. No. 2: field data``,
#: ``Vol. 3: Methods``): the label is followed by a colon and words, which a locator never is
#: (``caps.title_part_label@2``).
_TITLE_PART_LABEL_RE: Final = re.compile(
    r"\b(?:No|Nr|Vol|Part|Pt|Bd|Heft)\.?\s*[0-9IVX]{1,4}\s*:\s*[A-Za-z\u00c0-\u024f]"
)


#: A GB/T 7714 document-type marker at the end of a title (``Title[J]``, ``Title[M]``,
#: ``Title[EB/OL]``): the list prints names family name first without a comma (``Zhang Wei``),
#: which the name grammar may read the other way round.
_DOCUMENT_TYPE_MARK_RE: Final = re.compile(
    r"\[(?:[JMCDRNPSZAG]|EB/OL|[JMC]/OL|DB(?:/OL)?|CP/OL)\]\s*[.,]?\s*$"
)


#: An inverted first name whose family and given parts are each two written-out capitalised
#: words (or a particle and a word), followed by more names: ``Le Roux, Jose Luis, ...``,
#: ``Da Silva, Ana Maria, and ...``.
_TWO_WORD_INVERTED_RE: Final = re.compile(
    r"^[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019]+\s[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]+,\s"
    r"[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]+\s[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]+,\s"
)


def _two_word_inverted_pair(p: ParsedReference, text: str) -> bool:
    """``caps.two_word_inverted@1``: the name list opens with ``Family Family, Given Given,``
    (:data:`_TWO_WORD_INVERTED_RE`): one person with a two-word family and a two-word given name,
    or two persons; the grammar cannot tell."""
    authors = p.authors
    if authors is None or not authors.persons:
        return False
    return _TWO_WORD_INVERTED_RE.match(text, authors.span[0]) is not None


#: Lower-case words a place name may hold (``Newcastle upon Tyne``, ``Frankfurt am Main``).
_PLACE_PARTICLES: Final = frozenset(
    {
        "upon",
        "on",
        "am",
        "an",
        "im",
        "de",
        "del",
        "di",
        "da",
        "la",
        "le",
        "sur",
        "en",
        "der",
        "the",
        "of",
        "and",
    }
)
_PLACE_WORD_RE: Final = re.compile(r"[^\s,;:/]+")


def _address_not_a_place(p: ParsedReference) -> bool:
    """``caps.address_shape@1``: the field read as the place of publication holds a digit or a
    lower-case word that is not a place particle (``Le temps de Mai 68``, ``Pour une lecture
    lente``): it is the rest of the title (a subtitle) and the title read before it is cut."""
    f = p.field("address")
    if f is None or not (f.value or "").strip():
        return False
    for word in _PLACE_WORD_RE.findall(f.value or ""):
        w = word.strip(".()[]'\u2019")
        if not w:
            continue
        if any(ch.isdigit() for ch in w):
            return True
        if w[0].islower() and w.casefold() not in _PLACE_PARTICLES:
            return True
    return False


#: A year printed inside a venue value: ``..., 2021, 560 p. Journal``.
_YEAR_IN_VENUE_RE: Final = re.compile(r"(?<![\d./-])(?:1[5-9]|20)\d\d(?![\d./-])")
#: A sentence end followed by a capitalised word.
_SENTENCE_AFTER_RE: Final = re.compile(r"[a-z\d)]\.\s+[A-Z\u00c0-\u00de]")
#: A journal name that opens with the indefinite article: the subtitle of a book title.
_ARTICLE_VENUE_RE: Final = re.compile(r"^(?:A|An)\s+[A-Za-z\u00c0-\u024f]")


def _venue_is_subtitle(p: ParsedReference, text: str) -> bool:
    """``caps.article_venue@2``: a journal read after the title in a reference with no volume,
    issue or pages. When the journal opens with ``A``/``An`` (``Morphophonological
    Investigations. A Theory of PF. 2019.``), or the title is not printed in quotation marks,
    no DOI is printed and the year follows the "journal" (``Title of a Report. Qorvan Working
    Group. 2014.``), the "journal" may be the subtitle of a book or the body that issued a
    report, and where the title ends is a guess."""
    f = p.field("journal")
    if f is None or _has_numbers(p):
        return False
    if _ARTICLE_VENUE_RE.match((f.value or "").strip()) is not None:
        return True
    inner = _YEAR_IN_VENUE_RE.search(f.value or "")
    if inner is not None and _SENTENCE_AFTER_RE.search(f.value or "", inner.end()) is not None:
        # ``Title, Part One. Second sentence: City, Press, 2021, 560 p. Journal (2021)``: a year
        # and then a sentence end inside a "journal" with no locator is title or imprint text that
        # ran into the venue (a meeting name with its year, ``ICLR 2022, Virtual Event``, has no
        # sentence end after the year)
        return True
    # the year printed after the "journal" (``Title. Qorvan Working Group. 2014.``), as a book or
    # report list prints it after its publisher; an article list dates it before (ACM ``2014.
    # Title. Journal (2014).``) or prints a locator
    year = p.field("year")
    return (
        not _quoted_title(p, text)
        and p.field("doi") is None
        and year is not None
        and year.span is not None
        and f.span is not None
        and year.span[0] >= f.span[1]
    )


#: ``Family, Family (2012)`` / ``Family, Family, 2012.``: two written-out words separated by a
#: comma and followed at once by the year group of an author-date style.
_TWO_FAMILIES_YEAR_RE: Final = re.compile(
    r"([A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]+),\s([A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]+)"
    r"(?:\s\(|,\s)(?:1[5-9][0-9]{2}|20[0-9]{2})[a-z]?\b"
)


def _two_families_before_year(p: ParsedReference, text: str) -> bool:
    """``caps.two_families@1``: the whole name list is ``Word, Word`` followed by the year group
    (``Brodka, Valsenko (2012)``): one person with a written-out given name, or two persons
    printed with family names only. Author-date styles print given names as initials, so the
    second reading is as likely as the first; the grammar cannot tell."""
    authors = p.authors
    if authors is None or len(authors.persons) != 1:
        return False
    start = authors.span[0]
    m = _TWO_FAMILIES_YEAR_RE.match(text, start)
    return m is not None and m.start(2) < authors.span[1] + 1


#: A venue introduced inside the title after a full stop: ``. In Journal``, ``. Journal of``.
_VENUE_INSIDE_TITLE_RE: Final = re.compile(
    r"\.\s+(?:In:?\s+[A-Z]|(?:Journal|Proceedings|Transactions|Annals|Bulletin)\s+of\s)"
)


#: A comma list of short items ending in ``, and Word Word``: names, not a title.
_NAME_LIST_TITLE_RE: Final = re.compile(
    r"^(?:[^,]{1,30},\s){3,}and\s[A-Z\u00c0-\u00de][\w'\u2019\-]*(?:\s[A-Z\u00c0-\u00de][\w'\u2019\-]*)?$"
)


#: A family name in capitals and a comma right before the title (DIN 1505 ``VELMONT, Arek:``).
_CAPS_FAMILY_BEFORE_RE: Final = re.compile(r"(?<![\w])[A-Z\u00c0-\u00de][A-Z\u00c0-\u00de'\u2019\-]+,\s*$")


def _given_name_in_title(p: ParsedReference, text: str) -> bool:
    """``caps.caps_family_given@1``: the title starts right after ``FAMILY,`` (a family name in
    capitals and a comma): in a DIN 1505 name list the given name follows that comma, so the
    title opens with the given name."""
    f = p.field("title")
    if f is None or f.span is None:
        return False
    return _CAPS_FAMILY_BEFORE_RE.search(text, max(0, f.span[0] - 40), f.span[0]) is not None


def _title_is_name_list(title: str) -> bool:
    """``caps.name_list_title@1``: the title is a list of four or more short comma-separated
    items ending in ``and Word Word`` (``Snyk bot, eQ, Yiyuan Zhong, ..., and Stickler Bot``):
    the rest of a long name list read as the title."""
    return _NAME_LIST_TITLE_RE.match(title.strip().rstrip(".")) is not None


_INITIAL_RE: Final = re.compile(r"(?<![^\W\d_])[A-Z](?![^\W\d_])")
#: A title that opens with a capitalised word and then a lower-case word (``Mill on ...``).
_CAPITAL_THEN_LOWER_RE: Final = re.compile(r"^[A-Z][\w'\u2019\-]*\s+[a-z]")


def _initials_run_long(p: ParsedReference, title: str) -> bool:
    """``caps.long_initials@1``: the last person has three or more initials while every other
    person has at most two (or is alone), and the title opens with a capitalised word and a
    lower-case word: the title may open with initials of a name (``J. S. Mill on ...``) that
    were read into the author list."""
    authors = p.authors
    if authors is None or not authors.persons or _CAPITAL_THEN_LOWER_RE.match(title) is None:
        return False
    counts = [len(_INITIAL_RE.findall(ap.person.given or "")) for ap in authors.persons]
    return counts[-1] >= 3 and all(c <= 2 for c in counts[:-1])


def _value(p: ParsedReference, name: str) -> str:
    f = p.field(name)
    return (f.value or "").strip() if f is not None else ""


def _quoted_title(p: ParsedReference, text: str) -> bool:
    """The title is printed between quotation marks."""
    f = p.field("title")
    if f is None or f.span is None:
        return False
    start, end = f.span
    before = text[max(0, start - 2) : start + 1]
    after = text[max(0, end - 1) : end + 2]
    return any(q in before for q in _OPEN_QUOTES) and any(q in after for q in _QUOTES)


def _after_title(p: ParsedReference) -> ParsedField | None:
    """The first venue-like field after the title."""
    title = p.field("title")
    if title is None or title.span is None:
        return None
    for f in p.fields:
        if f.name in _VENUE_FIELDS and f.span is not None and f.span[0] >= title.span[1]:
            return f
    return None


#: A unit symbol after a number, then a full stop and a capitalised word (``at 45 °C. Review``,
#: ``300 K. Journal``): the end of a sentence, not an initial (``fields.unit_stop@1``).
_UNIT_STOP_RE: Final = re.compile(r"(?:[0-9]\s?|°\s?)([A-Z])\.\s+(?=[A-Z])")
#: A part numeral after a comma, then a full stop and a capitalised word (``Old Norse, I.
#: Population ...``): the title ends at the numeral (``fields.unit_stop@1``).
_COMMA_NUMERAL_STOP_RE: Final = re.compile(r",\s+((?:X{0,3}(?:IX|IV|V?I{1,3}|V)))\.\s+(?=[A-Z][a-z])")


def _sentence_breaks(text: str, *, venue: bool = False) -> list[int]:
    """Offsets of the full stops in ``text`` that end a sentence: not after an initial, a
    one-letter word or a common abbreviation, and in a venue (``venue``) not after a short
    capitalised word either (``Eur. Phys. J.``). A unit symbol after a number (``45 °C.``) and,
    in a title, a part numeral after a comma (``Norse, I.``) do end a sentence when a
    capitalised word follows."""
    out: list[int] = []
    for m in _SENTENCE_RE.finditer(text):
        word = m.group(1)
        if len(word) <= 1 or word.casefold() in _ABBREVIATIONS:
            continue
        if not venue and _PART_RE.match(text, m.end()) is not None:
            continue  # "... type. Part I: Discrete time analysis": one title in parts
        if venue and word[0].isupper() and len(word) <= _VENUE_ABBREVIATION_MAX:
            continue
        if (
            venue
            and word[0].isupper()
            and len(word) <= _VENUE_ABBREVIATION_LONG
            and _ABBREVIATION_BEFORE_RE.search(text, 0, m.start(1)) is not None
        ):
            continue  # "J. Inf. Process. Cybern": one abbreviated name, longer words in it
        out.append(m.end(1))
    for m in _UNIT_STOP_RE.finditer(text):
        out.append(m.end(1))
    if not venue:
        out.extend(m.end(1) for m in _COMMA_NUMERAL_STOP_RE.finditer(text))
    return sorted(set(out))


def _has_numbers(p: ParsedReference) -> bool:
    return any(p.field(name) is not None for name in _NUMBER_FIELDS)


def _title_tail(p: ParsedReference, text: str, title: str) -> bool:
    """``title_tail_ambiguous`` (module docstring); only for a title not printed in quotes."""
    if _quoted_title(p, text):
        return False
    if _REPOSITORY_TAIL_RE.search(title) or _PAGE_NOTE_RE.search(title):
        return True
    if _EDITION_TAIL_RE.search(title) or _BRACKET_NOTE_RE.search(title):
        return True
    if _EDITOR_NOTE_RE.search(title) or _THESIS_NOTE_RE.search(title) or _VENUE_TAIL_RE.search(title):
        return True  # "(..., eds.; pp. 200–223)", "[PhD thesis]", ", Journal of ..."
    nxt = _after_title(p)
    if title.endswith(("?", "!")) and nxt is not None and not _has_numbers(p):
        return True  # "Who Holds the Lamp? Quiet Disclosure ...", a thesis or book
    if nxt is None or not nxt.value:
        return False
    venue = nxt.value.strip()
    if venue.startswith(("(", "[")) or _REPOSITORY_TAIL_RE.search(venue):
        return True  # a translated title; "Part I. arXiv"
    if _PAGE_NOTE_RE.search(venue) and not _introduced(text, nxt):
        return True  # "Auflage (pp" read as the container
    if _PAREN_YEAR_RE.search(venue) and len(_PAREN_YEAR_RE.findall(text)) >= 2:
        return True  # "A response to Fisher (2017)" after "Klein, A. (2017)."
    if not _introduced(text, nxt) and _gap_words(p, text, nxt) >= _GAP_WORDS:
        return True  # words left unread between the container and the next field
    return bool(_sentence_breaks(venue, venue=True))


def _introduced(text: str, f: ParsedField) -> bool:
    """The field is introduced by ``In`` (``In Lecture Notes ... (pp. 1–20)``)."""
    if f.span is None:
        return False
    return re.search(r"\b[Ii]n:?\s*$", text[max(0, f.span[0] - 4) : f.span[0]]) is not None


def _gap_words(p: ParsedReference, text: str, f: ParsedField) -> int:
    """Words of text that no field covers between ``f`` and the next field."""
    if f.span is None:
        return 0
    later = [g.span[0] for g in p.fields if g.span is not None and g.span[0] >= f.span[1]]
    if not later:
        return 0
    gap = text[f.span[1] : min(later)]
    return sum(1 for w in _WORD_RE.findall(gap) if len(w) >= 3 and w.casefold() not in _GAP_STOPWORDS)


#: A part number that ends a title after a full stop (``Flows. Part I``, ``Part 2``): read by a
#: numbered grammar as part of the title (``numeric.plain_letter_stop@1``).
_PART_TAIL_RE: Final = re.compile(r"\.\s+Part\s+(?:[IVXLC]{1,6}|[0-9]{1,3}|[A-Z])$")
_COMMA_CAPITAL_RE: Final = re.compile(r",\s+[A-Z]")
#: A part number that ends a title in any grammar (``Models. I``, ``Lattices. Part II``): the
#: reader keeps it in the title (``title.part_numeral@1``); the sentence before it is the title's.
_ANY_PART_TAIL_RE: Final = re.compile(
    r"\.\s+(?:(?:Part|Pt\.)\s+(?:[IVXL]{1,6}|[0-9]{1,3})|(?P<num>X{0,3}(?:IX|IV|V?I{0,3})))$"
)


def _title_contains_venue(p: ParsedReference, text: str, title: str) -> bool:
    if _VENUE_NUMBERS_RE.search(title):
        return True
    body = title.rstrip(".")
    if p.family == "numeric" and (m := _PART_TAIL_RE.search(body)) is not None:
        body = body[: m.start()]
    elif (
        (m := _ANY_PART_TAIL_RE.search(body)) is not None
        and (m.group("num") is None or m.group("num"))
        and not any(_COMMA_CAPITAL_RE.search(_value(p, n)) for n in ("journal", "booktitle"))
    ):
        # a container with a comma and a capital inside ("Regionalisation and Disaggregation,
        # J. Hydrol") may hold the subtitle that follows the part number
        body = body[: m.start()]
    return not _quoted_title(p, text) and bool(_sentence_breaks(body))


def _title_abbreviation(p: ParsedReference, text: str, title: str) -> bool:
    """An abbreviation inside an unquoted title, or at its end when a container follows
    (``Concrete Mathematics, 2nd Ed.`` then ``Addison-Wesley``)."""
    if _quoted_title(p, text):
        return False
    for m in _TITLE_ABBREVIATION_RE.finditer(title):
        if title[m.end() :].strip(" .") or _after_title(p) is not None:
            return True
    return False


def _title_starts_with_name(title: str, p: ParsedReference) -> bool:
    if _NAME_START_RE.match(title) or _ET_AL_RE.search(title):
        return True
    year = _value(p, "year")[:4]
    head = title[:80]
    return bool(year) and any(m.group(0).strip("() ")[:4] == year for m in _PAREN_YEAR_RE.finditer(head))


def _numbers_inside_title(text: str, title: str) -> bool:
    """A citation in brackets anywhere after the label (``[NeuroImage 38 (2007) 43–56]``), a
    supplement, or numbers inside the title that a grammar may take for the volume or pages."""
    body = _LABEL_RE.sub("", text, count=1)
    return _CITATION_RE.search(body) is not None or _TITLE_NUMBERS_RE.search(title) is not None


def _author_text(p: ParsedReference, text: str) -> str:
    f = next((p.field(n) for n in _NAME_FIELDS if p.field(n) is not None), None)
    if f is None or f.span is None:
        return ""
    return text[f.span[0] : f.span[1]]


def _authors_irregular(p: ParsedReference, text: str) -> bool:
    printed = _author_text(p, text)
    if not printed:
        return False
    if "‐" in printed or _IRREGULAR_INITIALS_RE.search(printed):
        return True
    if p.authors is None:
        return False
    for pp in p.authors.persons:
        person = pp.person
        given = person.given or ""
        family = person.family or ""
        if re.search(r"\b(?:and|&)\b", family) or re.search(r"\b(?:and|&)\b", given):
            return True
        words = [w.strip(".,;") for w in given.split()]
        if any(w.isalpha() and w.islower() and w not in _PARTICLES for w in words):
            return True  # "Chen, Y.-. bei"
    return False


#: A name printed as two capitalised words, neither an initial (``Zhang Wei``, ``Dimitriou Brigitta``).
_TWO_WORD_NAME_RE: Final = re.compile(
    r"[^\W\d_](?:['’]?[^\W\d_])+(?:-[^\W\d_]+)?\s[^\W\d_](?:['’]?[^\W\d_])+(?:-[^\W\d_]+)?"
)


def _name_order_unknown(p: ParsedReference, text: str, *, style_contested: bool) -> bool:
    """Every name is printed as two whole words with no comma inside it and no initial, and
    names are joined by commas only (no ``and``), as East Asian lists print family names
    first (``Zhang Wei, Li Na``): the order of family and given name is not shown by the
    text. Styles that print given names first join the last two names with ``and``; a single
    such name is in doubt only when the list's style was not detected with certainty."""
    if p.authors is None or not p.authors.rule_id.endswith("direct@1"):
        return False
    printed = _author_text(p, text).strip().rstrip(".")
    if not printed or re.search(r"\b(?:and|und|et|y)\b|&", printed):
        return False
    names = [n.strip() for n in printed.split(",")]
    if not all(_TWO_WORD_NAME_RE.fullmatch(n) is not None and n[:1].isupper() for n in names):
        return False
    return len(names) >= 2 or style_contested


def _corporate(p: ParsedReference) -> bool:
    if p.authors is None:
        return False
    for pp in p.authors.persons:
        person = pp.person
        parts = " ".join(x for x in (person.given, person.von, person.family, person.literal) if x)
        if any(w.casefold() in _ORGANISATION_WORDS for w in _WORD_RE.findall(parts)):
            return True
    return False


def _quoted_name_in_authors(p: ParsedReference, text: str) -> bool:
    """A nickname in quotation marks among the author names, at or before the title (module
    docstring, ``quoted_name_in_authors``)."""
    title = p.field("title")
    title_start = title.span[0] if title is not None and title.span is not None else None
    for m in _NICKNAME_RE.finditer(text):
        words = m.group(1).split()
        if not all(w[:1].isupper() for w in words):
            continue
        if title_start is None or title_start <= m.end(1):
            return True
    return False


def _read_from_quotes(p: ParsedReference, text: str) -> bool:
    """The title was read from between quotation marks, double or single."""
    f = p.field("title")
    return _quoted_title(p, text) or (f is not None and f.rule_id.endswith("title_quoted@1"))


def _nested_quotes(title: str) -> bool:
    """An unbalanced double quotation mark inside the title: an inner quotation whose end
    was taken for the end of the title, or the reverse. (A title read from between quotation
    marks that still opens with one, ``'Reading Proust: 'Swann' and ...``, kept the outer mark
    of a title whose inner quotation uses the same marks: ``caps.quote_left@1`` in
    :func:`find_caps`.)"""
    return sum(title.count(q) for q in _QUOTES) % 2 == 1


#: Quotation marks a title value read from between quotation marks should not start with.
_LEADING_QUOTES: Final = frozenset("'\"‘’“”«»„‚")


_M = Confidence.MEDIUM
_L = Confidence.LOW


def find_caps(
    parsed: ParsedReference,
    text: str,
    *,
    split_reasons: Iterable[str] = (),
    style_weak: bool = False,
    style_contested: bool = False,
) -> tuple[Cap, ...]:
    """The caps that apply to ``parsed``, read from ``text`` (module docstring)."""
    caps: list[Cap] = []
    title = _value(parsed, "title")
    names = {n: _M for n in _NAME_FIELDS}
    if title:
        if _title_starts_with_name(title, parsed):
            caps.append(Cap("title_starts_with_name", {"title": _L, **names}))
        if _title_contains_venue(parsed, text, title):
            caps.append(Cap("title_contains_venue", {"title": _L}))
        if _title_abbreviation(parsed, text, title):
            caps.append(Cap("title_internal_abbreviation", {"title": _M}))
        if _title_tail(parsed, text, title):
            caps.append(Cap("title_tail_ambiguous", {"title": _M}))
        if _nested_quotes(title) or (title[:1] in _LEADING_QUOTES and _read_from_quotes(parsed, text)):
            caps.append(Cap("nested_quotes", {"title": _M}))
    if _numbers_inside_title(text, title):
        caps.append(Cap("numbers_inside_title", dict.fromkeys(_NUMBER_FIELDS, _M)))
    if _quoted_name_in_authors(parsed, text):
        caps.append(Cap("quoted_name_in_authors", {"title": _L, **names}))
    if _authors_irregular(parsed, text):
        caps.append(Cap("author_list_shape_irregular", names))
    if title and _names_left_in_title(title):
        # ``caps.name_list_rest@1``: ``u. a.: Title``, ``TEN BRINK, Ingrid: Title``
        caps.append(Cap("title_starts_with_name", {"title": _L, **names}))
    if _cut_particle_name(parsed):
        # ``caps.dotted_particle@1``: ``B. St. John`` read as the name ``St, B.``
        caps.append(Cap("author_list_shape_irregular", {"title": _L, **names}))
    if _two_word_inverted_pair(parsed, text):
        # ``caps.two_word_inverted@1``: ``Le Roux, Jose Luis, ...``
        caps.append(Cap("author_grammar_ambiguous", {"title": _M, **names}))
    if title and _initials_run_long(parsed, title):
        # ``caps.long_initials@1``: ``Pritchard, K. J. S. Mill on ...``
        caps.append(Cap("title_boundary_guessed", {"title": _M}))
    if _address_not_a_place(parsed):
        # ``caps.address_shape@1``: ``Title. Second sentence: Paris, Perrin``
        caps.append(Cap("title_boundary_guessed", {"title": _M, "address": _M}))
    if _venue_is_subtitle(parsed, text):
        # ``caps.article_venue@2``: ``Title. A Theory of PF. 2019.``
        caps.append(Cap("title_tail_ambiguous", {"title": _M, "journal": _M}))
    if _two_families_before_year(parsed, text):
        # ``caps.two_families@1``: ``Brodka, Valsenko (2012)``
        caps.append(Cap("author_grammar_ambiguous", dict(names)))
    if title and _given_name_in_title(parsed, text):
        # ``caps.caps_family_given@1``: ``DA VELMONT, Arek Zal: Title``
        caps.append(Cap("title_starts_with_name", {"title": _L, **names}))
    if title and _VENUE_INSIDE_TITLE_RE.search(title) is not None:
        # ``caps.venue_inside_title@1``: ``... by LC/MS/MS. In Journal of ...``
        caps.append(Cap("title_contains_venue", {"title": _L}))
    if title and _title_is_name_list(title):
        # ``caps.name_list_title@1``: the end of a long name list read as the title
        caps.append(Cap("title_starts_with_name", {"title": _L, **names}))
    for vname in ("booktitle", "journal"):
        if _CONTAINER_EDITOR_RE.search(_value(parsed, vname)):
            # ``caps.container_editor_clause@1``: the editors or the edition ran into the container
            caps.append(Cap("container_role_uncertain", {vname: _M}))
    if _PATENT_RE.search(text):
        # ``caps.patent_number@1``: a patent number's digit groups are no volume, issue or pages,
        # and "Patent" is no journal
        caps.append(Cap("container_role_uncertain", {"journal": _L, "volume": _L, "number": _L, "pages": _L}))
    if _part_label_outside_title(text, title):
        # ``caps.title_part_label@2``: ``No. 2: field data`` is part of the title, not an issue;
        # the grammar cut the title before it and may read the number as the issue or volume
        caps.append(Cap("title_tail_ambiguous", {"title": _M, "number": _M, "volume": _M}))
    if _given_first_compound(parsed):
        # ``caps.given_first_compound@1``: ``Helen Bonham Carter`` read as ``Carter, Helen Bonham``
        caps.append(Cap("author_grammar_ambiguous", dict(names)))
    if _particle_left_in_given(parsed):
        # ``caps.given_particle@1``: ``Els Van Damme`` read as ``Damme, Els Van``
        caps.append(Cap("author_list_shape_irregular", dict(names)))
    if title and _DOCUMENT_TYPE_MARK_RE.search(title) is not None:
        # ``caps.document_type_mark@1``: ``Lin Hao, Oru Danny. Title[J]. Journal, 2020``
        caps.append(Cap("author_grammar_ambiguous", {"title": _M, **names}))
    if _name_order_unknown(parsed, text, style_contested=style_contested):
        # ``caps.name_order_unknown@1``: ``Zhang Wei, Li Na. 2019.``: family-first or
        # given-first cannot be told
        caps.append(Cap("author_grammar_ambiguous", dict(names)))
    if _corporate(parsed):
        caps.append(Cap("corporate_author_suspected", names))
    if style_weak:
        caps.append(Cap("style_detection_weak", {}, _M))
    if "running_header_suspected" in split_reasons:
        # page furniture inside the reference: its words may be read into any field, and a DOI
        # on it is the citing article's (:func:`.caps_author_year.page_furniture_line`)
        caps.append(Cap("running_header_suspected", {"title": _L, "doi": _L}))
    if "glued_label" in split_reasons and not _REFERENCE_OPENING_RE.match(_LABEL_RE.sub("", text, count=1)):
        caps.append(Cap("glued_label", {}, _M))
    seen = {c.reason for c in caps}
    # self-consistency checks of a reference read with a numbered grammar (:mod:`.numeric_caps`)
    # or with an author-year one (:mod:`.caps_author_year`); each returns nothing for the other
    # family. The author-list checks (:mod:`.caps_authors`) apply to every grammar. One cap
    # per reason code: a repeated reason joins the existing cap's fields, and a
    # field named by both keeps the lower of the two limits (a cap never raises a confidence).
    extra = [
        *numeric_caps(parsed, text),
        *author_year_checks(parsed, text, split_reasons),
        *author_list_checks(parsed, text),
        *field_boundary_checks(parsed, text),
    ]
    for reason, fields in extra:
        if reason in seen:
            caps = [
                replace(c, fields=_join_limits(c.fields, fields)) if c.reason == reason else c for c in caps
            ]
        else:
            caps.append(Cap(reason, fields))
            seen.add(reason)
    return tuple(caps)


def _join_limits(a: Mapping[str, Confidence], b: Mapping[str, Confidence]) -> dict[str, Confidence]:
    """The field limits of two caps with one reason code: the lower limit of each field."""
    out = dict(a)
    for name, conf in b.items():
        out[name] = _lower(conf, out.get(name))
    return out


def _lower(conf: Confidence, cap: Confidence | None) -> Confidence:
    if cap is None or conf.rank <= cap.rank:
        return conf
    return cap


def _capped(u: Uncertainty, mine: Sequence[Cap], name: str) -> Uncertainty:
    conf = u.confidence
    for c in mine:
        conf = _lower(conf, c.fields[name])
    return make_uncertainty(conf, sorted({*u.reasons, *(c.reason for c in mine)}), u.alternatives)


def apply_caps(parsed: ParsedReference, caps: Sequence[Cap]) -> ParsedReference:
    """``parsed`` with ``caps`` applied: each named field (and the parsed author list with its
    field) and the entry lowered to the cap's confidence, never raised, with the cap's reason
    added; values, spans and alternative readings unchanged. The entry is also lowered to the
    lowest capped title, author or year. A field named by a cap but absent is ignored."""
    if not caps:
        return parsed
    fields: list[ParsedField] = []
    entry = parsed.uncertainty.confidence
    has_author = parsed.field("author") is not None
    for f in parsed.fields:
        mine = [c for c in caps if f.name in c.fields]
        if not mine:
            fields.append(f)
            continue
        capped = replace(f, uncertainty=_capped(f.uncertainty, mine, f.name))
        fields.append(capped)
        core = f.name in ("title", "year", "author") or (f.name == "editor" and not has_author)
        if core and f.value is not None:
            entry = _lower(entry, capped.uncertainty.confidence)
    for c in caps:
        entry = _lower(entry, c.entry)
    authors = parsed.authors
    if authors is not None:
        mine = [c for c in caps if authors.role in c.fields]
        if mine:
            authors = replace(authors, uncertainty=_capped(authors.uncertainty, mine, authors.role))
    u = parsed.uncertainty
    reasons = sorted({*u.reasons, *(c.reason for c in caps)})
    return replace(
        parsed,
        fields=tuple(fields),
        authors=authors,
        uncertainty=make_uncertainty(entry, reasons, u.alternatives),
    )


def cap_reference(
    parsed: ParsedReference,
    text: str,
    *,
    split_reasons: Iterable[str] = (),
    style_weak: bool = False,
    style_contested: bool = False,
) -> tuple[ParsedReference, tuple[str, ...]]:
    """:func:`find_caps` then :func:`apply_caps`; also the reason codes of the caps applied."""
    caps = find_caps(
        parsed, text, split_reasons=split_reasons, style_weak=style_weak, style_contested=style_contested
    )
    return apply_caps(parsed, caps), tuple(sorted({c.reason for c in caps}))
