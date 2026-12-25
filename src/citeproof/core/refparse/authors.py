# Typographic quotes, dashes and the ellipsis are the subject matter of this module.
# ruff: noqa: RUF001
"""Finite-state author-list parser (docs/research/08 appendix B) and the result types shared by
every reference grammar.

Shared by extract.pdf (PDF references) and formats.bbl (hand-written thebibliography /
\\bibitem); input is text plus a span map, output is fields with spans, rule ids and
confidence.

**Result types.** A grammar returns a :class:`ParsedReference` made of :class:`ParsedField`
values. Every field carries the decoded ``value``, a ``span`` of code-point offsets
``[start, end)`` into the reference text (``raw_text``), the id of the grammar rule that
assigned it (``refparse.<module>.<rule>@<version>``) and an
:class:`~citeproof.model.fields.Uncertainty`. Competing readings are ``Alternative`` values
in grammar order, so a field that cannot be assigned uniquely is never silently guessed:
it is LOW with ``field_boundary_ambiguous`` (or another registered reason) and lists every
other reading. :meth:`ParsedReference.to_field_values` converts the result to the model's
:class:`~citeproof.model.fields.FieldValue` with ``text_span`` and ``Provenance.rule_ids``.

**Author grammars.** The text is tokenized once (initials, capitalised words, lowercase
particles, name suffixes, short capital blocks, punctuation), and four list grammars run
over the tokens:

* ``inverted``: ``Family, G. G., Family, G. & Family, G.`` (APA, Harvard, LNCS, natbib-like
  Elsevier Harvard) including ``Family, Jr., G.``, ``Family, G., Jr.`` and a trailing
  particle block written after the given names (``Fuente, María de la``);
* ``first_inverted``: the first name inverted, the others direct (Chicago, MLA, biblatex
  ``authoryear``): ``Family, Given, Given Family, and Given Family``;
* ``vancouver``: ``Family AB, Family C`` (NLM/Vancouver, Springer basic);
* ``direct``: ``Given Family, Given Family, and Given Family`` and ``A. B. Family``
  (IEEE, ACM, plain, Elsevier numbered).

Each grammar consumes as many names as it can; a parse counts only if it stops at a
delimiter that can end an author block (``(``, ``:``, ``.``, a quotation mark, a year,
the end of the text; or a comma, which is weaker). Among the valid parses the one that ends
at the stronger delimiter and covers more names wins; a tie between grammars that read
different family names is reported with ``author_grammar_ambiguous`` and the other reading
as an alternative. ``et al.``, ``and others`` and the APA ellipsis set ``truncated``
(reason ``author_list_truncated``). A leading dash (``—``, ``---``) means "same authors as
the previous entry" (``repeat_previous``); the list-level parser fills it in.

Family names keep their particles separately (``von``), as BibTeX does, and a family name
in a direct name is its last word (``Erik F. Tjong Kim Sang`` gives ``Sang``, the BibTeX
reading). Nothing here consults external data.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.refparse.reasons import checked_reasons
from citeproof.model.enums import Confidence, ProvenanceKind
from citeproof.model.fields import Alternative, FieldValue, Provenance, Uncertainty
from citeproof.model.person import Person

__all__ = [
    "AUTHOR_GRAMMARS",
    "PARTICLES",
    "AuthorGrammar",
    "AuthorList",
    "ParsedField",
    "ParsedPerson",
    "ParsedReference",
    "bibtex_name",
    "bibtex_name_list",
    "make_uncertainty",
    "parse_authors",
    "repeat_marker",
]

AuthorGrammar = Literal["inverted", "first_inverted", "vancouver", "direct"]

#: The author grammars in their default tie-break order.
AUTHOR_GRAMMARS: Final[tuple[AuthorGrammar, ...]] = ("inverted", "first_inverted", "vancouver", "direct")

#: Lowercase name particles (BibTeX "von" parts) recognised between given and family names.
PARTICLES: Final[frozenset[str]] = frozenset(
    {
        "af",
        "al",
        "av",
        "bin",
        "da",
        "das",
        "de",
        "degli",
        "dei",
        "del",
        "della",
        "den",
        "der",
        "des",
        "di",
        "do",
        "dos",
        "du",
        "el",
        "ibn",
        "la",
        "le",
        "lo",
        "ten",
        "ter",
        "te",
        "het",
        "van",
        "vande",
        "vander",
        "von",
        "vom",
        "y",
        "zu",
        "zum",
        "zur",
    }
)

_SUFFIXES: Final[frozenset[str]] = frozenset({"jr", "sr", "ii", "iii", "iv", "jnr", "snr"})

#: Rule ids of this module.
RULE_INVERTED: Final = "refparse.authors.inverted@1"
RULE_FIRST_INVERTED: Final = "refparse.authors.first_inverted@1"
RULE_VANCOUVER: Final = "refparse.authors.vancouver@1"
RULE_DIRECT: Final = "refparse.authors.direct@1"
RULE_REPEAT: Final = "refparse.authors.repeat_dash@1"

_RULES: Final[dict[str, str]] = {
    "inverted": RULE_INVERTED,
    "first_inverted": RULE_FIRST_INVERTED,
    "vancouver": RULE_VANCOUVER,
    "direct": RULE_DIRECT,
}

#: Longest stretch of text (code points) the author grammars look at.
MAX_AUTHOR_TEXT: Final = 4000


# -- result types --------------------------------------------------------------------------------


def make_uncertainty(
    confidence: Confidence,
    reasons: Iterable[str] = (),
    alternatives: Sequence[Alternative] = (),
) -> Uncertainty:
    """An :class:`Uncertainty` with registered, sorted reason codes."""
    return Uncertainty(
        confidence=confidence, reasons=checked_reasons(reasons), alternatives=tuple(alternatives)
    )


_HIGH: Final = Uncertainty(confidence=Confidence.HIGH)


@dataclass(frozen=True, slots=True)
class ParsedField:
    """One field assigned by a grammar.

    ``span`` holds code-point offsets ``[start, end)`` into the reference text; ``value`` is
    the text of the span with surrounding delimiters removed (``None`` when the value could
    not be determined, which always comes with :attr:`Confidence.UNKNOWN`).
    """

    name: str
    value: str | None
    span: tuple[int, int] | None
    rule_id: str
    uncertainty: Uncertainty = _HIGH

    @property
    def confidence(self) -> Confidence:
        return self.uncertainty.confidence

    def to_field_value(self) -> FieldValue:
        """The field as a model :class:`FieldValue` (provenance ``extracted``)."""
        return FieldValue(
            name=self.name,
            value=self.value,
            text_span=self.span,
            provenance=Provenance(kind=ProvenanceKind.EXTRACTED, rule_ids=(self.rule_id,)),
            uncertainty=self.uncertainty,
        )


@dataclass(frozen=True, slots=True)
class ParsedPerson:
    """One printed name: the parsed :class:`Person` plus its span in the reference text."""

    person: Person
    span: tuple[int, int]


@dataclass(frozen=True, slots=True)
class AuthorList:
    """Result of :func:`parse_authors`.

    ``end`` is the offset just after the last consumed name (or ``et al.``); the grammar of
    the rest of the reference starts there. ``role`` is ``editor`` when the list is followed
    by ``(Ed.)``/``(Eds.)``/``, editors``; ``end`` then includes that marker.
    """

    persons: tuple[ParsedPerson, ...]
    truncated: bool
    grammar: AuthorGrammar | Literal["repeat"]
    span: tuple[int, int]
    end: int
    rule_id: str
    uncertainty: Uncertainty = _HIGH
    role: Literal["author", "editor"] = "author"
    repeat_previous: bool = False
    terminator: Literal["strong", "weak"] = "strong"

    @property
    def families(self) -> tuple[str, ...]:
        """Family names (without particles) in printed order."""
        return tuple(p.person.family or p.person.literal or "" for p in self.persons)

    @property
    def value(self) -> str:
        """The list in BibTeX form (``von Last, Jr, First and ... and others``)."""
        return bibtex_name_list([p.person for p in self.persons], truncated=self.truncated)

    def as_field(self) -> ParsedField:
        return ParsedField(
            name=self.role,
            value=self.value if self.persons else None,
            span=self.span,
            rule_id=self.rule_id,
            uncertainty=self.uncertainty
            if self.persons
            else make_uncertainty(Confidence.UNKNOWN, (*self.uncertainty.reasons, "name_unparseable")),
        )


@dataclass(frozen=True, slots=True)
class ParsedReference:
    """A reference split into fields by one grammar.

    ``fields`` are sorted by (span start, name); ``authors`` is the parsed author (or editor)
    list, also present in ``fields`` under its role. ``uncertainty`` is the entry-level
    summary: the lowest confidence of the core fields (authors, title, year) and the union of
    all field reasons plus entry-level ones (``style_undetected``).
    """

    raw_text: str
    style: str
    family: str
    fields: tuple[ParsedField, ...]
    authors: AuthorList | None
    uncertainty: Uncertainty
    year_suffix: str | None = None
    entry_type: str | None = None

    def field(self, name: str) -> ParsedField | None:
        """The first field called ``name``, or ``None``."""
        for f in self.fields:
            if f.name == name:
                return f
        return None

    def value(self, name: str) -> str | None:
        f = self.field(name)
        return None if f is None else f.value

    @property
    def rule_ids(self) -> tuple[str, ...]:
        """Every rule id that contributed, sorted."""
        return tuple(sorted({f.rule_id for f in self.fields}))

    def to_field_values(self) -> tuple[FieldValue, ...]:
        """All fields as model :class:`FieldValue` objects, in field order."""
        return tuple(f.to_field_value() for f in self.fields)


# -- BibTeX name strings ---------------------------------------------------------------------------


def bibtex_name(person: Person) -> str:
    """``von Last, Jr, First`` (BibTeX order) or the literal name in braces."""
    if person.literal:
        return "{" + person.literal + "}"
    last = " ".join(p for p in (person.von, person.family) if p)
    parts = [last]
    if person.suffix:
        parts.append(person.suffix)
    if person.given or person.suffix:
        parts.append(person.given or "")
    return ", ".join(parts)


def bibtex_name_list(persons: Sequence[Person], *, truncated: bool = False) -> str:
    names = [bibtex_name(p) for p in persons if not p.is_others]
    if truncated:
        names.append("others")
    return " and ".join(names)


# -- tokens ----------------------------------------------------------------------------------------

_TokKind = Literal["init", "name", "lower", "caps", "suffix", "num", "punct"]


@dataclass(frozen=True, slots=True)
class _Tok:
    kind: _TokKind
    text: str
    start: int
    end: int


_WORD_RE: Final = re.compile(r"[^\W\d_](?:[\w'’\-]*[^\W_])?")
_NUM_RE: Final = re.compile(r"\d+")
_HYPHEN_INIT_RE: Final = re.compile(r"-\s?([^\W\d_])\.")
_HYPHEN_CAPS_RE: Final = re.compile(r"[A-Z](?:-[A-Z]){1,2}")
_PUNCT: Final = ",;:&()[].…“”‘’\"'«»„—–"


def _is_upperish(ch: str) -> bool:
    """Uppercase, or a letter without case (CJK, Arabic, ...)."""
    return ch.isupper() or (ch.isalpha() and not ch.islower())


def _tokenize(text: str, start: int, end: int) -> list[_Tok]:
    toks: list[_Tok] = []
    i = start
    while i < end:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        m = _WORD_RE.match(text, i, end)
        if m is not None:
            word = m.group(0)
            j = m.end()
            has_dot = j < end and text[j] == "."
            low = word.lower()
            if len(word) == 1 and _is_upperish(word) and has_dot:
                j += 1
                hm = _HYPHEN_INIT_RE.match(text, j, end)
                if hm is not None:  # J.-P.
                    j = hm.end()
                toks.append(_Tok("init", text[i:j], i, j))
            elif low in _SUFFIXES and (
                word.isupper() if low in {"ii", "iii", "iv"} else not (word.isupper() and not has_dot)
            ):
                # "Jr", "Jr.", "SR." and "III" are suffixes; "SR" without a period is the
                # initials of a Vancouver name ("Bowman SR")
                if has_dot and low in {"jr", "sr", "jnr", "snr"}:
                    j += 1
                toks.append(_Tok("suffix", text[i:j], i, j))
            elif word[0].islower():
                if (low.startswith(("d'", "d’", "l'", "l’")) and len(word) > 2 and word[2].isupper()) or (
                    low.startswith(("mc", "mac")) and any(c.isupper() for c in word[1:])
                ):
                    toks.append(_Tok("name", word, i, j))
                else:
                    toks.append(_Tok("lower", word, i, j))
            elif word.isupper() and word.isalpha() and len(word) <= 4 and (len(word) > 1 or not has_dot):
                toks.append(_Tok("caps", word, i, j))
            elif _HYPHEN_CAPS_RE.fullmatch(word) is not None:
                # hyphenated Vancouver initials: "Zhao R-Z", "Langlois J-B", "Yu Z-B." (the
                # period stays a separate token and ends the author block)
                toks.append(_Tok("caps", word, i, j))
            elif _is_upperish(word[0]):
                toks.append(_Tok("name", word, i, j))
            else:  # pragma: no cover - the word regex starts with a letter
                toks.append(_Tok("lower", word, i, j))
            i = j
            continue
        m = _NUM_RE.match(text, i, end)
        if m is not None:
            toks.append(_Tok("num", m.group(0), i, m.end()))
            i = m.end()
            continue
        if text.startswith("...", i):
            toks.append(_Tok("punct", "…", i, i + 3))
            i += 3
            continue
        if text.startswith("``", i) or text.startswith("''", i):
            toks.append(_Tok("punct", "“" if ch == "`" else "”", i, i + 2))
            i += 2
            continue
        toks.append(_Tok("punct", ch, i, i + 1))
        i += 1
    return toks


def _is_particle(tok: _Tok) -> bool:
    return tok.kind == "lower" and tok.text.lower().replace("’", "'") in PARTICLES


def _is_punct(tok: _Tok | None, chars: str) -> bool:
    return tok is not None and tok.kind == "punct" and tok.text in chars


def _is_word(tok: _Tok | None, *words: str) -> bool:
    return tok is not None and tok.kind == "lower" and tok.text in words


# -- single names ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Name:
    given: str | None
    von: str | None
    family: str
    suffix: str | None
    start: int  # token index
    stop: int  # token index after the name
    initials_only: bool
    literal: bool = False


def _join(toks: Sequence[_Tok], text: str) -> str | None:
    if not toks:
        return None
    return text[toks[0].start : toks[-1].end]


def _bare_initial(toks: Sequence[_Tok], j: int, run: Sequence[_Tok]) -> bool:
    """One or two capital letters without a period between a given name and the next name
    word (``Andrew M Dai``, ``Quoc VV Le``). Only inside a direct name: a letter after the
    family name and before a comma (``Smith J,``) is a Vancouver initial and is never
    followed by a name word."""
    tok = toks[j]
    return (
        tok.kind == "caps"
        and len(tok.text) <= 2
        and bool(run)
        and run[-1].kind == "name"
        and j + 1 < len(toks)
        and toks[j + 1].kind == "name"
        and toks[j + 1].start > tok.end
    )


#: Two-letter capitals that open an organisation's name, not a person's initials (``UN
#: Habitat``, ``EU Commission``, ``UK Parliament``, ``AI Now``).
_LEAD_ACRONYMS: Final = frozenset({"AI", "EU", "IT", "UK", "UN", "US"})
#: Nouns of an institution: a two-letter lead before one of them is an acronym (``UN Women``,
#: ``EU Commission``), not an initial.
_INSTITUTION_NOUNS: Final = frozenset(
    {
        "agency",
        "assembly",
        "authority",
        "bank",
        "board",
        "bureau",
        "centre",
        "center",
        "commission",
        "committee",
        "council",
        "court",
        "department",
        "foundation",
        "government",
        "group",
        "habitat",
        "institute",
        "ministry",
        "office",
        "organisation",
        "organization",
        "parliament",
        "secretariat",
        "senate",
        "service",
        "society",
        "statistics",
        "treasury",
        "women",
    }
)


def _institution_lead(toks: Sequence[_Tok], j: int) -> bool:
    """Is the capitals token at ``j`` the acronym that opens an organisation's name
    (:data:`_LEAD_ACRONYMS`, or any two capitals before an institution noun)?"""
    tok = toks[j]
    if tok.text in _LEAD_ACRONYMS:
        return True
    nxt = toks[j + 1] if j + 1 < len(toks) else None
    return nxt is not None and nxt.text.casefold() in _INSTITUTION_NOUNS


def _bare_lead_initial(toks: Sequence[_Tok], j: int, run: Sequence[_Tok]) -> bool:
    """One or two capital letters without a period at the start of a direct name, before more
    such letters or a name word (``J Bowlby``, ``PR Shaver``, ``S A Malek-Hosseini``): pasted
    text only (ACM and others print initials so when the source holds them so). Not the
    acronym that opens an organisation's name (``UN Habitat``, ``EU Commission``)."""
    tok = toks[j]
    return (
        tok.kind == "caps"
        and len(tok.text) <= 2
        and not (not run and _institution_lead(toks, j))
        and all(t.kind == "init" and not t.text.endswith(".") for t in run)
        and len(run) < 3
        and j + 1 < len(toks)
        and toks[j + 1].start > tok.end
        and (toks[j + 1].kind == "name" or (toks[j + 1].kind == "caps" and len(toks[j + 1].text) <= 2))
    )


def _direct_name(toks: Sequence[_Tok], i: int, text: str, *, bare_lead: bool = False) -> _Name | None:
    """``Given [von] Family [Jr]`` / ``A. B. von Family, Jr.``; with ``bare_lead`` also
    ``J Bowlby`` and ``PR Shaver`` (:func:`_bare_lead_initial`)."""
    j = i
    run: list[_Tok] = []
    while j < len(toks):
        tok = toks[j]
        if bare_lead and _bare_lead_initial(toks, j, run):
            tok = _Tok("init", tok.text, tok.start, tok.end)
        elif _bare_initial(toks, j, run):
            # "Andrew M Dai" (acl_natbib and others print middle initials without a period)
            tok = _Tok("init", tok.text, tok.start, tok.end)
        elif not (tok.kind in ("init", "name", "suffix") or _is_particle(tok)):
            break
        if run and tok.kind != "suffix" and run[-1].kind == "suffix":
            break
        run.append(tok)
        j += 1
    suffix: list[_Tok] = []
    while run and run[-1].kind == "suffix":
        suffix.insert(0, run.pop())
    if len(run) == 1 and not suffix and run[0].kind == "name" and not run[0].text[0].isupper():
        # a name in a script without letter case (CJK, ...) is kept whole
        return _Name(None, None, run[0].text, None, i, j, initials_only=False, literal=True)
    if len(run) < 2 or run[-1].kind != "name" or len(run) > 6:
        return None
    k = len(run) - 1  # the family name is the last word
    g_end = k
    while g_end > 1 and _is_particle(run[g_end - 1]):  # particles sit before the family name
        g_end -= 1
    while (
        bare_lead
        and g_end > 1
        and run[g_end - 1].kind == "name"
        and run[g_end - 1].text[:1].isupper()
        and run[g_end - 1].text.lower() in PARTICLES
    ):
        # pasted text (``refparse.capital_particle@1``): a capitalised particle right before
        # the family name is part of it ("Barry D. Van Veen", "Els De Smet"), not a given name
        g_end -= 1
    given, von, family = run[:g_end], run[g_end:k], run[k:]
    if not given or any(t.kind not in ("init", "name") for t in given):
        return None
    if len(family) != 1 or sum(1 for t in given if t.kind == "name") > 3:
        return None
    # Only initials written with a period count here: a bare middle initial ("Vincent J Della
    # Pietra", "Erik F Tjong Kim Sang") is followed by the rest of the name.
    kinds = "".join(
        "p"
        if bare_lead and t.kind == "name" and t.text.lower() in PARTICLES
        else "i"
        if t.kind == "init" and t.text.endswith(".")
        else "n"
        for t in given
    )
    if bare_lead:
        # pasted text: a capitalised particle right before the family name belongs to it
        # ("Barry D. Van Veen", "Maria L. De Souza"), it is not more text after the name
        kinds = kinds.rstrip("p")
    if "ni" in kinds and "in" in kinds[kinds.index("ni") :]:
        # "Barrault L. Statistical Machine Translation": a full name, an initial and then
        # more full names is an inverted name followed by text, not one given-name block
        return None
    if not suffix and j + 1 < len(toks) and _is_punct(toks[j], ",") and toks[j + 1].kind == "suffix":
        suffix = [toks[j + 1]]
        j += 2
    return _Name(
        given=_join(given, text),
        von=_join(von, text),
        family=family[0].text,
        suffix=_join(suffix, text),
        start=i,
        stop=j,
        initials_only=all(t.kind == "init" for t in given),
    )


def _family_run(toks: Sequence[_Tok], i: int) -> tuple[list[_Tok], list[_Tok], list[_Tok], int] | None:
    """``[particles] Name [Name [Name]] [Jr]`` -> (von, family, suffix, next index)."""
    j = i
    von: list[_Tok] = []
    while j < len(toks) and _is_particle(toks[j]):
        von.append(toks[j])
        j += 1
    family: list[_Tok] = []
    while j < len(toks) and toks[j].kind == "name" and len(family) < 3:
        family.append(toks[j])
        j += 1
    if not family:
        return None
    # particles inside an inverted family name: "Hulsbergen-van de Kaa, C."
    k = j
    while k < len(toks) and _is_particle(toks[k]):
        k += 1
    if k > j and k + 1 < len(toks) and toks[k].kind == "name" and _is_punct(toks[k + 1], ","):
        family.extend(toks[j : k + 1])
        j = k + 1
    suffix: list[_Tok] = []
    if j < len(toks) and toks[j].kind == "suffix":
        suffix.append(toks[j])
        j += 1
    return von, family, suffix, j


def _inverted_name(toks: Sequence[_Tok], i: int, text: str) -> _Name | None:
    """``[von] Family, [Jr.,] Given [von] [, Jr.]``."""
    fam = _family_run(toks, i)
    if fam is None:
        return None
    von, family, suffix, j = fam
    if not _is_punct(toks[j] if j < len(toks) else None, ","):
        return None
    j += 1
    if not suffix and j + 1 < len(toks) and toks[j].kind == "suffix" and _is_punct(toks[j + 1], ","):
        suffix = [toks[j]]
        j += 2
    given: list[_Tok] = []
    seen_init = False
    while j < len(toks):
        t = toks[j]
        if t.kind == "init":
            seen_init = True
        elif (
            t.kind == "caps"
            and len(t.text) == 1
            and given
            and not any(g.kind == "init" for g in given)
            and (
                j + 1 >= len(toks)
                or _is_punct(toks[j + 1], ",;.&")
                or _is_word(toks[j + 1], "and")
                or toks[j + 1].kind == "caps"
            )
        ):
            # natbib/ICLR: "Kingma, Diederik P and Welling, Max" (initials without periods)
            seen_init = True
        elif t.kind == "name":
            if seen_init or sum(1 for g in given if g.kind == "name") >= 3:
                break
        else:
            break
        given.append(t)
        j += 1
    if not given:
        return None
    trailing_von: list[_Tok] = []
    while j < len(toks) and _is_particle(toks[j]):
        # biblatex prints the particle after the given names: "Fuente, María de la"
        trailing_von.append(toks[j])
        j += 1
    if trailing_von and von:
        return None
    if not suffix and j + 1 < len(toks) and _is_punct(toks[j], ",") and toks[j + 1].kind == "suffix":
        suffix = [toks[j + 1]]
        j += 2
    has_init = any(t.kind == "init" for t in given)
    if len(family) > 1 and not has_init:
        return None
    return _Name(
        given=_join(given, text),
        von=_join(von or trailing_von, text),
        family=_join(family, text) or "",
        suffix=_join(suffix, text),
        start=i,
        stop=j,
        initials_only=all(t.kind == "init" for t in given),
    )


def _vancouver_name(
    toks: Sequence[_Tok], i: int, text: str, *, final_initial: bool = True, trailing_particle: bool = False
) -> _Name | None:
    """``[von] Family AB [Jr]``; with ``final_initial`` also ``Family C.`` at the end of the list;
    with ``trailing_particle`` (pasted text) also ``Silva MC da`` (the particle printed after the
    initials, before a comma or the end of the list)."""
    fam = _family_run(toks, i)
    if fam is None:
        return None
    von, family, suffix, j = fam
    if suffix or j >= len(toks):
        return None
    initials = toks[j]
    if final_initial and initials.kind == "init" and len(initials.text) == 2:
        # "Lee C." at the end of the list: the period ends the author block
        initials = _Tok("caps", initials.text[0], initials.start, initials.start + 1)
    elif initials.kind != "caps":
        return None
    j += 1
    if (
        trailing_particle
        and not von
        and j < len(toks)
        and _is_particle(toks[j])
        and (j + 1 >= len(toks) or _is_punct(toks[j + 1], ",.;("))
    ):
        von = [toks[j]]
        j += 1
    if j < len(toks) and toks[j].kind == "suffix":
        suffix = [toks[j]]
        j += 1
    return _Name(
        given=initials.text,
        von=_join(von, text),
        family=_join(family, text) or "",
        suffix=_join(suffix, text),
        start=i,
        stop=j,
        initials_only=True,
    )


# -- lists -------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Sep:
    stop: int
    final: bool  # "and"/"&": the next name is the last one
    ellipsis: bool
    comma: bool = False  # a comma comes first (", and": the serial comma)


def _separator(toks: Sequence[_Tok], i: int, *, allow_semicolon: bool) -> _Sep | None:
    j = i
    comma = False
    if j < len(toks) and (_is_punct(toks[j], ",") or (allow_semicolon and _is_punct(toks[j], ";"))):
        comma = True
        j += 1
    if j < len(toks) and _is_punct(toks[j], "…"):
        return _Sep(j + 1, final=False, ellipsis=True)
    if j < len(toks) and (_is_word(toks[j], "and", "und", "et", "y") or _is_punct(toks[j], "&")):
        if _is_word(toks[j], "et") and j + 1 < len(toks) and _is_word(toks[j + 1], "al"):
            return None
        if allow_semicolon and not comma and _is_punct(toks[j], "&"):
            # the Unified Style Sheet for Linguistics joins every inverted name with "&":
            # "Frellesvig, Bjarke & Smith, J. C. & Shibatani, Masayoshi"
            return _Sep(j + 1, final=False, ellipsis=False, comma=comma)
        return _Sep(j + 1, final=True, ellipsis=False, comma=comma)
    if comma:
        return _Sep(j, final=False, ellipsis=False)
    return None


def _et_al(toks: Sequence[_Tok], i: int) -> int | None:
    """``[,] et al[.]`` / ``[,] and others`` / ``[,] and N others`` / ``[et al.]`` -> index after it."""
    j = i
    if j < len(toks) and _is_punct(toks[j], ","):
        j += 1
    bracket = j < len(toks) and _is_punct(toks[j], "[")
    if bracket:
        j += 1
    if j + 1 < len(toks) and _is_word(toks[j], "et") and _is_word(toks[j + 1], "al"):
        j += 2
        if j < len(toks) and _is_punct(toks[j], ".") and toks[j].start == toks[j - 1].end:
            j += 1
    elif j + 1 < len(toks) and _is_word(toks[j], "and") and _is_word(toks[j + 1], "others"):
        j += 2
    elif (
        j + 2 < len(toks)
        and _is_word(toks[j], "and")
        and toks[j + 1].kind == "num"
        and _is_word(toks[j + 2], "others", "other")
    ):
        # acl_natbib prints a truncated list as "and 1 others"
        j += 3
    else:
        return None
    if bracket:
        if j < len(toks) and _is_punct(toks[j], "]"):
            j += 1
        else:
            return None
    return j


_NameFn = Callable[[Sequence[_Tok], int, str], "_Name | None"]


@dataclass(frozen=True, slots=True)
class _ListParse:
    grammar: AuthorGrammar
    names: tuple[_Name, ...]
    truncated: bool
    stop: int  # token index after the list


def _vancouver_first(toks: Sequence[_Tok], i: int, text: str) -> _Name | None:
    return _vancouver_name(toks, i, text, final_initial=False)


def _full_name_belongs(
    toks: Sequence[_Tok], name: _Name, sep: _Sep, text: str, *, plain: bool = False
) -> bool:
    """A name with written-out given names that still belongs to a list of initials-only names.

    A list printed with initials may contain a name whose family name has several words
    (``L. Van Gool``, ``E. M. El Adel``, ``H. C. Silva de Assis``: initials first), or a name
    printed in full by the source (``Pin-Han Ho``, ``Quoc VV Le``). The second kind is
    accepted only where the text proves it is a name: it follows the final ``and`` and is
    followed by a strong end of the author block, or it is followed by a separator and a
    further name that starts with an initial (``..., Kayne Richard, and R. Cancel``). A title
    after the authors (``A. Smith, B. Jones, Deep learning, ...``) fits neither form, and
    neither does a title of two noun phrases joined by a bare "and" (``C. M. Bishop, Pattern
    Recognition and Machine Learning.``).
    """
    if toks[name.start].kind == "init" or (
        plain
        and toks[name.start].kind == "caps"
        and len(toks[name.start].text) <= 2
        and not _institution_lead(toks, name.start)
    ):
        # "A. Smith, M Nasiri Toosi": initials, with or without periods (a direct name opens
        # with bare initials only in pasted text, :func:`_bare_lead_initial`)
        return True
    if sep.final:
        return _terminator(text, toks, name.stop) == "strong"
    after = _separator(toks, name.stop, allow_semicolon=False)
    if after is None:
        return False
    nxt = _direct_name(toks, after.stop, text)
    if nxt is None:
        return False
    if after.final:
        # "C. M. Bishop, Pattern Recognition and Machine Learning. Springer": two written-out
        # "names" joined by a bare "and" after a list of initials are a title. A list that
        # prints initials joins its last name with a serial comma (", and") when it has three
        # names; a bare "and" here is only believed before a name that starts with an initial.
        if not after.comma and toks[nxt.start].kind != "init":
            return False
        return _terminator(text, toks, nxt.stop) == "strong"
    return toks[nxt.start].kind == "init"


def _parse_list(
    toks: Sequence[_Tok], grammar: AuthorGrammar, text: str, *, preferred: bool = False, plain: bool = False
) -> _ListParse | None:
    direct: _NameFn = functools.partial(_direct_name, bare_lead=True) if plain else _direct_name
    vancouver: _NameFn = (
        functools.partial(_vancouver_name, trailing_particle=True) if plain else _vancouver_name
    )
    vancouver_first: _NameFn = (
        functools.partial(_vancouver_name, final_initial=False, trailing_particle=True)
        if plain
        else _vancouver_first
    )
    first_fn: _NameFn = {
        "inverted": _inverted_name,
        "first_inverted": _inverted_name,
        "vancouver": vancouver if preferred else vancouver_first,
        "direct": direct,
    }[grammar]
    next_fn: _NameFn = {
        "inverted": _inverted_name,
        "first_inverted": direct,
        "vancouver": vancouver,
        "direct": direct,
    }[grammar]
    first = first_fn(toks, 0, text)
    if first is None:
        return None
    names = [first]
    i = first.stop
    truncated = False
    final = False
    while True:
        etal = _et_al(toks, i)
        if etal is not None:
            truncated = True
            i = etal
            break
        if final:
            break
        sep = _separator(toks, i, allow_semicolon=grammar == "inverted")
        if sep is None:
            break
        nxt = next_fn(toks, sep.stop, text)
        if nxt is None:
            break
        if (
            grammar in ("direct", "first_inverted")
            and names[0].initials_only
            and not nxt.initials_only
            and not _full_name_belongs(toks, nxt, sep, text, plain=plain)
        ):
            # one list, one form of given names: "A. Smith, B. Jones" never continues with
            # "Deep Learning" (a title in a comma-separated style)
            break
        if sep.ellipsis:
            truncated = True
            if plain:
                # "A, B, C, … Z": the name after the ellipsis is the last of a longer list; the
                # names left out stand before it, so it is not kept (the list is truncated)
                i = nxt.stop
                final = True
                continue
        names.append(nxt)
        i = nxt.stop
        final = sep.final
    return _ListParse(grammar, tuple(names), truncated, i)


_YEAR_AHEAD_RE: Final = re.compile(r"[.,]?\s*(?:1[5-9]\d\d|20\d\d)[a-z]?\b")
_OPEN_QUOTES: Final = "“\"‘'«„"


def _terminator(text: str, toks: Sequence[_Tok], stop: int) -> Literal["strong", "weak"] | None:
    """How well the text after a list ends an author block (``None``: it does not)."""
    if stop >= len(toks):
        return "strong"
    last = toks[stop - 1]
    nxt = toks[stop]
    after = text[last.end :]
    if nxt.kind == "punct" and nxt.text in "(:[":
        return "strong"
    if nxt.kind == "punct" and nxt.text == ".":
        follow = toks[stop + 1] if stop + 1 < len(toks) else None
        if follow is None or follow.start > nxt.end:
            return "strong"
        return None
    if nxt.kind == "punct" and nxt.text in _OPEN_QUOTES:
        return "strong"
    if _YEAR_AHEAD_RE.match(after.lstrip()) is not None and nxt.kind in ("num", "punct"):
        return "strong"
    if ((last.kind in ("init", "suffix") and last.text.endswith(".")) or _is_punct(last, ".")) and not (
        nxt.kind == "punct" and nxt.text in ",;"
    ):
        # the period of the last initial doubles as the end of the block: "Knuth, D. E. The..."
        return "strong" if nxt.start > last.end else None
    if nxt.kind == "punct" and nxt.text == ",":
        follow = toks[stop + 1] if stop + 1 < len(toks) else None
        if follow is not None and follow.kind == "punct" and follow.text in _OPEN_QUOTES:
            return "strong"
        return "weak"
    if nxt.kind == "punct" and nxt.text == ";":
        return "weak"
    return None


def _et_al_then_title(toks: Sequence[_Tok], parse: _ListParse) -> bool:
    """``refparse.authors.et_al_end@1`` (pasted text only): a list that ends in ``et al``
    without a full stop, followed by a capitalised word or an opening quotation mark
    (``Pilla ML, Childers BR, et al Value predictors ...``). ``et al`` closes an author list
    whatever follows it, so the next word starts the title."""
    if not parse.truncated or parse.stop < 2 or parse.stop >= len(toks):
        return False
    last, nxt = toks[parse.stop - 1], toks[parse.stop]
    if not (_is_word(last, "al") and _is_word(toks[parse.stop - 2], "et")) or nxt.start <= last.end:
        return False
    return nxt.kind == "name" or (nxt.kind == "punct" and nxt.text in _OPEN_QUOTES)


_EDITOR_RE: Final = re.compile(
    r"\s*(?:\(\s*(?:[Ee]ds?|[Hh]rsg|[Ee]ditors?)\.?\s*\)|,\s*(?:[Ee]ditors?|[Ee]ds?\.|[Ee]d\.)(?=[\s,.;:]|$))"
)
_REPEAT_RE: Final = re.compile(r"\s*(?:—{1,3}|–{2,3}|-{2,3}|_{3,})(?:\s*\.)?")


def repeat_marker(text: str, start: int = 0) -> tuple[int, int] | None:
    """Span of a leading "same authors as above" dash at ``start``, if any."""
    m = _REPEAT_RE.match(text, start)
    if m is None:
        return None
    dash = text[start : m.end()].strip()
    s = start + text[start : m.end()].index(dash[0])
    return s, m.end()


@dataclass(frozen=True, slots=True)
class _Candidate:
    parse: _ListParse
    strength: int
    families: tuple[str, ...]


def _person(name: _Name, toks: Sequence[_Tok], text: str) -> ParsedPerson:
    s, e = toks[name.start].start, toks[name.stop - 1].end
    if name.literal:
        return ParsedPerson(Person(raw=text[s:e], literal=name.family), (s, e))
    return ParsedPerson(
        Person(raw=text[s:e], given=name.given, von=name.von, family=name.family, suffix=name.suffix),
        (s, e),
    )


RULE_MONONYM: Final = "refparse.authors.mononym@1"
_MONO_YEAR: Final = r"(?:1[5-9]\d\d|20\d\d)[a-z]?"
#: One name word printed alone as the author, right before the date: ``Oksvik. (2007).``,
#: ``Oksvik (2007)``, ``Oksvik, 2007.``, ``Oksvik. 2007.`` (group ``name``).
_MONONYM_DATE_RE: Final = re.compile(
    r"\s*(?P<name>[^\W\d_][^\W\d_'’]*(?:[-'’][^\W\d_]+)?)"
    rf"(?=\.?\s+\(\s*{_MONO_YEAR}\s*\)|\.\s*\(\s*{_MONO_YEAR}\s*\)|[.,]\s+{_MONO_YEAR}[.,](?:\s|$))"
)
#: The same word followed by a full stop and a capitalised title: ``Oksvik. Harbour Lights ...``
#: (``sentence``; not ``Corinne. Kessel. 2000.``, a name cut by a stray full stop), or by a
#: comma (``comma``: ``Marshall, A Critical ...`` in a style that prints names in direct order).
_MONONYM_SENTENCE_RE: Final = re.compile(
    r"\s*(?P<name>[^\W\d_][^\W\d_'’]*(?:[-'’][^\W\d_]+)?)\.\s+(?=[A-Z“\"‘][^\s.]*\s)"
)
_MONONYM_COMMA_RE: Final = re.compile(r"\s*(?P<name>[^\W\d_][^\W\d_'’]*(?:[-'’][^\W\d_]+)?),\s+(?=[A-Z“\"‘])")
_MONONYM_FORMS: Final = {
    "date": _MONONYM_DATE_RE,
    "sentence": _MONONYM_SENTENCE_RE,
    "comma": _MONONYM_COMMA_RE,
}
#: Words that open a reference without being a person's name (an unsigned item's heading).
_NOT_MONONYMS: Final = frozenset(
    {
        "abstract",
        "abstracts",
        "addendum",
        "announcement",
        "anon",
        "anonymous",
        "author",
        "authors",
        "collective",
        "editor",
        "editors",
        "nn",
        "n.n",
        "staff",
        "team",
        "unknown",
        "various",
        "appendix",
        "comment",
        "commentary",
        "contents",
        "correction",
        "corrigendum",
        "editorial",
        "errata",
        "erratum",
        "foreword",
        "index",
        "introduction",
        "letter",
        "news",
        "obituary",
        "preface",
        "proceedings",
        "reply",
        "response",
        "retraction",
        "review",
        "untitled",
    }
)


def mononym_author(
    text: str, start: int, end: int, *, form: Literal["date", "sentence", "comma"]
) -> AuthorList | None:
    """A single name word printed alone as the author of a pasted reference (plain text
    only; never used for a PDF or a ``.bbl``).

    The word must be capitalised and hold a lower-case letter (``UNESCO`` is an acronym, not a
    name) and must not be a heading such as ``Editorial``. It counts when the date follows it
    at once (``form="date"``: ``Oksvik. (2007).``, ``Oksvik (2007)``, ``Oksvik, 2007.``,
    ``Oksvik. 2007.``), when a full stop and a capitalised word follow it (``"sentence"``:
    ``Oksvik. Harbour Lights ...``, the styles that print the date at the end) or a comma and a
    capitalised word (``"comma"``: ``Marshall, A Critical ...``, for the styles that print names
    in direct order, when no name grammar read the text). The person has a family name only, as
    BibTeX reads ``author = {Oksvik}``."""
    m = _MONONYM_FORMS[form].match(text, start, end)
    if m is None:
        return None
    word = m.group("name")
    if (
        len(word) < 2
        or not word[0].isupper()
        or not any(ch.islower() for ch in word)
        or word.casefold() in _NOT_MONONYMS
    ):
        return None
    s, e = m.span("name")
    person = ParsedPerson(Person(raw=word, family=word), (s, e))
    return AuthorList(
        persons=(person,),
        truncated=False,
        grammar="direct",
        span=(s, e),
        end=e,
        rule_id=RULE_MONONYM,
        # only the date right after the word shows it is an author (``Oksvik. (2007).``); a
        # word before a full stop or a comma may as well be the title of a work printed first
        # (``Beowulf. Translated by ...``, ``Aspirin. Drug information handbook.``,
        # ``Python, The Python language reference``): the reference may be looked up, but it
        # is never accused and never corrected (an identity-unreliable reason)
        uncertainty=_HIGH
        if form == "date"
        else make_uncertainty(Confidence.HIGH, ("author_list_shape_irregular",)),
    )


def parse_authors(
    text: str,
    start: int = 0,
    end: int | None = None,
    *,
    prefer: Sequence[AuthorGrammar] = AUTHOR_GRAMMARS,
    allow_weak: bool = True,
    plain: bool = False,
) -> AuthorList | None:
    """Parse the author (or editor) list that starts at ``start`` (leading white space allowed).

    ``prefer`` orders the grammars for tie-breaks (a style's own grammar first). With
    ``allow_weak=False`` a list must end at a strong delimiter. ``plain``: the reference was
    typed or pasted as plain text, never a PDF or a ``.bbl`` (a direct name may then open with
    initials printed without periods: ``J Bowlby``, ``PR Shaver``). Returns ``None`` when no
    grammar reads at least one name. Never raises.
    """
    stop_at = len(text) if end is None else min(end, len(text))
    stop_at = min(stop_at, start + MAX_AUTHOR_TEXT)
    rep = repeat_marker(text, start)
    if rep is not None:
        return AuthorList(
            persons=(),
            truncated=False,
            grammar="repeat",
            span=rep,
            end=rep[1],
            rule_id=RULE_REPEAT,
            repeat_previous=True,
        )
    toks = _tokenize(text, start, stop_at)
    if not toks:
        return None
    order = list(dict.fromkeys([*prefer, *AUTHOR_GRAMMARS]))
    candidates: list[_Candidate] = []
    for grammar in order:
        parse = _parse_list(toks, grammar, text, preferred=bool(prefer) and prefer[0] == grammar, plain=plain)
        if parse is None:
            continue
        term = _terminator(text, toks, parse.stop)
        if term is None and plain and _et_al_then_title(toks, parse):
            term = "strong"
        if term is None or (term == "weak" and not allow_weak):
            continue
        candidates.append(
            _Candidate(parse, 2 if term == "strong" else 1, tuple(n.family for n in parse.names))
        )
    if not candidates:
        return None
    best_key = max((c.strength, len(c.parse.names)) for c in candidates)
    top = [c for c in candidates if (c.strength, len(c.parse.names)) == best_key]
    chosen = top[0]  # ``order`` is the tie-break
    others: list[_Candidate] = []
    for c in top[1:]:
        if c.families != chosen.families and all(c.families != o.families for o in others):
            others.append(c)
    if any(n.literal for n in chosen.parse.names):
        # A name in a script without letter case is read as one literal word, so a comma
        # between two such words ("王, 小明 and 华 李") separates either two names or a
        # family and a given name. A grammar that reads fewer names as strongly is an equal
        # reading, not a weaker one.
        for c in candidates:
            if (
                c is not chosen
                and c.strength == chosen.strength
                and c.families != chosen.families
                and all(c.families != o.families for o in others)
            ):
                others.append(c)
    persons = tuple(_person(n, toks, text) for n in chosen.parse.names)
    last_tok = toks[chosen.parse.stop - 1]
    span = (toks[0].start, last_tok.end)
    list_end = last_tok.end
    role: Literal["author", "editor"] = "author"
    ed = _EDITOR_RE.match(text, list_end, stop_at)
    if ed is not None:
        role = "editor"
        list_end = ed.end()
    reasons: list[str] = []
    alternatives: list[Alternative] = []
    confidence = Confidence.HIGH
    if others:
        confidence = Confidence.LOW
        reasons.append("author_grammar_ambiguous")
        for o in others:
            reading = bibtex_name_list(
                [_person(n, toks, text).person for n in o.parse.names], truncated=o.parse.truncated
            )
            alternatives.append(Alternative(reading=reading))
    if chosen.parse.truncated:
        reasons.append("author_list_truncated")
    return AuthorList(
        persons=persons,
        truncated=chosen.parse.truncated,
        grammar=chosen.parse.grammar,
        span=span,
        end=list_end,
        rule_id=_RULES[chosen.parse.grammar],
        uncertainty=make_uncertainty(confidence, reasons, alternatives),
        role=role,
        terminator="strong" if chosen.strength == 2 else "weak",
    )
