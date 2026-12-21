# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001
"""Style-family detection for a reference list (numeric/author-year;
IEEE/ACM/APA/Springer/Elsevier/Vancouver signatures), and list-level parsing.

Shared by extract.pdf (PDF references) and formats.bbl (hand-written thebibliography /
\\bibitem); input is the reference texts, output is fields with spans, rule ids and
confidence.

**Features** (docs/research/06 section 5), computed per reference by fixed regular
expressions and the author FSM:

* ``label``: ``[12]`` (bracket), ``12.`` (dot), ``[Knu84]`` (alpha) or none;
* ``authors``: the author-list grammar that reads the entry (``inverted``,
  ``first_inverted``, ``vancouver``, ``direct``);
* ``after``: what follows the author block: ``(2019).`` / ``(2019),`` (``paren_year`` /
  ``paren_year_comma``), ``. 2019.`` (``dot_year``), ``, 2019.`` (``comma_year``), ``:``
  (``colon``), ``.`` (``period``), ``, “`` (``comma_quote``) or ``,`` (``comma``);
* ``quoted``: the title is in quotation marks;
* ``comma_body``: the body after the author block has no sentence break before its end,
  only commas (titles and containers are separated by commas);
* ``markers``: locator signatures such as ``2017;30:5998`` (Vancouver), ``30 (2017) 5998``
  (Elsevier numbered), ``30 (2017), pp.`` (SIAM), ``vol. 30`` / ``pp.`` (IEEE),
  ``30:5998`` (BibTeX standard styles), ``(2017)`` at the end (LNCS).

**Scoring.** The family is decided first, by the majority label form (``numeric-bracket``,
``numeric-dot``, ``alphabetic``, ``author-year``). Within the family every catalogue style
has a signature; an entry adds fixed integer points for each feature the signature expects
(:data:`WEIGHTS`). The highest total wins; ties go to catalogue order. The family is
``unknown`` (reason ``style_undetected``, generic grammar) when no label form has a strict
majority. A winning style whose lead over the runner-up is below one point per entry is
reported with confidence MEDIUM and reason ``competing_parse``; a winner averaging fewer than
:data:`MIN_SCORE_PER_ENTRY` points is not named (generic grammar, ``style_undetected``).
Nothing is learned: the weights are constants of this module.

**List parsing.** :func:`parse_reference_list` detects the style once, parses every entry
with its grammar (falling back to the family's generic grammar for an entry the style
grammar cannot read, with ``style_undetected`` on that entry) and resolves the "same authors
as above" dash (``———``) to the previous entry's author list.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from citeproof.core.refparse.author_year import AUTHOR_YEAR_GRAMMARS, GENERIC_AUTHOR_YEAR
from citeproof.core.refparse.authors import (
    RULE_REPEAT,
    AuthorList,
    ParsedField,
    ParsedPerson,
    ParsedReference,
    make_uncertainty,
    parse_authors,
)
from citeproof.core.refparse.numeric import (
    GENERIC_NUMERIC,
    NUMERIC_GRAMMARS,
    PlainText,
    StyleGrammar,
    body_boundaries,
    parse_with,
)
from citeproof.model.enums import Confidence

__all__ = [
    "CATALOGUE",
    "WEIGHTS",
    "EntryFeatures",
    "StyleDetection",
    "StyleFamily",
    "StyleScore",
    "detect_style",
    "entry_features",
    "grammar_for",
    "parse_reference",
    "parse_reference_list",
]

StyleFamily = Literal["numeric-bracket", "numeric-dot", "alphabetic", "author-year", "unknown"]
StyleClass = Literal["numeric", "author-year", "alphabetic", "unknown"]
LabelKind = Literal["bracket", "dot", "alpha", "none"]
After = Literal[
    "paren_year",
    "paren_year_comma",
    "dot_year",
    "comma_year",
    "colon",
    "period",
    "comma_quote",
    "comma",
    "other",
    "none",
]

_YEAR: Final = r"(?:1[5-9]\d\d|20\d\d)"

_LABEL_RES: Final[tuple[tuple[LabelKind, re.Pattern[str]], ...]] = (
    ("bracket", re.compile(r"\s*\[\s*\d{1,4}\s*\]\s*")),
    ("dot", re.compile(r"\s*\d{1,4}\.\s+")),
    ("alpha", re.compile(r"\s*\[[^\[\]\s\d][^\[\]\s]{0,23}\]\s*")),
)

_AFTER_RES: Final[tuple[tuple[After, re.Pattern[str]], ...]] = (
    ("paren_year_comma", re.compile(rf"\s*\(\s*(?:{_YEAR}[a-z]?|n\.\s?d\.)\s*\)\s*,")),
    ("paren_year", re.compile(rf"\s*[,.]?\s*\(\s*(?:{_YEAR}[a-z]?|n\.\s?d\.)[^)]{{0,20}}\)")),
    ("dot_year", re.compile(rf"\s*\.\s*{_YEAR}[a-z]?\s*\.")),
    ("comma_year", re.compile(rf"\s*,\s*{_YEAR}[a-z]?\s*\.")),
    ("colon", re.compile(r"\s*:")),
    ("comma_quote", re.compile(r"\s*,(?=\s*[“\"‘'«„])")),
    ("comma", re.compile(r"\s*,")),
    ("period", re.compile(r"\s*\.")),
)

#: Locator and cue signatures (marker name, pattern).
_MARKER_RES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("vancouver_semicolon", re.compile(rf"\b{_YEAR}[a-z]?(?:\s+[A-Z][a-z]{{2}}(?:\s+\d{{1,2}})?)?;\s*\d+")),
    ("vol_year_pages", re.compile(rf"\b\d+\s+(?:\(\s*\d+\s*\)\s+)?\(\s*{_YEAR}\s*\)\s+[A-Za-z]?\d+")),
    ("vol_year_comma_pp", re.compile(rf"\b\d+\s+\(\s*{_YEAR}\s*\),\s*pp?\.")),
    ("vol_no_pp", re.compile(r"\bvol\.\s*\d|\bno\.\s*\d|,\s*pp\.\s*\d")),
    ("colon_pages", re.compile(r"\b\d+(?:\s*\(\s*\d+\s*\))?\s*:\s*[A-Za-z]?\d+\s*[–-]")),
    ("year_paren_end", re.compile(rf"\(\s*{_YEAR}[a-z]?\s*\)\s*\.?\s*$")),
    ("pages_word", re.compile(r"\bpages\s+\d")),
    ("in_colon_lower", re.compile(r"[,.]\s+in:\s")),
    ("in_colon_upper", re.compile(r"\.\s+In:\s")),
    ("year_end", re.compile(rf"[,.]\s+{_YEAR}[a-z]?\.\s*$")),
)


@dataclass(frozen=True, slots=True)
class EntryFeatures:
    """The detection features of one reference (see the module docstring)."""

    label: LabelKind
    authors: str | None
    after: After
    quoted: bool
    comma_body: bool
    markers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Signature:
    family: StyleFamily
    authors: tuple[str, ...]
    after: tuple[After, ...]
    quoted: bool | None
    comma_body: bool | None
    markers: tuple[str, ...]


#: Points per agreeing feature (integers; no learned weights).
WEIGHTS: Final[Mapping[str, int]] = {
    "authors": 2,
    "after": 3,
    "quoted": 1,
    "comma_body": 2,
    "marker": 2,
}

#: Catalogue of detectable styles: style id -> signature. Order is the tie-break.
CATALOGUE: Final[Mapping[str, _Signature]] = {
    # numbered, bracket labels
    "ieee": _Signature("numeric-bracket", ("direct",), ("comma_quote", "comma"), True, None, ("vol_no_pp",)),
    "acm": _Signature("numeric-bracket", ("direct",), ("dot_year",), False, False, ()),
    "plain": _Signature(
        "numeric-bracket", ("direct",), ("period",), False, False, ("colon_pages", "pages_word", "year_end")
    ),
    "elsevier-num": _Signature(
        "numeric-bracket", ("direct",), ("comma",), False, True, ("vol_year_pages", "in_colon_lower")
    ),
    "siam": _Signature("numeric-bracket", ("direct",), ("comma",), False, True, ("vol_year_comma_pp",)),
    "biblatex-numeric": _Signature("numeric-bracket", ("direct",), ("period",), True, False, ()),
    # numbered, dot labels
    "lncs": _Signature(
        "numeric-dot", ("inverted",), ("colon",), False, False, ("year_paren_end", "in_colon_upper")
    ),
    "vancouver": _Signature(
        "numeric-dot", ("vancouver",), ("period",), False, False, ("vancouver_semicolon",)
    ),
    # alphabetic labels
    "alpha": _Signature(
        "alphabetic", ("direct",), ("period",), False, False, ("colon_pages", "pages_word", "year_end")
    ),
    # author-year
    "apa": _Signature("author-year", ("inverted",), ("paren_year",), False, False, ()),
    "chicago": _Signature("author-year", ("first_inverted",), ("paren_year", "dot_year"), False, False, ()),
    "harvard": _Signature("author-year", ("inverted",), ("paren_year_comma", "paren_year"), None, True, ()),
    "elsevier-harv": _Signature(
        "author-year", ("inverted",), ("comma_year",), False, False, ("in_colon_lower",)
    ),
    "natbib": _Signature(
        "author-year", ("direct",), ("period",), False, False, ("colon_pages", "pages_word", "year_end")
    ),
    "acl": _Signature("author-year", ("direct",), ("dot_year",), False, False, ()),
    "mla": _Signature("author-year", ("first_inverted",), ("period",), True, False, ()),
}

_FAMILY_OF_LABEL: Final[Mapping[LabelKind, StyleFamily]] = {
    "bracket": "numeric-bracket",
    "dot": "numeric-dot",
    "alpha": "alphabetic",
    "none": "author-year",
}

_CLASS_OF_FAMILY: Final[Mapping[StyleFamily, StyleClass]] = {
    "numeric-bracket": "numeric",
    "numeric-dot": "numeric",
    "alphabetic": "alphabetic",
    "author-year": "author-year",
    "unknown": "unknown",
}

_GRAMMARS: Final[Mapping[str, StyleGrammar]] = {**NUMERIC_GRAMMARS, **AUTHOR_YEAR_GRAMMARS}

#: Average points per entry below which no catalogue style is named (an author-list grammar
#: and the delimiter after it must agree: ``authors`` + ``after`` is 5).
MIN_SCORE_PER_ENTRY: Final = 4
#: Longest prefix of a reference used for features (code points).
_MAX_FEATURE_TEXT: Final = 2000
#: References scored at most (the first ones of the list).
MAX_SCORED_ENTRIES: Final = 500


@dataclass(frozen=True, slots=True)
class StyleScore:
    style: str
    score: int


@dataclass(frozen=True, slots=True)
class StyleDetection:
    """Result of :func:`detect_style`.

    ``style`` is a catalogue style id, or ``generic-numeric`` / ``generic-author-year`` when
    no specific style was decided. ``style_class`` is the value of
    ``CtxFacts.style_class``. ``scores`` lists every catalogue style of the family, highest
    first (ties in catalogue order).
    """

    family: StyleFamily
    style: str
    confidence: Confidence
    reasons: tuple[str, ...]
    scores: tuple[StyleScore, ...]
    entries: int

    @property
    def style_class(self) -> StyleClass:
        return _CLASS_OF_FAMILY[self.family]

    @property
    def grammar(self) -> StyleGrammar:
        return grammar_for(self.style, self.family)


def grammar_for(style: str, family: StyleFamily = "unknown") -> StyleGrammar:
    """The grammar of a catalogue style id; the family's generic grammar otherwise."""
    g = _GRAMMARS.get(style)
    if g is not None:
        return g
    if style == GENERIC_AUTHOR_YEAR.style or family == "author-year":
        return GENERIC_AUTHOR_YEAR
    return GENERIC_NUMERIC


# -- features ---------------------------------------------------------------------------------


def _label_kind(text: str) -> tuple[LabelKind, int]:
    for kind, rx in _LABEL_RES:
        m = rx.match(text)
        if m is not None:
            return kind, m.end()
    return "none", 0


def entry_features(text: str) -> EntryFeatures:
    """Detection features of one reference text. Never raises."""
    text = text[:_MAX_FEATURE_TEXT]
    label, pos = _label_kind(text)
    authors = parse_authors(text, pos)
    if authors is not None and authors.span[0] > pos + 2:
        authors = None
    after: After = "none"
    grammar: str | None = None
    body = pos
    if authors is not None:
        grammar = authors.grammar if authors.grammar != "repeat" else None
        end = authors.end
        last = text[authors.span[1] - 1] if authors.span[1] > 0 else ""
        after = "other"
        for name, rx in _AFTER_RES:
            m = rx.match(text, end)
            if m is not None:
                after = name
                body = m.end()
                break
        else:
            body = end
            if last == "." and end < len(text) and text[end].isspace():
                after = "period"  # the last initial's period ends the block
    quoted = False
    rest = text[body:].lstrip(" .,:")
    if rest[:1] in "“\"‘'«„" and rest[:1] != "":
        quoted = True
    breaks = body_boundaries(text, body, len(text), "sentence")
    commas = body_boundaries(text, body, len(text), "comma")
    comma_body = not quoted and not breaks and len(commas) > 0
    if quoted:
        comma_body = True
    markers = tuple(name for name, rx in _MARKER_RES if rx.search(text, pos) is not None)
    return EntryFeatures(label, grammar, after, quoted, comma_body, markers)


def _entry_score(sig: _Signature, f: EntryFeatures) -> int:
    score = 0
    if f.authors is not None and f.authors in sig.authors:
        score += WEIGHTS["authors"]
    if f.after in sig.after:
        score += WEIGHTS["after"]
    if sig.quoted is not None and f.quoted == sig.quoted:
        score += WEIGHTS["quoted"]
    if sig.comma_body is not None and f.comma_body == sig.comma_body:
        score += WEIGHTS["comma_body"]
    score += WEIGHTS["marker"] * sum(1 for m in sig.markers if m in f.markers)
    return score


def detect_style(texts: Sequence[str]) -> StyleDetection:
    """Detect the style of a reference list (see the module docstring). Never raises."""
    feats = [entry_features(t) for t in texts[:MAX_SCORED_ENTRIES] if t.strip()]
    n = len(feats)
    if n == 0:
        return StyleDetection(
            "unknown", GENERIC_NUMERIC.style, Confidence.UNKNOWN, ("style_undetected",), (), 0
        )
    labels = Counter(f.label for f in feats)
    top_label, top_count = sorted(labels.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    if top_count * 2 <= n:
        return StyleDetection("unknown", GENERIC_NUMERIC.style, Confidence.LOW, ("style_undetected",), (), n)
    family = _FAMILY_OF_LABEL[top_label]
    members = [f for f in feats if f.label == top_label]
    order = [s for s, sig in CATALOGUE.items() if sig.family == family]
    totals = {s: sum(_entry_score(CATALOGUE[s], f) for f in members) for s in order}
    ranked = sorted(order, key=lambda s: (-totals[s], order.index(s)))
    scores = tuple(StyleScore(s, totals[s]) for s in ranked)
    reasons: list[str] = []
    confidence = Confidence.HIGH
    if top_count < n:
        confidence = Confidence.MEDIUM
        reasons.append("competing_parse")
    best = ranked[0]
    if totals[best] < MIN_SCORE_PER_ENTRY * len(members):
        # no style signature fits the entries; use the family's generic grammar
        generic = GENERIC_AUTHOR_YEAR if family == "author-year" else GENERIC_NUMERIC
        return StyleDetection(
            family, generic.style, Confidence.LOW, tuple(sorted({*reasons, "style_undetected"})), scores, n
        )
    if len(ranked) > 1 and totals[best] - totals[ranked[1]] < len(members):
        confidence = Confidence.MEDIUM
        reasons.append("competing_parse")
    return StyleDetection(family, best, confidence, tuple(sorted(set(reasons))), scores, n)


# -- parsing -----------------------------------------------------------------------------------

_CORE_FIELDS: Final = ("author", "editor", "title", "year")


def _quality(p: ParsedReference) -> tuple[int, int]:
    core = sum(1 for f in p.fields if f.name in _CORE_FIELDS and f.value is not None)
    confident = sum(
        1
        for f in p.fields
        if f.name in _CORE_FIELDS and f.uncertainty.confidence.rank >= Confidence.HIGH.rank
    )
    return core, confident


def parse_reference(
    text: str, detection: StyleDetection | str | None = None, *, plain: PlainText | None = None
) -> ParsedReference:
    """Parse one reference with a detected style, a style id, or (``None``) the style detected
    from this single text. An entry the style grammar reads with fewer core fields (authors,
    title, year) than the family's generic grammar is taken from the generic grammar, with
    ``style_undetected``. ``plain``: the reference was typed or pasted as plain text
    (:class:`~citeproof.core.refparse.numeric.PlainText`). Never raises."""
    if detection is None:
        detection = detect_style([text])
    if isinstance(detection, str):
        grammar = grammar_for(detection)
        undetected = False
    else:
        grammar = detection.grammar
        undetected = "style_undetected" in detection.reasons
    extra = ("style_undetected",) if undetected else ()
    parsed = parse_with(text, grammar, extra_reasons=extra, plain=plain)
    generic = GENERIC_AUTHOR_YEAR if grammar.family == "author-year" else GENERIC_NUMERIC
    if grammar is not generic and _quality(parsed)[0] < 3:
        other = parse_with(text, generic, extra_reasons=("style_undetected",), plain=plain)
        if _quality(other)[0] > _quality(parsed)[0]:
            return other
    return parsed


def _fill_repeat(p: ParsedReference, previous: AuthorList) -> ParsedReference:
    """Replace a "same authors as above" dash by the previous entry's author list."""
    assert p.authors is not None
    span = p.authors.span
    persons = tuple(ParsedPerson(pp.person, span) for pp in previous.persons)
    filled = replace(
        p.authors,
        persons=persons,
        truncated=previous.truncated,
        rule_id=RULE_REPEAT,
        uncertainty=make_uncertainty(
            Confidence.HIGH
            if previous.uncertainty.confidence.rank >= Confidence.HIGH.rank
            else previous.uncertainty.confidence,
            previous.uncertainty.reasons,
            previous.uncertainty.alternatives,
        ),
        role=previous.role,
    )
    new_field = filled.as_field()
    fields: list[ParsedField] = []
    for f in p.fields:
        if f.rule_id == RULE_REPEAT and f.span == span:
            fields.append(new_field)
        else:
            fields.append(f)
    reasons = set(p.uncertainty.reasons) | set(new_field.uncertainty.reasons)
    reasons.discard("name_unparseable")
    core = [f for f in fields if f.name in _CORE_FIELDS]
    ranks = [f.uncertainty.confidence for f in core]
    confidence = min(ranks, key=lambda c: c.rank) if ranks else Confidence.LOW
    if p.uncertainty.confidence.rank < confidence.rank and (
        "style_undetected" in reasons or "missing_expected_delimiter" in reasons
    ):
        confidence = p.uncertainty.confidence
    if confidence.rank < Confidence.HIGH.rank and not reasons:
        reasons.add("field_from_fallback_rule")
    return replace(
        p,
        fields=tuple(fields),
        authors=filled,
        uncertainty=make_uncertainty(confidence, sorted(reasons)),
    )


def parse_reference_list(
    texts: Sequence[str], detection: StyleDetection | str | None = None, *, plain: PlainText | None = None
) -> tuple[ParsedReference, ...]:
    """Parse a whole reference list: detect the style once (unless given), parse each entry,
    and resolve repeat dashes to the previous entry's authors. ``plain`` as in
    :func:`parse_reference`. Never raises."""
    if detection is None:
        detection = detect_style(texts)
    out: list[ParsedReference] = []
    previous: AuthorList | None = None
    for text in texts:
        p = parse_reference(text, detection, plain=plain)
        if p.authors is not None and p.authors.repeat_previous and previous is not None:
            p = _fill_repeat(p, previous)
        if p.authors is not None and p.authors.persons:
            previous = p.authors
        out.append(p)
    return tuple(out)
