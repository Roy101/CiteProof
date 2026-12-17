"""FetchTransport: the network transport of the browser edition.

The browser edition runs the Python core in a Web Worker. A worker may use *synchronous*
``XMLHttpRequest``, which is what the synchronous :class:`~citeproof.providers.transport.Transport`
port needs; the same rate limiting, retry, cache, recording and privacy layers as in the native
editions wrap this transport (``pipeline.wiring`` builds the stack around whatever ``network``
transport it is given).

Differences from :class:`~citeproof.adapters.http.httpx_transport.HttpxTransport` that the
browser imposes, and how they are handled:

* **Cross-origin rules (CORS).** A registry that does not allow cross-origin requests gives
  no response at all (status 0). That is :attr:`UnavailableReason.NETWORK_ERROR`, never
  ``not_found``.
* **User-Agent.** Browsers send their own ``User-Agent`` and forbid scripts to set it; no
  identifying header is added.
* **Redirects** are followed by the browser. A redirect that ends on a non-``https`` URL is
  refused (``UNEXPECTED_RESPONSE``), as in the native transport.
* **Credentials.** Only query-string credentials (the contact email of the polite pools) are
  sent. API keys travel in request headers, and the browser would repeat a header on a
  redirect to another host, so the browser edition never sends them; a provider with a
  configured key behaves as without one.
* **Response headers.** Scripts see only the headers a registry exposes to them; the others
  are absent (the allow-list of ``model.snapshot`` is applied to what is visible).
* **Echoed credentials** are redacted from bodies and headers exactly as in the native
  transport (:func:`redact_bytes`, :func:`redact_text`).

Timeouts raise ``TransportError(TIMEOUT)``; any other failure to get a response
``TransportError(NETWORK_ERROR)``; an oversized body ``TransportError(UNEXPECTED_RESPONSE)``.
Messages name the failure kind only, never the URL.

The JavaScript side is reached through a :class:`JsBridge`; :class:`PyodideBridge` is the real
one (it imports ``js`` and ``pyodide.ffi`` when it is created), tests inject their own.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final, Protocol
from urllib.parse import quote, quote_plus, urlencode, urlsplit

from pydantic import SecretStr

from citeproof.adapters.clock import Clock
from citeproof.config.models import CiteProofConfig
from citeproof.model.enums import UnavailableReason
from citeproof.model.snapshot import filter_response_headers
from citeproof.providers.transport import HttpRequest, HttpResponse, TransportError

__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "REDACTED",
    "FetchTransport",
    "JsBridge",
    "PyodideBridge",
    "XhrLike",
    "parse_header_block",
    "redact_bytes",
    "redact_text",
]

DEFAULT_MAX_BODY_BYTES: Final = 64 * 1024 * 1024
#: What a credential echoed by a registry is replaced with (same text as the native transport).
REDACTED: Final = "REDACTED"
#: DOMException names a synchronous XMLHttpRequest throws on a timeout.
_TIMEOUT_NAMES: Final = frozenset({"TimeoutError"})


class XhrLike(Protocol):
    """The part of ``XMLHttpRequest`` the transport uses."""

    status: int
    responseURL: str
    response: Any
    timeout: int
    responseType: str

    def open(self, method: str, url: str, is_async: bool) -> None: ...

    def setRequestHeader(self, name: str, value: str) -> None: ...

    def send(self, body: Any) -> None: ...

    def getAllResponseHeaders(self) -> str: ...


class JsBridge(Protocol):
    """Creates requests and converts bytes between Python and JavaScript."""

    def new_request(self) -> XhrLike: ...

    def to_js_bytes(self, data: bytes) -> Any: ...

    def to_py_bytes(self, value: Any) -> bytes: ...

    def error_name(self, exc: BaseException) -> str: ...


class PyodideBridge:
    """The bridge inside Pyodide: ``js.XMLHttpRequest`` and ``pyodide.ffi`` conversions."""

    def __init__(self) -> None:
        import js  # type: ignore[import-not-found]  # provided by Pyodide only
        from pyodide.ffi import to_js  # type: ignore[import-not-found]  # provided by Pyodide only

        self._js = js
        self._to_js = to_js

    def new_request(self) -> XhrLike:
        request: XhrLike = self._js.XMLHttpRequest.new()
        return request

    def to_js_bytes(self, data: bytes) -> Any:
        return self._to_js(data)

    def to_py_bytes(self, value: Any) -> bytes:
        if value is None:
            return b""
        return bytes(value.to_bytes())

    def error_name(self, exc: BaseException) -> str:
        return str(getattr(exc, "name", "") or type(exc).__name__)


def _secret_forms(secrets: Iterable[str]) -> list[str]:
    """Every written form of the secrets (raw and URL-encoded), longest first."""
    forms: set[str] = set()
    for secret in secrets:
        if len(secret) < 4:  # too short to be told apart from ordinary text
            continue
        forms.update({secret, quote(secret, safe=""), quote_plus(secret), quote(secret)})
    return sorted(forms, key=lambda f: (-len(f), f))


def redact_text(text: str, secrets: Iterable[str]) -> str:
    """``text`` with every configured credential replaced by :data:`REDACTED`."""
    for form in _secret_forms(secrets):
        text = text.replace(form, REDACTED)
    return text


def redact_bytes(data: bytes, secrets: Iterable[str]) -> bytes:
    """``data`` with every configured credential replaced by :data:`REDACTED`."""
    for form in _secret_forms(secrets):
        data = data.replace(form.encode("utf-8"), REDACTED.encode("ascii"))
    return data


def parse_header_block(block: str) -> list[tuple[str, str]]:
    """``getAllResponseHeaders()`` text (``name: value`` lines) as (name, value) pairs."""
    out: list[tuple[str, str]] = []
    for line in block.replace("\r\n", "\n").split("\n"):
        name, sep, value = line.partition(":")
        if sep and name.strip():
            out.append((name.strip(), value.strip()))
    return out


class FetchTransport:
    """Network transport over the browser's synchronous ``XMLHttpRequest`` (Web Worker only)."""

    def __init__(
        self,
        *,
        clock: Clock,
        contact_email: SecretStr | None = None,
        bridge: JsBridge | None = None,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    ) -> None:
        if max_body_bytes < 1:
            raise ValueError("max_body_bytes must be >= 1")
        self._clock = clock
        self._contact_email = contact_email
        self._bridge = bridge if bridge is not None else PyodideBridge()
        self._max_body_bytes = max_body_bytes

    @classmethod
    def from_config(
        cls, config: CiteProofConfig, *, clock: Clock, bridge: JsBridge | None = None
    ) -> FetchTransport:
        """The contact email from user configuration (API keys are never sent; see module)."""
        return cls(clock=clock, contact_email=config.network.contact_email, bridge=bridge)

    def has_credential(self, provider: str, slot: str) -> bool:
        """Whether a value for ``slot`` would be sent (only the contact email can be)."""
        return slot == "contact_email" and self._email() is not None

    def _email(self) -> str | None:
        if self._contact_email is None:
            return None
        return self._contact_email.get_secret_value() or None

    def _credential_params(self, request: HttpRequest) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = []
        email = self._email()
        for cred in request.credentials:
            if cred.placement == "query" and cred.slot == "contact_email" and email is not None:
                params.append((cred.name, cred.template.replace("{value}", email)))
        return params

    def send(self, request: HttpRequest) -> HttpResponse:
        fp = request.fingerprint()
        cred_params = self._credential_params(request)
        params = list(request.sorted_params()) + cred_params
        url = request.url + (f"?{urlencode(params)}" if params else "")
        start = self._clock.monotonic()
        xhr = self._bridge.new_request()
        try:
            xhr.open(request.method, url, False)
            xhr.responseType = "arraybuffer"
            xhr.timeout = max(round(request.timeout_s * 1000), 1)
            for name, value in request.headers:
                xhr.setRequestHeader(name, value)
            xhr.send(None if request.body is None else self._bridge.to_js_bytes(request.body))
        except Exception as exc:  # a DOMException from the browser (network, CORS, timeout)
            name = self._bridge.error_name(exc)
            reason = UnavailableReason.TIMEOUT if name in _TIMEOUT_NAMES else UnavailableReason.NETWORK_ERROR
            raise TransportError(
                reason, f"{request.provider}: {name}", retrieved_at=self._clock.now()
            ) from None
        status = int(xhr.status)
        if status == 0:
            # No response: blocked by the browser (CORS, mixed content), offline or aborted.
            raise TransportError(
                UnavailableReason.NETWORK_ERROR,
                f"{request.provider}: no response (blocked by the browser or offline)",
                retrieved_at=self._clock.now(),
            )
        final_url = str(xhr.responseURL or "")
        if final_url and urlsplit(final_url).scheme != "https":
            raise TransportError(
                UnavailableReason.UNEXPECTED_RESPONSE,
                f"{request.provider}: redirected to a non-https address",
                retrieved_at=self._clock.now(),
            )
        if not 100 <= status <= 599:
            raise TransportError(
                UnavailableReason.UNEXPECTED_RESPONSE,
                f"{request.provider}: invalid HTTP status",
                retrieved_at=self._clock.now(),
            )
        body = self._bridge.to_py_bytes(xhr.response)
        if len(body) > self._max_body_bytes:
            raise TransportError(
                UnavailableReason.UNEXPECTED_RESPONSE,
                f"{request.provider}: response body exceeds {self._max_body_bytes} bytes",
                retrieved_at=self._clock.now(),
            )
        email = self._email()
        secrets = [
            cred.template.replace("{value}", email)
            for cred in request.credentials
            if email is not None
            and cred.carries_secret
            and cred.placement == "query"
            and cred.slot == "contact_email"
        ]
        headers = parse_header_block(str(xhr.getAllResponseHeaders() or ""))
        elapsed = max(round((self._clock.monotonic() - start) * 1000), 0)
        return HttpResponse(
            request_fingerprint=fp,
            status=status,
            headers=filter_response_headers([(k, redact_text(v, secrets)) for k, v in headers]),
            body=redact_bytes(body, secrets),
            retrieved_at=self._clock.now(),
            elapsed_ms=elapsed,
        )
