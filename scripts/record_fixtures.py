#!/usr/bin/env python3
"""Record provider HTTP fixtures from live registries (opt-in; CONTRIBUTING.md, "Provider fixtures").

Usage::

    CITEPROOF_LIVE=1 .venv/bin/python scripts/record_fixtures.py SPEC.toml [--case NAME ...]
        [--overwrite] [--dry-run]

The script refuses to send anything unless ``CITEPROOF_LIVE=1`` is set. ``--dry-run``
prints the planned requests without sending; a selection made only of synthetic cases
(see below) needs no network and runs without the flag.

Spec file (TOML)::

    provider = "crossref"                       # provider name (citeproof.providers.registry)
    output = "tests/fixtures/http/crossref"     # relative to the repository root
    min_interval_ms = 1000                      # optional; never faster than the provider's pacing
    max_requests = 25                           # optional run budget (default 25)

    # Provider mode: the implemented provider class builds the requests.
    [[case]]
    name = "found_doi"
    kind = "found"                              # NOTE.md kind (REQUIRED_KINDS or any slug)
    call = "lookup_by_id"                       # lookup_by_id | search | lookup_batch | resolve
    identifier = { type = "doi", value = "10.1109/cvpr.2016.90" }
    # search: title = "...", author_surnames = ["He"], year = 2016
    # lookup_batch: identifiers = [{ type = "doi", value = "..." }, ...]; resolve: dois = ["..."]
    expect = "found"                            # optional in provider mode (observed value is used)
    note = "Free text for NOTE.md"

    # Raw mode: for a provider that is not implemented yet, give the request explicitly.
    [[case]]
    name = "not_found_404"
    kind = "not_found"
    expect = "not_found"
    not_found_rule = "crossref.404_text_plain@1"
    [case.request]
    url = "https://api.crossref.org/works/10.1234/does-not-exist"
    params = [["rows", "5"]]
    headers = [["accept", "application/json"]]
    queries = [{ mode = "identifier_lookup",
                 identifier = { type = "doi", value = "10.1234/does-not-exist" } }]

    # Synthetic failure case derived from a recorded one (no network; labelled synthetic).
    [[case]]
    name = "rate_limited"
    kind = "rate_limited"
    expect = "unavailable"
    reason = "rate_limited"
    derive_from = "found_doi"                   # reuse that case's request (from this run or disk)
    answers = [{ status = 429, headers = [["content-type", "text/plain"]], body = "" }]
    # or answers = [{ transport_error = "timeout" }], or several answers for a sequence
    # body_path = "relative/file" may replace body for real captured error pages
    note = "Shape observed in docs/research/02-crossref.md section 2.2."

Transport stack (outermost first): PrivacyGuard -> capture -> RecordingTransport (in-memory
SnapshotBuilder) -> pacing/budget -> ``HttpxTransport`` (``citeproof.adapters.http``, the
same sender a live run uses, ARCHITECTURE.md section 14): fixed User-Agent
``CiteProof/<major.minor> (+https://citeproof.palashroy.me/)`` without any email,
redirects followed (credentials dropped when a redirect leaves the host), only allow-listed
response headers kept, bounded bodies, and credentials injected from
``CITEPROOF_CONTACT_EMAIL`` / ``CITEPROOF_<PROVIDER>_API_KEY`` only when the request names a
credential slot and the variable is set.

Sanitizing: requests never contain secrets (credentials are slots outside fingerprints),
headers are allow-listed, and any configured secret value found in a response body is
replaced by ``REDACTED`` (NOTE.md then says ``redacted: true``). After writing, every file
of the case is scanned again; a hit deletes the case and aborts. A review summary is
printed at the end.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import inspect
import os
import shutil
import sys
import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from tests.support.http_fixtures import (  # noqa: E402
    AnswerLike,
    FixtureNote,
    find_secrets,
    load_case,
    redact_secrets,
    write_case,
)

from citeproof import __version__  # noqa: E402
from citeproof.adapters.clock import SystemClock  # noqa: E402
from citeproof.adapters.http.httpx_transport import HttpxTransport  # noqa: E402
from citeproof.model.enums import Confidence, IdentifierType, Outcome, RetrievalMode, UnavailableReason  # noqa: E402
from citeproof.model.identifiers import Identifier  # noqa: E402
from citeproof.model.provider import OutboundQuery, PrivacyPolicy  # noqa: E402
from citeproof.model.snapshot import filter_response_headers  # noqa: E402
from citeproof.providers.base import (  # noqa: E402
    Provider,
    ProviderCall,
    ProviderContext,
    RegistrationAgencyResolver,
)
from citeproof.providers.registry import BUILTIN_PROVIDERS  # noqa: E402
from citeproof.providers.transport import (  # noqa: E402
    HttpRequest,
    HttpResponse,
    PrivacyGuardTransport,
    Transport,
    TransportError,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder  # noqa: E402

USER_AGENT = "CiteProof/{} (+https://citeproof.palashroy.me/)".format(".".join(__version__.split(".")[:2]))
DEFAULT_INTERVAL_MS = 1000
DEFAULT_MAX_REQUESTS = 25
MAX_REQUESTS_PER_CASE = 5


class RecorderError(Exception):
    """A spec or recording problem; the script exits with status 2."""


# ----------------------------------------------------------------------------- secrets
def configured_secrets(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Secret values from the environment: contact email and every CITEPROOF_*_API_KEY."""
    env = dict(os.environ if environ is None else environ)
    out: dict[str, str] = {}
    for k, v in sorted(env.items()):
        if v and (k == "CITEPROOF_CONTACT_EMAIL" or (k.startswith("CITEPROOF_") and k.endswith("_API_KEY"))):
            out[k] = v
    return out


def credential_value(provider: str, slot: str, environ: dict[str, str]) -> str | None:
    if slot == "contact_email":
        return environ.get("CITEPROOF_CONTACT_EMAIL") or None
    return environ.get(f"CITEPROOF_{provider.upper()}_API_KEY") or None


# ----------------------------------------------------------------------------- transports
def live_transport(
    provider: str, environ: dict[str, str], client: httpx.Client | None = None
) -> HttpxTransport:
    """The live sender: CiteProof's own :class:`HttpxTransport` (the only network code path),
    with the recorder's User-Agent and only the credentials configured in ``environ``
    (``CITEPROOF_CONTACT_EMAIL``, ``CITEPROOF_<PROVIDER>_API_KEY``)."""
    keys: dict[str, SecretStr] = {}
    key = credential_value(provider, "api_key", environ)
    if key is not None:
        keys[provider] = SecretStr(key)
    email = credential_value(provider, "contact_email", environ)
    return HttpxTransport(
        clock=SystemClock(),
        api_keys=keys,
        contact_email=SecretStr(email) if email is not None else None,
        client=client if client is not None else make_client(),
        user_agent=USER_AGENT,
    )


def make_client() -> httpx.Client:
    """The live httpx client (replaced by tests with an ``httpx.MockTransport`` client).
    Redirects are followed by :class:`HttpxTransport` itself, which drops credentials when a
    redirect leaves the original host."""
    return httpx.Client(follow_redirects=False)


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


class PacedTransport:
    """Spaces request starts by ``interval_ms`` and enforces the run and per-case budgets."""

    def __init__(self, inner: Transport, interval_ms: int, max_requests: int) -> None:
        self._inner = inner
        self._interval_s = interval_ms / 1000
        self._max = max_requests
        self._last: float | None = None
        self.sent = 0
        self.case_sent = 0

    def send(self, request: HttpRequest) -> HttpResponse:
        if self.sent >= self._max:
            raise RecorderError(f"run budget of {self._max} requests exhausted")
        if self.case_sent >= MAX_REQUESTS_PER_CASE:
            raise RecorderError(f"a case may send at most {MAX_REQUESTS_PER_CASE} requests")
        if self._last is not None:
            wait = self._interval_s - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
        self._last = time.monotonic()
        self.sent += 1
        self.case_sent += 1
        return self._inner.send(request)


class CaptureTransport:
    """Keeps every request and its outcome, in order, for writing the case."""

    def __init__(self, inner: Transport) -> None:
        self._inner = inner
        self.exchanges: list[tuple[HttpRequest, AnswerLike]] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        try:
            resp = self._inner.send(request)
        except TransportError as err:
            self.exchanges.append((request, err))
            raise
        self.exchanges.append((request, resp))
        return resp


# ----------------------------------------------------------------------------- spec
@dataclass
class CaseSpec:
    name: str
    kind: str
    raw: dict[str, Any]
    mode: str  # provider | raw | synthetic

    @property
    def is_live(self) -> bool:
        return self.mode != "synthetic"


@dataclass
class Spec:
    provider: str
    output: Path
    interval_ms: int
    max_requests: int
    cases: list[CaseSpec] = field(default_factory=list)


_CASE_KEYS = {
    "name", "kind", "call", "identifier", "identifiers", "dois", "title", "author_surnames", "year",
    "title_confidence", "expect", "reason", "not_found_rule", "note", "request", "derive_from",
    "answers", "source",
}  # fmt: skip


def load_spec(path: Path) -> Spec:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RecorderError(f"{path}: {exc}") from None
    unknown = sorted(set(data) - {"provider", "output", "min_interval_ms", "max_requests", "case"})
    if unknown:
        raise RecorderError(f"{path}: unknown top-level keys {unknown}")
    provider = data.get("provider")
    if not isinstance(provider, str) or not provider:
        raise RecorderError(f"{path}: 'provider' is required")
    raw_output = Path(str(data.get("output", f"tests/fixtures/http/{provider}")))
    output = raw_output if raw_output.is_absolute() else REPO_ROOT / raw_output
    if not raw_output.is_absolute() and REPO_ROOT.resolve() not in output.resolve().parents:
        raise RecorderError(f"{path}: a relative output must stay inside the repository")
    cases: list[CaseSpec] = []
    names: set[str] = set()
    for raw in data.get("case", []):
        unknown = sorted(set(raw) - _CASE_KEYS)
        if unknown:
            raise RecorderError(f"{path}: case {raw.get('name')!r} has unknown keys {unknown}")
        name, kind = raw.get("name"), raw.get("kind")
        if not isinstance(name, str) or not name.replace("_", "").replace("-", "").isalnum():
            raise RecorderError(f"{path}: every case needs a slug 'name'")
        if name in names:
            raise RecorderError(f"{path}: duplicate case {name!r}")
        names.add(name)
        if not isinstance(kind, str):
            raise RecorderError(f"{path}: case {name!r} needs 'kind'")
        if "derive_from" in raw:
            if "answers" not in raw:
                raise RecorderError(f"{path}: synthetic case {name!r} needs 'answers'")
            mode = "synthetic"
        elif "request" in raw:
            mode = "raw"
        else:
            mode = "provider"
        cases.append(CaseSpec(name, kind, raw, mode))
    return Spec(
        provider=provider,
        output=output,
        interval_ms=int(data.get("min_interval_ms", DEFAULT_INTERVAL_MS)),
        max_requests=int(data.get("max_requests", DEFAULT_MAX_REQUESTS)),
        cases=cases,
    )


def _identifier(raw: Any) -> Identifier:
    return Identifier(type=IdentifierType(raw["type"]), value=raw["value"])


def _query(provider: str, raw: dict[str, Any]) -> OutboundQuery:
    if "identifier" in raw:
        return OutboundQuery(
            provider=provider,
            mode=RetrievalMode(raw.get("mode", "identifier_lookup")),
            identifier=_identifier(raw["identifier"]),
        )
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.SEARCH,
        title=raw["title"],
        title_confidence=Confidence(raw.get("title_confidence", "exact")),
        author_surnames=tuple(raw.get("author_surnames", ())),
        year=raw.get("year"),
    )


def raw_request(provider: str, raw: dict[str, Any]) -> HttpRequest:
    req = raw["request"]
    body_path = req.get("body_path")
    return HttpRequest(
        provider=provider,
        method=req.get("method", "GET"),
        url=req["url"],
        params=tuple((str(k), str(v)) for k, v in req.get("params", [])),
        headers=tuple((str(k), str(v)) for k, v in req.get("headers", [])),
        body=(REPO_ROOT / body_path).read_bytes() if body_path else None,
        queries=tuple(_query(provider, q) for q in req["queries"]),
    )


def _all_identifier_policy() -> PrivacyPolicy:
    return PrivacyPolicy(
        allowed_identifier_types=tuple(IdentifierType), min_title_confidence=Confidence.UNKNOWN
    )


# ----------------------------------------------------------------------------- provider mode
def provider_class(name: str) -> type[Provider] | type[RegistrationAgencyResolver] | None:
    """The implemented class for a built-in provider, or None while its module is a stub."""
    entry = next((p for p in BUILTIN_PROVIDERS if p.name == name), None)
    if entry is None:
        raise RecorderError(f"unknown provider {name!r}")
    module = importlib.import_module(entry.module)
    found = [
        obj
        for _, obj in sorted(vars(module).items())
        if inspect.isclass(obj)
        and obj.__module__ == module.__name__
        and issubclass(obj, (Provider, RegistrationAgencyResolver))
        and not inspect.isabstract(obj)
        and getattr(obj, "name", None) == name
    ]
    if len(found) > 1:
        names = [c.__name__ for c in found]
        raise RecorderError(f"{entry.module} defines several classes named {name!r}: {names}")
    return found[0] if found else None


def _observe(result: Any) -> tuple[str, str, str]:
    """(expect, reason, not_found_rule) observed from a provider result, for NOTE.md."""
    calls: list[ProviderCall] = []
    if isinstance(result, ProviderCall):
        calls = [result]
    elif isinstance(result, tuple) and result and isinstance(result[0], ProviderCall):
        calls = list(result)
    if calls:
        expect = ",".join(c.result.outcome.value for c in calls)
        reasons = [c.result.unavailable_reason.value for c in calls if c.result.unavailable_reason]
        rules = sorted({e.not_found_rule for c in calls for e in c.evidence if e.not_found_rule})
        return expect, ",".join(reasons), rules[0] if rules else ""
    ra_results, evidence = result
    expect = ",".join(r.outcome.value for r in ra_results)
    reasons = [r.unavailable_reason.value for r in ra_results if r.unavailable_reason]
    rules = sorted({e.not_found_rule for e in evidence if e.not_found_rule})
    return expect, ",".join(reasons), rules[0] if rules else ""


def run_provider_case(
    cls: type[Provider] | type[RegistrationAgencyResolver],
    spec: Spec,
    case: CaseSpec,
    transport: Transport,
    env: dict[str, str],
) -> Any:
    context = ProviderContext(
        has_api_key=credential_value(spec.provider, "api_key", env) is not None,
        has_contact_email=credential_value(spec.provider, "contact_email", env) is not None,
        tool_version=__version__,
    )
    provider = cls(transport, context)
    raw = case.raw
    call = raw.get("call", "resolve" if isinstance(provider, RegistrationAgencyResolver) else "lookup_by_id")
    if isinstance(provider, RegistrationAgencyResolver):
        return provider.resolve(tuple(raw["dois"]))
    if call == "lookup_by_id":
        return provider.lookup_by_id(_identifier(raw["identifier"]))
    if call == "lookup_batch":
        return provider.lookup_batch(tuple(_identifier(i) for i in raw["identifiers"]))
    if call == "search":
        return provider.search(_query(spec.provider, raw))
    raise RecorderError(f"case {case.name!r}: unknown call {call!r}")


# ----------------------------------------------------------------------------- writing
def _group(captured: Sequence[tuple[HttpRequest, AnswerLike]]) -> list[tuple[HttpRequest, list[AnswerLike]]]:
    order: list[str] = []
    grouped: dict[str, tuple[HttpRequest, list[AnswerLike]]] = {}
    for req, ans in captured:
        fp = req.fingerprint()
        if fp not in grouped:
            grouped[fp] = (req, [])
            order.append(fp)
        grouped[fp][1].append(ans)
    return [grouped[fp] for fp in order]


def _redact(answers: list[AnswerLike], secrets: list[str]) -> tuple[list[AnswerLike], bool]:
    out: list[AnswerLike] = []
    any_redacted = False
    for a in answers:
        if isinstance(a, HttpResponse):
            body, changed = redact_secrets(a.body, secrets)
            any_redacted |= changed
            a = a.model_copy(update={"body": body}) if changed else a
        out.append(a)
    return out, any_redacted


def _note(
    case: CaseSpec, observed: tuple[str, str, str], synthetic: bool, redacted: bool, source: str
) -> FixtureNote:
    raw = case.raw
    expect = str(raw.get("expect") or observed[0])
    reason = str(raw.get("reason") or observed[1])
    rule = str(raw.get("not_found_rule") or observed[2]) or None
    try:
        return FixtureNote(
            kind=case.kind,
            expect=tuple(Outcome(v.strip()) for v in expect.split(",") if v.strip()),
            synthetic=synthetic,
            recorded=datetime.now(UTC).date().isoformat(),
            reason=tuple(UnavailableReason(v.strip()) for v in reason.split(",") if v.strip()),
            not_found_rule=rule,
            call=raw.get("call"),
            source=str(raw.get("source", source)),
            redacted=redacted,
            text=str(raw.get("note", "")),
        )
    except ValueError as exc:
        raise RecorderError(f"case {case.name!r}: {exc}") from None


def _check_written(case_dir: Path, secrets: list[str]) -> None:
    for path in sorted((p for p in case_dir.rglob("*") if p.is_file()), key=lambda p: p.as_posix()):
        hits = find_secrets(path.read_bytes(), secrets)
        if hits:
            shutil.rmtree(case_dir)
            raise RecorderError(f"{path}: contains configured secrets {list(hits)}; case deleted")


def _synthetic_answers(case: CaseSpec, request: HttpRequest) -> list[AnswerLike]:
    out: list[AnswerLike] = []
    for a in case.raw["answers"]:
        if "transport_error" in a:
            out.append(UnavailableReason(a["transport_error"]))
            continue
        body = (
            (REPO_ROOT / a["body_path"]).read_bytes() if "body_path" in a else str(a.get("body", "")).encode()
        )
        out.append(
            HttpResponse(
                request_fingerprint=request.fingerprint(),
                status=int(a["status"]),
                headers=filter_response_headers([tuple(h) for h in a.get("headers", [])]),
                body=body,
                retrieved_at=datetime.now(UTC).replace(microsecond=0),
            )
        )
    return out


@dataclass
class Summary:
    rows: list[str] = field(default_factory=list)

    def add(self, case: str, req: HttpRequest, answers: Sequence[AnswerLike], note: FixtureNote) -> None:
        for a in answers:
            if isinstance(a, HttpResponse):
                ctype = a.header("content-type") or "-"
                what = f"HTTP {a.status} {ctype} {len(a.body)} B sha256 {a.body_sha256()[:12]}"
            else:
                what = f"transport error {(a.reason if isinstance(a, TransportError) else a).value}"
            self.rows.append(
                f"{case:<28} {note.kind:<14} expect={','.join(o.value for o in note.expect):<12} "
                f"fp {req.fingerprint()[:12]}  {what}{'  [synthetic]' if note.synthetic else ''}"
                f"{'  [REDACTED]' if note.redacted else ''}\n    {req.method} {req.sanitized_url()}"
            )


# ----------------------------------------------------------------------------- main
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("spec", type=Path)
    parser.add_argument("--case", action="append", default=[], help="record only these cases")
    parser.add_argument("--overwrite", action="store_true", help="replace existing case directories")
    parser.add_argument("--dry-run", action="store_true", help="print the plan; send and write nothing")
    args = parser.parse_args(argv)
    env = dict(os.environ)
    try:
        spec = load_spec(args.spec)
        selected = [c for c in spec.cases if not args.case or c.name in args.case]
        missing = sorted(set(args.case) - {c.name for c in spec.cases})
        if missing:
            raise RecorderError(f"unknown cases {missing}")
        if args.dry_run:
            for c in selected:
                print(f"{c.name:<28} {c.kind:<14} mode={c.mode}")
            return 0
        if any(c.is_live for c in selected) and env.get("CITEPROOF_LIVE") != "1":
            print("refusing to contact live registries: set CITEPROOF_LIVE=1", file=sys.stderr)
            return 2
        return _record(spec, selected, env, overwrite=args.overwrite)
    except RecorderError as exc:
        print(f"record_fixtures: {exc}", file=sys.stderr)
        return 2


def _record(spec: Spec, selected: list[CaseSpec], env: dict[str, str], *, overwrite: bool) -> int:
    secrets = sorted(configured_secrets(env).values())
    live: HttpxTransport | None = None
    paced: PacedTransport | None = None
    cls = None
    if any(c.mode == "provider" for c in selected):
        cls = provider_class(spec.provider)
        if cls is None:
            raise RecorderError(
                f"provider {spec.provider!r} has no implemented class yet; give raw [case.request] tables"
            )
    interval = spec.interval_ms
    if cls is not None and issubclass(cls, Provider):
        ctx = ProviderContext(tool_version=__version__)
        caps = cls(_NoNetwork(), ctx).capabilities()
        interval = max(interval, caps.rate_limit.min_interval_ms, caps.rate_limit.search_min_interval_ms or 0)
    if any(c.is_live for c in selected):
        live = live_transport(spec.provider, env)
        paced = PacedTransport(live, interval, spec.max_requests)
    summary = Summary()
    recorded: dict[str, HttpRequest] = {}
    try:
        for case in selected:
            case_dir = spec.output / case.name
            if case_dir.exists() and any(case_dir.iterdir()) and not overwrite:
                raise RecorderError(f"{case_dir} exists (use --overwrite)")
            observed = ("", "", "")
            if case.mode == "synthetic":
                base = str(case.raw["derive_from"])
                req = recorded.get(base) or load_case(spec.output / base).exchanges[0].recorded.request
                groups: list[tuple[HttpRequest, list[AnswerLike]]] = [(req, _synthetic_answers(case, req))]
                source = f"synthetic, derived from case {base}"
            else:
                assert paced is not None
                paced.case_sent = 0
                snap = SnapshotBuilder()
                capture = CaptureTransport(RecordingTransport(paced, snap))
                guarded = PrivacyGuardTransport(capture, _all_identifier_policy())
                if case.mode == "raw":
                    with contextlib.suppress(TransportError):
                        guarded.send(raw_request(spec.provider, case.raw))
                else:
                    assert cls is not None
                    observed = _observe(run_provider_case(cls, spec, case, guarded, env))
                groups = _group(capture.exchanges)
                if not groups:
                    raise RecorderError(f"case {case.name!r}: the provider sent no request")
                for req, _ in groups:
                    if snap.exchange(req.fingerprint()) is None:
                        raise RecorderError(
                            f"case {case.name!r}: exchange missing from the snapshot recorder"
                        )
                recorded[case.name] = groups[0][0]
                today = datetime.now(UTC).date().isoformat()
                source = f"live {today} via scripts/record_fixtures.py ({USER_AGENT})"
            redacted = False
            cleaned: list[tuple[HttpRequest, list[AnswerLike]]] = []
            for req, answers in groups:
                ans, changed = _redact(answers, secrets)
                redacted |= changed
                cleaned.append((req, ans))
            note = _note(case, observed, case.mode == "synthetic", redacted, source)
            write_case(case_dir, [(r, a) for r, a in cleaned], note, overwrite=overwrite)
            _check_written(case_dir, secrets)
            for req, ans in cleaned:
                summary.add(case.name, req, ans, note)
    finally:
        if live is not None:
            live.close()
    print(
        f"Recorded {len(selected)} case(s) into {_display(spec.output)}"
        f" ({paced.sent if paced else 0} live request(s)). Review before committing:"
    )
    for row in summary.rows:
        print("  " + row)
    return 0


def _display(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


class _NoNetwork:
    """Used only to instantiate a provider for its capabilities; never sends."""

    def send(self, request: HttpRequest) -> HttpResponse:
        raise RecorderError("capabilities() must not send requests")


if __name__ == "__main__":
    sys.exit(main())
