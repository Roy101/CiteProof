"""Read access to stored evidence for the review pages.

The web pages may not reach into the adapters, so the evidence page reads the local user store
through :func:`evidence_detail`: the evidence record, the exchange it was derived from and the
raw response body as bytes. Nothing is interpreted here; the page shows the body as escaped
text. Errors about unknown evidence carry the code ``not_found``, like the REST API's.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.model.evidence import Evidence
from citeproof.model.snapshot import Exchange
from citeproof.pipeline.service_impl import LocalServices, NotFoundError

__all__ = ["EvidenceDetail", "evidence_detail"]

_EVIDENCE_ID: Final = re.compile(r"^[0-9a-f]{64}$")


@contextmanager
def _user_store(services: LocalServices) -> Iterator[EvidenceStore]:
    path = services.env.user_store
    if path is None or not path.is_file():
        raise NotFoundError(
            "there is no local evidence store yet: online and offline runs record their evidence there"
        )
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        yield EvidenceStore(conn, clock=services.env.clock)
    finally:
        conn.close()


@dataclass(frozen=True)
class EvidenceDetail:
    """An evidence record with the exchange it came from and the raw response body.

    ``body`` is ``None`` when nothing was received or the body is no longer stored
    (``body_missing`` tells the two apart).
    """

    evidence: Evidence
    exchange: Exchange | None
    body: bytes | None
    body_missing: bool


def evidence_detail(services: LocalServices, evidence_id: str) -> EvidenceDetail:
    """The stored evidence ``evidence_id`` (64 hex digits)."""
    wanted = evidence_id.strip().lower()
    if not _EVIDENCE_ID.fullmatch(wanted):
        raise NotFoundError(f"evidence {evidence_id} does not exist (evidence ids are 64 hex digits)")
    with _user_store(services) as store:
        evidence = store.evidence(wanted)
        if evidence is None:
            raise NotFoundError(
                f"evidence {wanted} is not in the local evidence store "
                "(runs replayed from an imported snapshot do not store their evidence)"
            )
        exchange = store.exchange_by_id(evidence.exchange_id) if evidence.exchange_id else None
        body: bytes | None = None
        missing = False
        if evidence.response_sha256 is not None:
            if store.has_blob(evidence.response_sha256):
                body = store.blob(evidence.response_sha256)
            else:
                missing = True
    return EvidenceDetail(evidence=evidence, exchange=exchange, body=body, body_missing=missing)
