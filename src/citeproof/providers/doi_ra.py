"""doi.org/ra registration-agency resolver (batched); 'DOI does not exist' is the only NOT_FOUND.

``GET https://doi.org/ra/{doi1},{doi2},...`` answers HTTP 200 ``application/json`` with one
object per DOI, in request order (research note 02 section 6, re-recorded for the fixtures):

* ``{"DOI": "10.1038/nature14539", "RA": "Crossref"}``: registered with that agency (FOUND);
* ``{"DOI": "10.9999/x", "status": "DOI does not exist"}``: NOT_FOUND under the documented
  rule ``doi_ra.does_not_exist@1`` (VERIFICATION_PROTOCOL.md section 6);
* any other ``status`` (``"Invalid DOI"``, ...): UNAVAILABLE(unexpected_response).

Batch absence is not absence (``batch_absence_means = "unknown"``): doi.org answers every sent
DOI with an object, a nonexistent one included (recorded live, SICI DOIs too), so a DOI that
was sent but has no object in the answer (an empty list, a dropped DOI) is
UNAVAILABLE(unexpected_response), never NOT_FOUND. A malformed answer (not a JSON list of
objects with a ``DOI`` string) is UNAVAILABLE(unexpected_response) for every DOI of the
batch; an HTML page on a 2xx is UNAVAILABLE(anti_bot) (an interception page, doi.org is behind
a CDN); 429, 5xx, 401, 403, 3xx and 202 follow :func:`~citeproof.providers.base.default_http_outcome`.

Batching: the input DOIs are de-duplicated and sorted, then chunked into slices of at most
:data:`MAX_BATCH` DOIs whose encoded path also stays under :data:`MAX_PATH_CHARS`. A DOI is
percent-encoded in the path (a comma inside a DOI becomes ``%2C``, which doi.org decodes
back, so it cannot split the list). Each batch request lists one
:class:`~citeproof.model.provider.OutboundQuery` per DOI. Every DOI gets its own
:class:`~citeproof.model.evidence.Evidence` interpreting the shared exchange (its outcome and
the JSON paths read for it, ``query_interpretation = "doi:<doi>"``), so a FOUND and a
NOT_FOUND answer from one batch never share an evidence record.

:func:`batch_slices` splits a batch answer into per-DOI singleton requests and bodies for
``CachingTransport.store_slices`` (ARCHITECTURE.md section 6, FR-042).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, ClassVar, Final
from urllib.parse import quote

from citeproof.model.base import canonical_dumps
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    RetrievalMode,
    UnavailableReason,
)
from citeproof.model.evidence import Evidence
from citeproof.model.identifiers import PATTERNS, Identifier
from citeproof.model.provider import OutboundQuery
from citeproof.providers.base import (
    ProviderCapabilities,
    RaResult,
    RateLimitPolicy,
    RegistrationAgencyResolver,
    default_http_outcome,
)
from citeproof.providers.transport import (
    HttpRequest,
    HttpResponse,
    TransportError,
    exchange_for_error,
    exchange_for_response,
)

__all__ = [
    "BASE_URL",
    "DOES_NOT_EXIST",
    "MAX_BATCH",
    "MAX_PATH_CHARS",
    "NOT_FOUND_RULE",
    "DoiRaResolver",
    "batch_slices",
    "chunk_dois",
    "encode_doi",
]

BASE_URL: Final = "https://doi.org/ra/"
#: The documented "no such DOI" status (VERIFICATION_PROTOCOL.md section 6).
DOES_NOT_EXIST: Final = "DOI does not exist"
NOT_FOUND_RULE: Final = "doi_ra.does_not_exist@1"
#: DOIs per request. doi.org/ra answered a 60-DOI batch when recorded (2026-12-12); the
#: maximum is undocumented, so CiteProof stays well below it.
MAX_BATCH: Final = 20
#: Upper bound for the encoded ``{doi},{doi}`` path of one request (URL hygiene).
MAX_PATH_CHARS: Final = 1800
#: Characters left unencoded in a DOI path segment. ``,`` (the list separator), ``;`` (a
#: path-parameter delimiter for some servers), ``?``, ``#``, ``%``, ``<``, ``>``, space and
#: every non-ASCII character are percent-encoded.
_SAFE: Final = "/()-._~:@!$&'*+="
_DOI_RE: Final = re.compile(PATTERNS[IdentifierType.DOI])


def encode_doi(doi: str) -> str:
    """The DOI as one percent-encoded path segment of a doi.org/ra request."""
    return quote(doi, safe=_SAFE)


def _is_canonical_doi(value: str) -> bool:
    return _DOI_RE.fullmatch(value) is not None


def chunk_dois(dois: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """De-duplicate, sort and chunk canonical DOIs (``MAX_BATCH`` per chunk, bounded path length)."""
    chunks: list[tuple[str, ...]] = []
    current: list[str] = []
    length = 0
    for doi in sorted(set(dois)):
        size = len(encode_doi(doi)) + (1 if current else 0)
        if current and (len(current) >= MAX_BATCH or length + size > MAX_PATH_CHARS):
            chunks.append(tuple(current))
            current, length = [], 0
            size = len(encode_doi(doi))
        current.append(doi)
        length += size
    if current:
        chunks.append(tuple(current))
    return tuple(chunks)


def _query(doi: str) -> OutboundQuery:
    return OutboundQuery(
        provider="doi_ra",
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.DOI, value=doi),
    )


@dataclass(frozen=True, slots=True)
class _Entry:
    """What one DOI's answer says: (outcome, agency, reason, json paths read)."""

    outcome: Outcome
    agency: str | None
    reason: UnavailableReason | None
    paths: tuple[str, ...]


def _media_type(response: HttpResponse) -> str:
    return (response.header("content-type") or "").split(";")[0].strip().lower()


def _parse_list(body: bytes) -> list[dict[str, Any]] | None:
    """The answer as a list of objects that each carry a ``DOI`` string, or None (drift)."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, list):
        return None
    if not all(isinstance(e, dict) and isinstance(e.get("DOI"), str) for e in data):
        return None
    return data


def _interpret(chunk: tuple[str, ...], entries: list[dict[str, Any]]) -> dict[str, _Entry]:
    """Per sent DOI: its answer. The answer's ``DOI`` echoes the sent value (decoded); it is
    compared case-insensitively because doi.org echoes the case it received."""
    by_doi: dict[str, list[int]] = {}
    for i, e in enumerate(entries):
        by_doi.setdefault(str(e["DOI"]).strip().lower(), []).append(i)
    out: dict[str, _Entry] = {}
    for doi in chunk:
        idx = by_doi.get(doi, [])
        if not idx:
            # doi.org lists every sent DOI; a missing one is an inconsistent answer.
            out[doi] = _Entry(Outcome.UNAVAILABLE, None, UnavailableReason.UNEXPECTED_RESPONSE, ("$[*].DOI",))
            continue
        answers: set[tuple[Outcome, str | None, UnavailableReason | None]] = set()
        paths: list[str] = []
        for i in idx:
            e = entries[i]
            ra = e.get("RA")
            status = e.get("status")
            paths.append(f"$[{i}].DOI")
            if isinstance(ra, str) and ra.strip() and status is None:
                answers.add((Outcome.FOUND, ra.strip(), None))
                paths.append(f"$[{i}].RA")
            elif ra is None and isinstance(status, str) and status.strip() == DOES_NOT_EXIST:
                answers.add((Outcome.NOT_FOUND, None, None))
                paths.append(f"$[{i}].status")
            else:
                answers.add((Outcome.UNAVAILABLE, None, UnavailableReason.UNEXPECTED_RESPONSE))
                paths.append(f"$[{i}].status" if "status" in e else f"$[{i}]")
        if len(answers) != 1:  # contradictory duplicate answers for one DOI
            answers = {(Outcome.UNAVAILABLE, None, UnavailableReason.UNEXPECTED_RESPONSE)}
        outcome, agency, reason = answers.pop()
        out[doi] = _Entry(outcome, agency, reason, tuple(sorted(set(paths))))
    return out


class DoiRaResolver(RegistrationAgencyResolver):
    """doi.org/ra: the registration agency of every DOI reading, before any existence verdict."""

    name: ClassVar[str] = "doi_ra"
    adapter_version: ClassVar[str] = "1"

    def capabilities(self) -> ProviderCapabilities:
        """Static description; doi.org/ra is keyless and paced at 2 requests per second."""
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.REGISTRATION_AGENCY,
            lookup_id_types=(IdentifierType.DOI,),
            max_batch=MAX_BATCH,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="none",
            rate_limit=RateLimitPolicy(min_interval_ms=500, max_concurrency=1),
            data_license="facts-not-copyrightable",
            terms_url="https://www.doi.org/the-identifier/resources/factsheets/doi-resolution-documentation",
        )

    def build_request(self, chunk: tuple[str, ...]) -> HttpRequest:
        """The batch request for one chunk of canonical DOIs (as produced by :func:`chunk_dois`)."""
        return HttpRequest(
            provider=self.name,
            url=BASE_URL + ",".join(encode_doi(d) for d in chunk),
            headers=(("accept", "application/json"),),
            timeout_s=self.context.timeout_s,
            queries=tuple(_query(d) for d in chunk),
        )

    def resolve(self, dois: tuple[str, ...]) -> tuple[tuple[RaResult, ...], tuple[Evidence, ...]]:
        """Resolve RAs for normalized DOIs. Output order == input order (duplicates repeat the
        answer). A value that is not a canonical DOI is UNAVAILABLE(unsupported) and not sent."""
        valid = tuple(d for d in dois if _is_canonical_doi(d))
        answers: dict[str, RaResult] = {}
        evidence: list[Evidence] = []
        seen: set[str] = set()
        for chunk in chunk_dois(valid):
            for part in self.plan_chunk(chunk):
                results, chunk_evidence = self._resolve_chunk(part)
                answers.update(results)
                for ev in chunk_evidence:
                    if ev.evidence_id not in seen:
                        seen.add(ev.evidence_id)
                        evidence.append(ev)
        out: list[RaResult] = []
        for d in dois:
            hit = answers.get(d)
            if hit is None:
                hit = RaResult(
                    doi=d, outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.UNSUPPORTED
                )
            out.append(hit)
        return tuple(out), tuple(evidence)

    def plan_chunk(self, chunk: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
        """The requests one chunk is sent as (FR-042, partial reuse of stored batch slices).

        Without a probe, or when the whole batch is stored, the chunk is one batch. Otherwise
        every DOI whose singleton slice is stored is asked for alone (answered from storage)
        and the remaining DOIs go out as one batch, so adding a DOI to a bibliography
        re-requests only the DOIs that have no stored answer. The order is fixed: the
        singletons in DOI order, then the remainder."""
        if self.probe is None or len(chunk) == 1 or self.probe.has_response(self.build_request(chunk)):
            return (chunk,)
        stored = tuple(d for d in chunk if self.probe.has_response(self.build_request((d,))))
        if not stored:
            return (chunk,)
        rest = tuple(d for d in chunk if d not in stored)
        return (*((d,) for d in stored), *((rest,) if rest else ()))

    # ------------------------------------------------------------------ one batch
    def _resolve_chunk(self, chunk: tuple[str, ...]) -> tuple[dict[str, RaResult], list[Evidence]]:
        request = self.build_request(chunk)
        try:
            response = self.transport.send(request)
        except TransportError as err:
            exchange = exchange_for_error(request, err)
            ev = Evidence.build(
                kind=EvidenceKind.HTTP,
                provider=self.name,
                adapter_version=self.adapter_version,
                request_fingerprint=exchange.request_fingerprint,
                exchange_id=exchange.exchange_id,
                method=request.method,
                sanitized_url=exchange.sanitized_url,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=err.reason,
                retrieved_at=err.retrieved_at,
            )
            return {
                d: RaResult(
                    doi=d,
                    outcome=Outcome.UNAVAILABLE,
                    unavailable_reason=err.reason,
                    evidence_id=ev.evidence_id,
                )
                for d in chunk
            }, [ev]

        reason = self._batch_failure(response)
        if reason is not None:
            ev = self._evidence(request, response, Outcome.UNAVAILABLE, reason, (), None)
            return {
                d: RaResult(
                    doi=d, outcome=Outcome.UNAVAILABLE, unavailable_reason=reason, evidence_id=ev.evidence_id
                )
                for d in chunk
            }, [ev]

        entries = _parse_list(response.body)
        assert entries is not None  # _batch_failure checked it
        interpreted = _interpret(chunk, entries)
        results: dict[str, RaResult] = {}
        evidence: list[Evidence] = []
        for doi in chunk:
            entry = interpreted[doi]
            ev = self._evidence(request, response, entry.outcome, entry.reason, entry.paths, doi)
            evidence.append(ev)
            results[doi] = RaResult(
                doi=doi,
                outcome=entry.outcome,
                agency=entry.agency,
                unavailable_reason=entry.reason,
                evidence_id=ev.evidence_id,
            )
        return results, evidence

    def _batch_failure(self, response: HttpResponse) -> UnavailableReason | None:
        """Why the whole batch answer is unusable, or None when it is a well-formed 200 list."""
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            return reason
        if 200 <= response.status < 300 and _media_type(response) in ("text/html", "application/xhtml+xml"):
            return UnavailableReason.ANTI_BOT
        if response.status != 200:
            return UnavailableReason.UNEXPECTED_RESPONSE
        if _parse_list(response.body) is None:
            return UnavailableReason.UNEXPECTED_RESPONSE
        return None

    def _evidence(
        self,
        request: HttpRequest,
        response: HttpResponse,
        outcome: Outcome,
        reason: UnavailableReason | None,
        paths: tuple[str, ...],
        doi: str | None,
    ) -> Evidence:
        exchange = exchange_for_response(request, response)
        return Evidence.build(
            kind=EvidenceKind.HTTP,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=exchange.request_fingerprint,
            exchange_id=exchange.exchange_id,
            method=request.method,
            sanitized_url=exchange.sanitized_url,
            http_status=response.status,
            outcome=outcome,
            unavailable_reason=reason,
            not_found_rule=NOT_FOUND_RULE if outcome is Outcome.NOT_FOUND else None,
            response_sha256=response.body_sha256(),
            response_media_type=_media_type(response) or None,
            response_size=len(response.body),
            json_paths_used=paths,
            query_interpretation=None if doi is None else f"doi:{doi}",
            retrieved_at=response.retrieved_at,
            attempts=response.attempts,
            elapsed_ms=response.elapsed_ms,
            from_cache=response.from_cache,
        )


def batch_slices(request: HttpRequest, response: HttpResponse) -> tuple[tuple[HttpRequest, bytes], ...]:
    """Per-DOI singleton requests and bodies for caching a well-formed batch answer.

    Each slice is the request :meth:`DoiRaResolver.build_request` builds for that DOI alone,
    with the DOI's own answer objects as a JSON list. A DOI absent from the answer gets no
    slice (its answer is unavailable, so nothing is cached for it). Returns () for an answer
    that is not a well-formed 200 JSON list.
    """
    if response.status != 200 or request.provider != DoiRaResolver.name:
        return ()
    entries = _parse_list(response.body)
    if entries is None:
        return ()
    out: list[tuple[HttpRequest, bytes]] = []
    for q in request.queries:
        if q.identifier is None:
            continue
        doi = q.identifier.value
        own = [e for e in entries if str(e["DOI"]).strip().lower() == doi]
        if not own:
            continue
        single = HttpRequest(
            provider=request.provider,
            method=request.method,
            url=BASE_URL + encode_doi(doi),
            params=request.params,
            headers=request.headers,
            credentials=request.credentials,
            timeout_s=request.timeout_s,
            queries=(q,),
        )
        out.append((single, canonical_dumps(own)))
    return tuple(out)
