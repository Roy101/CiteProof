"""/snapshots, /snapshots/{sid}, /snapshots/{sid}/export and POST /snapshots/import.

Every run records what the registries answered (and what the style engines rendered) in an
evidence snapshot in the local user store. A snapshot exported as a ``.cpsnap`` bundle lets
anyone replay the analysis offline with the same result: start a run with ``mode: "replay"``
and the snapshot id (``POST /projects/{pid}/runs``).

* ``GET /snapshots`` lists the stored snapshots (oldest first).
* ``GET /snapshots/{sid}`` is the :class:`~citeproof.model.snapshot.SnapshotManifest`.
* ``GET /snapshots/{sid}/export`` is the bundle, a deterministic ZIP archive: the same
  snapshot always gives the same bytes.
* ``POST /snapshots/import`` stores a bundle sent as the request body
  (``application/octet-stream``) or as the ``file`` field of a ``multipart/form-data`` upload;
  ``?pin=true`` keeps it when the cache is pruned. Every name, size and hash is verified before
  anything is stored. A bundle with unexpected member names (for example ``../`` paths), a
  corrupt member or a hash mismatch is refused with ``409``.

Snapshots are named by their id or a unique prefix of at least 8 hex digits.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from citeproof.adapters.storage.evidence_store import EvidenceStore, SnapshotInfo
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.api.app import (
    API_PREFIX,
    DEFAULT_LIMIT,
    ApiSettings,
    get_services,
    get_settings,
    json_response,
    paginate,
)
from citeproof.errors import InputError, IntegrityError, UsageError
from citeproof.model.base import CPModel
from citeproof.model.snapshot import SnapshotManifest
from citeproof.pipeline.admin import MIN_SNAPSHOT_PREFIX
from citeproof.pipeline.service_impl import SNAPSHOT_SUFFIX, LocalServices, NotFoundError
from citeproof.snapshot.bundle import export_snapshot, import_bundle, read_bundle

__all__ = ["BUNDLE_MEDIA_TYPE", "SnapshotView", "router", "user_store"]

router = APIRouter(tags=["snapshots"])

#: Media type of an exported bundle (a ZIP archive).
BUNDLE_MEDIA_TYPE: Final = "application/zip"
_CHUNK: Final = 1024 * 1024
_NO_STORE: Final = (
    "there is no local evidence store yet: every run records a snapshot there, or import a bundle "
    f"with POST {API_PREFIX}/snapshots/import"
)


class SnapshotView(CPModel):
    """One stored snapshot."""

    snapshot_id: str
    as_of_date: str
    created_at: str
    pinned: bool
    entries: int
    entries_by_kind: dict[str, int] = Field(default_factory=dict)
    damaged: bool = Field(
        default=False, description="The stored record fails its integrity checks (no export or replay)."
    )


@contextmanager
def user_store(services: LocalServices, *, create: bool = False) -> Iterator[EvidenceStore]:
    """The local user store (``404`` when it does not exist and ``create`` is false)."""
    path = services.env.user_store
    if path is None:
        raise NotFoundError("this server keeps no local evidence store")
    if not path.is_file():
        if not create:
            raise NotFoundError(_NO_STORE)
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        yield EvidenceStore(conn, clock=services.env.clock)
    finally:
        conn.close()


def resolve(store: EvidenceStore, ref: str) -> str:
    """The full id of the stored snapshot named by ``ref`` (an id or a unique prefix)."""
    wanted = ref.strip().lower()
    if len(wanted) < MIN_SNAPSHOT_PREFIX or any(c not in "0123456789abcdef" for c in wanted):
        raise UsageError(
            f"snapshot id {ref!r} is not valid: give the id or at least "
            f"{MIN_SNAPSHOT_PREFIX} of its hex digits"
        )
    matches = [s.snapshot_id for s in store.list_snapshots() if s.snapshot_id.startswith(wanted)]
    if not matches:
        raise NotFoundError(f"there is no snapshot {ref} in the local evidence store")
    if len(matches) > 1:
        raise UsageError(f"snapshot id prefix {ref} is ambiguous ({len(matches)} snapshots match)")
    return matches[0]


def _view(
    info: SnapshotInfo, manifest: SnapshotManifest | None = None, *, damaged: bool = False
) -> SnapshotView:
    kinds = Counter(e.kind.value for e in manifest.entries) if manifest is not None else Counter()
    return SnapshotView(
        snapshot_id=info.snapshot_id,
        as_of_date=info.as_of_date,
        created_at=info.created_at,
        pinned=info.pinned,
        entries=info.entry_count,
        entries_by_kind=dict(sorted(kinds.items())),
        damaged=damaged,
    )


def _checked_view(store: EvidenceStore, info: SnapshotInfo) -> SnapshotView:
    """A listing row; a stored record that fails its integrity checks is listed as damaged."""
    try:
        manifest = store.snapshot(info.snapshot_id)
    except IntegrityError:
        return _view(info, damaged=True)
    return _view(info, manifest)


@router.get("/snapshots")
def list_snapshots(
    services: Annotated[LocalServices, Depends(get_services)],
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """The stored snapshots, oldest first."""
    path = services.env.user_store
    views: list[SnapshotView] = []
    if path is not None and path.is_file():
        with user_store(services) as store:
            views = [_checked_view(store, i) for i in store.list_snapshots()]
    return paginate(
        views, key=lambda v: (v.created_at, v.snapshot_id), scope="snapshots", cursor=cursor, limit=limit
    )


@router.get("/snapshots/{snapshot_id}")
def get_snapshot(snapshot_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The snapshot manifest: every recorded exchange, dataset lookup and rendering."""
    with user_store(services) as store:
        manifest = store.snapshot(resolve(store, snapshot_id))
    if manifest is None:  # pragma: no cover - resolve found it
        raise NotFoundError(f"there is no snapshot {snapshot_id}")
    return json_response(manifest)


@router.get("/snapshots/{snapshot_id}/export")
def export(snapshot_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The snapshot as a deterministic ``.cpsnap`` bundle (an attachment)."""
    with user_store(services) as store:
        sid = resolve(store, snapshot_id)
        data = export_snapshot(store, sid)
    headers = {
        "Content-Disposition": f'attachment; filename="{sid[:16]}{SNAPSHOT_SUFFIX}"',
        "X-CiteProof-Snapshot-Id": sid,
    }
    return Response(data, media_type=BUNDLE_MEDIA_TYPE, headers=headers)


async def _body(request: Request, limit: int) -> bytes:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type == "multipart/form-data":
        form = await request.form(max_files=1, max_fields=4)
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                raise UsageError("send the bundle as the 'file' field of the form, or as the request body")
            chunks: list[bytes] = []
            size = 0
            while chunk := await upload.read(_CHUNK):
                size += len(chunk)
                if size > limit:
                    raise InputError(f"the bundle is larger than the upload limit of {limit} bytes")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            await form.close()
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise InputError(f"the bundle is larger than the upload limit of {limit} bytes")
    return bytes(data)


@router.post("/snapshots/import", status_code=201)
async def import_snapshot(
    request: Request,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    pin: bool = False,
) -> Response:
    """Verify a ``.cpsnap`` bundle and add it to the local evidence store."""
    data = await _body(request, settings.max_upload_bytes)
    if not data:
        raise UsageError("the request has no bundle: send the .cpsnap file as the request body")
    view = await run_in_threadpool(_import, services, data, pin)
    return json_response(
        view,
        status_code=201,
        headers={"Location": f"{API_PREFIX}/snapshots/{view.snapshot_id}"},
    )


def _import(services: LocalServices, data: bytes, pin: bool) -> SnapshotView:
    bundle = read_bundle(data)  # raises SnapshotError / IntegrityError (409) before anything is stored
    with user_store(services, create=True) as store:
        manifest = import_bundle(store, bundle, pinned=pin)
        info = next(i for i in store.list_snapshots() if i.snapshot_id == manifest.snapshot_id)
    return _view(info, manifest)
