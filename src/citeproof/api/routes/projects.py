"""/projects and /projects/{pid}/inputs.

* ``GET /projects`` lists the known projects (the directories the server was started with and
  every project below its workspace folder); ``POST /projects`` with ``{"name": ...}`` creates
  an empty project in the workspace folder.
* ``GET /projects/{pid}`` shows one project with its inputs and its latest finished run.
* ``GET /projects/{pid}/inputs`` lists the registered inputs. ``POST /projects/{pid}/inputs``
  uploads files (``multipart/form-data``, field ``files``), registers files that are already
  in the project folder (``application/json`` ``{"paths": [...]}``), or stores a pasted
  reference list (``application/json`` ``{"references_text": "..."}``, or the multipart text
  field ``references_text``, alone or with files).

Uploaded files are stored inside the project folder under content-addressed names:
``uploads/<first 16 hex digits of the SHA-256>/<file name>``. The file name is kept (made
safe) so that report locations stay readable; the same bytes uploaded again reuse the stored
file. Bibliography and manuscript formats are accepted (``.aux .bbl .bcf .bib .pdf .tex``)
and reference lists (``.txt .docx .odt``), each file at most
:attr:`~citeproof.api.app.ApiSettings.max_upload_bytes` long.

A pasted list is stored in its canonical form (UTF-8, LF line ends, one final line end) as
``pasted-references.txt`` in the project folder, as on the command line and in the browser
edition, so the same text gives the same artifact id and result hash on every surface. Its
length and number of references are checked against the server's list limits
(``input.max_reflist_chars``, ``input.max_reflist_references`` of the server's user
configuration); a project's ``citeproof.toml`` cannot raise them. Choose the reading style of
a run with the override ``input.reflist_style=apa`` (``POST /projects/{pid}/runs``).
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
from citeproof.pipeline.service_impl import (
    MAX_PASTED_BYTES,
    UPLOAD_SUFFIXES,
    LocalServices,
    check_input_content,
    is_reserved_windows_name,
)

__all__ = [
    "ACCEPTED_SUFFIXES",
    "INPUTS_REQUEST_BODY",
    "UPLOAD_DIR",
    "InputsRequest",
    "PasteRequest",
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
#: File name suffixes accepted as inputs (the service's upload list).
ACCEPTED_SUFFIXES: Final[tuple[str, ...]] = UPLOAD_SUFFIXES
#: Name of the text field (JSON and multipart) that holds a pasted reference list.
PASTE_FIELD: Final = "references_text"
_MAX_NAME: Final = 120
_MAX_FILES: Final = 200
_CHUNK: Final = 1024 * 1024
_UNSAFE: Final = re.compile(r"[^A-Za-z0-9._-]+")


class ProjectCreate(CPModel):
    name: str = Field(min_length=1, max_length=200)


class InputsRequest(CPModel):
    paths: tuple[str, ...] = Field(min_length=1, max_length=_MAX_FILES)


class PasteRequest(CPModel):
    references_text: str = Field(
        min_length=1,
        description="A reference list in any citation style, one reference per line or paragraph.",
    )


#: The OpenAPI description of ``POST /projects/{pid}/inputs`` (the route reads the body itself).
INPUTS_REQUEST_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "oneOf": [
                        {
                            "type": "object",
                            "title": "Register project files",
                            "required": ["paths"],
                            "additionalProperties": False,
                            "properties": {
                                "paths": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "minItems": 1,
                                    "maxItems": _MAX_FILES,
                                    "description": "Paths of files inside the project folder.",
                                }
                            },
                        },
                        {
                            "type": "object",
                            "title": "Paste a reference list",
                            "required": [PASTE_FIELD],
                            "additionalProperties": False,
                            "properties": {
                                PASTE_FIELD: {
                                    "type": "string",
                                    "minLength": 1,
                                    "description": "A reference list in any citation style (APA, MLA, IEEE, "
                                    "Harvard, Vancouver, Chicago and others). A list read as Harvard, "
                                    "Chicago author-date, MLA or Chicago notes-bibliography is "
                                    "checked in full, with or without a DOI. "
                                    "A list read as any other style is checked by DOI only in this "
                                    "version. Stored as pasted-references.txt; refused when it is longer "
                                    "than the server's list limits.",
                                }
                            },
                        },
                    ]
                }
            },
            "application/x-www-form-urlencoded": {
                "schema": {
                    "type": "object",
                    "required": [PASTE_FIELD],
                    "properties": {
                        PASTE_FIELD: {"type": "string", "description": "A pasted reference list."}
                    },
                }
            },
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {
                        "files": {
                            "type": "array",
                            "items": {"type": "string", "format": "binary"},
                            "description": "Files to add: " + ", ".join(UPLOAD_SUFFIXES) + ".",
                        },
                        PASTE_FIELD: {
                            "type": "string",
                            "description": "A pasted reference list (optional; stored as "
                            "pasted-references.txt).",
                        },
                    },
                }
            },
        },
    }
}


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
    return _listed(services, project_id, services.projects.add_inputs(project_id, paths))


def _listed(services: LocalServices, project_id: str, ids_or_paths: tuple[str, ...]) -> Response:
    """The 201 answer listing the inputs with these artifact ids or project paths."""
    wanted = set(ids_or_paths)
    added = tuple(
        a for a in services.projects.inputs(project_id) if a.artifact_id in wanted or a.path in wanted
    )
    return json_response(
        {"items": tuple(sorted(added, key=lambda a: (a.path, a.artifact_id))), "total": len(added)},
        status_code=201,
    )


async def _json_body(request: Request) -> InputsRequest | PasteRequest:
    try:
        payload: Any = json.loads(await request.body())
        if isinstance(payload, dict) and PASTE_FIELD in payload:
            return PasteRequest.model_validate(payload)
        return InputsRequest.model_validate(payload)
    except (ValueError, ValidationError):
        raise UsageError(
            'send {"paths": ["refs.bib", ...]} with paths inside the project folder, '
            '{"references_text": "..."} with a reference list, '
            "or upload the files as multipart/form-data in the field 'files'"
        ) from None


def _store_paste(services: LocalServices, project_id: str, text: str) -> tuple[str, ...]:
    return (services.projects.store_paste(project_id, text),)


@router.post("/projects/{project_id}/inputs", status_code=201, openapi_extra=INPUTS_REQUEST_BODY)
async def add_inputs(
    project_id: str,
    request: Request,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Upload files (multipart field ``files``), register project files (JSON ``paths``) or
    store a pasted reference list (JSON or multipart field ``references_text``)."""
    await run_in_threadpool(services.registry.root, project_id)  # unknown project: 404 first
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "application/json":
        body = await _json_body(request)
        if isinstance(body, PasteRequest):
            stored = await run_in_threadpool(_store_paste, services, project_id, body.references_text)
            return await run_in_threadpool(_listed, services, project_id, stored)
        return await run_in_threadpool(_register, services, project_id, body.paths)
    if content_type not in ("multipart/form-data", "application/x-www-form-urlencoded"):
        raise UsageError(
            "add inputs with multipart/form-data (field 'files' or 'references_text') or with "
            'application/json {"paths": [...]} or {"references_text": "..."}'
        )
    form = await request.form(max_files=_MAX_FILES, max_part_size=MAX_PASTED_BYTES)
    try:
        uploads = [f for f in form.getlist("files") if isinstance(f, UploadFile)]
        texts = [t for t in form.getlist(PASTE_FIELD) if isinstance(t, str) and t.strip()]
        if not uploads and not texts:
            raise UsageError(
                "nothing was uploaded: send files in the multipart field 'files', or a reference list "
                "in the field 'references_text'"
            )
        if len(texts) > 1:
            raise UsageError("send one reference list in the field 'references_text'")
        files: list[tuple[str, bytes]] = []
        for upload in uploads:
            name = upload.filename or ""
            safe_file_name(name)  # refuse unsupported names before reading the body
            files.append((name, await _read_upload(upload, upload_limit(name, services, settings))))
    finally:
        await form.close()
    if not files:
        stored = await run_in_threadpool(_store_paste, services, project_id, texts[0])
        return await run_in_threadpool(_listed, services, project_id, stored)
    # every part is checked before anything is written: the list (limits, another list already
    # in the project), then the files (_store_uploads checks them all before writing one)
    if texts:
        await run_in_threadpool(services.projects.check_paste, project_id, texts[0])
    paths, created = await run_in_threadpool(_store_uploads, services, project_id, files)
    try:
        pasted = await run_in_threadpool(_store_paste, services, project_id, texts[0]) if texts else ()
        return await run_in_threadpool(_register, services, project_id, (*pasted, *paths))
    except BaseException:
        await run_in_threadpool(_remove_uploads, services, project_id, created)
        raise
