"""HttpxTransport against respx-mocked endpoints (no real network)."""

from __future__ import annotations

import gzip
from collections.abc import Iterator

import httpx
import pytest
import respx
from pydantic import SecretStr

from citeproof import __version__
from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.httpx_transport import (
    USER_AGENT,
    HttpxTransport,
    safe_request_path,
    same_registry_host,
    user_agent,
)
from citeproof.config.models import CiteProofConfig, NetworkConfig, ProviderConfig
from citeproof.model.enums import UnavailableReason
from citeproof.model.snapshot import RESPONSE_HEADER_ALLOWLIST, is_allowed_response_header
from citeproof.providers.transport import Credential, HttpRequest, TransportError
from tests.support.factories import make_doi_query, make_request
from tests.unit.http_transport.conftest import T0

URL = "https://api.crossref.example.org/works/10.1109/cvpr.2016.90"
EMAIL = "someone@example.invalid"
KEY = "k-123-secret"

MAILTO = Credential(slot="contact_email", placement="query", name="mailto")
BEARER = Credential(slot="api_key", placement="header", name="authorization", template="Bearer {value}")
XKEY = Credential(slot="api_key", placement="header", name="x-api-key")
QKEY = Credential(slot="api_key", placement="query", name="api_key")


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


def _transport(clock: FakeClock, **kw: object) -> HttpxTransport:
    return HttpxTransport(clock=clock, **kw)  # type: ignore[arg-type]


def test_user_agent_has_version_and_project_url_and_no_email() -> None:
    assert f"CiteProof/{__version__} (+https://citeproof.palashroy.me/)" == USER_AGENT
    assert user_agent("0.1") == "CiteProof/0.1 (+https://citeproof.palashroy.me/)"
    with pytest.raises(ValueError, match="email"):
        HttpxTransport(clock=FakeClock(T0), user_agent=f"CiteProof/1 ({EMAIL})")


def test_sends_user_agent_params_and_public_headers(clock: FakeClock, mock: respx.MockRouter) -> None:
    route = mock.get(URL).mock(return_value=httpx.Response(200, json={"status": "ok"}))
    req = make_request(params=(("rows", "5"), ("a", "1")))
    with _transport(clock, contact_email=SecretStr(EMAIL)) as t:
        resp = t.send(req)
    sent = route.calls.last.request
    assert sent.headers["user-agent"] == USER_AGENT
    assert sent.headers["accept"] == "application/json"
    assert EMAIL not in str(sent.url) and EMAIL not in str(sent.headers)  # no slot declared -> not sent
    assert sent.url.params.multi_items() == [("a", "1"), ("rows", "5")]
    assert resp.status == 200
    assert resp.request_fingerprint == req.fingerprint()
    assert resp.body == b'{"status":"ok"}'
    assert resp.retrieved_at == T0
    assert resp.attempts == 1 and not resp.from_cache


def test_unconfigured_credentials_are_not_sent(clock: FakeClock, mock: respx.MockRouter) -> None:
    route = mock.get(URL).mock(return_value=httpx.Response(200))
    req = make_request(credentials=(MAILTO, XKEY))
    _transport(clock).send(req)
    sent = route.calls.last.request
    assert "mailto" not in sent.url.params
    assert "x-api-key" not in sent.headers


def test_configured_credentials_are_injected(clock: FakeClock, mock: respx.MockRouter) -> None:
    route = mock.get(URL).mock(return_value=httpx.Response(200))
    req = make_request(credentials=(MAILTO, BEARER, QKEY))
    before = (req.fingerprint(), req.sanitized_url())
    t = _transport(clock, api_keys={"crossref": SecretStr(KEY)}, contact_email=SecretStr(EMAIL))
    resp = t.send(req)
    sent = route.calls.last.request
    assert sent.url.params["mailto"] == EMAIL
    assert sent.url.params["api_key"] == KEY
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers["user-agent"] == USER_AGENT  # never the email
    # Secrets never reach the request identity or the response.
    assert (req.fingerprint(), req.sanitized_url()) == before
    assert KEY not in req.sanitized_url() and EMAIL not in req.sanitized_url()
    assert resp.request_fingerprint == before[0]
    assert t.has_credential("crossref", "api_key") and not t.has_credential("datacite", "api_key")


def test_api_key_is_per_provider(clock: FakeClock, mock: respx.MockRouter) -> None:
    route = mock.get("https://api.openalex.example.org/works/10.1109/cvpr.2016.90").mock(
        return_value=httpx.Response(200)
    )
    t = _transport(clock, api_keys={"crossref": SecretStr(KEY)})
    t.send(make_request("openalex", credentials=(XKEY,)))
    assert "x-api-key" not in route.calls.last.request.headers


def test_from_config_reads_only_configured_secrets(clock: FakeClock, mock: respx.MockRouter) -> None:
    route = mock.get(URL).mock(return_value=httpx.Response(200))
    cfg = CiteProofConfig(
        network=NetworkConfig(contact_email=SecretStr(EMAIL)),
        providers={"crossref": ProviderConfig(api_key=SecretStr(KEY)), "datacite": ProviderConfig()},
    )
    t = HttpxTransport.from_config(cfg, clock=clock)
    t.send(make_request(credentials=(MAILTO, XKEY)))
    sent = route.calls.last.request
    assert sent.url.params["mailto"] == EMAIL and sent.headers["x-api-key"] == KEY
    t2 = HttpxTransport.from_config(CiteProofConfig(), clock=clock)
    t2.send(make_request(credentials=(MAILTO, XKEY)))
    sent2 = route.calls.last.request
    assert "mailto" not in sent2.url.params and "x-api-key" not in sent2.headers
    t.close()
    t2.close()


def test_response_headers_lowercased_filtered_sorted(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(
        return_value=httpx.Response(
            200,
            headers=[
                ("Set-Cookie", "session=abc"),
                ("Server", "nginx"),
                ("X-Rate-Limit-Limit", "50"),
                ("X-Rate-Limit-Interval", "1s"),
                ("X-Ratelimit-Remaining-USD", "0.09"),
                ("Content-Type", "application/json"),
                ("ETag", '"abc"'),
                ("X-Concurrency-Limit", "5"),
                ("Access-Control-Allow-Origin", "*"),
            ],
            content=b"{}",
        )
    )
    resp = _transport(clock).send(make_request())
    names = [k for k, _ in resp.headers]
    assert names == sorted(names)
    assert all(k == k.lower() and is_allowed_response_header(k) for k in names)
    assert "set-cookie" not in names and "server" not in names
    assert resp.header("x-ratelimit-remaining-usd") == "0.09"
    assert resp.header("x-rate-limit-limit") == "50"
    assert (
        {"content-type", "etag", "x-concurrency-limit"}
        <= set(names)
        <= set(RESPONSE_HEADER_ALLOWLIST)
        | {
            "x-rate-limit-limit",
            "x-rate-limit-interval",
            "x-ratelimit-remaining-usd",
        }
    )


def test_gzip_body_is_decoded(clock: FakeClock, mock: respx.MockRouter) -> None:
    raw = b'{"message":{"title":["Deep residual learning"]}}'
    mock.get(URL).mock(
        return_value=httpx.Response(
            200,
            headers={"content-encoding": "gzip", "content-type": "application/json"},
            content=gzip.compress(raw),
        )
    )
    assert _transport(clock).send(make_request()).body == raw


def test_corrupt_gzip_is_unexpected_response(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(
        return_value=httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"nope")
        )
    )
    with pytest.raises(TransportError) as ei:
        _transport(clock).send(make_request())
    assert ei.value.reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_oversized_body_is_unexpected_response(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(return_value=httpx.Response(200, content=b"x" * 2048))
    with pytest.raises(TransportError) as ei:
        _transport(clock, max_body_bytes=1024).send(make_request())
    assert ei.value.reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (httpx.ConnectTimeout("t"), UnavailableReason.TIMEOUT),
        (httpx.ReadTimeout("t"), UnavailableReason.TIMEOUT),
        (httpx.PoolTimeout("t"), UnavailableReason.TIMEOUT),
        (httpx.ConnectError("dns"), UnavailableReason.NETWORK_ERROR),
        (httpx.RemoteProtocolError("eof"), UnavailableReason.NETWORK_ERROR),
        (httpx.ReadError("reset"), UnavailableReason.NETWORK_ERROR),
    ],
)
def test_failures_raise_transport_errors_without_secrets(
    clock: FakeClock, mock: respx.MockRouter, exc: Exception, reason: UnavailableReason
) -> None:
    mock.get(URL).mock(side_effect=exc)
    t = _transport(clock, api_keys={"crossref": SecretStr(KEY)}, contact_email=SecretStr(EMAIL))
    clock.sleep(5)
    with pytest.raises(TransportError) as ei:
        t.send(make_request(credentials=(MAILTO, QKEY)))
    assert ei.value.reason is reason
    assert ei.value.retrieved_at == clock.now()
    assert KEY not in str(ei.value) and EMAIL not in str(ei.value)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__


@pytest.mark.parametrize("status", [404, 410, 429, 500, 503])
def test_error_statuses_are_responses(clock: FakeClock, mock: respx.MockRouter, status: int) -> None:
    mock.get(URL).mock(
        return_value=httpx.Response(status, headers={"retry-after": "3"}, text="Resource not found.")
    )
    resp = _transport(clock).send(make_request())
    assert resp.status == status
    assert resp.header("retry-after") == "3"


def test_anubis_202_is_returned_unparsed(clock: FakeClock, mock: respx.MockRouter) -> None:
    html = b"<!doctype html><title>Making sure you&#39;re not a bot!</title>"
    mock.get("https://dblp.org/search/publ/api").mock(
        return_value=httpx.Response(
            202,
            headers={"content-type": "text/html; charset=utf-8", "refresh": "2; url=/x", "set-cookie": "a=b"},
            content=html,
        )
    )
    req = HttpRequest(
        provider="dblp",
        url="https://dblp.org/search/publ/api",
        params=(("q", "x"),),
        queries=(make_doi_query("dblp"),),
    )
    resp = _transport(clock).send(req)
    assert resp.status == 202 and resp.body == html
    assert resp.headers == (("content-type", "text/html; charset=utf-8"),)


# --------------------------------------------------------------------------- redirects


def test_same_host_redirect_is_followed_with_credentials(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(return_value=httpx.Response(301, headers={"location": "/works/moved"}))
    final = mock.get("https://api.crossref.example.org/works/moved").mock(
        return_value=httpx.Response(200, json={})
    )
    t = _transport(clock, api_keys={"crossref": SecretStr(KEY)})
    resp = t.send(make_request(credentials=(XKEY,)))
    assert resp.status == 200
    assert final.calls.last.request.headers["x-api-key"] == KEY


def test_cross_host_redirect_drops_credentials(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(
        return_value=httpx.Response(
            302, headers={"location": f"https://crossref.example.org/x?mailto={EMAIL}&k=v"}
        )
    )
    other = mock.get("https://crossref.example.org/x").mock(return_value=httpx.Response(200))
    t = _transport(clock, api_keys={"crossref": SecretStr(KEY)}, contact_email=SecretStr(EMAIL))
    assert t.send(make_request(credentials=(XKEY, BEARER, MAILTO))).status == 200
    sent = other.calls.last.request
    assert "x-api-key" not in sent.headers and "authorization" not in sent.headers
    assert EMAIL not in str(sent.url)
    assert sent.url.params["k"] == "v"
    assert sent.headers["user-agent"] == USER_AGENT


def test_redirect_away_from_the_registry_is_not_followed(clock: FakeClock, mock: respx.MockRouter) -> None:
    """A DOI's landing page (or any other host) is never requested: the server talks to the
    registries only."""
    mock.get(URL).mock(
        return_value=httpx.Response(302, headers={"location": "https://internal-service.example:9443/admin"})
    )
    other = mock.get("https://internal-service.example:9443/admin").mock(return_value=httpx.Response(200))
    resp = _transport(clock).send(make_request())
    assert resp.status == 302
    assert not other.called


@pytest.mark.parametrize(
    "path",
    ["/works/10.9999/../../10.1000/182", "/works/10.9999/./x", "/works/10.9/%2E%2E/x", "/works/10.9/a\\b"],
)
def test_a_path_that_would_move_is_not_sent(clock: FakeClock, mock: respx.MockRouter, path: str) -> None:
    route = mock.route().mock(return_value=httpx.Response(200))
    req = make_request().model_copy(update={"url": "https://api.crossref.example.org" + path})
    with pytest.raises(TransportError) as err:
        _transport(clock).send(req)
    assert err.value.reason is UnavailableReason.UNSUPPORTED
    assert not route.called


def test_registry_hosts() -> None:
    assert same_registry_host("api.crossref.org", "api.crossref.org")
    assert same_registry_host("dblp.org", "www.dblp.org")
    assert same_registry_host("api.openalex.org", "openalex.org")
    assert not same_registry_host("doi.org", "evil.example")
    assert not same_registry_host("doi.org", "doi.org.evil.example")
    assert not same_registry_host("www.ebi.ac.uk", "uk")
    assert safe_request_path("https://doi.org/ra/10.1000/x.y..z")
    assert not safe_request_path("https://doi.org/ra/10.1000/..")


def test_redirect_to_plain_http_is_not_followed(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(
        return_value=httpx.Response(301, headers={"location": "http://api.crossref.example.org/x"})
    )
    resp = _transport(clock).send(make_request())
    assert resp.status == 301
    assert resp.header("location") == "http://api.crossref.example.org/x"


def test_redirect_loop_stops_at_the_limit(clock: FakeClock, mock: respx.MockRouter) -> None:
    route = mock.get(URL).mock(return_value=httpx.Response(302, headers={"location": URL}))
    resp = _transport(clock, max_redirects=3).send(make_request())
    assert resp.status == 302
    assert route.call_count == 4


def test_303_turns_post_into_get(clock: FakeClock, mock: respx.MockRouter) -> None:
    post_url = "https://api.semanticscholar.example.org/graph/v1/paper/batch"
    mock.post(post_url).mock(return_value=httpx.Response(303, headers={"location": "/graph/v1/result"}))
    get = mock.get("https://api.semanticscholar.example.org/graph/v1/result").mock(
        return_value=httpx.Response(200, json=[])
    )
    req = HttpRequest(
        provider="semanticscholar",
        method="POST",
        url=post_url,
        headers=(("content-type", "application/json"),),
        body=b'{"ids":["DOI:10.1109/cvpr.2016.90"]}',
        queries=(make_doi_query("semanticscholar"),),
    )
    assert _transport(clock).send(req).status == 200
    sent = get.calls.last.request
    assert sent.method == "GET" and sent.content == b""


def test_post_body_and_elapsed(clock: FakeClock, mock: respx.MockRouter) -> None:
    post_url = "https://api.semanticscholar.example.org/graph/v1/paper/batch"
    route = mock.post(post_url).mock(return_value=httpx.Response(200, json=[]))
    body = b'{"ids":["DOI:10.1109/cvpr.2016.90"]}'
    req = HttpRequest(
        provider="semanticscholar",
        method="POST",
        url=post_url,
        headers=(("content-type", "application/json"),),
        body=body,
        queries=(make_doi_query("semanticscholar"),),
    )
    resp = _transport(clock).send(req)
    assert route.calls.last.request.content == body
    assert resp.elapsed_ms == 0  # FakeClock does not advance during the call


def test_external_client_is_not_closed(clock: FakeClock, mock: respx.MockRouter) -> None:
    mock.get(URL).mock(return_value=httpx.Response(200))
    client = httpx.Client()
    with HttpxTransport(clock=clock, client=client) as t:
        t.send(make_request())
    assert not client.is_closed
    client.close()


def test_echoed_credentials_are_redacted_from_the_response(clock: FakeClock, mock: respx.MockRouter) -> None:
    """DataCite echoes the request URL (with mailto) in links.self; it must not be stored."""
    echoed = (
        '{"links":{"self":"https://api.datacite.example/dois?query=x&mailto='
        + EMAIL.replace("@", "%40")
        + '","next":"https://api.datacite.example/dois?mailto='
        + EMAIL
        + "&page=2&key="
        + KEY
        + '"}}'
    )
    mock.get(URL).mock(return_value=httpx.Response(200, text=echoed))
    req = make_request(credentials=(MAILTO, QKEY))
    t = _transport(clock, api_keys={"crossref": SecretStr(KEY)}, contact_email=SecretStr(EMAIL))
    resp = t.send(req)
    body = resp.body.decode("utf-8")
    assert EMAIL not in body and EMAIL.replace("@", "%40") not in body and KEY not in body
    assert body.count("REDACTED") == 3
    assert resp.body_sha256() != httpx.Response(200, text=echoed).content


def test_unsent_credentials_are_not_redacted(clock: FakeClock, mock: respx.MockRouter) -> None:
    """Only values actually sent with the request are replaced."""
    mock.get(URL).mock(return_value=httpx.Response(200, text=f'{{"note":"{EMAIL}"}}'))
    resp = _transport(clock, contact_email=SecretStr(EMAIL)).send(make_request())
    assert EMAIL in resp.body.decode("utf-8")


def test_companion_value_travels_with_its_credential_and_is_not_redacted(
    clock: FakeClock, mock: respx.MockRouter
) -> None:
    """A fixed companion value (PubMed's ``tool``) is sent only with the email, outside the fingerprint."""
    tool = Credential(slot="contact_email", placement="query", name="tool", template="CiteProof")
    route = mock.get(URL).mock(return_value=httpx.Response(200, text='{"by":"CiteProof"}'))
    req = make_request(credentials=(MAILTO, tool))
    assert req.fingerprint() == make_request().fingerprint()
    resp = _transport(clock, contact_email=SecretStr(EMAIL)).send(req)
    sent = route.calls.last.request
    assert dict(sent.url.params.multi_items()) == {"mailto": EMAIL, "tool": "CiteProof"}
    assert resp.body == b'{"by":"CiteProof"}'
    _transport(clock).send(req)
    assert "tool" not in route.calls.last.request.url.params
