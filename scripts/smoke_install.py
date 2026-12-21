"""Smoke-test an installed ``citeproof`` command on any operating system.

Runs three checks against the given executable, each in a fresh, isolated home directory so
that nothing outside a temporary folder is read or written:

1. ``citeproof --version`` prints the expected version (``--expect-version``, optional);
2. ``citeproof check`` replays the committed evidence snapshot of the ``full_check`` golden
   scenario over its project (offline: nothing is contacted) and the run's ``result_hash`` must
   equal the one in ``tests/golden/full_check/expected/report.json``. This is the
   determinism check across operating systems and install methods;
3. ``citeproof serve`` starts, answers ``GET /api/v1/health`` with ``{"status": "ok"}`` and the
   home page with HTML, and stops.

Usage::

    python scripts/smoke_install.py PATH/TO/citeproof [--expect-version X.Y.Z] [--repo DIR]

Exit status 0 when every check passes; the result hash is printed as ``result_hash <hex>``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROJECT = Path("tests", "golden", "extract_pdf_tex", "project")
SNAPSHOT = Path("tests", "golden", "full_check", "snapshot.cpsnap")
EXPECTED_REPORT = Path("tests", "golden", "full_check", "expected", "report.json")
AS_OF = "2026-12-11"
INPUTS = ("paper.pdf", "paper.tex", "refs.bib")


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
        }
    )
    return env


def run(argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout: float = 600) -> str:
    done = subprocess.run(  # noqa: S603  (the executable under test)
        list(argv),
        cwd=cwd,
        env=dict(env),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    out = done.stdout.decode("utf-8", "replace")
    err = done.stderr.decode("utf-8", "replace")
    if done.returncode != 0:
        raise SystemExit(f"FAILED ({done.returncode}): {' '.join(argv)}\n{out}\n{err}")
    return out


def check_version(exe: str, expected: str | None, env: Mapping[str, str], cwd: Path) -> None:
    out = run([exe, "--version"], cwd=cwd, env=env).strip()
    print(f"version: {out}")
    if expected is not None and expected not in out:
        raise SystemExit(f"FAILED: expected version {expected!r} in {out!r}")


def check_replay(exe: str, repo: Path, env: Mapping[str, str], work: Path) -> str:
    project = work / "project"
    shutil.copytree(repo / PROJECT, project)
    out_dir = work / "out"
    argv = [
        exe,
        "check",
        *INPUTS,
        "--replay",
        str(repo / SNAPSHOT),
        "--strict",
        "--as-of",
        AS_OF,
        "--format",
        "json",
        "--out",
        str(out_dir),
        "--no-store",
        "--quiet",
    ]
    run(argv, cwd=project, env=env)
    report = json.loads((out_dir / "report.json").read_bytes())
    got = str(report["manifest"]["result_hash"])
    expected = str(json.loads((repo / EXPECTED_REPORT).read_bytes())["manifest"]["result_hash"])
    print(f"result_hash {got}")
    if got != expected:
        raise SystemExit(f"FAILED: result_hash {got} differs from the golden {expected}")
    for name in INPUTS:
        if (project / name).read_bytes() != (repo / PROJECT / name).read_bytes():
            raise SystemExit(f"FAILED: input {name} was changed")
    return got


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get(url: str) -> tuple[int, str, bytes]:
    with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310  (loopback only)
        return int(resp.status), str(resp.headers.get("content-type", "")), resp.read()


def check_serve(exe: str, env: Mapping[str, str], work: Path, timeout: float = 90) -> None:
    port = free_port()
    workspace = work / "workspace"
    workspace.mkdir()
    log = (work / "serve.log").open("wb")
    argv = [exe, "serve", "--port", str(port), "--offline", "--workspace", str(workspace)]
    proc = subprocess.Popen(argv, cwd=work, env=dict(env), stdout=log, stderr=subprocess.STDOUT)  # noqa: S603
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + timeout
        while True:
            if proc.poll() is not None:
                raise SystemExit("FAILED: citeproof serve exited early:\n" + _log(work))
            try:
                status, _, body = _get(f"{base}/api/v1/health")
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if time.monotonic() > deadline:
                    raise SystemExit("FAILED: citeproof serve did not answer:\n" + _log(work)) from None
                time.sleep(0.5)
        health = json.loads(body)
        if status != 200 or health.get("status") != "ok":
            raise SystemExit(f"FAILED: unexpected health answer {status} {health}")
        status, ctype, page = _get(f"{base}/")
        if status != 200 or not ctype.startswith("text/html") or b"CiteProof" not in page:
            raise SystemExit(f"FAILED: the web UI home page answered {status} {ctype}")
        print(f"serve: health ok (version {health.get('version')}), web UI ok")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=20)
        log.close()


def _log(work: Path) -> str:
    return (work / "serve.log").read_bytes().decode("utf-8", "replace")


def tolerant_stdio() -> None:
    """Let this script print what the command printed whatever the console's encoding.

    The command runs with ``PYTHONIOENCODING=utf-8`` and its output is decoded as UTF-8, so it
    may hold characters (the heart of ``--version``, non-ASCII names) that this script's own
    standard output cannot encode, for example a Windows code page such as cp1252 when the
    output is piped. Those characters are written as escapes instead of failing the run.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def main(argv: Sequence[str] | None = None) -> int:
    tolerant_stdio()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("executable", help="the citeproof command to test")
    parser.add_argument("--expect-version", default=None, help="text that --version must contain")
    parser.add_argument("--repo", type=Path, default=REPO, help="repository checkout with the test data")
    parser.add_argument("--skip-serve", action="store_true", help="do not start the web server")
    args = parser.parse_args(argv)
    found = shutil.which(args.executable)
    if found is None:
        raise SystemExit(f"FAILED: {args.executable} is not an executable command")
    exe = str(Path(found).resolve())
    with tempfile.TemporaryDirectory(prefix="citeproof-smoke-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        env = isolated_env(work / "home")
        check_version(exe, args.expect_version, env, work)
        check_replay(exe, args.repo.resolve(), env, work)
        if not args.skip_serve:
            check_serve(exe, env, work)
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
