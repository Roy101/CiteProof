"""/runs/{rid}/issues with filters: severity, rule, category, baseline state and suppression.

Issues are listed in result order (location, then rule, then fingerprints). Filters:

* ``severity``: ``error``, ``warning`` or ``info``;
* ``rule``: a rule id such as ``CP-SYN-004``;
* ``category``: a rule category such as ``integrity`` or ``coverage``;
* ``baseline_state``: ``new``, ``unchanged``, ``updated`` or ``absent``;
* ``suppressed``: ``true`` lists only issues with an accepted suppression, ``false`` only the
  others.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.api.app import DEFAULT_LIMIT, get_services, paginate
from citeproof.errors import UsageError
from citeproof.model.enums import BaselineState, RuleCategory, SuppressionStatus
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.pipeline.service_impl import LocalServices

__all__ = ["is_suppressed", "router"]

router = APIRouter(tags=["issues"])


def is_suppressed(issue: Issue) -> bool:
    """Whether an accepted suppression applies to the issue."""
    return any(s.status is SuppressionStatus.ACCEPTED for s in issue.suppressions or ())


def _category(value: str | None) -> RuleCategory | None:
    if value is None or not value.strip():
        return None
    try:
        return RuleCategory(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown category {value!r} (use one of: {', '.join(c.value for c in RuleCategory)})"
        ) from None


def _baseline_state(value: str | None) -> BaselineState | None:
    if value is None or not value.strip():
        return None
    try:
        return BaselineState(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown baseline state {value!r} (use one of: {', '.join(b.value for b in BaselineState)})"
        ) from None


@router.get("/runs/{run_id}/issues")
def list_issues(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    severity: str | None = None,
    rule: str | None = None,
    category: str | None = None,
    baseline_state: str | None = None,
    suppressed: bool | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Issues of a run, filtered."""
    wanted_category = _category(category)
    wanted_state = _baseline_state(baseline_state)
    rule_id = rule.strip() if rule and rule.strip() else None
    level = severity.strip() if severity and severity.strip() else None
    issues = [
        i
        for i in services.runs.issues(run_id, severity=level, rule=rule_id)
        if (wanted_category is None or i.category is wanted_category)
        and (wanted_state is None or i.baseline_state is wanted_state)
        and (suppressed is None or is_suppressed(i) is suppressed)
    ]
    scope = (
        f"issues:{run_id}:{(level or '').lower()}:{rule_id or ''}:"
        f"{wanted_category.value if wanted_category else ''}:"
        f"{wanted_state.value if wanted_state else ''}:{suppressed}"
    )
    return paginate(issues, key=issue_sort_key, scope=scope, cursor=cursor, limit=limit)
