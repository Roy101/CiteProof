"""/runs/{rid}/stats, /metrics and /metrics/{key}: bibliography statistics and their definitions.

* ``GET /runs/{rid}/stats`` lists the :class:`~citeproof.model.metrics.MetricValue` records of a
  run, sorted by metric, population and stratum. Filters: ``?metric=`` (a metric key),
  ``?population=original_entries|unique_publications`` and ``?stratum=`` (a stratum such as
  ``article/journal``); ``?total=true`` keeps only the overall values. Ratios are exact:
  numerator, denominator and a decimal string rounded half to even; subjects whose value is
  unknown are counted in ``excluded_unknown`` and never silently dropped.
* ``GET /metrics`` lists every metric definition (docs/STATISTICS.md): what is counted, out of
  what, for which subjects, how missing data is treated and which populations it covers.
* ``GET /metrics/{key}`` is one definition.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.api.app import DEFAULT_LIMIT, get_services, json_response, paginate
from citeproof.errors import UsageError
from citeproof.model.enums import Population
from citeproof.pipeline.service_impl import LocalServices, NotFoundError
from citeproof.pipeline.stages.stats import load_metric_definitions

__all__ = ["router"]

router = APIRouter(tags=["stats"])


def _population(value: str | None) -> Population | None:
    if value is None or not value.strip():
        return None
    try:
        return Population(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown population {value!r} (use one of: {', '.join(p.value for p in Population)})"
        ) from None


@router.get("/runs/{run_id}/stats")
def list_stats(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    metric: Annotated[str | None, Query(max_length=100)] = None,
    population: str | None = None,
    stratum: Annotated[str | None, Query(max_length=200)] = None,
    total: Annotated[bool, Query(description="Only the overall values (no strata).")] = False,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Metric values of a run."""
    wanted_population = _population(population)
    key = metric.strip().lower() if metric and metric.strip() else None
    if key is not None and key not in {d.key for d in load_metric_definitions()}:
        raise NotFoundError(f"there is no metric {metric!r}: GET /metrics lists them")
    wanted_stratum = stratum.strip() if stratum and stratum.strip() else None
    items = [
        m
        for m in services.runs.report(run_id).result.metrics
        if (key is None or m.key == key)
        and (wanted_population is None or m.population is wanted_population)
        and (wanted_stratum is None or m.stratum == wanted_stratum)
        and (not total or m.stratum == "")
    ]
    scope = (
        f"stats:{run_id}:{key or ''}:{wanted_population.value if wanted_population else ''}:"
        f"{wanted_stratum or ''}:{total}"
    )
    return paginate(
        items, key=lambda m: (m.key, m.population.value, m.stratum), scope=scope, cursor=cursor, limit=limit
    )


@router.get("/metrics")
def list_metrics(cursor: str | None = None, limit: Annotated[int, Query()] = DEFAULT_LIMIT) -> Response:
    """Every metric definition, sorted by key."""
    return paginate(
        list(load_metric_definitions()), key=lambda d: (d.key,), scope="metrics", cursor=cursor, limit=limit
    )


@router.get("/metrics/{key}")
def get_metric(key: str) -> Response:
    """One metric definition."""
    wanted = key.strip().lower()
    for definition in load_metric_definitions():
        if definition.key == wanted:
            return json_response(definition)
    raise NotFoundError(f"there is no metric {key!r}: GET /metrics lists them")
