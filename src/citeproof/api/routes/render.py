"""/runs/{rid}/render and /runs/{rid}/render/comparisons: rendered style and style comparisons.

* ``GET /runs/{rid}/render`` is the style of the run (with the content hash of the style file
  actually used), every :class:`~citeproof.model.render.RenderResult` (engine, version, status,
  rendered entries and engine findings; a missing engine is reported as ``unavailable`` with
  its reason, never substituted) and summary counts of the style comparisons.
* ``GET /runs/{rid}/render/comparisons`` lists the
  :class:`~citeproof.model.render.StyleComparison` records: the expected rendering of each
  linked reference compared token by token with the reference list of the manuscript. Filters:
  ``?level=strict|loose``, ``?key=`` and ``?differs=true`` (only comparisons with at least one
  token that differs).

A ``.bst`` rendering always comes from BibTeX itself, a CSL rendering from a CSL processor; one
is never presented as the other.
"""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.api.app import DEFAULT_LIMIT, get_services, json_response, paginate
from citeproof.errors import UsageError
from citeproof.model.base import CPModel
from citeproof.model.document import StyleRef
from citeproof.model.render import RenderResult, StyleComparison
from citeproof.pipeline.service_impl import LocalServices

__all__ = ["ComparisonSummary", "RenderView", "differs", "router"]

router = APIRouter(tags=["render"])

_LEVELS: Final = ("loose", "strict")


class ComparisonSummary(CPModel):
    total: int
    by_level: dict[str, int]
    differing: dict[str, int]


class RenderView(CPModel):
    run_id: str
    rendered: bool
    style: StyleRef | None = None
    renders: tuple[RenderResult, ...] = ()
    comparisons: ComparisonSummary


def differs(comparison: StyleComparison) -> bool:
    """Whether the expected and the actual rendering differ in at least one token."""
    return any(op.op != "equal" for op in comparison.ops) or comparison.expected != comparison.actual


@router.get("/runs/{run_id}/render")
def get_render(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The rendered style of a run and a summary of the style comparisons."""
    report = services.runs.report(run_id)
    result = report.result
    comparisons = result.style_comparisons
    levels = Counter(c.level for c in comparisons)
    differing = Counter(c.level for c in comparisons if differs(c))
    return json_response(
        RenderView(
            run_id=run_id,
            rendered="render" in report.manifest.stages_run,
            style=report.manifest.style,
            renders=result.renders,
            comparisons=ComparisonSummary(
                total=len(comparisons),
                by_level={lv: levels.get(lv, 0) for lv in _LEVELS},
                differing={lv: differing.get(lv, 0) for lv in _LEVELS},
            ),
        )
    )


@router.get("/runs/{run_id}/render/comparisons")
def list_comparisons(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    level: str | None = None,
    key: Annotated[str | None, Query(max_length=300)] = None,
    differs_only: Annotated[bool, Query(alias="differs")] = False,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Style comparisons of a run (expected rendering against the manuscript's reference list)."""
    wanted = level.strip().lower() if level and level.strip() else None
    if wanted is not None and wanted not in _LEVELS:
        raise UsageError(f"unknown level {level!r} (use 'strict' or 'loose')")
    needle = (key or "").strip().casefold()
    items = [
        c
        for c in services.runs.report(run_id).result.style_comparisons
        if (wanted is None or c.level == wanted)
        and (not needle or (c.key is not None and c.key.casefold() == needle))
        and (not differs_only or differs(c))
    ]
    scope = f"comparisons:{run_id}:{wanted or ''}:{needle}:{differs_only}"
    return paginate(
        items,
        key=lambda c: (c.expected_record_id, c.actual_record_id, c.level),
        scope=scope,
        cursor=cursor,
        limit=limit,
    )
