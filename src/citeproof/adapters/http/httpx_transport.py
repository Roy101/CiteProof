"""HttpxTransport: httpx.Client, fixed User-Agent 'CiteProof/<version>' (no email), credential
injection from config, redirects followed, response header normalization.

This is the only network code path of CiteProof (ARCHITECTURE.md sections 9 and 14).

* **Identification.** Every request carries ``User-Agent: CiteProof/<version>
  (+https://citeproof.palashroy.me/)`` and never an email address. Providers cannot
  set the User-Agent (``HttpRequest`` rejects it).
* **Credentials.** A request names :class:`~citeproof.providers.transport.Credential`
  slots only. The value is injected here, at send time, and only when the user configured
  it: ``api_key`` from ``[providers.<name>].api_key``, ``contact_email`` from
  ``[network].contact_email``. An unconfigured slot is simply not sent. Values never
  appear in fingerprints, sanitized URLs, exchanges, evidence, errors or logs.
* **Echoed credentials.** A registry may echo the request URL in its answer (DataCite's
  ``links.self`` holds ``mailto=<email>``). Every configured value that was sent is replaced
  by ``REDACTED`` in the response body and headers, raw and URL-encoded, before the response
  leaves this module, so it reaches no cache, evidence store, report or snapshot.
* **Redirects** are followed by hand (at most ``max_redirects``) so that credentials are
  dropped when a redirect leaves the original host. A redirect to a non-``https`` URL, or to
  a host that is neither the registry's own host nor one of its subdomains or parent domain,
  is not followed (the 3xx is returned; providers map it to
  ``UNAVAILABLE(unexpected_response)``): CiteProof talks to the registries only, never to
  an address a DOI's owner chose. 301/302/303 turn a POST into a body-less GET.
* **Paths.** A request whose path has a ``.`` or ``..`` segment or a backslash (an
  identifier such as ``10.9999/../../x`` would move it to another path of the registry
  host) is not sent: ``TransportError(UNSUPPORTED)``.
* **Responses.** Header names are lower-cased and only ``RESPONSE_HEADER_ALLOWLIST``
  headers are kept (``filter_response_headers``), so a live run and its replay see the
  same headers. Bodies are decoded (gzip/deflate) and bounded by ``max_body_bytes``.
* **Failures** never become responses: timeouts raise ``TransportError(TIMEOUT)``;
  connection, protocol and DNS errors ``TransportError(NETWORK_ERROR)``; undecodable or
  oversized bodies ``TransportError(UNEXPECTED_RESPONSE)``. Messages name the exception
  type only (httpx messages may contain URLs with credentials).

**Safe XML parsing (for providers that parse XML/Atom: arXiv, PubMed, Europe PMC).**
Providers receive raw bytes and must parse them with external entities, DTD loading and
network access disabled, and without the huge-tree switch::

    lxml.etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                         huge_tree=False, remove_blank_text=False)
    lxml.etree.fromstring(body, parser)   # bytes, so the XML declaration's encoding is used

Never use ``lxml.html`` on API responses and never parse an anti-bot HTML page.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import TracebackType
from typing import Final
from urllib.parse import quote, quote_plus, unquote, urlsplit

import httpx
from pydantic import SecretStr

from citeproof import __version__
from citeproof.adapters.clock import Clock
from citeproof.config.models import CiteProofConfig
from citeproof.model.enums import UnavailableReason
from citeproof.model.snapshot import filter_response_headers
from citeproof.providers.transport import Credential, HttpRequest, HttpResponse, TransportError

__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_MAX_REDIRECTS",
    "PROJECT_URL",
    "USER_AGENT",
    "HttpxTransport",
    "safe_request_path",
    "same_registry_host",
    "user_agent",
]

PROJECT_URL = "https://citeproof.palashroy.me/"
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_BODY_BYTES = 64 * 1024 * 1024
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def user_agent(version: str = __version__) -> str:
    """``CiteProof/<version> (+https://citeproof.palashroy.me/)``; never an email."""
    return f"CiteProof/{version} (+{PROJECT_URL})"


USER_AGENT = user_agent()


#: What a credential echoed by a registry is replaced with in stored response bodies.
REDACTED: Final = "REDACTED"


def _secret_forms(secrets: Iterable[str]) -> list[str]:
    """Every written form of the secrets (raw and URL-encoded), longest first."""
    forms: set[str] = set()
    for secret in secrets:
        if len(secret) < 4:  # too short to be told apart from ordinary text
            continue
        forms.update({secret, quote(secret, safe=""), quote_plus(secret), quote(secret)})
    return sorted(forms, key=lambda f: (-len(f), f))


def redact_text(text: str, secrets: Iterable[str]) -> str:
    """``text`` with every configured credential (contact email, API key) replaced."""
    for form in _secret_forms(secrets):
        text = text.replace(form, REDACTED)
    return text


def redact_bytes(data: bytes, secrets: Iterable[str]) -> bytes:
    """``data`` with every configured credential replaced (DataCite, for example, echoes the
    request URL with ``mailto=`` in its ``links``), so that it never reaches the cache, the
    evidence store or an exported snapshot."""
    for form in _secret_forms(secrets):
        data = data.replace(form.encode("utf-8"), REDACTED.encode("ascii"))
    return data


def safe_request_path(url: str) -> bool:
    """False when the path of ``url`` has a ``.`` or ``..`` segment (also percent-encoded) or a
    backslash: such a path would be resolved to another path of the host."""
    path = urlsplit(url).path
    if "\\" in path:
        return False
    return all(unquote(segment).strip() not in (".", "..") for segment in path.split("/"))


def same_registry_host(origin: str, target: str) -> bool:
    """True when a redirect from host ``origin`` to host ``target`` stays with the registry:
    the same host, a subdomain of it, or its parent domain (``api.example.org`` and
    ``example.org``), never a public suffix alone."""
    a, b = origin.lower().rstrip("."), target.lower().rstrip(".")
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    return shorter.count(".") >= 1 and longer.endswith("." + shorter)


class HttpxTransport:
    """Real network transport over a synchronous :class:`httpx.Client`."""

    def __init__(
        self,
        *,
        clock: Clock,
        api_keys: Mapping[str, SecretStr] | None = None,
        contact_email: SecretStr | None = None,
        client: httpx.Client | None = None,
        user_agent: str = USER_AGENT,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    ) -> None:
        if "@" in user_agent:
            raise ValueError("the User-Agent must not contain an email address")
        if max_redirects < 0 or max_body_bytes < 1:
            raise ValueError("max_redirects must be >= 0 and max_body_bytes >= 1")
        self._clock = clock
        self._api_keys: dict[str, SecretStr] = dict(api_keys or {})
        self._contact_email = contact_email
        self._owns_client = client is None
        self._client = client if client is not None else httpx.Client(follow_redirects=False)
        self._user_agent = user_agent
        self._max_redirects = max_redirects
        self._max_body_bytes = max_body_bytes

    @classmethod
    def from_config(
        cls, config: CiteProofConfig, *, clock: Clock, client: httpx.Client | None = None
    ) -> HttpxTransport:
        """Credentials from user configuration only (no defaults)."""
        keys = {name: p.api_key for name, p in sorted(config.providers.items()) if p.api_key is not None}
        return cls(clock=clock, api_keys=keys, contact_email=config.network.contact_email, client=client)

    # ------------------------------------------------------------------ lifecycle

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> HttpxTransport:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ credentials

    def has_credential(self, provider: str, slot: str) -> bool:
        """Whether a value is configured for ``slot`` (providers learn it via ProviderContext)."""
        return self._secret(provider, slot) is not None

    def _secret(self, provider: str, slot: str) -> str | None:
        value = self._api_keys.get(provider) if slot == "api_key" else self._contact_email
        if value is None:
            return None
        secret = value.get_secret_value()
        return secret or None

    def _credential_parts(self, request: HttpRequest) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        headers: list[tuple[str, str]] = []
        params: list[tuple[str, str]] = []
        for cred in request.credentials:
            value = self._render(request.provider, cred)
            if value is None:
                continue
            (headers if cred.placement == "header" else params).append((cred.name, value))
        return headers, params

    def _render(self, provider: str, cred: Credential) -> str | None:
        secret = self._secret(provider, cred.slot)
        return None if secret is None else cred.template.replace("{value}", secret)

    def _redactions(self, request: HttpRequest) -> list[str]:
        """Rendered credential values to redact from the answer (fixed companion values are public)."""
        out: list[str] = []
        for cred in request.credentials:
            value = self._render(request.provider, cred) if cred.carries_secret else None
            if value is not None:
                out.append(value)
        return out

    # ------------------------------------------------------------------ send

    def send(self, request: HttpRequest) -> HttpResponse:
        if not safe_request_path(request.url):
            raise TransportError(
                UnavailableReason.UNSUPPORTED,
                f"{request.provider}: the identifier would change the request path; nothing was sent",
                retrieved_at=self._clock.now(),
            )
        fp = request.fingerprint()
        cred_headers, cred_params = self._credential_parts(request)
        headers = httpx.Headers(list(request.headers))
        headers["user-agent"] = self._user_agent
        for k, v in cred_headers:
            headers[k] = v
        method: str = request.method
        body = request.body
        url = httpx.URL(request.url, params=list(request.sorted_params()) + cred_params)
        timeout = httpx.Timeout(request.timeout_s)
        start = self._clock.monotonic()
        origin = url.host
        try:
            for hop in range(self._max_redirects + 1):
                status, raw_headers, content, location = self._exchange(method, url, headers, body, timeout)
                if status in _REDIRECT_STATUSES and location is not None and hop < self._max_redirects:
                    nxt = url.join(location)
                    if nxt.scheme != "https" or not same_registry_host(origin, nxt.host):
                        break
                    if nxt.host != url.host:
                        for k, _ in cred_headers:
                            headers.pop(k, None)
                        nxt = nxt.copy_with(
                            params=[(k, v) for k, v in nxt.params.multi_items() if (k, v) not in cred_params]
                        )
                    if status == 303 or (status in (301, 302) and method == "POST"):
                        method, body = "GET", None
                        headers.pop("content-type", None)
                    url = nxt
                    continue
                break
        except httpx.TimeoutException as err:
            raise self._error(UnavailableReason.TIMEOUT, request, err) from None
        except httpx.DecodingError as err:
            raise self._error(UnavailableReason.UNEXPECTED_RESPONSE, request, err) from None
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            raise self._error(UnavailableReason.NETWORK_ERROR, request, err) from None
        except _BodyTooLarge:
            raise TransportError(
                UnavailableReason.UNEXPECTED_RESPONSE,
                f"{request.provider}: response body exceeds {self._max_body_bytes} bytes",
                retrieved_at=self._clock.now(),
            ) from None
        elapsed = max(round((self._clock.monotonic() - start) * 1000), 0)
        secrets = self._redactions(request)
        return HttpResponse(
            request_fingerprint=fp,
            status=status,
            headers=filter_response_headers([(k, redact_text(v, secrets)) for k, v in raw_headers]),
            body=redact_bytes(content, secrets),
            retrieved_at=self._clock.now(),
            elapsed_ms=elapsed,
        )

    def _exchange(
        self,
        method: str,
        url: httpx.URL,
        headers: httpx.Headers,
        body: bytes | None,
        timeout: httpx.Timeout,
    ) -> tuple[int, list[tuple[str, str]], bytes, str | None]:
        req = self._client.build_request(method, url, headers=headers, content=body, timeout=timeout)
        resp = self._client.send(req, stream=True, follow_redirects=False)
        try:
            chunks: list[bytes] = []
            size = 0
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > self._max_body_bytes:
                    raise _BodyTooLarge
                chunks.append(chunk)
            return (
                resp.status_code,
                list(resp.headers.multi_items()),
                b"".join(chunks),
                resp.headers.get("location"),
            )
        finally:
            resp.close()

    def _error(self, reason: UnavailableReason, request: HttpRequest, err: Exception) -> TransportError:
        return TransportError(
            reason, f"{request.provider}: {type(err).__name__}", retrieved_at=self._clock.now()
        )


class _BodyTooLarge(Exception):
    """Internal: the response body exceeded ``max_body_bytes``."""
