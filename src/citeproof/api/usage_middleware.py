"""Counting page views on a public server (``citeproof serve --usage-dir``).

:class:`UsageMiddleware` is a plain ASGI middleware, the outermost of the application, so it
sees each request as the browser sent it (a ``HEAD`` is still a ``HEAD``) and the answer as
it leaves. After the answer, it asks :func:`citeproof.pipeline.usage.counted_page` whether
this was a page view, and only then hands the visitor's address to the counter. The address
is read from ``X-Real-IP`` only when the request came from the reverse proxy (a loopback
address, or an address named with ``--trusted-proxy``: :func:`trusted_ip`), lives in the
local variables of this one call and is never stored, put on the request, logged or passed
anywhere but the counter. The user agent is read only by
``counted_page``. Counting never changes or delays an answer, and a counting problem never
reaches the visitor.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Collection, Container, Mapping
from typing import Any, Final

from citeproof.pipeline.usage import IpAddress, UsageCounter, counted_page

__all__ = ["UsageMiddleware", "trusted_ip"]

_log = logging.getLogger(__name__)
_HEADERS_READ: Final = frozenset(
    {
        "x-real-ip",
        "user-agent",
        "sec-fetch-dest",
        "sec-fetch-mode",
        "sec-purpose",
        "purpose",
        "sec-gpc",
        "dnt",
    }
)


def trusted_ip(client: str, given: str, proxies: Collection[str] = ()) -> IpAddress | None:
    """The visitor's address in ``X-Real-IP`` (``given``), trusted only when the request came
    from the reverse proxy (``client``): a loopback address (nginx on this machine), or one of
    ``proxies``, the addresses or networks named with ``citeproof serve --trusted-proxy``
    (the Docker bridge gateway in front of the container). Any other peer, a private address
    of the same network included, could claim any address, so it is not trusted. ``None``
    without the header, from any other peer, or for a value that is not an address."""
    given = given.strip()
    if not given or not client:
        return None
    try:
        peer = ipaddress.ip_address(client)
        address = ipaddress.ip_address(given)
    except ValueError:
        return None
    if not (peer.is_loopback or _named(peer, proxies)):
        return None
    return address


def _named(peer: IpAddress, proxies: Collection[str]) -> bool:
    for proxy in proxies:
        try:
            if peer in ipaddress.ip_network(proxy, strict=False):
                return True
        except ValueError:
            continue
    return False


def _headers(scope: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", ()):
        name = raw_name.decode("latin-1").lower()
        if name in _HEADERS_READ and name not in out:
            out[name] = raw_value.decode("latin-1")
    return out


class UsageMiddleware:
    """Counts page views (see the module documentation)."""

    def __init__(
        self, app: Any, *, counter: UsageCounter, pages: Container[str], proxies: Collection[str] = ()
    ) -> None:
        self.app = app
        self.counter = counter
        self.pages = pages
        self.proxies = tuple(proxies)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") != "GET" or scope.get("path") not in self.pages:
            await self.app(scope, receive, send)
            return
        answer: dict[str, Any] = {"status": 0, "type": ""}

        async def watching_send(message: Any) -> None:
            if message.get("type") == "http.response.start":
                answer["status"] = int(message.get("status", 0))
                for raw_name, raw_value in message.get("headers", ()):
                    if raw_name.lower() == b"content-type":
                        answer["type"] = raw_value.decode("latin-1")
            await send(message)

        await self.app(scope, receive, watching_send)
        try:
            headers = _headers(scope)
            client = scope.get("client")
            address = trusted_ip(str(client[0]) if client else "", headers.get("x-real-ip", ""), self.proxies)
            if address is None:
                return
            path = str(scope["path"])
            if counted_page(
                method="GET",
                path=path,
                status=answer["status"],
                content_type=answer["type"],
                headers=headers,
                pages=self.pages,
            ):
                self.counter.page_view(address, path)
        except Exception as exc:  # counting never reaches the visitor
            _log.error("counting a page view failed: %s", type(exc).__name__)
