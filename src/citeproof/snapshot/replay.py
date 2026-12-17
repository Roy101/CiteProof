"""Replay side of snapshots: answer strictly from recorded inputs, never from the network.

:class:`ReplayTransport` rebuilds the exact :class:`HttpResponse` a provider saw live
(status, allow-listed headers, body) or re-raises the recorded
:class:`TransportError` (timeout stays timeout). A request with no recorded outcome is
``TransportError(NOT_IN_SNAPSHOT)`` in lenient mode and :class:`SnapshotMissError` (exit 5)
in strict mode. Render runs and dataset lookups are replayed through the same
:class:`SnapshotSource`; ``render`` callers compare the local engine identity with the
recorded one (``compare_engine``) and fail (strict) or warn (lenient) on a difference.
"""

from __future__ import annotations

from typing import Literal, Protocol

from citeproof.errors import IntegrityError, SnapshotMissError
from citeproof.model.base import sha256_hex
from citeproof.model.enums import UnavailableReason
from citeproof.model.evidence import EngineInfo
from citeproof.model.snapshot import DatasetLookup, Exchange, RenderRun
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError

__all__ = ["ReplayTransport", "SnapshotSource", "compare_engine"]


class SnapshotSource(Protocol):
    def exchange(self, fingerprint: str) -> Exchange | None: ...

    def dataset(self, fingerprint: str) -> DatasetLookup | None: ...

    def render(self, fingerprint: str) -> RenderRun | None: ...

    def blob(self, sha256: str) -> bytes: ...


class ReplayTransport:
    def __init__(self, source: SnapshotSource, *, strict: bool = False) -> None:
        self._source = source
        self._strict = strict

    def send(self, request: HttpRequest) -> HttpResponse:
        fp = request.fingerprint()
        ex = self._source.exchange(fp)
        if ex is None:
            if self._strict:
                raise SnapshotMissError(f"no recorded outcome for {request.sanitized_url()}")
            raise TransportError(UnavailableReason.NOT_IN_SNAPSHOT, request.sanitized_url())
        if ex.transport_error is not None:
            raise TransportError(ex.transport_error, "recorded transport error", retrieved_at=ex.retrieved_at)
        assert ex.status is not None and ex.body_sha256 is not None  # Exchange invariant
        body = self._source.blob(ex.body_sha256)
        if sha256_hex(body) != ex.body_sha256:
            raise IntegrityError(f"blob {ex.body_sha256} does not match its hash")
        return HttpResponse(
            request_fingerprint=fp,
            status=ex.status,
            headers=ex.response_headers,
            body=body,
            retrieved_at=ex.retrieved_at,
            attempts=max(ex.attempts, 1),
            elapsed_ms=ex.elapsed_ms,
            from_cache=ex.from_cache,
        )


def compare_engine(recorded: EngineInfo, local: EngineInfo | None) -> Literal["same", "different", "missing"]:
    """Compare a recorded render engine with the locally available one (name and version).

    The executable hash stays in the recorded identity for auditing, but it is not compared:
    the same release of an engine has a different binary on every processor architecture and
    build, and a replay uses the recorded output either way.
    """
    if local is None:
        return "missing"
    same = (recorded.name, recorded.version) == (local.name, local.version)
    return "same" if same else "different"
