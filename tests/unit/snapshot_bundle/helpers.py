"""Builders shared by the snapshot bundle tests: toy requests, a fixture-driven run, records."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import IdentifierType, RetrievalMode, UnavailableReason
from citeproof.model.evidence import EngineInfo
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery
from citeproof.model.snapshot import DatasetLookup, RenderRun, dataset_fingerprint, render_fingerprint
from citeproof.providers.transport import (
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    MemoTransport,
    Transport,
    TransportError,
)
from citeproof.snapshot.bundle import SnapshotBundle
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder

T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
AS_OF = "2026-12-11"


def req(doi: str, provider: str = "crossref") -> HttpRequest:
    q = OutboundQuery(
        provider=provider,
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.DOI, value=doi),
    )
    return HttpRequest(provider=provider, url=f"https://api.example.org/works/{doi}", queries=(q,))


def resp(
    doi: str,
    status: int,
    body: bytes,
    ctype: str = "application/json",
    *,
    extra: tuple[tuple[str, str], ...] = (),
    provider: str = "crossref",
) -> HttpResponse:
    return HttpResponse(
        request_fingerprint=req(doi, provider).fingerprint(),
        status=status,
        headers=tuple(sorted((("content-type", ctype), *extra))),
        body=body,
        retrieved_at=T0,
    )


def flaky_fixtures() -> FixtureTransport:
    """A timeout, a 503-then-200 sequence, a 404 and a 200 (ARCHITECTURE.md section 10)."""
    return FixtureTransport(
        {
            req("10.1234/timeout").fingerprint(): UnavailableReason.TIMEOUT,
            req("10.1234/flaky").fingerprint(): [
                resp("10.1234/flaky", 503, b"busy", "text/plain", extra=(("retry-after", "5"),)),
                resp("10.1234/flaky", 200, b'{"title":"T"}'),
            ],
            req("10.1234/gone").fingerprint(): resp(
                "10.1234/gone", 404, b"Resource not found.", "text/plain"
            ),
            req("10.1234/ok").fingerprint(): resp("10.1234/ok", 200, b'{"title":"Deep"}'),
        }
    )


RUN_DOIS = ("10.1234/ok", "10.1234/timeout", "10.1234/flaky", "10.1234/gone", "10.1234/flaky")


def outcomes(transport: Transport, dois: Sequence[str] = RUN_DOIS) -> list[tuple[object, ...]]:
    """What a provider would observe for each request, in order (response or error reason)."""
    out: list[tuple[object, ...]] = []
    for d in dois:
        try:
            r = transport.send(req(d))
        except TransportError as err:
            out.append(("error", err.reason.value))
        else:
            out.append(("response", r.status, r.headers, r.body))
    return out


def record_run(sink: object, dois: Sequence[str] = RUN_DOIS) -> list[tuple[object, ...]]:
    """A live toy run (memo outermost, recorder over the fixtures) into ``sink``."""
    return outcomes(MemoTransport(RecordingTransport(flaky_fixtures(), sink)), dois)  # type: ignore[arg-type]


def rows_blob(rows: Iterable[dict[str, str]]) -> bytes:
    return canonical_dumps(sorted(rows, key=lambda r: sorted(r.items())))


def dataset_lookup(key: str, rows: bytes, *, version: str = "2026-12-01") -> DatasetLookup:
    return DatasetLookup.build(
        fingerprint=dataset_fingerprint("retraction_watch", version, key),
        dataset="retraction_watch",
        dataset_version=version,
        dataset_sha256="d" * 64,
        key=key,
        row_count=0,
        rows_sha256=sha256_hex(rows),
        retrieved_at=T0,
    )


def render_run(outputs: dict[str, bytes], *, style: str = "5" * 64, exit_status: int | None = 0) -> RenderRun:
    return RenderRun.build(
        fingerprint=render_fingerprint("bibtex", style, "1" * 64, "0" * 64),
        engine=EngineInfo(name="bibtex", version="0.99e", executable_sha256="e" * 64),
        style_sha256=style,
        input_sha256="1" * 64,
        options_sha256="0" * 64,
        exit_status=exit_status,
        outputs=tuple(sorted((n, sha256_hex(b)) for n, b in outputs.items())),
        retrieved_at=T0,
    )


def full_builder() -> SnapshotBuilder:
    """HTTP (incl. timeout and 503), a dataset lookup and a render with a shared blob."""
    b = SnapshotBuilder()
    record_run(b)
    rows = rows_blob([{"RetractionDOI": "10.1234/x", "OriginalPaperDOI": "10.1234/y"}])
    b.record_dataset(dataset_lookup("doi:10.1234/y", rows), rows)
    outs = {"job.bbl": b"\\begin{thebibliography}{1}\n", "job.blg": b"busy", "stdout": b""}
    b.record_render(render_run(outs), outs)  # "busy" is also the 503 body: a shared blob
    return b


def bundle_of(builder: SnapshotBuilder, as_of: str = AS_OF) -> SnapshotBundle:
    return SnapshotBundle.from_builder(builder, builder.manifest(as_of, tool_version="0.1.0", created_at=T0))


def zip_members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {i.filename: zf.read(i) for i in zf.infolist()}


def make_zip(members: Iterable[tuple[str, bytes]]) -> bytes:
    """A plain (non-canonical) ZIP with the given members, in the given order."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members:
            zf.writestr(name, data)
    return buf.getvalue()
