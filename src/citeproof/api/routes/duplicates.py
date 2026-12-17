"""/runs/{rid}/duplicates, /runs/{rid}/duplicates/{gid} and /runs/{rid}/migration-map.

* ``GET /runs/{rid}/duplicates`` lists the duplicate groups of a run (merge clusters, sorted by
  group id), optionally only the ``confirmed`` or the ``probable`` ones (``?class=``) or the
  groups that contain a citation key (``?key=``, compared case-insensitively).
* ``GET /runs/{rid}/duplicates/{gid}`` is one group together with the related-publication links
  that involve the group or one of its members, and the duplicate findings (``CP-DUP-*``) of its
  members.
* ``GET /runs/{rid}/migration-map`` is the run's key migration map (old citation key to the key
  of the canonical entry, chains flattened) and the proposed renames of identical keys on
  different publications. Both are proposals: no file is changed.

Related publications (preprint and published version, erratum, extended version) are links,
never merge groups, so they are not listed as groups.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.api.app import DEFAULT_LIMIT, get_services, json_response, paginate
from citeproof.errors import UsageError
from citeproof.model.base import CPModel
from citeproof.model.duplicates import DuplicateGroup, KeyMigrationMap, KeyRename, RelatedLink
from citeproof.model.enums import DuplicateClass
from citeproof.model.issue import Issue
from citeproof.pipeline.service_impl import LocalServices, NotFoundError

__all__ = ["DUPLICATE_RULE_PREFIX", "DuplicateGroupDetail", "MigrationMapView", "router"]

router = APIRouter(tags=["duplicates"])

#: Rule id prefix of the duplicate findings.
DUPLICATE_RULE_PREFIX: Final = "CP-DUP-"
_GROUP_CLASSES: Final = (DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE)


class DuplicateGroupDetail(CPModel):
    """One duplicate group with its related links and the duplicate findings of its members."""

    group: DuplicateGroup
    related_links: tuple[RelatedLink, ...] = ()
    issues: tuple[Issue, ...] = ()


class MigrationMapView(CPModel):
    """The key migration map (``None`` when the run proposes no migration) and the key renames."""

    migration_map: KeyMigrationMap | None = None
    key_renames: tuple[KeyRename, ...] = ()


def _group_class(value: str | None) -> DuplicateClass | None:
    if value is None or not value.strip():
        return None
    try:
        wanted = DuplicateClass(value.strip().lower())
    except ValueError:
        wanted = None
    if wanted not in _GROUP_CLASSES:
        raise UsageError(f"unknown group class {value!r} (use 'confirmed' or 'probable')")
    return wanted


@router.get("/runs/{run_id}/duplicates")
def list_duplicates(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    group_class: Annotated[str | None, Query(alias="class", description="confirmed or probable")] = None,
    key: Annotated[str | None, Query(max_length=200, description="Groups containing this key.")] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Duplicate groups of a run."""
    wanted = _group_class(group_class)
    needle = (key or "").strip().casefold()
    groups = [
        g
        for g in services.runs.report(run_id).result.duplicate_groups
        if (wanted is None or g.cls is wanted)
        and (not needle or any(m.key is not None and m.key.casefold() == needle for m in g.members))
    ]
    scope = f"duplicates:{run_id}:{wanted.value if wanted else ''}:{needle}"
    return paginate(groups, key=lambda g: (g.group_id,), scope=scope, cursor=cursor, limit=limit)


@router.get("/runs/{run_id}/duplicates/{group_id}")
def get_duplicate_group(
    run_id: str, group_id: str, services: Annotated[LocalServices, Depends(get_services)]
) -> Response:
    """One duplicate group with its related links and findings."""
    result = services.runs.report(run_id).result
    group = next((g for g in result.duplicate_groups if g.group_id == group_id), None)
    if group is None:
        raise NotFoundError(f"run {run_id} has no duplicate group {group_id}")
    members = {m.record_id for m in group.members}
    refs = members | {f"group:{group_id}"}
    links = tuple(li for li in result.related_links if li.a in refs or li.b in refs)
    issues = tuple(
        i
        for i in result.issues
        if i.rule_id.startswith(DUPLICATE_RULE_PREFIX) and i.record_id is not None and i.record_id in members
    )
    return json_response(DuplicateGroupDetail(group=group, related_links=links, issues=issues))


@router.get("/runs/{run_id}/migration-map")
def get_migration_map(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The run's key migration map and key renames (proposals only)."""
    result = services.runs.report(run_id).result
    return json_response(
        MigrationMapView(migration_map=result.key_migration_map, key_renames=result.key_renames)
    )
