"""FetchTransport over a fake XMLHttpRequest bridge: the tri-state mapping, credentials,
redaction and limits of the browser edition's network transport."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr

from citeproof.adapters.browser import fetch
from citeproof.adapters.browser.fetch import FetchTransport, parse_header_block
from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http import httpx_transport
from citeproof.config.models import CiteProofConfig, NetworkConfig
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import Credential, TransportError
from tests.support.factories import make_request

T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
EMAIL = "someone@example.invalid"
MAILTO = Credential(slot="contact_email", placement="query", name="mailto")
XKEY = Credential(slot="api_key", placement="header", name="x-api-key")
QKEY = Credential(slot="api_key", placement="query", name="api_key")


class DomError(Exception):
    """What Pyodide raises for a DOMException (it carries the DOMException name)."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


@dataclass
class FakeXhr:
    status: int = 200
    body: bytes = b'{"message":{}}'
    header_block: str = "content-type: application/json\r\n"
    final_url: str | None = None
    raise_on_send: BaseException | None = None
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    headers: list[tuple[str, str]] = field(default_factory=list)
    timeout: int = 0
    responseType: str = ""
    responseURL: str = ""
    response: Any = None
    sent_body: Any = None

    def open(self, method: str, url: str, is_async: bool) -> None:
        self.calls.append(("open", method, url, is_async))
        self.responseURL = self.final_url if self.final_url is not None else url

    def setRequestHeader(self, name: str, value: str) -> None:
        self.headers.append((name, value))

    def send(self, body: Any) -> None:
        self.sent_body = body
        if self.raise_on_send is not None:
            raise self.raise_on_send
        self.response = self.body

    def getAllResponseHeaders(self) -> str:
        return self.header_block


class FakeBridge:
    def __init__(self, xhr: FakeXhr) -> None:
        self.xhr = xhr

    def new_request(self) -> FakeXhr:
        return self.xhr

    def to_js_bytes(self, data: bytes) -> Any:
        return ("js-bytes", data)

    def to_py_bytes(self, value: Any) -> bytes:
        return b"" if value is None else bytes(value)

    def error_name(self, exc: BaseException) -> str:
        return str(getattr(exc, "name", "") or type(exc).__name__)


def _transport(xhr: FakeXhr, **kw: Any) -> FetchTransport:
    return FetchTransport(clock=FakeClock(T0), bridge=FakeBridge(xhr), **kw)


def test_success_maps_status_body_and_visible_headers() -> None:
    xhr = FakeXhr(
        header_block="Content-Type: application/json\r\nx-rate-limit-limit: 50\r\nset-cookie: a=b\r\n"
    )
    req = make_request(params=(("rows", "5"), ("a", "1")))
    resp = _transport(xhr).send(req)
    method, url, is_async = xhr.calls[0][1:]
    assert method == "GET" and is_async is False
    assert url == req.url + "?a=1&rows=5"
    assert xhr.responseType == "arraybuffer"
    assert xhr.timeout == round(req.timeout_s * 1000)
    assert xhr.headers == [("accept", "application/json")]
    assert xhr.sent_body is None
    assert resp.status == 200
    assert resp.body == b'{"message":{}}'
    assert resp.request_fingerprint == req.fingerprint()
    assert resp.retrieved_at == T0
    names = [k for k, _ in resp.headers]
    assert "set-cookie" not in names
    assert "content-type" in names


@pytest.mark.parametrize("status", [404, 429, 500, 503])
def test_http_errors_are_responses_for_the_provider_mapping(status: int) -> None:
    """Statuses go back to the provider, whose mapping decides (429/5xx: unavailable)."""
    resp = _transport(FakeXhr(status=status, body=b"")).send(make_request())
    assert resp.status == status


def test_status_zero_is_network_error_never_not_found() -> None:
    with pytest.raises(TransportError) as caught:
        _transport(FakeXhr(status=0, body=b"")).send(make_request())
    assert caught.value.reason is UnavailableReason.NETWORK_ERROR
    assert "example.org" not in str(caught.value)


def test_timeout_dom_exception_is_timeout() -> None:
    with pytest.raises(TransportError) as caught:
        _transport(FakeXhr(raise_on_send=DomError("TimeoutError"))).send(make_request())
    assert caught.value.reason is UnavailableReason.TIMEOUT


@pytest.mark.parametrize("name", ["NetworkError", "SecurityError", "InvalidAccessError"])
def test_other_dom_exceptions_are_network_errors(name: str) -> None:
    with pytest.raises(TransportError) as caught:
        _transport(FakeXhr(raise_on_send=DomError(name))).send(make_request())
    assert caught.value.reason is UnavailableReason.NETWORK_ERROR


def test_redirect_to_http_is_refused() -> None:
    xhr = FakeXhr(final_url="http://api.crossref.example.org/works/x")
    with pytest.raises(TransportError) as caught:
        _transport(xhr).send(make_request())
    assert caught.value.reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_https_redirect_is_followed() -> None:
    xhr = FakeXhr(final_url="https://other.example.org/works/x")
    assert _transport(xhr).send(make_request()).status == 200


def test_oversized_body_is_unexpected_response() -> None:
    xhr = FakeXhr(body=b"x" * 101)
    with pytest.raises(TransportError) as caught:
        _transport(xhr, max_body_bytes=100).send(make_request())
    assert caught.value.reason is UnavailableReason.UNEXPECTED_RESPONSE
    with pytest.raises(ValueError):
        _transport(xhr, max_body_bytes=0)


def test_invalid_status_is_unexpected_response() -> None:
    with pytest.raises(TransportError) as caught:
        _transport(FakeXhr(status=700)).send(make_request())
    assert caught.value.reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_contact_email_goes_in_the_query_and_is_redacted_from_the_answer() -> None:
    body = f'{{"echo":"{EMAIL}","url":"mailto={EMAIL.replace("@", "%40")}"}}'.encode()
    xhr = FakeXhr(body=body, header_block=f"content-type: application/json\r\nlink: <{EMAIL}>\r\n")
    t = _transport(xhr, contact_email=SecretStr(EMAIL))
    assert t.has_credential("crossref", "contact_email")
    resp = t.send(make_request(credentials=(MAILTO,)))
    url = xhr.calls[0][2]
    assert "mailto=someone%40example.invalid" in url
    assert EMAIL.encode() not in resp.body
    assert b"someone%40example.invalid" not in resp.body
    assert b"REDACTED" in resp.body
    assert all(EMAIL not in v for _k, v in resp.headers)


def test_api_keys_are_never_sent() -> None:
    xhr = FakeXhr()
    config = CiteProofConfig(network=NetworkConfig(contact_email=SecretStr(EMAIL)))
    t = FetchTransport.from_config(config, clock=FakeClock(T0), bridge=FakeBridge(xhr))
    assert not t.has_credential("semantic_scholar", "api_key")
    t.send(make_request(credentials=(XKEY, QKEY, MAILTO)))
    assert all(name != "x-api-key" for name, _ in xhr.headers)
    assert "api_key" not in xhr.calls[0][2]
    assert "mailto=" in xhr.calls[0][2]


def test_unconfigured_email_is_not_sent() -> None:
    xhr = FakeXhr()
    t = _transport(xhr, contact_email=SecretStr(""))
    assert not t.has_credential("crossref", "contact_email")
    t.send(make_request(credentials=(MAILTO,)))
    assert "mailto" not in xhr.calls[0][2]


def test_post_body_is_converted_for_javascript() -> None:
    xhr = FakeXhr()
    _transport(xhr).send(make_request(method="POST", body=b"ids=1"))
    assert xhr.sent_body == ("js-bytes", b"ids=1")


def test_header_block_parsing() -> None:
    block = "Content-Type: text/plain\r\nX-A:  1 \r\n\r\nbroken line\r\n: no name\r\nx-b: a:b\n"
    assert parse_header_block(block) == [("Content-Type", "text/plain"), ("X-A", "1"), ("x-b", "a:b")]


@pytest.mark.parametrize(
    ("data", "secrets"),
    [
        ("plain someone@example.invalid text", [EMAIL]),
        ("url someone%40example.invalid&x", [EMAIL]),
        ("key k-123-secret and k-123-secret", ["k-123-secret"]),
        ("short abc stays", ["abc"]),
        ("space a+b c and a%2Bb%20c", ["a+b c"]),
        ("nothing to hide", []),
    ],
)
def test_redaction_equals_the_native_transport(data: str, secrets: list[str]) -> None:
    assert fetch.redact_text(data, secrets) == httpx_transport.redact_text(data, secrets)
    raw = data.encode()
    assert fetch.redact_bytes(raw, secrets) == httpx_transport.redact_bytes(raw, secrets)
    assert fetch.REDACTED == httpx_transport.REDACTED


def test_pyodide_bridge_needs_pyodide() -> None:
    with pytest.raises(ImportError):
        fetch.PyodideBridge()
