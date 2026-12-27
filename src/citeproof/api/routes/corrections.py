"""/runs/{rid}/corrections, /corrections/{cid} and ``PATCH /corrections/{cid}`` (approve or reject).

* ``GET /runs/{rid}/corrections`` lists the corrections a run proposes, sorted by correction
  id, optionally filtered by ``?state=`` (the state the run recorded: ``proposed``,
  ``approved``, ``rejected``), ``?mode=`` (``suggest`` or ``autofix``), ``?kind=`` (``fix`` or
  ``fill``: a missing field added from a registry), ``?safe=true|false`` and ``?key=``. Each
  item carries the stored decision, which may be newer than the run.
* ``GET /runs/{rid}/corrections/safe`` is the run's safe set (VERIFICATION_PROTOCOL.md section
  14.7): the safe corrections not rejected, their ``digest``, the number still waiting for a
  decision, counts per kind and field, and whether the run is the latest of its project.
* ``POST /runs/{rid}/corrections/accept-safe`` with ``{"digest": ..., "note": ...}`` approves
  every pending correction of that set in one action ("Accept all safe fixes"). The digest
  must be the one ``GET .../safe`` returned: ``409`` when the set changed since (a decision was
  taken, or a newer run finished), so that exactly the set shown is approved. Accepting the
  same set again approves nothing new. A single fix is reverted with ``PATCH
  /corrections/{cid}`` (``rejected``, or ``proposed`` to withdraw).
* ``GET /corrections/{cid}`` is one correction as proposed by the latest run of its project.
  Correction ids are content hashes, so projects with the same bibliography share them; such a
  correction needs ``?project_id=`` on this route and on ``PATCH`` (400 without it).
* ``PATCH /corrections/{cid}`` with ``{"state": "approved" | "rejected" | "proposed", "note":
  ...}`` records a decision. It is stored in the project state and recorded as USER evidence in
  the local evidence store, so the next run applies it: the decision changes that run's
  ``RunManifest.state.approvals_sha256`` and an approved correction is written into the
  corrected ``.bib`` copy. ``proposed`` withdraws an earlier decision.

Correction ids are content hashes of the field changes, so a decision survives edits elsewhere in
the bibliography. Nothing is ever written into the input files themselves.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import Field

from citeproof.adapters.storage.project_store import ApprovalRecord
from citeproof.api.app import DEFAULT_LIMIT, get_services, json_response, paginate
from citeproof.api.routes.suppressions import project_of_run, project_store
from citeproof.errors import UsageError
from citeproof.model.base import CPModel, UtcDatetime
from citeproof.model.correction import Correction
from citeproof.model.enums import ApprovalState, CorrectionKind, CorrectionMode
from citeproof.pipeline.service_impl import LocalServices, NotFoundError

__all__ = [
    "AcceptSafe",
    "AcceptSafeView",
    "CorrectionView",
    "Decision",
    "DecisionView",
    "SafeSetSummary",
    "router",
]

router = APIRouter(tags=["corrections"])

_DECISIONS: Final = (ApprovalState.APPROVED, ApprovalState.REJECTED, ApprovalState.PROPOSED)


class Decision(CPModel):
    """Body of ``PATCH /corrections/{cid}``."""

    state: str = Field(description="approved, rejected, or proposed to withdraw a decision.")
    note: str = Field(default="", max_length=4000)


class DecisionView(CPModel):
    """A stored decision on a correction."""

    state: ApprovalState
    note: str | None = None
    decided_at: UtcDatetime
    evidence_id: str | None = Field(default=None, description="The USER evidence record of the decision.")


class AcceptSafe(CPModel):
    """Body of ``POST /runs/{rid}/corrections/accept-safe``."""

    digest: str = Field(
        pattern=r"^[0-9a-fA-F]{64}$", description="The digest of the safe set, from GET .../safe."
    )
    note: str = Field(default="", max_length=4000)


class SafeSetSummary(CPModel):
    """The safe set of a run under the decisions stored in its project."""

    run_id: str
    project_id: str
    latest: bool = Field(description="Whether the run is the latest finished run of its project.")
    digest: str = Field(description="SHA-256 of the sorted ids of the safe corrections not rejected.")
    count: int = Field(description="Safe corrections waiting for a decision.")
    by_kind: dict[str, int]
    by_field: dict[str, int]
    correction_ids: tuple[str, ...]
    pending_ids: tuple[str, ...]


class AcceptSafeView(CPModel):
    """The outcome of ``POST /runs/{rid}/corrections/accept-safe``."""

    run_id: str
    digest: str
    approved: tuple[str, ...]
    already_approved: tuple[str, ...]


class CorrectionView(CPModel):
    """A proposed correction, the state its run recorded and the stored decision (if any)."""

    project_id: str
    correction: Correction
    decision: DecisionView | None = None


def _decision(rec: ApprovalRecord | None) -> DecisionView | None:
    if rec is None:
        return None
    return DecisionView(
        state=rec.state, note=rec.note, decided_at=rec.decided_at, evidence_id=rec.evidence_id
    )


def _state(value: str | None) -> ApprovalState | None:
    if value is None or not value.strip():
        return None
    try:
        return ApprovalState(value.strip().lower())
    except ValueError:
        raise UsageError(
            f"unknown state {value!r} (use one of: {', '.join(s.value for s in ApprovalState)})"
        ) from None


def _mode(value: str | None) -> CorrectionMode | None:
    if value is None or not value.strip():
        return None
    try:
        return CorrectionMode(value.strip().lower())
    except ValueError:
        raise UsageError(f"unknown mode {value!r} (use 'suggest' or 'autofix')") from None


def _kind(value: str | None) -> CorrectionKind | None:
    if value is None or not value.strip():
        return None
    try:
        return CorrectionKind(value.strip().lower())
    except ValueError:
        raise UsageError(f"unknown kind {value!r} (use 'fix' or 'fill')") from None


def _flag(value: str | None) -> bool | None:
    if value is None or not value.strip():
        return None
    text = value.strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise UsageError(f"safe must be true or false, not {value!r}")


def _decisions(services: LocalServices, project_id: str) -> dict[str, ApprovalRecord]:
    with project_store(services, project_id) as store:
        return {a.correction_id: a for a in store.approvals()}


@router.get("/runs/{run_id}/corrections")
def list_corrections(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    state: str | None = None,
    mode: str | None = None,
    kind: str | None = None,
    safe: str | None = None,
    key: Annotated[str | None, Query(max_length=300)] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """The corrections a run proposes, with the stored decisions."""
    wanted_state = _state(state)
    wanted_mode = _mode(mode)
    wanted_kind = _kind(kind)
    wanted_safe = _flag(safe)
    needle = (key or "").strip().casefold()
    project_id = project_of_run(services, run_id)
    corrections = services.approvals.corrections(run_id)
    decided = _decisions(services, project_id)
    views = [
        CorrectionView(project_id=project_id, correction=c, decision=_decision(decided.get(c.correction_id)))
        for c in corrections
        if (wanted_state is None or c.state is wanted_state)
        and (wanted_mode is None or c.mode is wanted_mode)
        and (wanted_kind is None or c.kind is wanted_kind)
        and (wanted_safe is None or c.safe is wanted_safe)
        and (not needle or (c.key is not None and c.key.casefold() == needle))
    ]
    scope = (
        f"corrections:{run_id}:{wanted_state.value if wanted_state else ''}:"
        f"{wanted_mode.value if wanted_mode else ''}:{wanted_kind.value if wanted_kind else ''}:"
        f"{'' if wanted_safe is None else wanted_safe}:{needle}"
    )
    return paginate(
        views, key=lambda v: (v.correction.correction_id,), scope=scope, cursor=cursor, limit=limit
    )


@router.get("/runs/{run_id}/corrections/safe")
def safe_corrections(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The safe set of a run: what ``POST .../accept-safe`` approves, and its digest."""
    view = services.approvals.safe_set(run_id)
    return json_response(
        SafeSetSummary(
            run_id=view.run_id,
            project_id=view.project_id,
            latest=view.latest,
            digest=view.safe.digest,
            count=view.safe.count,
            by_kind=view.safe.by_kind,
            by_field=view.safe.by_field,
            correction_ids=view.safe.correction_ids,
            pending_ids=tuple(c.correction_id for c in view.safe.pending),
        )
    )


@router.post("/runs/{run_id}/corrections/accept-safe")
def accept_safe(
    run_id: str, body: AcceptSafe, services: Annotated[LocalServices, Depends(get_services)]
) -> Response:
    """Approve every safe correction of the set named by ``digest`` (409 when it changed)."""
    done = services.approvals.accept_safe(run_id, body.digest, body.note.strip())
    return json_response(
        AcceptSafeView(
            run_id=done.run_id,
            digest=done.digest,
            approved=done.approved,
            already_approved=done.already_approved,
        )
    )


def _find(services: LocalServices, correction_id: str, project_id: str | None) -> tuple[str, Correction]:
    """The project whose latest finished run proposes ``correction_id``, and the correction.

    Correction ids are content hashes, so projects with the same bibliography propose the same
    ids; such a correction needs ``?project_id=``.
    """
    try:
        return services.approvals.find(correction_id, project_id)
    except NotFoundError:
        raise NotFoundError(
            f"correction {correction_id} is not proposed by the latest run of "
            f"{'project ' + project_id if project_id else 'any project'}: "
            "list the corrections of a run with GET /runs/{rid}/corrections"
        ) from None


def _view(services: LocalServices, correction_id: str, wanted: str | None = None) -> CorrectionView:
    project_id, correction = _find(services, correction_id, wanted)
    with project_store(services, project_id) as store:
        rec = store.approval(correction_id)
    return CorrectionView(project_id=project_id, correction=correction, decision=_decision(rec))


_PROJECT_QUERY = Query(
    max_length=64, description="Project id; required when several projects propose the correction."
)


def _project(project_id: str | None) -> str | None:
    return project_id.strip() if project_id and project_id.strip() else None


@router.get("/corrections/{correction_id}")
def get_correction(
    correction_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    project_id: Annotated[str | None, _PROJECT_QUERY] = None,
) -> Response:
    """One correction as proposed by the latest run of its project, with its decision."""
    return json_response(_view(services, correction_id.strip().lower(), _project(project_id)))


@router.patch("/corrections/{correction_id}")
def decide_correction(
    correction_id: str,
    body: Decision,
    services: Annotated[LocalServices, Depends(get_services)],
    project_id: Annotated[str | None, _PROJECT_QUERY] = None,
) -> Response:
    """Approve or reject a correction (``proposed`` withdraws the decision)."""
    try:
        state = ApprovalState(body.state.strip().lower())
    except ValueError:
        state = None
    if state not in _DECISIONS:
        raise UsageError(
            f"unknown decision {body.state!r}: use 'approved', 'rejected', "
            "or 'proposed' to withdraw a decision"
        )
    cid = correction_id.strip().lower()
    wanted = _project(project_id)
    project, _ = _find(services, cid, wanted)  # 404 or an ambiguous id (400) before anything is stored
    services.approvals.decide(cid, state.value, body.note.strip(), project_id=project)
    return json_response(_view(services, cid, project))
