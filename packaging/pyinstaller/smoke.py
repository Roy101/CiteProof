"""Smoke-test a built standalone CiteProof program (what a double-click starts).

Checks, each in a fresh, isolated home directory:

1. the program started with no arguments (the launcher, with ``CITEPROOF_NO_BROWSER=1``)
   prints its address, answers ``GET /api/v1/health`` and serves the web UI home page, and
   stops cleanly (exit status 0, "CiteProof has stopped.") after Ctrl+C (Ctrl+Break on
   Windows);
2. the bundled interpreter runs the CSL renderer's worker modules (``-I -B -c``), which the
   CSL fallback renderer needs.

``scripts/smoke_install.py`` covers ``--version``, the replayed check of the golden scenario
(the same ``result_hash`` as every other edition) and ``citeproof serve``; run both.

Usage::

    python packaging/pyinstaller/smoke.py PATH/TO/citeproof[.exe]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import IO

ADDRESS = re.compile(rb"http://127\.0\.0\.1:(\d+)/")
WORKER_CHECK = (
    "import citeproc, citeproc.frontend, citeproc.source.json, lxml.etree, sys; "
    "print('worker-ok', citeproc.__name__, sys.argv[1:])"
)


def isolated_env(home: Path) -> dict[str, str]:
    """The current environment with every per-user location moved below ``home``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CITEPROOF_")}
    for name in ("config", "cache", "data", "appdata", "localappdata"):
        (home / name).mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_DATA_HOME": str(home / "data"),
            "APPDATA": str(home / "appdata"),
            "LOCALAPPDATA": str(home / "localappdata"),
            "NO_COLOR": "1",
            "PYTHONIOENCODING": "utf-8",
            "CITEPROOF_NO_BROWSER": "1",
        }
    )
    return env


def _get(url: str) -> tuple[int, str, bytes]:
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - loopback only
        return int(resp.status), str(resp.headers.get("content-type", "")), resp.read()


def _reader(stream: IO[bytes], sink: list[bytes], seen: threading.Event) -> None:
    for line in iter(stream.readline, b""):
        sink.append(line)
        if ADDRESS.search(line):
            seen.set()
    seen.set()


def _interrupt(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT"))  # noqa: B009 - Windows only
    else:
        proc.send_signal(signal.SIGINT)


def check_launcher(exe: str, work: Path, timeout: float = 120) -> None:
    env = isolated_env(work / "home")
    # Windows: a process group of its own, so that Ctrl+Break reaches only the program
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(  # noqa: S603 - the program under test
        [exe],
        cwd=work,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=flags,
    )
    lines: list[bytes] = []
    seen = threading.Event()
    assert proc.stdout is not None
    reader = threading.Thread(target=_reader, args=(proc.stdout, lines, seen), daemon=True)
    reader.start()
    try:
        if not seen.wait(timeout):
            raise SystemExit("FAILED: the launcher printed no address:\n" + _text(lines))
        match = next((m for m in (ADDRESS.search(x) for x in lines) if m), None)
        if match is None:
            raise SystemExit("FAILED: the launcher stopped before it was ready:\n" + _text(lines))
        base = f"http://127.0.0.1:{int(match.group(1))}"
        status, _, body = _get(base + "/api/v1/health")
        health = json.loads(body)
        if status != 200 or health.get("status") != "ok":
            raise SystemExit(f"FAILED: unexpected health answer {status} {health}")
        status, ctype, page = _get(base + "/")
        if status != 200 or not ctype.startswith("text/html") or b"CiteProof" not in page:
            raise SystemExit(f"FAILED: the web UI home page answered {status} {ctype}")
        time.sleep(0.5)
        _interrupt(proc)
        try:
            code = proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            raise SystemExit("FAILED: the launcher did not stop after Ctrl+C:\n" + _text(lines)) from None
        reader.join(10)
        output = _text(lines)
        if code != 0 or "CiteProof has stopped." not in output:
            raise SystemExit(f"FAILED: the launcher exited with status {code}:\n{output}")
        print(f"launcher: health ok (version {health.get('version')}), web UI ok, clean stop")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=20)


def check_worker(exe: str, work: Path) -> None:
    env = isolated_env(work / "home")
    done = subprocess.run(  # noqa: S603 - the program under test
        [exe, "-I", "-B", "-c", WORKER_CHECK, "a1"],
        cwd=work,
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    out = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0 or "worker-ok citeproc ['a1']" not in out:
        err = done.stderr.decode("utf-8", "replace")
        raise SystemExit(f"FAILED: the bundled interpreter ({done.returncode}):\n{out}\n{err}")
    print("worker: the bundled interpreter runs the CSL renderer modules")


def _text(lines: list[bytes]) -> str:
    return b"".join(lines).decode("utf-8", "replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a built standalone CiteProof program.")
    parser.add_argument("executable", type=Path, help="the citeproof program inside the unpacked folder")
    args = parser.parse_args(argv)
    exe = args.executable.resolve()
    if not exe.is_file():
        raise SystemExit(f"FAILED: {exe} does not exist")
    with tempfile.TemporaryDirectory(prefix="citeproof-app-smoke-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        check_worker(str(exe), work)
        check_launcher(str(exe), work)
    print("standalone smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
