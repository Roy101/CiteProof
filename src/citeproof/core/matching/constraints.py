"""Hard identity constraints with Kleene outcomes (VERIFICATION_PROTOCOL.md section 11.1).

Each constraint is a :class:`~citeproof.model.matching.ConstraintOutcome` with the value
``true`` (satisfied), ``false`` (violated) or ``unknown`` (the inputs exist but the truth cannot be
determined). A constraint whose inputs are absent is *not applicable*: it is not listed and the
trace records ``skipped``, so missing data never causes abstention.

The effect of a ``false`` constraint depends on how the candidate was retrieved ("id" = by an
identifier already in the entry; "search" = search or relation lookup):

=========================  ==========================================  ===============
constraint                 ``false`` when                              search / id
=========================  ==========================================  ===============
identifier.conflict@1      identifiers differ, not version-related,    break / n.a.
                           entry identifier validated
title.floor@1              title score < ``title_floor``               break / cap
year.tolerance@1           distance > ``year_tolerance`` (strict kinds) break / cap
kind.compatible@1          incompatible kinds                          break / cap
version.class@1            incompatible version classes                cap / cap
authors.overlap@1          too little author overlap                   cap / cap
evidence.corroboration@1   < 2 positive comparisons, or none of them   cap / cap
                           is title or authors
sbmv.validation@1          the SBMV gate fails                         cap / n.a.
=========================  ==========================================  ===============

:func:`resolves_to_other_work` is the predicate behind the signal ``id.resolves_to_other_work``
(section 2.2) and decision step 3 of section 11.2.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import (
    WorkView,
    compare_pages,
    families_may_agree,
    family_overlap,
    names_comparable_views,
    title_similarity,
    titles_comparable,
    year_gap,
)
from citeproof.core.matching.scoring import SbmvResult
from citeproof.model.enums import Confidence, IdentifierType, TriState, WorkKind
from citeproof.model.matching import ConstraintOutcome, FieldComparison

__all__ = [
    "AUTHORS_OVERLAP",
    "CONSTRAINT_ORDER",
    "CORROBORATION",
    "IDENTIFIER_CONFLICT",
    "KIND_COMPATIBLE",
    "LENIENT_YEAR_KINDS",
    "SBMV_VALIDATION",
    "STRICT_YEAR_KINDS",
    "TEXT_KINDS",
    "TITLE_FLOOR",
    "VERSION_CLASS",
    "YEAR_TOLERANCE",
    "Effect",
    "EvaluatedConstraint",
    "IdentifierState",
    "evaluate_constraints",
    "kinds_compatible",
    "locators_conflict",
    "resolves_to_other_work",
    "title_contained",
    "title_numbers_differ",
    "version_class",
    "version_classes_compatible",
]

IDENTIFIER_CONFLICT: Final = "identifier.conflict@1"
TITLE_FLOOR: Final = "title.floor@1"
YEAR_TOLERANCE: Final = "year.tolerance@1"
KIND_COMPATIBLE: Final = "kind.compatible@1"
VERSION_CLASS: Final = "version.class@1"
AUTHORS_OVERLAP: Final = "authors.overlap@1"
CORROBORATION: Final = "evidence.corroboration@1"
SBMV_VALIDATION: Final = "sbmv.validation@1"

#: Evaluation (and listing) order.
CONSTRAINT_ORDER: Final[tuple[str, ...]] = (
    IDENTIFIER_CONFLICT,
    TITLE_FLOOR,
    YEAR_TOLERANCE,
    KIND_COMPATIBLE,
    VERSION_CLASS,
    AUTHORS_OVERLAP,
    CORROBORATION,
    SBMV_VALIDATION,
)

#: Kinds whose year distance beyond the tolerance is a violation (``false``).
STRICT_YEAR_KINDS: Final = frozenset(
    {
        WorkKind.JOURNAL_ARTICLE,
        WorkKind.PROCEEDINGS_ARTICLE,
        WorkKind.BOOK_CHAPTER,
        WorkKind.PREPRINT,
        WorkKind.NOTICE,
    }
)
#: Kinds with editions, reprints and versions: a year gap is ``unknown``.
LENIENT_YEAR_KINDS: Final = frozenset(set(WorkKind) - STRICT_YEAR_KINDS)

#: Text kinds (for rule (d) of ``kind.compatible@1``: dataset/software vs any text kind).
TEXT_KINDS: Final = frozenset(
    {
        WorkKind.JOURNAL_ARTICLE,
        WorkKind.PROCEEDINGS_ARTICLE,
        WorkKind.PREPRINT,
        WorkKind.BOOK,
        WorkKind.BOOK_CHAPTER,
        WorkKind.EDITED_BOOK,
        WorkKind.THESIS,
        WorkKind.REPORT,
        WorkKind.STANDARD,
        WorkKind.WEBPAGE,
        WorkKind.NOTICE,
    }
)
_NON_TEXT: Final = frozenset({WorkKind.DATASET, WorkKind.SOFTWARE})
_WILDCARD: Final = frozenset({WorkKind.OTHER, WorkKind.UNKNOWN})


class Effect(StrEnum):
    """What a ``false`` constraint does to the candidate decision (section 11.2)."""

    BREAK = "break"  # NON_MATCH
    CAP = "cap"  # at most POSSIBLE


class IdentifierState(StrEnum):
    """What the entry's own identifier lookup established (input of ``identifier.conflict@1``).

    * ``validated``: an id candidate for it is a MATCH (a validated identifier match);
    * ``unvalidated``: it resolved only to POSSIBLE/ABSTAIN, or it is registered at an agency
      without a 1.0 registry and nothing validated it;
    * ``unavailable``: the lookup could not be made or answered;
    * ``absent``: it is not registered, not found, or resolved to another work (NON_MATCH): it
      cannot conflict with anything.
    """

    VALIDATED = "validated"
    UNVALIDATED = "unvalidated"
    UNAVAILABLE = "unavailable"
    ABSENT = "absent"


_EFFECTS: Final[Mapping[str, tuple[Effect | None, Effect | None]]] = {
    # (search effect, id effect); None = not applicable for that retrieval
    IDENTIFIER_CONFLICT: (Effect.BREAK, None),
    TITLE_FLOOR: (Effect.BREAK, Effect.CAP),
    YEAR_TOLERANCE: (Effect.BREAK, Effect.CAP),
    KIND_COMPATIBLE: (Effect.BREAK, Effect.CAP),
    VERSION_CLASS: (Effect.CAP, Effect.CAP),
    AUTHORS_OVERLAP: (Effect.CAP, Effect.CAP),
    CORROBORATION: (Effect.CAP, Effect.CAP),
    SBMV_VALIDATION: (Effect.CAP, None),
}


@dataclass(frozen=True, slots=True)
class EvaluatedConstraint:
    """One applicable constraint: its outcome and the effect a ``false`` value has."""

    outcome: ConstraintOutcome
    effect: Effect

    @property
    def constraint_id(self) -> str:
        return self.outcome.constraint_id

    @property
    def result(self) -> TriState:
        return self.outcome.result


def version_class(kind: WorkKind) -> str:
    """Section 1.2: ``preprint`` for preprints, ``any`` for ``other``/``unknown``, else
    ``published``."""
    if kind is WorkKind.PREPRINT:
        return "preprint"
    if kind in _WILDCARD:
        return "any"
    return "published"


def version_classes_compatible(a: str, b: str) -> bool:
    return a == b or "any" in (a, b)


def kinds_compatible(a: WorkKind, b: WorkKind, *, fragment: bool = False) -> bool:
    """``kind.compatible@1`` rules (a)-(e). ``fragment`` marks a ``fragment_or_container``
    record. Pairs with ``other``/``unknown`` are compatible (unless a fragment)."""
    if fragment:
        return False
    if a in _WILDCARD or b in _WILDCARD:
        return True
    pair = {a, b}
    if (a is WorkKind.NOTICE) != (b is WorkKind.NOTICE):
        return False
    if pair == {WorkKind.BOOK, WorkKind.BOOK_CHAPTER}:
        return False
    if WorkKind.EDITED_BOOK in pair and pair & {WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}:
        return False
    if (a in _NON_TEXT and b in TEXT_KINDS) or (b in _NON_TEXT and a in TEXT_KINDS):
        return False
    return (a is WorkKind.THESIS) == (b is WorkKind.THESIS)


def _outcome(cid: str, value: bool | None, detail: str) -> ConstraintOutcome:
    return ConstraintOutcome(constraint_id=cid, result=TriState.of(value), detail=detail)


def _high(conf: Confidence) -> bool:
    return conf.rank >= Confidence.HIGH.rank


def _identifier_conflict(
    entry: WorkView,
    cand: WorkView,
    states: Mapping[str, IdentifierState],
    version_related: bool,
) -> ConstraintOutcome | None:
    entry_doi = {k for k in entry.id_keys if k.startswith("doi:")}
    cand_doi = {k for k in cand.id_keys if k.startswith("doi:")}
    entry_ax = {k for k in entry.id_keys if k.startswith("arxiv:")}
    cand_ax = {k for k in cand.id_keys if k.startswith("arxiv:")}
    applicable = [(e, c) for e, c in ((entry_doi, cand_doi), (entry_ax, cand_ax)) if e and c]
    if not applicable:
        return None
    if set(entry.id_keys) & set(cand.id_keys):
        return _outcome(IDENTIFIER_CONFLICT, True, "same identifier")
    if version_related:
        return _outcome(IDENTIFIER_CONFLICT, True, "identifiers differ but are version-related")
    involved = sorted(k for e, _ in applicable for k in e)
    found = [states.get(k, IdentifierState.UNAVAILABLE) for k in involved]
    detail = (
        f"entry {','.join(involved)} vs candidate {','.join(sorted(k for _, c in applicable for k in c))}"
    )
    if IdentifierState.VALIDATED in found:
        return _outcome(IDENTIFIER_CONFLICT, False, detail + "; entry identifier validated")
    if IdentifierState.UNVALIDATED in found or IdentifierState.UNAVAILABLE in found:
        return _outcome(IDENTIFIER_CONFLICT, None, detail + "; entry identifier unavailable or unvalidated")
    return _outcome(IDENTIFIER_CONFLICT, True, detail + "; entry identifier absent")


def _title_floor(
    entry: WorkView, cand: WorkView, comparisons: Sequence[FieldComparison], cfg: MatchingConfig
) -> ConstraintOutcome | None:
    title = next((c for c in comparisons if c.field == "title"), None)
    if title is None or title.score is None or not entry.title_keys or not cand.title_keys:
        return None
    detail = f"score={title.score:.6f} floor={cfg.title_floor}"
    if title.score >= cfg.title_floor:
        return _outcome(TITLE_FLOOR, True, detail)
    if not _high(entry.title_confidence):
        return _outcome(
            TITLE_FLOOR, None, detail + f"; entry title confidence {entry.title_confidence.value}"
        )
    return _outcome(TITLE_FLOOR, False, detail)


def _year_tolerance(entry: WorkView, cand: WorkView, cfg: MatchingConfig) -> ConstraintOutcome | None:
    gap = year_gap(entry, cand)
    if gap is None:
        return None
    detail = f"distance={gap} tolerance={cfg.year_tolerance} kind={entry.work_kind.value}"
    if gap <= cfg.year_tolerance:
        return _outcome(YEAR_TOLERANCE, True, detail)
    if entry.work_kind in STRICT_YEAR_KINDS:
        return _outcome(YEAR_TOLERANCE, False, detail)
    return _outcome(YEAR_TOLERANCE, None, detail)


def _kind_compatible(entry: WorkView, cand: WorkView) -> ConstraintOutcome | None:
    if entry.work_kind is WorkKind.UNKNOWN or cand.work_kind is WorkKind.UNKNOWN:
        return None
    ok = kinds_compatible(entry.work_kind, cand.work_kind, fragment=entry.is_fragment or cand.is_fragment)
    detail = f"{entry.work_kind.value} vs {cand.work_kind.value}" + (
        " (fragment_or_container)" if cand.is_fragment or entry.is_fragment else ""
    )
    return _outcome(KIND_COMPATIBLE, ok, detail)


#: Kinds a technical report is a different version of (``version.class@1``, report rule): the
#: report "Learning internal representations by error propagation" (ICS 8506, 1985) is not the
#: 1986 chapter of the same title.
_REPORT_DIFFERS_FROM: Final = frozenset(
    {
        WorkKind.JOURNAL_ARTICLE,
        WorkKind.PROCEEDINGS_ARTICLE,
        WorkKind.BOOK_CHAPTER,
        WorkKind.BOOK,
        WorkKind.EDITED_BOOK,
        WorkKind.THESIS,
    }
)


def _version_class(entry: WorkView, cand: WorkView) -> ConstraintOutcome:
    a, b = version_class(entry.work_kind), version_class(cand.work_kind)
    kinds = (entry.work_kind, cand.work_kind)
    if WorkKind.REPORT in kinds and (set(kinds) - {WorkKind.REPORT}) & _REPORT_DIFFERS_FROM:
        detail = f"{entry.work_kind.value} vs {cand.work_kind.value}: a report is another version"
        return _outcome(VERSION_CLASS, False, detail)
    return _outcome(VERSION_CLASS, version_classes_compatible(a, b), f"{a} vs {b}")


def _authors_overlap(entry: WorkView, cand: WorkView, cfg: MatchingConfig) -> ConstraintOutcome | None:
    na, nb = len(entry.author_families), len(cand.author_families)
    if na == 0 or nb == 0:
        return None
    overlap = family_overlap(entry.author_families, cand.author_families)
    n = min(na, nb)
    detail = f"overlap={overlap} min_len={n}"
    if n >= cfg.author_overlap_min_authors:
        ok = overlap * 1_000_000 >= round(cfg.author_overlap_min * 1_000_000) * n
    else:
        ok = overlap > 0
    if ok:
        return _outcome(AUTHORS_OVERLAP, True, detail)
    weak = not _high(entry.authors_confidence) or not _high(cand.authors_confidence)
    if weak or entry.has_corporate_author or cand.has_corporate_author:
        return _outcome(AUTHORS_OVERLAP, None, detail + "; low confidence or corporate name")
    return _outcome(AUTHORS_OVERLAP, False, detail)


def _corroboration(comparisons: Sequence[FieldComparison]) -> ConstraintOutcome:
    positive = [c.field for c in comparisons if c.weight > 0]
    ok = len(positive) >= 2 and any(f in ("title", "authors") for f in positive)
    return _outcome(CORROBORATION, ok, "positive=" + ",".join(positive))


def evaluate_constraints(
    entry: WorkView,
    cand: WorkView,
    comparisons: Sequence[FieldComparison],
    cfg: MatchingConfig,
    *,
    id_candidate: bool,
    sbmv_result: SbmvResult | None,
    identifier_states: Mapping[str, IdentifierState] | None = None,
    version_related: bool = False,
) -> tuple[tuple[EvaluatedConstraint, ...], tuple[str, ...]]:
    """Evaluate every constraint in :data:`CONSTRAINT_ORDER`.

    Returns ``(applicable, skipped)``: the applicable constraints with their effect for this
    retrieval, and the ids of the constraints that were not applicable (absent inputs, or not
    applicable to this retrieval). ``version_related`` says whether the candidate's work cluster
    is version-related to the work the entry's identifier resolved to (or a registry relation
    links them); ``identifier_states`` maps the entry's identifier keys (``doi:...``,
    ``arxiv:...``) to :class:`IdentifierState`."""
    states = identifier_states or {}
    computed: dict[str, ConstraintOutcome | None] = {
        IDENTIFIER_CONFLICT: None
        if id_candidate
        else _identifier_conflict(entry, cand, states, version_related),
        TITLE_FLOOR: _title_floor(entry, cand, comparisons, cfg),
        YEAR_TOLERANCE: _year_tolerance(entry, cand, cfg),
        KIND_COMPATIBLE: _kind_compatible(entry, cand),
        VERSION_CLASS: _version_class(entry, cand),
        AUTHORS_OVERLAP: _authors_overlap(entry, cand, cfg),
        CORROBORATION: _corroboration(comparisons),
        SBMV_VALIDATION: (
            None
            if id_candidate or sbmv_result is None
            else _outcome(SBMV_VALIDATION, sbmv_result.passed, sbmv_result.detail())
        ),
    }
    applicable: list[EvaluatedConstraint] = []
    skipped: list[str] = []
    for cid in CONSTRAINT_ORDER:
        search_eff, id_eff = _EFFECTS[cid]
        effect = id_eff if id_candidate else search_eff
        outcome = computed[cid]
        if outcome is None or effect is None:
            skipped.append(cid)
            continue
        applicable.append(EvaluatedConstraint(outcome, effect))
    return tuple(applicable), tuple(skipped)


#: Shortest title (in tokens) whose verbatim occurrence inside the other title counts as
#: containment for :func:`title_contained`.
CONTAINED_TITLE_MIN_TOKENS: Final = 4


def title_contained(entry: WorkView, cand: WorkView) -> bool:
    """``title.contained@1``: a title key of one side occurs, token for token, inside a title key
    of the other, and the shorter title has at least :data:`CONTAINED_TITLE_MIN_TOKENS` tokens.
    A reference whose title absorbed the author list or a series name ("Moshkov, ... . On
    partial covers, reducts and decision rules") still names the record's work."""
    for a in entry.title_keys:
        for b in cand.title_keys:
            short, long = (a, b) if len(a) <= len(b) else (b, a)
            if len(short.split()) < CONTAINED_TITLE_MIN_TOKENS:
                continue
            if f" {short} " in f" {long} ":
                return True
    return False


def _number_tokens(key: str) -> tuple[str, ...]:
    """The digit runs of a title key, sorted (``su4`` and ``su 4`` both give ``("4",)``)."""
    runs: list[str] = []
    current = ""
    for ch in key:
        if ch.isdigit():
            current += ch
        elif current:
            runs.append(current.lstrip("0") or "0")
            current = ""
    if current:
        runs.append(current.lstrip("0") or "0")
    return tuple(sorted(runs))


def title_numbers_differ(entry: WorkView, cand: WorkView) -> bool:
    """``title.numbers@1``: both titles carry numbers (an issue, a part, a survey wave, a year)
    and no title key of the record has the entry's numbers (the digit runs, compared as sorted
    lists). "NIST time and frequency bulletin,
    no. 658" and "... no. 659" are two works of a series, whatever their title similarity."""
    if not entry.title_keys:
        return False
    mine = _number_tokens(entry.title_keys[0])
    if not mine:
        return False
    theirs = [_number_tokens(k) for k in cand.title_keys]
    numbered = [t for t in theirs if t]
    return bool(numbered) and all(t != mine for t in numbered)


def _locator(value: str | None) -> str | None:
    if value is None:
        return None
    digits = "".join(ch for ch in value if not ch.isspace()).lstrip("0").casefold()
    return digits or None


def _page_span(view: WorkView) -> tuple[int, int] | None:
    p = view.pages
    if p is None or p.kind not in ("range", "single") or p.first is None:
        return None
    last = p.last if p.last is not None else p.first
    if not (p.first.isdigit() and last.isdigit()):
        return None
    return int(p.first), int(last)


def _pages_disjoint(entry: WorkView, cand: WorkView) -> bool:
    """Both page spans are numeric and share no page."""
    a, b = _page_span(entry), _page_span(cand)
    return a is not None and b is not None and (a[1] < b[0] or b[1] < a[0])


def locators_conflict(entry: WorkView, cand: WorkView) -> bool:
    """``locator.conflict@1``: the record sits elsewhere in the serial: its pages share no page
    with the entry's **and** its volume or its issue differs too. Recurring items of a journal
    ("Book reviews", "Abstracts", "Editorial") share title, author and year across issues; such
    a record is another item of the series (or the entry's locators are wrong), so it is not
    presented as the cited work. A single differing locator stays a correctable difference."""
    if compare_pages(entry, cand)[0] != "diff" or not _pages_disjoint(entry, cand):
        return False
    pairs = ((entry.volume, cand.volume), (entry.issue, cand.issue))
    return any(
        _locator(a) is not None and _locator(b) is not None and _locator(a) != _locator(b) for a, b in pairs
    )


def resolves_to_other_work(entry: WorkView, cand: WorkView, cfg: MatchingConfig) -> bool:
    """``id.resolves_to_other_work`` (section 2.2): the resolved record is another work when its
    title similarity is below ``title_similar`` **and** either no author family overlaps or the
    year gap exceeds ``year_tolerance``. It needs the entry title, and the authors or the year,
    at confidence >= HIGH; otherwise it does not hold (the signal is not emitted).

    It never holds when one title contains the other (:func:`title_contained`): the record then
    names the cited work and only the entry's title field is malformed."""
    if not entry.title_keys or not _high(entry.title_confidence):
        return False
    if not titles_comparable(entry, cand):
        # ``match.script@1``: a translated title says nothing about the work
        return False
    best = title_similarity(entry, cand)
    if best is None or best[0] >= cfg.title_similar:
        return False
    if title_contained(entry, cand):
        return False
    authors_usable = (
        bool(entry.author_families)
        and bool(cand.author_families)
        and _high(entry.authors_confidence)
        and names_comparable_views(entry, cand)
    )
    gap = year_gap(entry, cand)
    year_usable = gap is not None and _high(entry.year_confidence)
    no_overlap = (
        authors_usable
        and family_overlap(entry.author_families, cand.author_families, families_may_agree) == 0
    )
    year_far = year_usable and gap is not None and gap > cfg.year_tolerance
    return no_overlap or year_far


def identifier_type_of_key(key: str) -> IdentifierType:
    """The identifier type of a clustering key (``doi:...`` -> DOI)."""
    return IdentifierType(key.split(":", 1)[0])
