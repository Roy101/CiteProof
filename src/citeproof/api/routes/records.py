"""/runs/{rid}/records and /runs/{rid}/records/{record_id}: references with their verdicts.

The list is in result order (input artifact, then position in it) and can be filtered by
verdict (``?verdict=LIKELY_FABRICATED,ID_POINTS_ELSEWHERE``) and by a case-insensitive text
search (``?q=``) over the citation key, printed label, title, DOI and author family names. The
detail is the :class:`~citeproof.model.record.BibRecord`, its
:class:`~citeproof.model.verdict.VerificationResult`, the field-by-field comparison with the
best matching registry record, and the issues and corrections of that reference.
"""

from __future__ import annotations

from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.api.app import DEFAULT_LIMIT, get_services, json_response, paginate
from citeproof.errors import UsageError
from citeproof.model.base import CPModel
from citeproof.model.correction import Correction
from citeproof.model.enums import RecordSourceFormat, RetractionStatus, Severity, Verdict
from citeproof.model.issue import Issue
from citeproof.model.location import SourceLocation
from citeproof.model.matching import FieldComparison
from citeproof.model.record import BibRecord
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.service_impl import LocalServices, NotFoundError

__all__ = ["RecordDetail", "RecordView", "parse_verdicts", "router"]

router = APIRouter(tags=["records"])


class RecordView(CPModel):
    """One reference in the record list."""

    record_id: str
    key: str | None = None
    label: str | None = None
    entry_type: str
    source_format: RecordSourceFormat
    title: str | None = None
    year: int | None = None
    doi: str | None = None
    location: SourceLocation
    verdict: Verdict | None = None
    retraction: RetractionStatus | None = None
    issues: int
    issues_by_severity: dict[str, int]


class RecordDetail(CPModel):
    record: BibRecord
    verification: VerificationResult | None = None
    field_comparison: tuple[FieldComparison, ...] = ()
    issues: tuple[Issue, ...] = ()
    corrections: tuple[Correction, ...] = ()


def parse_verdicts(value: str | None) -> frozenset[Verdict] | None:
    """The verdicts of a ``verdict=`` filter (comma separated, case-insensitive)."""
    if value is None or not value.strip():
        return None
    wanted: set[Verdict] = set()
    for part in value.split(","):
        name = part.strip().upper()
        if not name:
            continue
        try:
            wanted.add(Verdict(name))
        except ValueError:
            raise UsageError(
                f"unknown verdict {part.strip()!r} (use one of: {', '.join(v.value for v in Verdict)})"
            ) from None
    return frozenset(wanted)


def _title(record: BibRecord) -> str | None:
    fv = record.fields.get("title") or record.inherited.get("title")
    if fv is None:
        return None
    return fv.value if fv.value is not None else fv.raw


def _search_text(record: BibRecord) -> str:
    parts = [record.key or "", record.label or "", _title(record) or "", record.identifiers.doi or ""]
    parts.extend(p.family or p.literal or p.raw for p in record.authors)
    return "\n".join(parts).casefold()


@router.get("/runs/{run_id}/records")
def list_records(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    verdict: Annotated[str | None, Query(description="Comma-separated verdicts.")] = None,
    q: Annotated[str | None, Query(max_length=200, description="Text search.")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """References of a run with their verdicts."""
    wanted = parse_verdicts(verdict)
    needle = (q or "").strip().casefold()
    result = services.runs.report(run_id).result
    by_record = {v.record_id: v for v in result.verifications}
    issue_counts: dict[str, Counter[str]] = {}
    for issue in result.issues:
        if issue.record_id is not None:
            issue_counts.setdefault(issue.record_id, Counter())[issue.severity.value] += 1
    views: list[RecordView] = []
    for record in result.records:
        ver = by_record.get(record.record_id)
        if wanted is not None and (ver is None or ver.verdict not in wanted):
            continue
        if needle and needle not in _search_text(record):
            continue
        counts = issue_counts.get(record.record_id, Counter())
        views.append(
            RecordView(
                record_id=record.record_id,
                key=record.key,
                label=record.label,
                entry_type=record.entry_type,
                source_format=record.source_format,
                title=_title(record),
                year=record.issued.year if record.issued is not None else None,
                doi=record.identifiers.doi,
                location=record.location,
                verdict=ver.verdict if ver is not None else None,
                retraction=ver.retraction.status if ver is not None else None,
                issues=sum(counts.values()),
                issues_by_severity={s.value: counts[s.value] for s in Severity if counts[s.value]},
            )
        )
    order = {r.record_id: (r.artifact_id, r.ordinal) for r in result.records}
    scope = f"records:{run_id}:{','.join(sorted(v.value for v in wanted)) if wanted else ''}:{needle}"
    return paginate(views, key=lambda v: order[v.record_id], scope=scope, cursor=cursor, limit=limit)


@router.get("/runs/{run_id}/records/{record_id}")
def get_record(
    run_id: str, record_id: str, services: Annotated[LocalServices, Depends(get_services)]
) -> Response:
    """One reference: record, verification, field comparison, issues and corrections."""
    result = services.runs.report(run_id).result
    record = next((r for r in result.records if r.record_id == record_id), None)
    if record is None:
        raise NotFoundError(f"run {run_id} has no record {record_id}")
    ver = next((v for v in result.verifications if v.record_id == record_id), None)
    comparison = ver.best_match.comparisons if ver is not None and ver.best_match is not None else ()
    return json_response(
        RecordDetail(
            record=record,
            verification=ver,
            field_comparison=comparison,
            issues=tuple(i for i in result.issues if i.record_id == record_id),
            corrections=tuple(c for c in result.corrections if c.record_id == record_id),
        )
    )
