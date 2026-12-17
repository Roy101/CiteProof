"""/evidence/{evidence_id} metadata and /evidence/{evidence_id}/body (the raw response body).

Evidence lives in the user store (it is written by online and offline runs; a replay of an
imported snapshot rebuilds its evidence in memory and stores none). The raw body is never
rendered: it is served as a ``text/plain`` attachment with ``X-Content-Type-Options: nosniff``
and a ``sandbox`` content security policy, and its recorded media type is given in the
``X-CiteProof-Media-Type`` header.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Final

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.api.app import get_services, json_response
from citeproof.model.evidence import Evidence
from citeproof.pipeline.service_impl import LocalServices, NotFoundError

__all__ = ["router"]

router = APIRouter(tags=["evidence"])

_EVIDENCE_ID: Final = re.compile(r"^[0-9a-f]{64}$")
_SAFE_MEDIA_TYPE: Final = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


@contextmanager
def _store(services: LocalServices) -> Iterator[EvidenceStore]:
    path: Path | None = services.env.user_store
    if path is None or not path.is_file():
        raise NotFoundError(
            "there is no local evidence store yet: evidence is stored by online and offline runs"
        )
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        yield EvidenceStore(conn, clock=services.env.clock)
    finally:
        conn.close()


def _evidence(services: LocalServices, evidence_id: str) -> tuple[Evidence, bytes | None]:
    if not _EVIDENCE_ID.fullmatch(evidence_id):
        raise NotFoundError(f"evidence {evidence_id} does not exist (evidence ids are 64 hex digits)")
    with _store(services) as store:
        evidence = store.evidence(evidence_id)
        if evidence is None:
            raise NotFoundError(
                f"evidence {evidence_id} is not in the local evidence store "
                "(runs replayed from an imported snapshot do not store their evidence)"
            )
        body: bytes | None = None
        if evidence.response_sha256 is not None and store.has_blob(evidence.response_sha256):
            body = store.blob(evidence.response_sha256)
    return evidence, body


@router.get("/evidence/{evidence_id}")
def get_evidence(evidence_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The evidence record: request (sanitized URL), status, outcome, hashes and JSON paths used."""
    evidence, _ = _evidence(services, evidence_id)
    return json_response(evidence)


@router.get("/evidence/{evidence_id}/body")
def get_evidence_body(
    evidence_id: str, services: Annotated[LocalServices, Depends(get_services)]
) -> Response:
    """The raw response body, as a plain-text attachment."""
    evidence, body = _evidence(services, evidence_id)
    if evidence.response_sha256 is None:
        raise NotFoundError(
            f"evidence {evidence_id} has no response body "
            f"(outcome {evidence.outcome.value}; nothing was received)"
        )
    if body is None:
        raise NotFoundError(f"the response body of evidence {evidence_id} is no longer in the store")
    media = (evidence.response_media_type or "application/octet-stream").split(";")[0].strip()
    headers = {
        "Content-Disposition": f'attachment; filename="evidence-{evidence_id[:16]}.txt"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "X-CiteProof-Media-Type": media if _SAFE_MEDIA_TYPE.fullmatch(media) else "unknown",
        "X-CiteProof-Body-Sha256": evidence.response_sha256,
    }
    return Response(body, media_type="text/plain; charset=utf-8", headers=headers)
