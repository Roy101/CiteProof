"""/projects/{pid}/runs, /runs/{rid} and /runs/{rid}/manifest.

``POST /projects/{pid}/runs`` with ``{command, mode, overrides, snapshot_id, strict, as_of}``
queues an analysis of the project's registered inputs on the single run worker and answers
``202 Accepted`` with the ``run_id`` as soon as the run is recorded. Errors found before that
point (configuration, inputs, snapshot) are answered at once. ``GET /runs/{rid}`` shows the
status (``running``, ``finished`` or ``failed``) and, for a finished run, summary counts;
``GET /runs/{rid}/manifest`` is the run's :class:`~citeproof.model.manifest.RunManifest`.

A replay names a snapshot of the user store by its id (or a unique prefix of at least eight
hex digits); the API never reads snapshot files from arbitrary paths.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from functools import partial
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from citeproof.api.app import (
    API_PREFIX,
    DEFAULT_LIMIT,
    ApiSettings,
    get_services,
    get_settings,
    json_response,
    paginate,
)
from citeproof.config.models import RunOptions
from citeproof.errors import UsageError
from citeproof.model.base import CPModel, IsoDate, UtcDatetime
from citeproof.model.enums import RunMode
from citeproof.model.manifest import Report
from citeproof.pipeline.service_impl import LocalServices, QueuedRun, RunStatus, parse_run_id

__all__ = ["RUN_COMMANDS", "RunCreate", "RunError", "RunSummary", "RunView", "router"]

router = APIRouter(tags=["runs"])

#: Commands that a run started through the API can execute.
RUN_COMMANDS: Final[tuple[str, ...]] = ("check", "dedupe", "extract", "render", "stats", "verify")


class RunCreate(CPModel):
    """Body of ``POST /projects/{pid}/runs``."""

    command: Literal["check", "dedupe", "extract", "render", "stats", "verify"] = "check"
    mode: RunMode = RunMode.ONLINE
    overrides: tuple[str, ...] = Field(
        default=(), max_length=100, description="Configuration overrides 'key=value' (like --set)."
    )
    snapshot_id: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{8,64}$", description="Snapshot to replay (mode 'replay')."
    )
    strict: bool = Field(default=False, description="Replay only: fail on any request the snapshot lacks.")
    as_of: IsoDate | None = Field(default=None, description="Reference date; default: today (UTC).")
    reflist_style: Literal["detect", "apa", "harvard", "chicago", "mla", "ieee", "vancouver"] = Field(
        default="detect",
        description=(
            "How the project's reference lists (a pasted list, .txt, .docx, .odt) are read: 'detect' "
            "(the default) or the style to read them as when they are read wrongly. Same as the "
            "override input.reflist_style."
        ),
    )

    @property
    def all_overrides(self) -> tuple[str, ...]:
        """The overrides with ``reflist_style`` as ``input.reflist_style`` (a style chosen with
        both must agree)."""
        if self.reflist_style == "detect":
            return self.overrides
        given = [o for o in self.overrides if o.split("=", 1)[0].strip() == "input.reflist_style"]
        if any(o.split("=", 1)[-1].strip().strip("'\"") != self.reflist_style for o in given):
            raise UsageError("reflist_style and the override input.reflist_style name different styles")
        return (*self.overrides, f"input.reflist_style={self.reflist_style}") if not given else self.overrides


class RunError(CPModel):
    code: str
    message: str


class RunSummary(CPModel):
    """Counts over a finished run's result."""

    records: int
    verdicts: dict[str, int]
    issues: int
    issues_by_severity: dict[str, int]
    issues_by_category: dict[str, int]
    corrections: int
    duplicate_groups: int
    citations: int
    diagnostics: int


class RunView(CPModel):
    run_id: str
    project_id: str
    command: str
    mode: RunMode
    status: str
    as_of_date: str
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    result_hash: str | None = None
    snapshot_id: str | None = None
    error: RunError | None = None
    summary: RunSummary | None = None
    links: dict[str, str] = Field(default_factory=dict)


def _options(body: RunCreate) -> RunOptions:
    if body.mode is RunMode.REPLAY and body.snapshot_id is None:
        raise UsageError("a replay needs snapshot_id: the id of a snapshot in the user store")
    if body.mode is not RunMode.REPLAY and body.snapshot_id is not None:
        raise UsageError("snapshot_id is only used with mode 'replay'")
    if body.strict and body.mode is not RunMode.REPLAY:
        raise UsageError("strict applies to replays only")
    try:
        return RunOptions(
            command=body.command,
            mode=body.mode,
            snapshot=body.snapshot_id,
            strict_replay=body.strict,
            as_of=body.as_of,
        )
    except ValidationError as exc:  # pragma: no cover - the checks above cover the validators
        raise UsageError(f"invalid run options: {exc.errors()[0]['msg']}") from None


def summarize(report: Report) -> RunSummary:
    """Summary counts of one report (sorted keys)."""
    result = report.result
    verdicts = Counter(v.verdict.value for v in result.verifications)
    severity = Counter(i.severity.value for i in result.issues)
    category = Counter(i.category.value for i in result.issues)
    return RunSummary(
        records=len(result.records),
        verdicts=dict(sorted(verdicts.items())),
        issues=len(result.issues),
        issues_by_severity=dict(sorted(severity.items())),
        issues_by_category=dict(sorted(category.items())),
        corrections=len(result.corrections),
        duplicate_groups=len(result.duplicate_groups),
        citations=len(result.citations),
        diagnostics=len(result.diagnostics),
    )


def _links(run_id: str, finished: bool) -> dict[str, str]:
    base = f"{API_PREFIX}/runs/{run_id}"
    links = {"self": base}
    if finished:
        links.update(
            {
                "manifest": f"{base}/manifest",
                "records": f"{base}/records",
                "issues": f"{base}/issues",
            }
        )
    return links


def _view(services: LocalServices, status: RunStatus, *, summary: bool) -> RunView:
    finished = status.status == "finished"
    snapshot_id: str | None = None
    run_summary: RunSummary | None = None
    if finished:
        if summary:
            report = services.runs.report(status.run_id)
            run_summary = summarize(report)
            snapshot_id = report.manifest.snapshot_id
        else:
            snapshot_id = services.runs.manifest(status.run_id).snapshot_id
    error = None
    if status.error_code is not None:
        error = RunError(code=status.error_code, message=status.error_message or status.error_code)
    elif status.status == "failed":
        error = RunError(code="run.failed", message="the run stopped before it finished")
    return RunView(
        run_id=status.run_id,
        project_id=status.project_id,
        command=status.command,
        mode=status.mode,
        status=status.status,
        as_of_date=status.as_of_date,
        started_at=status.started_at,
        finished_at=status.finished_at,
        result_hash=status.result_hash,
        snapshot_id=snapshot_id,
        error=error,
        summary=run_summary,
        links=_links(status.run_id, finished),
    )


def _run_key(view: RunView) -> tuple[int]:
    return (parse_run_id(view.run_id)[1],)


#: Longest wait of ``POST /projects/{pid}/runs`` for its run to be recorded.
START_TIMEOUT_S: Final = 600.0


async def _started(job: QueuedRun, timeout_s: float) -> str:
    """The run id of a queued run once it is recorded, awaited without holding a worker
    thread (a server's threads stay free for every other request while checks wait)."""
    assert job.future is not None
    until = time.monotonic() + timeout_s
    while not job.started.is_set():
        if job.future.done():
            job.future.result()  # the error that stopped it before it was recorded
            break
        if time.monotonic() > until:
            raise UsageError("the run did not start in time: another run is still in progress")
        await asyncio.sleep(0.05)
    if job.run_id is None:  # pragma: no cover - a finished non-dry run always records itself
        raise UsageError("the run finished without being recorded")
    return job.run_id


@router.post("/projects/{project_id}/runs", status_code=202)
async def start_run(
    project_id: str,
    body: RunCreate,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Queue a run over the project's inputs; ``202`` with its ``run_id``.

    A server started with ``--offline`` runs offline when no mode is given and refuses
    mode ``online``.
    """
    if settings.offline and body.mode is RunMode.ONLINE:
        if "mode" in body.model_fields_set:
            raise UsageError(
                "this server was started with --offline: runs cannot contact registries "
                "(use mode 'offline' or 'replay')"
            )
        body = body.model_copy(update={"mode": RunMode.OFFLINE})
    options = _options(body)
    job = await run_in_threadpool(
        partial(services.projects.queue_run, project_id, options, overrides=body.all_overrides)
    )
    run_id = await _started(job, START_TIMEOUT_S)
    status = await run_in_threadpool(services.runs.status, run_id)
    return json_response(
        {"run_id": run_id, "status": status.status, "links": _links(run_id, False)},
        status_code=202,
        headers={"Location": f"{API_PREFIX}/runs/{run_id}"},
    )


@router.get("/projects/{project_id}/runs")
def list_runs(
    project_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """The project's runs, oldest first (no summary counts; see ``GET /runs/{rid}``)."""
    views = [_view(services, s, summary=False) for s in services.runs.runs(project_id)]
    return paginate(views, key=_run_key, scope=f"runs:{project_id}", cursor=cursor, limit=limit)


@router.get("/runs/{run_id}")
def get_run(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """Status of one run and, once it has finished, its summary counts."""
    return json_response(_view(services, services.runs.status(run_id), summary=True))


@router.get("/runs/{run_id}/manifest")
def get_manifest(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The run's manifest (exported: the host name is never included)."""
    return json_response(services.runs.manifest(run_id))
