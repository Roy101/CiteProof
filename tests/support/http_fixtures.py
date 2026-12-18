"""Recorded HTTP fixtures: on-disk format, loader, writer and strict fixture transport.

Format. One directory per case, ``tests/fixtures/http/<provider>/<case>/``::

    request.json     the request as the provider builds it (see below)
    response.json    one answer, or a list of answers for sequences ("503 then 200")
    body*.json|xml|html|txt|bin   raw response bodies, referenced by name from response.json
    request-body.bin raw request body (POST batches only)
    NOTE.md          header block of ``key: value`` lines (expectations, provenance), then prose

A case with several requests (a provider that needs two calls) uses numbered
sub-directories instead of the two JSON files at the top: ``01-lookup/request.json``,
``01-lookup/response.json``, ``02-fallback/...``; ``NOTE.md`` stays at the case level.

``request.json``::

    {"provider": "crossref", "method": "GET", "url": "https://api.crossref.org/works/10.1/x",
     "params": [["rows", "5"]], "headers": [["accept", "application/json"]],
     "credentials": [], "body_file": null, "body_sha256": null, "timeout_s": 20.0,
     "sanitized_url": "...", "request_fingerprint": "<sha256>", "queries": [<OutboundQuery>]}

Credentials appear only as slots (:class:`~citeproof.providers.transport.Credential`):
their values are injected by the network transport and are never in a request, so they
can never be in a fixture or a fingerprint.

``response.json`` answers are ``{"status": 200, "headers": [[k, v]], "body_file":
"body.json", "retrieved_at": "2026-12-11T10:00:00Z"}`` (headers allow-listed,
lower-cased, sorted; ``retrieved_at`` optional, default ``FIXTURE_TIME``) or
``{"transport_error": "timeout"}``.

``NOTE.md`` header keys (one per line, until the first blank line):

=================  ==========================================================================
``kind``           required. Case category, e.g. ``found``, ``not_found``, ``rate_limited``,
                   ``server_error``, ``timeout``, ``anti_bot``, ``schema_drift`` (the kinds
                   every provider must ship, :data:`REQUIRED_KINDS`), or any other slug.
``expect``         required. ``found`` / ``not_found`` / ``unavailable``; a comma list gives
                   one value per call of a batch (in call order).
``reason``         the expected ``UnavailableReason`` (comma list allowed) when unavailable.
``not_found_rule`` the expected rule id when ``not_found`` (e.g. ``crossref.404_text_plain@1``).
``call``           ``lookup_by_id`` / ``search`` / ``lookup_batch`` / ``resolve``; inferred
                   from the first request's queries when omitted.
``synthetic``      required. ``true`` for derived failure cases (429, 5xx, timeout, anti-bot,
                   drift), ``false`` for live recordings.
``recorded``       required. ISO date of the recording (or of derivation for synthetic ones).
``source``         where it was recorded or what it was derived from.
``redacted``       ``true`` if configured secrets were redacted from a body when recording.
=================  ==========================================================================

Loading checks the files against each other: the recorded fingerprint must equal the
fingerprint of the request rebuilt from ``request.json``, every body file must exist and
every header must be allow-listed. :class:`StrictFixtureTransport` then fails loudly
(:class:`FixtureMismatch`, an ``AssertionError`` that providers do not swallow) when a
provider sends a request whose fingerprint was not recorded, with a field-by-field
comparison against the closest recorded request.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import quote, quote_plus

from citeproof.model.enums import Outcome, RetrievalMode, UnavailableReason
from citeproof.model.provider import OutboundQuery
from citeproof.providers.transport import (
    FIXTURE_TIME,
    Credential,
    FixtureAnswer,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    TransportError,
)

__all__ = [
    "NOTE_FILE",
    "REQUEST_FILE",
    "REQUIRED_KINDS",
    "RESPONSE_FILE",
    "CallKind",
    "FixtureCase",
    "FixtureFormatError",
    "FixtureMismatch",
    "FixtureNote",
    "RecordedExchange",
    "RecordedRequest",
    "StrictFixtureTransport",
    "body_file_name",
    "build_transport",
    "describe_request_difference",
    "find_secrets",
    "load_case",
    "load_cases",
    "redact_secrets",
    "write_case",
]

REQUEST_FILE = "request.json"
RESPONSE_FILE = "response.json"
NOTE_FILE = "NOTE.md"
REQUEST_BODY_FILE = "request-body.bin"

#: Kinds every provider ships (the common provider acceptance), with the outcome each must give.
REQUIRED_KINDS: Mapping[str, Outcome] = {
    "found": Outcome.FOUND,
    "not_found": Outcome.NOT_FOUND,
    "rate_limited": Outcome.UNAVAILABLE,
    "server_error": Outcome.UNAVAILABLE,
    "timeout": Outcome.UNAVAILABLE,
    "anti_bot": Outcome.UNAVAILABLE,
    "schema_drift": Outcome.UNAVAILABLE,
}

CallKind = Literal["lookup_by_id", "search", "lookup_batch", "resolve"]
_CALL_KINDS: tuple[str, ...] = ("lookup_by_id", "search", "lookup_batch", "resolve")
_NOTE_KEYS = frozenset(
    {"kind", "expect", "reason", "not_found_rule", "call", "synthetic", "recorded", "source", "redacted"}
)
_NOTE_REQUIRED = ("kind", "expect", "synthetic", "recorded")


class FixtureFormatError(ValueError):
    """A fixture directory is malformed or internally inconsistent."""


class FixtureMismatch(AssertionError):
    """A provider sent a request that no fixture recorded (the request shape changed)."""


# ----------------------------------------------------------------------------- JSON helpers
def _dump_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FixtureFormatError(f"{path}: missing") from None
    except json.JSONDecodeError as exc:
        raise FixtureFormatError(f"{path}: invalid JSON ({exc})") from None


def _pairs(value: Any, where: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or not all(
        isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p) for p in value
    ):
        raise FixtureFormatError(f"{where}: expected a list of [name, value] string pairs")
    return tuple((p[0], p[1]) for p in value)


def _parse_time(value: Any, where: str) -> datetime:
    if value is None:
        return FIXTURE_TIME
    if not isinstance(value, str):
        raise FixtureFormatError(f"{where}: retrieved_at must be an ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise FixtureFormatError(f"{where}: invalid retrieved_at {value!r}") from None
    if parsed.tzinfo is None:
        raise FixtureFormatError(f"{where}: retrieved_at must carry a time zone")
    return parsed.astimezone(UTC)


def _format_time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def body_file_name(content_type: str | None, index: int = 0) -> str:
    """``body.json`` / ``body-2.xml`` ...: the extension follows the media type."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.endswith("json") or ct.endswith("+json"):
        ext = "json"
    elif ct.endswith("xml") or ct in ("application/atom+xml", "application/rss+xml"):
        ext = "xml"
    elif ct == "text/html":
        ext = "html"
    elif ct.startswith("text/"):
        ext = "txt"
    else:
        ext = "bin"
    return f"body.{ext}" if index == 0 else f"body-{index + 1}.{ext}"


# ----------------------------------------------------------------------------- the note
@dataclass(frozen=True)
class FixtureNote:
    """Parsed ``NOTE.md`` header: what the case is and what a provider must make of it."""

    kind: str
    expect: tuple[Outcome, ...]
    synthetic: bool
    recorded: str
    reason: tuple[UnavailableReason, ...] = ()
    not_found_rule: str | None = None
    call: CallKind | None = None
    source: str = ""
    redacted: bool = False
    text: str = ""

    def __post_init__(self) -> None:
        if not self.kind or not all(c.isalnum() or c == "_" for c in self.kind):
            raise FixtureFormatError(f"kind {self.kind!r} must be a snake_case slug")
        if not self.expect:
            raise FixtureFormatError("expect must name at least one outcome")
        required = REQUIRED_KINDS.get(self.kind)
        if required is not None and any(o is not required for o in self.expect):
            raise FixtureFormatError(f"kind {self.kind!r} must expect {required.value!r}")
        if Outcome.NOT_FOUND in self.expect and self.not_found_rule is None:
            raise FixtureFormatError(
                "a not_found expectation needs not_found_rule (VERIFICATION_PROTOCOL §6)"
            )
        if Outcome.UNAVAILABLE in self.expect and not self.reason:
            raise FixtureFormatError("an unavailable expectation needs reason")

    def expected_outcome(self, index: int) -> Outcome:
        return self.expect[0] if len(self.expect) == 1 else self.expect[index]

    def expected_reason(self, index: int) -> UnavailableReason | None:
        if self.expected_outcome(index) is not Outcome.UNAVAILABLE:
            return None
        return self.reason[0] if len(self.reason) == 1 else self.reason[index]

    @classmethod
    def parse(cls, text: str, where: str = NOTE_FILE) -> FixtureNote:
        header: dict[str, str] = {}
        lines = text.splitlines()
        body_start = len(lines)
        for i, line in enumerate(lines):
            if not line.strip():
                body_start = i + 1
                break
            key, sep, value = line.partition(":")
            key = key.strip()
            if not sep or key not in _NOTE_KEYS:
                raise FixtureFormatError(
                    f"{where}: header line {i + 1} is not a known 'key: value' ({line!r})"
                )
            if key in header:
                raise FixtureFormatError(f"{where}: duplicate header key {key!r}")
            header[key] = value.strip()
        missing = [k for k in _NOTE_REQUIRED if k not in header]
        if missing:
            raise FixtureFormatError(f"{where}: missing header keys {missing}")
        call = header.get("call") or None
        if call is not None and call not in _CALL_KINDS:
            raise FixtureFormatError(f"{where}: call must be one of {_CALL_KINDS}")

        def flag(name: str) -> bool:
            value = header.get(name, "false").lower()
            if value not in ("true", "false"):
                raise FixtureFormatError(f"{where}: {name} must be true or false")
            return value == "true"

        def split(name: str) -> tuple[str, ...]:
            return tuple(v.strip() for v in header.get(name, "").split(",") if v.strip())

        try:
            expect = tuple(Outcome(v) for v in split("expect"))
            reason = tuple(UnavailableReason(v) for v in split("reason"))
        except ValueError as exc:
            raise FixtureFormatError(f"{where}: {exc}") from None
        try:
            return cls(
                kind=header["kind"],
                expect=expect,
                synthetic=flag("synthetic"),
                recorded=header["recorded"],
                reason=reason,
                not_found_rule=header.get("not_found_rule") or None,
                call=cast("CallKind | None", call),
                source=header.get("source", ""),
                redacted=flag("redacted"),
                text="\n".join(lines[body_start:]).strip(),
            )
        except FixtureFormatError as exc:
            raise FixtureFormatError(f"{where}: {exc}") from None

    def render(self) -> str:
        """``NOTE.md`` text (header block, blank line, prose)."""
        rows = [
            ("kind", self.kind),
            ("expect", ",".join(o.value for o in self.expect)),
            ("reason", ",".join(r.value for r in self.reason)),
            ("not_found_rule", self.not_found_rule or ""),
            ("call", self.call or ""),
            ("synthetic", "true" if self.synthetic else "false"),
            ("recorded", self.recorded),
            ("source", self.source),
            ("redacted", "true" if self.redacted else ""),
        ]
        head = "\n".join(f"{k}: {v}" for k, v in rows if v)
        return head + "\n\n" + (self.text.strip() + "\n" if self.text.strip() else "")


# ----------------------------------------------------------------------------- requests
@dataclass(frozen=True)
class RecordedRequest:
    """``request.json``: everything needed to rebuild the request and its fingerprint."""

    request: HttpRequest
    request_fingerprint: str
    sanitized_url: str

    @classmethod
    def from_request(cls, request: HttpRequest) -> RecordedRequest:
        return cls(request, request.fingerprint(), request.sanitized_url())

    def to_json(self) -> dict[str, Any]:
        r = self.request
        return {
            "provider": r.provider,
            "method": r.method,
            "url": r.url,
            "params": [list(p) for p in r.params],
            "headers": [list(h) for h in r.headers],
            "credentials": [c.model_dump(mode="json") for c in r.credentials],
            "body_file": None if r.body is None else REQUEST_BODY_FILE,
            "body_sha256": None if r.body is None else _sha256(r.body),
            "timeout_s": r.timeout_s,
            "sanitized_url": self.sanitized_url,
            "request_fingerprint": self.request_fingerprint,
            "queries": [q.model_dump(mode="json") for q in r.queries],
        }

    @classmethod
    def from_json(cls, data: Any, directory: Path) -> RecordedRequest:
        where = str(directory / REQUEST_FILE)
        if not isinstance(data, dict):
            raise FixtureFormatError(f"{where}: expected an object")
        known = {
            "provider", "method", "url", "params", "headers", "credentials", "body_file",
            "body_sha256", "timeout_s", "sanitized_url", "request_fingerprint", "queries",
        }  # fmt: skip
        unknown = sorted(set(data) - known)
        if unknown:
            raise FixtureFormatError(f"{where}: unknown keys {unknown}")
        body: bytes | None = None
        if data.get("body_file") is not None:
            body_path = directory / str(data["body_file"])
            if not body_path.is_file():
                raise FixtureFormatError(f"{where}: request body file {body_path.name} is missing")
            body = body_path.read_bytes()
            if _sha256(body) != data.get("body_sha256"):
                raise FixtureFormatError(f"{where}: body_sha256 does not match {body_path.name}")
        elif data.get("body_sha256") is not None:
            raise FixtureFormatError(f"{where}: body_sha256 without body_file")
        try:
            request = HttpRequest(
                provider=data["provider"],
                method=data.get("method", "GET"),
                url=data["url"],
                params=_pairs(data.get("params", []), where),
                headers=_pairs(data.get("headers", []), where),
                body=body,
                credentials=tuple(Credential.model_validate(c) for c in data.get("credentials", [])),
                timeout_s=data.get("timeout_s", 20.0),
                queries=tuple(OutboundQuery.model_validate(q) for q in data.get("queries", [])),
            )
        except (KeyError, ValueError) as exc:
            raise FixtureFormatError(f"{where}: invalid request: {exc}") from None
        recorded_fp = data.get("request_fingerprint")
        if recorded_fp != request.fingerprint():
            raise FixtureFormatError(
                f"{where}: recorded request_fingerprint {recorded_fp} != fingerprint of the request "
                f"rebuilt from this file {request.fingerprint()} (the file was edited inconsistently)"
            )
        if data.get("sanitized_url") != request.sanitized_url():
            raise FixtureFormatError(f"{where}: sanitized_url does not match url + params")
        return cls(request, request.fingerprint(), request.sanitized_url())


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ----------------------------------------------------------------------------- answers
def _answer_from_json(item: Any, fingerprint: str, directory: Path, index: int) -> FixtureAnswer:
    where = f"{directory / RESPONSE_FILE} answer {index + 1}"
    if not isinstance(item, dict):
        raise FixtureFormatError(f"{where}: expected an object")
    if "transport_error" in item:
        if set(item) != {"transport_error"}:
            raise FixtureFormatError(f"{where}: a transport_error answer has no other keys")
        try:
            return UnavailableReason(item["transport_error"])
        except ValueError:
            raise FixtureFormatError(
                f"{where}: unknown transport_error {item['transport_error']!r}"
            ) from None
    unknown = sorted(set(item) - {"status", "headers", "body_file", "retrieved_at"})
    if unknown or "status" not in item:
        raise FixtureFormatError(
            f"{where}: expected status/headers/body_file/retrieved_at, got {sorted(item)}"
        )
    body = b""
    if item.get("body_file") is not None:
        body_path = directory / str(item["body_file"])
        if not body_path.is_file():
            raise FixtureFormatError(f"{where}: body file {body_path.name} is missing")
        body = body_path.read_bytes()
    try:
        return HttpResponse(
            request_fingerprint=fingerprint,
            status=item["status"],
            headers=_pairs(item.get("headers", []), where),
            body=body,
            retrieved_at=_parse_time(item.get("retrieved_at"), where),
        )
    except ValueError as exc:
        raise FixtureFormatError(f"{where}: {exc}") from None


@dataclass(frozen=True)
class RecordedExchange:
    """One recorded request and its answer(s), consumed in order (the last one repeats)."""

    directory: Path
    recorded: RecordedRequest
    answers: tuple[FixtureAnswer, ...]

    @property
    def fingerprint(self) -> str:
        return self.recorded.request_fingerprint

    def with_retrieved_at(self, when: datetime) -> RecordedExchange:
        """Same exchange with every response's ``retrieved_at`` replaced (clock-reading probe)."""
        answers = tuple(
            a.model_copy(update={"retrieved_at": when}) if isinstance(a, HttpResponse) else a
            for a in self.answers
        )
        return RecordedExchange(self.directory, self.recorded, answers)


def _load_exchange(directory: Path) -> RecordedExchange:
    recorded = RecordedRequest.from_json(_read_json(directory / REQUEST_FILE), directory)
    raw = _read_json(directory / RESPONSE_FILE)
    items = raw if isinstance(raw, list) else [raw]
    if not items:
        raise FixtureFormatError(f"{directory / RESPONSE_FILE}: no answers")
    answers = tuple(
        _answer_from_json(item, recorded.request_fingerprint, directory, i) for i, item in enumerate(items)
    )
    return RecordedExchange(directory, recorded, answers)


# ----------------------------------------------------------------------------- cases
@dataclass(frozen=True)
class FixtureCase:
    """A loaded case directory: its note and its recorded exchanges (in directory order)."""

    provider: str
    name: str
    path: Path
    note: FixtureNote
    exchanges: tuple[RecordedExchange, ...]

    @property
    def id(self) -> str:
        return f"{self.provider}/{self.name}"

    @property
    def call(self) -> CallKind:
        """How to invoke the provider for this case (NOTE ``call`` or inferred from queries)."""
        if self.note.call is not None:
            return self.note.call
        queries = self.exchanges[0].recorded.request.queries
        if self.provider == "doi_ra":
            return "resolve"
        if len(queries) > 1:
            return "lookup_batch"
        if queries[0].mode is RetrievalMode.SEARCH:
            return "search"
        return "lookup_by_id"

    @property
    def queries(self) -> tuple[OutboundQuery, ...]:
        """The queries of the first request: the input the case is about."""
        return self.exchanges[0].recorded.request.queries

    def answers_map(self, *, retrieved_at: datetime | None = None) -> dict[str, list[FixtureAnswer]]:
        exchanges = (
            self.exchanges
            if retrieved_at is None
            else tuple(e.with_retrieved_at(retrieved_at) for e in self.exchanges)
        )
        return {e.fingerprint: list(e.answers) for e in exchanges}

    def transport(self, *, retrieved_at: datetime | None = None) -> StrictFixtureTransport:
        """A fresh strict transport answering exactly this case's recorded requests."""
        return build_transport([self], retrieved_at=retrieved_at)


def load_case(path: Path) -> FixtureCase:
    """Load one case directory (``<provider>/<case>/``)."""
    path = Path(path)
    if not path.is_dir():
        raise FixtureFormatError(f"{path}: not a directory")
    note_path = path / NOTE_FILE
    if not note_path.is_file():
        raise FixtureFormatError(f"{note_path}: missing")
    note = FixtureNote.parse(note_path.read_text(encoding="utf-8"), str(note_path))
    if (path / REQUEST_FILE).exists():
        exchanges: tuple[RecordedExchange, ...] = (_load_exchange(path),)
    else:
        subdirs = sorted(
            (p for p in path.iterdir() if p.is_dir() and p.name[:1].isdigit()), key=lambda p: p.name
        )
        if not subdirs:
            raise FixtureFormatError(f"{path}: neither {REQUEST_FILE} nor numbered exchange directories")
        exchanges = tuple(_load_exchange(d) for d in subdirs)
    providers = {e.recorded.request.provider for e in exchanges}
    if len(providers) != 1:
        raise FixtureFormatError(f"{path}: requests name several providers {sorted(providers)}")
    seen: set[str] = set()
    for e in exchanges:
        if e.fingerprint in seen:
            raise FixtureFormatError(f"{path}: two exchanges record the same request fingerprint")
        seen.add(e.fingerprint)
    return FixtureCase(providers.pop(), path.name, path, note, exchanges)


def load_cases(provider_dir: Path) -> tuple[FixtureCase, ...]:
    """All cases under a provider directory, sorted by name (``_*``/``.*`` dirs are ignored)."""
    provider_dir = Path(provider_dir)
    if not provider_dir.is_dir():
        raise FixtureFormatError(f"{provider_dir}: fixture directory does not exist")
    # Sort by name, not by Path: Windows paths compare case-insensitively.
    dirs = sorted(
        (p for p in provider_dir.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))),
        key=lambda p: p.name,
    )
    dirs = [d for d in dirs if d.name != "__pycache__"]
    return tuple(load_case(d) for d in dirs)


# ----------------------------------------------------------------------------- transport
def _request_fields(r: HttpRequest) -> dict[str, Any]:
    return {
        "provider": r.provider,
        "method": r.method,
        "url": r.url,
        "params": list(r.sorted_params()),
        "headers": sorted((k.lower(), v) for k, v in r.headers),
        "body_sha256": None if r.body is None else _sha256(r.body),
    }


def describe_request_difference(sent: HttpRequest, recorded: HttpRequest) -> str:
    """Field-by-field difference of the fingerprinted parts of two requests."""
    a, b = _request_fields(sent), _request_fields(recorded)
    lines = [f"  {k}: sent {a[k]!r} != recorded {b[k]!r}" for k in a if a[k] != b[k]]
    return "\n".join(lines) or "  (fingerprinted fields are equal)"


class StrictFixtureTransport:
    """A :class:`FixtureTransport` that fails loudly on unrecorded requests.

    Unknown fingerprints raise :class:`FixtureMismatch` (an AssertionError, never a
    TransportError, so a provider cannot turn a changed request shape into a quiet
    UNAVAILABLE). ``unused()`` lists recorded fingerprints that were never requested.
    """

    def __init__(
        self, exchanges: Iterable[RecordedExchange], *, retrieved_at: datetime | None = None
    ) -> None:
        answers: dict[str, list[FixtureAnswer]] = {}
        self._recorded: dict[str, RecordedExchange] = {}
        for e in exchanges:
            ex = e if retrieved_at is None else e.with_retrieved_at(retrieved_at)
            if ex.fingerprint in self._recorded:
                if self._recorded[ex.fingerprint].answers != ex.answers:
                    raise FixtureFormatError(
                        f"{ex.directory.as_posix()} and {self._recorded[ex.fingerprint].directory.as_posix()} record different "
                        "answers for the same request fingerprint"
                    )
                continue
            self._recorded[ex.fingerprint] = ex
            answers[ex.fingerprint] = list(ex.answers)
        self._inner = FixtureTransport(answers)

    @property
    def calls(self) -> list[str]:
        """Fingerprints sent, in order."""
        return self._inner.calls

    def recorded(self) -> tuple[RecordedExchange, ...]:
        return tuple(self._recorded[fp] for fp in sorted(self._recorded))

    def unused(self) -> tuple[str, ...]:
        return tuple(sorted(set(self._recorded) - set(self.calls)))

    def send(self, request: HttpRequest) -> HttpResponse:
        fp = request.fingerprint()
        if fp not in self._recorded:
            raise FixtureMismatch(self._mismatch_message(request))
        return self._inner.send(request)

    def _mismatch_message(self, request: HttpRequest) -> str:
        msg = f"no recorded fixture for {request.method} {request.sanitized_url()} (fingerprint {request.fingerprint()})"
        if not self._recorded:
            return msg + "; the transport has no fixtures"

        def distance(e: RecordedExchange) -> tuple[int, str]:
            a, b = _request_fields(request), _request_fields(e.recorded.request)
            return (sum(a[k] != b[k] for k in a), e.fingerprint)

        closest = min(self._recorded.values(), key=distance)
        return (
            msg
            + f"\nclosest recorded request ({closest.directory.as_posix()}):\n"
            + describe_request_difference(request, closest.recorded.request)
            + "\nIf the request shape changed on purpose, re-record the fixture (scripts/record_fixtures.py)."
        )


def build_transport(
    cases: Sequence[FixtureCase], *, retrieved_at: datetime | None = None
) -> StrictFixtureTransport:
    """One strict transport answering every recorded request of ``cases``."""
    return StrictFixtureTransport((e for c in cases for e in c.exchanges), retrieved_at=retrieved_at)


# ----------------------------------------------------------------------------- secrets
def find_secrets(data: bytes, secrets: Iterable[str]) -> tuple[str, ...]:
    """Which of ``secrets`` (non-empty, also URL-encoded) occur in ``data``; sorted, values masked."""
    hits: list[str] = []
    for s in sorted({s for s in secrets if s}):
        forms = {s, quote(s, safe=""), quote_plus(s)}
        if any(f.encode("utf-8") in data for f in forms):
            hits.append(s[:2] + "***")
    return tuple(hits)


def redact_secrets(data: bytes, secrets: Iterable[str]) -> tuple[bytes, bool]:
    """Replace every occurrence of a secret (plain or URL-encoded) by ``REDACTED``."""
    changed = False
    for s in sorted({s for s in secrets if s}, key=lambda x: (-len(x), x)):
        for form in sorted({s, quote(s, safe=""), quote_plus(s)}, key=lambda x: (-len(x), x)):
            raw = form.encode("utf-8")
            if raw in data:
                data = data.replace(raw, b"REDACTED")
                changed = True
    return data, changed


# ----------------------------------------------------------------------------- writing
AnswerLike = HttpResponse | TransportError | UnavailableReason


def _write_text(path: Path, text: str) -> None:
    """Write UTF-8 with LF line endings on every platform (fixtures are compared byte for byte)."""
    path.write_bytes(text.encode("utf-8"))


def _write_exchange(
    directory: Path, request: HttpRequest, answers: Sequence[AnswerLike], out: list[Path]
) -> None:
    if not answers:
        raise ValueError("an exchange needs at least one answer")
    directory.mkdir(parents=True, exist_ok=True)
    recorded = RecordedRequest.from_request(request)
    req_json = recorded.to_json()
    if request.body is not None:
        (directory / REQUEST_BODY_FILE).write_bytes(request.body)
        out.append(directory / REQUEST_BODY_FILE)
    _write_text(directory / REQUEST_FILE, _dump_json(req_json))
    out.append(directory / REQUEST_FILE)
    items: list[dict[str, Any]] = []
    for i, ans in enumerate(answers):
        if isinstance(ans, (TransportError, UnavailableReason)):
            reason = ans.reason if isinstance(ans, TransportError) else ans
            items.append({"transport_error": reason.value})
            continue
        if ans.request_fingerprint != recorded.request_fingerprint:
            raise ValueError("response.request_fingerprint does not match the request")
        name = body_file_name(ans.header("content-type"), i)
        (directory / name).write_bytes(ans.body)
        out.append(directory / name)
        items.append(
            {
                "status": ans.status,
                "headers": [list(h) for h in ans.headers],
                "body_file": name,
                "retrieved_at": _format_time(ans.retrieved_at),
            }
        )
    payload: Any = items[0] if len(items) == 1 else items
    _write_text(directory / RESPONSE_FILE, _dump_json(payload))
    out.append(directory / RESPONSE_FILE)


def write_case(
    case_dir: Path,
    exchanges: Sequence[tuple[HttpRequest, Sequence[AnswerLike]]],
    note: FixtureNote,
    *,
    overwrite: bool = False,
) -> tuple[Path, ...]:
    """Write a case directory in the recorded format and return the files written.

    One exchange is written flat; several go to ``01/``, ``02/``, ... sub-directories. The
    result is loaded back and checked (fingerprints, bodies) before returning.
    """
    case_dir = Path(case_dir)
    if case_dir.exists() and any(case_dir.iterdir()):
        if not overwrite:
            raise FileExistsError(f"{case_dir} exists and is not empty (use overwrite)")
        for p in sorted(case_dir.rglob("*"), reverse=True):
            if p.is_file():
                p.unlink()
            elif p.is_dir():
                p.rmdir()
    if not exchanges:
        raise ValueError("a case needs at least one exchange")
    case_dir.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    if len(exchanges) == 1:
        _write_exchange(case_dir, exchanges[0][0], exchanges[0][1], out)
    else:
        for i, (req, answers) in enumerate(exchanges, start=1):
            _write_exchange(case_dir / f"{i:02d}", req, answers, out)
    _write_text(case_dir / NOTE_FILE, note.render())
    out.append(case_dir / NOTE_FILE)
    load_case(case_dir)  # round-trip check
    # Compare as text: Windows paths sort case-insensitively, which would reorder NOTE.md.
    return tuple(sorted(out, key=lambda p: p.as_posix()))
