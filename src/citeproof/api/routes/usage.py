"""``GET /usage``: the public usage numbers of this server (``citeproof serve --usage-dir``).

The body is the public object of :func:`citeproof.pipeline.usage.public_summary`: daily
totals of visits, page views and checks since counting started, the last 30 days, and the
countries and continents, each with its dates. A server that does not count answers
``{"format": 1, "counting": false}``; one that counts but has no readable totals yet,
``{"format": 1, "counting": true, "available": false}``. It needs no token, account or
session, sets no cookie, is not itself counted, and is kept out of search engines.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from citeproof.pipeline.usage import summary_off

__all__ = ["router"]

router = APIRouter(tags=["system"])


@router.get("/usage")
def usage(request: Request) -> Response:
    """The public usage numbers of this server (they hold no personal data)."""
    summary: Callable[[], dict[str, object]] | None = getattr(request.app.state, "usage_summary", None)
    body = summary() if summary is not None else summary_off()
    return JSONResponse(
        body,
        headers={"Cache-Control": "public, max-age=60", "X-Robots-Tag": "noindex"},
    )
