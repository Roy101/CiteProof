"""Container health check: ``GET /api/v1/health`` of the local CiteProof server.

Exit status 0 when the server answers ``{"status": "ok"}``, 1 otherwise. The port is 8000
unless ``CITEPROOF_HEALTH_PORT`` names another one (for a server started with ``--port``).
The health endpoint needs no token.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping

DEFAULT_PORT = 8000


def health_url(environ: Mapping[str, str]) -> str:
    """The health address for the port named in ``environ`` (default 8000)."""
    raw = environ.get("CITEPROOF_HEALTH_PORT", "").strip()
    port = int(raw) if raw.isdigit() and 1 <= int(raw) <= 65535 else DEFAULT_PORT
    return f"http://127.0.0.1:{port}/api/v1/health"


def main() -> int:
    url = health_url(os.environ)
    try:
        # No proxy: http_proxy in the container must not capture the loopback request.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=4) as resp:
            body = json.loads(resp.read())
            ok = resp.status == 200 and isinstance(body, dict) and body.get("status") == "ok"
    except (urllib.error.URLError, OSError, ValueError):
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
