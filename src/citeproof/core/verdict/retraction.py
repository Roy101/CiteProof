"""Retraction status synthesis (VERIFICATION_PROTOCOL.md section 15, ``retraction.status@1``).

Combines Crossref ``updated-by``, the local Retraction Watch dataset, OpenAlex
``is_retracted``/``is_pulled``/``pull_notice_works`` (and, when configured, PubMed / Europe PMC
notices) into a :class:`~citeproof.model.verdict.RetractionReport`. The status is orthogonal to
the verdict and never changes it. The protocol never asserts "not retracted": the negative
answer is ``none_found`` ("none found in these sources as of this snapshot", with the sources
listed), and when no source answered the status is ``not_checked``.

**Subject** (section 15.1). The identifier keys (``doi:<doi>``, ``pmid:<pmid>``) of the work the
entry cites, chosen by the policy (:func:`subject_keys`). A record is about the subject when one
of its DOIs or its PMID is a subject key.

**Algorithm.**

1. Collect the subject records' :class:`~citeproof.model.provider.UpdateNotice`\\ s (the providers
   already map Crossref ``type``, Retraction Watch ``RetractionNature`` and OpenAlex
   ``link_type`` to :class:`~citeproof.model.enums.UpdateType`).
2. De-duplicate by ``(type, notice_doi or record_id, source)`` (the copy with the smallest
   evidence id is kept) and sort by ``update_sort_key``. Crossref's ``retraction-watch`` source
   and the Retraction Watch dataset share the source name, so the same notice is counted once.
3. Direction: Crossref ``update-to`` entries are mapped to relations, never to notices, so a
   record that *points at* its notices (the Surgisphere case) or a notice that points at the
   paper it updates never receives a status from them. A cited notice is visible as
   ``work_kind = notice``.
4. Rank: ``retraction`` 6, ``removal`` 5, ``withdrawal`` 4, ``partial_retraction`` 3,
   ``expression_of_concern`` 2, ``correction`` = ``erratum`` 1. ``new_version`` and ``other``
   are kept as notices but set no status.
5. Reinstatement: a ``reinstatement`` notice dated later than every notice of rank >= 3 gives
   ``reinstated``; if any of those dates is missing or the dates cannot be ordered at their
   common precision, the status is ``ambiguous`` (``reinstatement_order_unknown``). A
   reinstatement without any ranked notice is ``ambiguous`` (``reinstatement_without_notice``).
6. Status: the class of the highest-ranked notice.
7. Label disagreement: two different types for the same notice DOI keep the higher rank and
   record ``label_disagreement:<doi>``.
8. Flags without notices: ``is_retracted`` -> ``retracted`` with a synthesized ``openalex``
   notice; ``is_pulled`` without ``is_retracted`` -> ``ambiguous`` (``pulled_without_notice``);
   a registry title stamp only -> ``ambiguous`` (``title_stamp_only``). Refinement: an
   ``is_retracted`` flag next to notices none of which is of rank >= 3 means the sources
   disagree about the direction (rule A11), so the status is ``ambiguous``
   (``is_retracted_without_retraction_notice``).
9. Nothing found: ``none_found`` when at least one source answered, else ``not_checked``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from citeproof.core.normalize.titles import TitleSource, normalize_title
from citeproof.model.enums import IdentifierType, Outcome, RetractionStatus, UpdateType
from citeproof.model.provider import LookupResult, ProviderRecord, UpdateNotice, update_sort_key
from citeproof.model.record import DateParts
from citeproof.model.verdict import RetractionReport

__all__ = [
    "RANK",
    "RETRACTION_RULE",
    "RETRACTION_SOURCES",
    "STATUS_OF",
    "compare_dates",
    "not_checked",
    "record_subject_keys",
    "source_outcomes",
    "subject_keys",
    "synthesize",
]

RETRACTION_RULE: Final = "retraction.status@1"

#: Sources whose answers feed the retraction status (section 15.2; PubMed / Europe PMC when
#: configured).
RETRACTION_SOURCES: Final[tuple[str, ...]] = (
    "crossref",
    "europepmc",
    "openalex",
    "pubmed",
    "retraction_watch",
)

#: Step 4: rank of each notice type; types not listed set no status.
RANK: Final[Mapping[UpdateType, int]] = {
    UpdateType.RETRACTION: 6,
    UpdateType.REMOVAL: 5,
    UpdateType.WITHDRAWAL: 4,
    UpdateType.PARTIAL_RETRACTION: 3,
    UpdateType.EXPRESSION_OF_CONCERN: 2,
    UpdateType.CORRECTION: 1,
    UpdateType.ERRATUM: 1,
}

#: Step 6: status of the highest-ranked notice.
STATUS_OF: Final[Mapping[UpdateType, RetractionStatus]] = {
    UpdateType.RETRACTION: RetractionStatus.RETRACTED,
    UpdateType.REMOVAL: RetractionStatus.REMOVED,
    UpdateType.WITHDRAWAL: RetractionStatus.WITHDRAWN,
    UpdateType.PARTIAL_RETRACTION: RetractionStatus.PARTIALLY_RETRACTED,
    UpdateType.EXPRESSION_OF_CONCERN: RetractionStatus.EXPRESSION_OF_CONCERN,
    UpdateType.CORRECTION: RetractionStatus.CORRECTED,
    UpdateType.ERRATUM: RetractionStatus.CORRECTED,
}

_RETRACTION_CLASS: Final = 3
_ANSWERED: Final = (Outcome.FOUND, Outcome.NOT_FOUND)


def not_checked() -> RetractionReport:
    """The report when there is no subject (section 15.1)."""
    return RetractionReport(status=RetractionStatus.NOT_CHECKED)


def record_subject_keys(record: ProviderRecord) -> tuple[str, ...]:
    """The DOI and PMID keys of one record (an arXiv DOI keeps its ``doi:`` form here, because
    retraction sources are keyed on DOIs)."""
    keys: set[str] = set()
    ids = record.identifiers
    if ids.doi:
        keys.add(f"doi:{ids.doi}")
    if ids.pmid:
        keys.add(f"pmid:{ids.pmid}")
    return tuple(sorted(keys))


def subject_keys(records: Iterable[ProviderRecord]) -> tuple[str, ...]:
    """The subject: every DOI and PMID key of the given records (the subject work's cluster)."""
    return tuple(sorted({k for r in records for k in record_subject_keys(r)}))


def _lookup_key(lk: LookupResult) -> str | None:
    ident = lk.query.identifier
    if ident is None or ident.type not in (IdentifierType.DOI, IdentifierType.PMID):
        return None
    return f"{ident.type.value}:{ident.value}"


def source_outcomes(
    lookups: Sequence[LookupResult], subject: Sequence[str], sources: Sequence[str] = RETRACTION_SOURCES
) -> dict[str, Outcome]:
    """Per retraction source: ``found``/``not_found`` when one of its calls answered about the
    subject (an identifier lookup of a subject key, or any call that returned a subject
    record), ``unavailable`` when such calls exist and none answered. Sources never asked
    about the subject are absent."""
    wanted = set(subject)
    out: dict[str, Outcome] = {}
    for provider in sorted(set(sources)):
        relevant: list[LookupResult] = []
        for lk in lookups:
            if lk.provider != provider:
                continue
            about = _lookup_key(lk) in wanted or any(set(record_subject_keys(r)) & wanted for r in lk.records)
            if about:
                relevant.append(lk)
        if not relevant:
            continue
        if any(lk.outcome is Outcome.FOUND for lk in relevant):
            out[provider] = Outcome.FOUND
        elif any(lk.outcome is Outcome.NOT_FOUND for lk in relevant):
            out[provider] = Outcome.NOT_FOUND
        else:
            out[provider] = Outcome.UNAVAILABLE
    return out


def compare_dates(a: DateParts | None, b: DateParts | None) -> int | None:
    """``-1``/``0``/``1`` comparing two dates at their common precision, ``None`` when either is
    missing or they are equal at the common precision but differ in precision (unordered)."""
    if a is None or b is None:
        return None
    pa = (a.year, a.month, a.day)
    pb = (b.year, b.month, b.day)
    for x, y in zip(pa, pb, strict=True):
        if x is None or y is None:
            return None if x != y else 0
        if x != y:
            return -1 if x < y else 1
    return 0


def _dedupe(notices: Iterable[UpdateNotice]) -> tuple[UpdateNotice, ...]:
    chosen: dict[tuple[str, str, str], UpdateNotice] = {}
    for n in sorted(notices, key=lambda u: (update_sort_key(u), u.evidence.evidence_id)):
        key = (n.type.value, n.notice_doi or n.record_id or "", n.source)
        chosen.setdefault(key, n)
    return tuple(sorted(chosen.values(), key=lambda u: (update_sort_key(u), u.evidence.evidence_id)))


def _label_disagreements(notices: Sequence[UpdateNotice]) -> tuple[str, ...]:
    types: dict[str, set[UpdateType]] = {}
    for n in notices:
        if n.notice_doi and n.type in RANK:
            types.setdefault(n.notice_doi, set()).add(n.type)
    return tuple(f"label_disagreement:{doi}" for doi in sorted(types) if len(types[doi]) > 1)


def _stamps(records: Iterable[ProviderRecord]) -> tuple[str, ...]:
    out: set[str] = set()
    for r in records:
        if r.title:
            out.update(normalize_title(r.title, TitleSource.MARKUP).stamps)
    return tuple(sorted(out))


def _reinstated(notices: Sequence[UpdateNotice]) -> bool | None:
    """``True``: a reinstatement is later than every notice of rank >= 3; ``False``: none is;
    ``None``: the order cannot be decided."""
    reinst = [n for n in notices if n.type is UpdateType.REINSTATEMENT]
    serious = [n for n in notices if RANK.get(n.type, 0) >= _RETRACTION_CLASS]
    undecided = False
    for r in reinst:
        later_than_all = True
        for s in serious:
            c = compare_dates(r.date, s.date)
            if c is None:
                undecided = True
                later_than_all = False
                break
            if c <= 0:
                later_than_all = False
                break
        if later_than_all:
            return True
    return None if undecided else False


def synthesize(
    subject: Sequence[str],
    records: Sequence[ProviderRecord],
    sources: Mapping[str, Outcome],
) -> RetractionReport:
    """``retraction.status@1`` for one subject (see the module docstring).

    ``records`` may contain records of other works: only those about the subject are read.
    ``sources`` is :func:`source_outcomes` (which source answered about the subject)."""
    if not subject:
        return not_checked()
    wanted = set(subject)
    about = [r for r in records if set(record_subject_keys(r)) & wanted]
    notices = _dedupe(n for r in about for n in r.updates)
    checked = {p for p, o in sources.items() if o in _ANSWERED}
    checked.update(r.provider for r in about if r.provider in RETRACTION_SOURCES)
    unavailable = {p for p, o in sources.items() if o is Outcome.UNAVAILABLE} - checked
    flagged = [r for r in about if "is_retracted" in r.flags]
    pulled = [r for r in about if "is_pulled" in r.flags]

    ambiguity: list[str] = list(_label_disagreements(notices))
    ranked = [n for n in notices if n.type in RANK]
    has_reinstatement = any(n.type is UpdateType.REINSTATEMENT for n in notices)
    status: RetractionStatus
    if ranked:
        top = max(ranked, key=lambda n: (RANK[n.type], n.type.value))
        status = STATUS_OF[top.type]
        if has_reinstatement and RANK[top.type] >= _RETRACTION_CLASS:
            order = _reinstated(notices)
            if order is None:
                status = RetractionStatus.AMBIGUOUS
                ambiguity.append("reinstatement_order_unknown")
            elif order:
                status = RetractionStatus.REINSTATED
        if flagged and RANK[top.type] < _RETRACTION_CLASS:
            status = RetractionStatus.AMBIGUOUS
            ambiguity.append("is_retracted_without_retraction_notice")
    elif has_reinstatement:
        status = RetractionStatus.AMBIGUOUS
        ambiguity.append("reinstatement_without_notice")
    elif flagged:
        status = RetractionStatus.RETRACTED
        first = sorted(flagged, key=lambda r: (r.provider, r.provider_record_id))[0]
        synthesized = UpdateNotice(
            type=UpdateType.RETRACTION,
            source="openalex" if first.provider == "openalex" else first.provider,
            record_id=first.provider_record_id,
            evidence=first.evidence,
        )
        notices = _dedupe((*notices, synthesized))
    elif pulled:
        status = RetractionStatus.AMBIGUOUS
        ambiguity.append("pulled_without_notice")
    elif _stamps(about):
        status = RetractionStatus.AMBIGUOUS
        ambiguity.append("title_stamp_only")
    elif checked:
        status = RetractionStatus.NONE_FOUND
    else:
        status = RetractionStatus.NOT_CHECKED
    return RetractionReport(
        status=status,
        notices=notices,
        sources_checked=tuple(sorted(checked)),
        sources_unavailable=tuple(sorted(unavailable)),
        ambiguity=";".join(sorted(set(ambiguity))) or None,
    )
