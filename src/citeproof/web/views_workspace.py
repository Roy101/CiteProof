"""The "Delete my checks now" pages: a person erases their private workspace on a shared server.

On a server with accounts or private sessions, every person has a private workspace (their
projects, runs, uploaded files, reports, evidence and caches). These pages let them erase it at
once, after one confirmation step; both work without JavaScript:

* ``GET /workspace/delete``: what would be deleted, and the form that deletes it.
* ``POST /workspace/delete``: checks the CSRF token, erases the workspace through
  :meth:`~citeproof.pipeline.tenancy.Tenancy.delete_workspace` and, in a private session,
  clears the session cookie; then redirects to ``/workspace/deleted``.
* ``GET /workspace/deleted``: the plain confirmation.

Project folders the server shares are never touched, and nobody can delete the workspace of
someone else: the request's own account or session names the folder. On a server with one
shared workspace these pages do not exist (``404``). The REST equivalent is
``DELETE /api/v1/workspace``.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from citeproof.pipeline.service_impl import WorkspaceBusyError
from citeproof.pipeline.tenancy import PRIVATE_COOKIE, Tenancy, Tenant, cookie_name
from citeproof.web.views import (
    cookie_secure_flag,
    read_form,
    render_error,
    render_page,
    require_csrf,
    services_of,
    tenant_of,
    workspace_note,
)

__all__ = ["DELETED_PATH", "DELETE_PATH", "router"]

router = APIRouter(include_in_schema=False)

#: The confirmation step and the form target.
DELETE_PATH: Final = "/workspace/delete"
#: The page shown after the workspace was erased.
DELETED_PATH: Final = "/workspace/deleted"
_BUSY: Final = "Your running check is still stopping. Try again in a minute."
_AGAIN: Final = "Your checks could not be deleted just now. Try again in a moment."


def _who(request: Request) -> tuple[Tenancy, Tenant] | None:
    tenancy: Tenancy | None = getattr(request.app.state, "tenancy", None)
    tenant = tenant_of(request)
    if tenancy is None or tenant is None:
        return None
    return tenancy, tenant


def _not_here(request: Request) -> HTMLResponse:
    return render_error(
        request,
        404,
        "not_found",
        "This server keeps no private workspaces: everyone who can reach it shares one.",
    )


def _counts(request: Request, tenancy: Tenancy) -> tuple[int, int]:
    """The projects (not those the server shares) and runs of this person."""
    services = services_of(request)
    mine = [p.project_id for p in services.projects.projects() if not tenancy.is_shared(p.project_id)]
    return len(mine), sum(len(services.runs.runs(pid)) for pid in mine)


def _confirm_page(request: Request, *, error: str | None = None, status_code: int = 200) -> HTMLResponse:
    found = _who(request)
    if found is None:
        return _not_here(request)
    tenancy, tenant = found
    projects, runs = _counts(request, tenancy)
    active, unrecorded = tenancy.base.worker.owner_checks(tenant.tenant_id)
    runs += unrecorded  # waiting checks are erased too
    shared = bool(tenancy.shared_roots) and (tenant.admin or tenancy.share_projects)
    context: dict[str, Any] = {
        "kind": tenant.kind,
        "projects": projects,
        "runs": runs,
        "active": active,
        "shared": shared,
        "note": workspace_note(request),
        "error": error,
    }
    return render_page(
        request,
        "pages/workspace_delete.html.j2",
        context,
        title="Delete my checks",
        status_code=status_code,
    )


@router.get(DELETE_PATH, response_class=HTMLResponse)
async def confirm_delete(request: Request) -> Response:
    """The confirmation step: what would be deleted, and the button that deletes it."""
    return await run_in_threadpool(_confirm_page, request)


@router.post(DELETE_PATH)
async def delete_workspace(request: Request) -> Response:
    """Erase the workspace of the person who sends the form (CSRF-checked)."""
    form = await read_form(request)
    try:
        require_csrf(request, form)
    finally:
        await form.close()
    found = _who(request)
    if found is None:
        return _not_here(request)
    tenancy, tenant = found
    try:
        await run_in_threadpool(
            partial(tenancy.delete_workspace, tenant, services_of(request), own_requests=1)
        )
    except WorkspaceBusyError as exc:
        error = _BUSY if "stopping" in str(exc) else _AGAIN
        return await run_in_threadpool(partial(_confirm_page, request, error=error, status_code=409))
    response = RedirectResponse(DELETED_PATH, status_code=303, headers={"Cache-Control": "no-store"})
    if tenant.kind == "session":
        # the session ends with its workspace: the next page starts a new, empty one
        request.state.workspace_deleted = True
        response.headers["Clear-Site-Data"] = '"cache", "cookies", "storage"'
        response.delete_cookie(
            cookie_name(PRIVATE_COOKIE, secure=cookie_secure_flag(request)),
            path="/",
            httponly=True,
            samesite="lax",
            secure=cookie_secure_flag(request),
        )
    return response


@router.get(DELETED_PATH, response_class=HTMLResponse)
async def workspace_deleted(request: Request) -> Response:
    """The plain confirmation after the workspace was erased."""
    if _who(request) is None:
        return _not_here(request)
    return render_page(request, "pages/workspace_deleted.html.j2", {}, title="Your checks were deleted")
