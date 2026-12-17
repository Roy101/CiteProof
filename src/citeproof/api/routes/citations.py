"""/runs/{rid}/citations and /runs/{rid}/citations/coverage: citations and the coverage matrix.

* ``GET /runs/{rid}/citations`` lists the citation occurrences found in the manuscript
  (``\\cite`` commands, ``.aux``/``.bcf`` entries, hyperref links and citation patterns of
  PDF text) in document order. Filters: ``?key=`` (a cited key, case-insensitive),
  ``?record_id=`` (occurrences that resolve to a reference), ``?via=`` (how it was found) and
  ``?resolved=false`` (occurrences that resolve to no reference).
* ``GET /runs/{rid}/citations/coverage`` is the cited-versus-listed matrix: one row per
  reference with the number of citations and where they are (line or PDF page), the
  references that are never cited, and the cited keys that are missing from the bibliography,
  each with its locations. ``uncited`` and ``missing`` follow the coverage findings of the run
  (``CP-COV-002`` and ``CP-COV-001``), so suppressed findings are marked as such; nothing is
  ever removed from the bibliography.

Without a manuscript (only a ``.bib`` was checked), coverage cannot be judged:
``has_manuscript`` is false and no reference is reported as uncited.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.api.app import DEFAULT_LIMIT, get_services, json_response, paginate
from citeproof.errors import UsageError
from citeproof.model.base import CPModel
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.enums import CitationVia, InputRole, RecordSourceFormat, SuppressionStatus
from citeproof.model.issue import Issue
from citeproof.model.location import SourceLocation
from citeproof.pipeline.service_impl import LocalServices

__all__ = ["RULE_MISSING", "RULE_UNCITED", "CoverageRow", "CoverageView", "MissingKey", "router"]

router = APIRouter(tags=["citations"])

#: Coverage rules: a cited key without an entry, and an entry that is never cited.
RULE_MISSING: Final = "CP-COV-001"
RULE_UNCITED: Final = "CP-COV-002"
#: Most locations listed per row (the count is always complete).
MAX_LOCATIONS: Final = 200


class CoverageRow(CPModel):
    """One reference of the bibliography (or of a reference list) and its citations."""

    record_id: str
    key: str | None = None
    label: str | None = None
    source_format: RecordSourceFormat
    listed_at: SourceLocation
    citations: int
    cited_at: tuple[SourceLocation, ...] = ()
    uncited: bool = False
    uncited_suppressed: bool = False


class MissingKey(CPModel):
    """A cited key (or printed label) that resolves to no reference."""

    key: str
    citations: int
    locations: tuple[SourceLocation, ...] = ()
    suppressed: bool = False


class CoverageView(CPModel):
    run_id: str
    has_manuscript: bool
    occurrences: int
    counts: dict[str, int]
    rows: tuple[CoverageRow, ...] = ()
    uncited: tuple[str, ...] = ()
    missing: tuple[MissingKey, ...] = ()


def _via(value: str | None) -> CitationVia | None:
    if value is None or not value.strip():
        return None
    try:
        return CitationVia(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown source {value!r} (use one of: {', '.join(v.value for v in CitationVia)})"
        ) from None


def _suppressed(issue: Issue) -> bool:
    return any(s.status is SuppressionStatus.ACCEPTED for s in issue.suppressions or ())


@router.get("/runs/{run_id}/citations")
def list_citations(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    key: Annotated[str | None, Query(max_length=300)] = None,
    record_id: Annotated[str | None, Query(max_length=100)] = None,
    via: str | None = None,
    resolved: bool | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Citation occurrences of a run, in document order."""
    wanted_via = _via(via)
    needle = (key or "").strip().casefold()
    target = (record_id or "").strip()
    items = [
        c
        for c in services.runs.report(run_id).result.citations
        if (wanted_via is None or c.via is wanted_via)
        and (not needle or any(k.casefold() == needle for k in (*c.keys, *c.labels)))
        and (not target or target in c.resolved_record_ids)
        and (resolved is None or bool(c.resolved_record_ids) is resolved)
    ]
    scope = f"citations:{run_id}:{needle}:{target}:{wanted_via.value if wanted_via else ''}:{resolved}"
    return paginate(
        items, key=lambda c: occurrence_sort_key(c.occurrence_id), scope=scope, cursor=cursor, limit=limit
    )


def _occurrences_by_record(citations: tuple[CitationOccurrence, ...]) -> dict[str, list[CitationOccurrence]]:
    out: dict[str, list[CitationOccurrence]] = defaultdict(list)
    for c in citations:
        for rid in dict.fromkeys(c.resolved_record_ids):
            out[rid].append(c)
    return out


@router.get("/runs/{run_id}/citations/coverage")
def get_coverage(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The cited-versus-listed matrix with the uncited references and the missing keys."""
    report = services.runs.report(run_id)
    result = report.result
    has_manuscript = bool(result.citations) or any(
        a.role is InputRole.MANUSCRIPT for a in report.manifest.inputs
    )
    by_record = _occurrences_by_record(result.citations)
    uncited: dict[str, bool] = {}
    missing: dict[str, list[Issue]] = {}
    for issue in result.issues:
        if issue.rule_id == RULE_UNCITED and issue.record_id is not None:
            uncited[issue.record_id] = uncited.get(issue.record_id, True) and _suppressed(issue)
        elif issue.rule_id == RULE_MISSING:
            name = issue.key or issue.original or issue.message
            missing.setdefault(name, []).append(issue)
    rows = []
    for record in result.records:
        cites = by_record.get(record.record_id, [])
        rows.append(
            CoverageRow(
                record_id=record.record_id,
                key=record.key,
                label=record.label,
                source_format=record.source_format,
                listed_at=record.location,
                citations=len(cites),
                cited_at=tuple(c.location for c in cites[:MAX_LOCATIONS]),
                uncited=record.record_id in uncited,
                uncited_suppressed=uncited.get(record.record_id, False),
            )
        )
    missing_rows = tuple(
        MissingKey(
            key=name,
            citations=len(issues),
            locations=tuple(i.location for i in issues[:MAX_LOCATIONS] if i.location is not None),
            suppressed=all(_suppressed(i) for i in issues),
        )
        for name, issues in sorted(missing.items())
    )
    uncited_keys = tuple(r.key or r.label or r.record_id for r in rows if r.uncited)
    counts = {
        "listed": len(rows),
        "cited": sum(1 for r in rows if r.citations),
        "uncited": len(uncited_keys),
        "missing": len(missing_rows),
    }
    return json_response(
        CoverageView(
            run_id=run_id,
            has_manuscript=has_manuscript,
            occurrences=len(result.citations),
            counts=counts,
            rows=tuple(rows),
            uncited=uncited_keys,
            missing=missing_rows,
        )
    )
