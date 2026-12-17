"""/projects and /projects/{pid}/inputs.

* ``GET /projects`` lists the known projects (the directories the server was started with and
  every project below its workspace folder); ``POST /projects`` with ``{"name": ...}`` creates
  an empty project in the workspace folder.
* ``GET /projects/{pid}`` shows one project with its inputs and its latest finished run.
* ``GET /projects/{pid}/inputs`` lists the registered inputs. ``POST /projects/{pid}/inputs``
  either uploads files (``multipart/form-data``, field ``files``) or registers files that are
  already in the project folder (``application/json`` ``{"paths": [...]}``).

Uploaded files are stored inside the project folder under content-addressed names:
``uploads/<first 16 hex digits of the SHA-256>/<file name>``. The file name is kept (made
safe) so that report locations stay readable; the same bytes uploaded again reuse the stored
file. Only bibliography and manuscript formats are accepted (``.aux .bbl .bcf .bib .pdf
.tex``), each file at most :attr:`~citeproof.api.app.ApiSettings.max_upload_bytes` long.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import unicodedata
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from citeproof.adapters.fs.outputs import OutputDir
from citeproof.api.app import (
    API_PREFIX,
    DEFAULT_LIMIT,
    ApiSettings,
    get_services,
    get_settings,
    json_response,
    paginate,
)
from citeproof.errors import InputError, UnsupportedFormatError, UsageError
from citeproof.model.base import CPModel
from citeproof.model.document import InputArtifact
from citeproof.pipeline.service_impl import LocalServices, check_input_content, is_reserved_windows_name

__all__ = [
    "ACCEPTED_SUFFIXES",
    "UPLOAD_DIR",
    "InputsRequest",
    "ProjectCreate",
    "ProjectDetail",
    "ProjectView",
    "router",
    "safe_file_name",
    "upload_path",
]

router = APIRouter(tags=["projects"])

#: Folder of uploaded inputs inside a project.
UPLOAD_DIR: Final = "uploads"
#: File name suffixes accepted as inputs.
ACCEPTED_SUFFIXES: Final[tuple[str, ...]] = (".aux", ".bbl", ".bcf", ".bib", ".pdf", ".tex")
_MAX_NAME: Final = 120
_MAX_FILES: Final = 200
_CHUNK: Final = 1024 * 1024
_UNSAFE: Final = re.compile(r"[^A-Za-z0-9._-]+")


class ProjectCreate(CPModel):
    name: str = Field(min_length=1, max_length=200)


class InputsRequest(CPModel):
    paths: tuple[str, ...] = Field(min_length=1, max_length=_MAX_FILES)


class ProjectView(CPModel):
    project_id: str
    name: str
    root: str
    inputs: int
    latest_run_id: str | None = None


class ProjectDetail(CPModel):
    project_id: str
    name: str
    root: str
    inputs: tuple[InputArtifact, ...]
    latest_run_id: str | None = None


def _view(services: LocalServices, project_id: str) -> ProjectView:
    info = services.projects.project(project_id)
    return ProjectView(
        project_id=info.project_id,
        name=info.name,
        root=info.root,
        inputs=len(services.projects.inputs(project_id)),
        latest_run_id=services.runs.latest_run(project_id),
    )


def _detail(services: LocalServices, project_id: str) -> ProjectDetail:
    info = services.projects.project(project_id)
    return ProjectDetail(
        project_id=info.project_id,
        name=info.name,
        root=info.root,
        inputs=services.projects.inputs(project_id),
        latest_run_id=services.runs.latest_run(project_id),
    )


@router.get("/projects")
def list_projects(
    services: Annotated[LocalServices, Depends(get_services)],
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Known projects, sorted by project id."""
    views = [_view(services, pid) for pid in services.registry.ids()]
    return paginate(views, key=lambda v: (v.project_id,), scope="projects", cursor=cursor, limit=limit)


@router.post("/projects", status_code=201)
def create_project(
    body: ProjectCreate, services: Annotated[LocalServices, Depends(get_services)]
) -> Response:
    """Create an empty project folder in the workspace."""
    info = services.projects.create_project(body.name)
    return json_response(
        _detail(services, info.project_id),
        status_code=201,
        headers={"Location": f"{API_PREFIX}/projects/{info.project_id}"},
    )


@router.get("/projects/{project_id}")
def get_project(project_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    return json_response(_detail(services, project_id))


@router.get("/projects/{project_id}/inputs")
def list_inputs(
    project_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """Registered inputs, sorted by path."""
    inputs = services.projects.inputs(project_id)
    return paginate(
        inputs,
        key=lambda a: (a.path, a.artifact_id),
        scope=f"inputs:{project_id}",
        cursor=cursor,
        limit=limit,
    )


def safe_file_name(filename: str) -> str:
    """The stored name of an uploaded file: its last path segment, restricted to safe characters.

    Refuses names whose suffix is not one of :data:`ACCEPTED_SUFFIXES`.
    """
    base = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    base = unicodedata.normalize("NFKC", base)
    stem, dot, suffix = base.rpartition(".")
    ext = f".{suffix.lower()}" if dot else ""
    if ext not in ACCEPTED_SUFFIXES:
        shown = filename or "(no name)"
        raise UnsupportedFormatError(
            f"{shown}: only {', '.join(ACCEPTED_SUFFIXES)} files can be added as inputs"
        )
    clean = _UNSAFE.sub("_", stem).strip("._-")[: _MAX_NAME - len(ext)] or "upload"
    if is_reserved_windows_name(clean):
        clean = f"_{clean}"  # CON, NUL, COM1 ... name devices on Windows
    return f"{clean}{ext}"


def upload_path(data: bytes, filename: str) -> str:
    """Project-relative, content-addressed path of an uploaded file."""
    digest = hashlib.sha256(data).hexdigest()
    return f"{UPLOAD_DIR}/{digest[:16]}/{safe_file_name(filename)}"


async def _read_upload(upload: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await upload.read(_CHUNK)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise InputError(
                f"{upload.filename or 'upload'} is larger than the upload limit of {limit} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def upload_limit(filename: str, services: LocalServices, settings: ApiSettings) -> int:
    """Size limit of one uploaded file: the run's input limit for its kind, at most the
    server's upload limit."""
    limits = services.env.input_limits
    kind_limit = limits.max_pdf_bytes if filename.lower().endswith(".pdf") else limits.max_bytes
    return min(kind_limit, settings.max_upload_bytes)


def _store_uploads(
    services: LocalServices, project_id: str, files: list[tuple[str, bytes]]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Write the uploads into the project; ``(paths, paths written by this call)``.

    Every file is checked before anything is written (its content must be a supported
    format), so a refused request leaves no file behind.
    """
    root = services.registry.root(project_id)
    for name, data in files:
        check_input_content(data, safe_file_name(name))
    out = OutputDir(root)
    paths: list[str] = []
    created: list[str] = []
    for name, data in files:
        rel = upload_path(data, name)
        target = out.target(rel)
        if not (target.is_file() and target.read_bytes() == data):
            existed = target.exists()
            out.write_bytes(rel, data)
            if not existed:
                created.append(rel)
        paths.append(rel)
    return tuple(paths), tuple(created)


def _remove_uploads(services: LocalServices, project_id: str, created: tuple[str, ...]) -> None:
    """Remove files written by a request whose registration failed (and their empty folders)."""
    root = services.registry.root(project_id)
    for rel in created:
        target = root / rel
        with contextlib.suppress(OSError):
            target.unlink()
        with contextlib.suppress(OSError):
            target.parent.rmdir()  # only when empty


def _register(services: LocalServices, project_id: str, paths: tuple[str, ...]) -> Response:
    ids = services.projects.add_inputs(project_id, paths)
    wanted = set(ids)
    added = tuple(a for a in services.projects.inputs(project_id) if a.artifact_id in wanted)
    return json_response(
        {"items": tuple(sorted(added, key=lambda a: (a.path, a.artifact_id))), "total": len(added)},
        status_code=201,
    )


async def _json_paths(request: Request) -> tuple[str, ...]:
    try:
        payload: Any = json.loads(await request.body())
        return InputsRequest.model_validate(payload).paths
    except (ValueError, ValidationError):
        raise UsageError(
            'send {"paths": ["refs.bib", ...]} with paths inside the project folder, '
            "or upload the files as multipart/form-data in the field 'files'"
        ) from None


@router.post("/projects/{project_id}/inputs", status_code=201)
async def add_inputs(
    project_id: str,
    request: Request,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Upload files (multipart field ``files``) or register project files (JSON ``paths``)."""
    await run_in_threadpool(services.registry.root, project_id)  # unknown project: 404 first
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "application/json":
        paths = await _json_paths(request)
        return await run_in_threadpool(_register, services, project_id, paths)
    if content_type != "multipart/form-data":
        raise UsageError(
            "add inputs with multipart/form-data (field 'files') or with application/json {\"paths\": [...]}"
        )
    form = await request.form(max_files=_MAX_FILES)
    try:
        uploads = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        if not uploads:
            raise UsageError("no files were uploaded: send them in the multipart field 'files'")
        files: list[tuple[str, bytes]] = []
        for upload in uploads:
            name = upload.filename or ""
            safe_file_name(name)  # refuse unsupported names before reading the body
            files.append((name, await _read_upload(upload, upload_limit(name, services, settings))))
    finally:
        await form.close()
    paths, created = await run_in_threadpool(_store_uploads, services, project_id, files)
    try:
        return await run_in_threadpool(_register, services, project_id, paths)
    except BaseException:
        await run_in_threadpool(_remove_uploads, services, project_id, created)
        raise
