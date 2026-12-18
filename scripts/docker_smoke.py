"""Smoke-test a CiteProof container image.

Checks, each against the given image:

1. ``citeproof --version`` answers (``--expect-version`` optional);
2. the image's bibtex, kpsewhich and the official BibTeX styles are present, and the sandbox
   level is the expected one: ``limits-only`` with Docker's default confinement, and
   ``os-sandbox`` (bubblewrap) with the options of :data:`FULL_SANDBOX_OPTIONS`
   (``--full-sandbox``);
3. ``citeproof check`` replays the committed evidence snapshot of the ``full_check`` golden
   scenario over its project, in a folder mounted at ``/work`` and with the caller's user id;
   the run's ``result_hash`` must equal the golden one, and the inputs must be unchanged.
   With ``--host-exe`` the same replay also runs with an installed ``citeproof`` on this
   computer and both hashes must agree. The snapshot records the name and version of the
   bibtex that rendered its style; an image with another bibtex release must refuse the strict
   replay with exit status 5 and say so (``--expect-engine-differs``) instead of giving a
   different result. The same release on another processor architecture is the same engine;
4. ``citeproof serve`` (the image's default command) becomes healthy, answers
   ``/api/v1/health`` and the home page through a port published on 127.0.0.1, and with a
   token refuses API requests that do not carry it.

Usage::

    python scripts/docker_smoke.py IMAGE [--full-sandbox] [--host-exe PATH] [--platform P]

Exit status 0 when every check passes; the result hash is printed as ``result_hash <hex>``.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
PROJECT = Path("tests", "golden", "extract_pdf_tex", "project")
SNAPSHOT_DIR = Path("tests", "golden", "full_check")
SNAPSHOT_NAME = "snapshot.cpsnap"
EXPECTED_REPORT = Path("tests", "golden", "full_check", "expected", "report.json")
AS_OF = "2026-12-11"
INPUTS = ("paper.pdf", "paper.tex", "refs.bib")
#: Exit status of a strict replay whose recorded engine differs from the local one.
ENGINE_DIFFERS_EXIT = 5

#: ``docker run`` options that let bubblewrap create its namespaces inside a container.
FULL_SANDBOX_OPTIONS = (
    "--security-opt",
    "seccomp=unconfined",
    "--security-opt",
    "apparmor=unconfined",
    "--security-opt",
    "systempaths=unconfined",
)

#: BibTeX styles the image must find with kpsewhich.
REQUIRED_STYLES = (
    "plain",
    "alpha",
    "abbrv",
    "unsrt",
    "apalike",
    "plainnat",
    "unsrtnat",
    "IEEEtran",
    "ACM-Reference-Format",
    "splncs04",
    "elsarticle-num",
)


def fail(message: str) -> SystemExit:
    return SystemExit(f"FAILED: {message}")


def docker_argv(args: Sequence[str]) -> list[str]:
    """``docker`` (its full path) followed by ``args``."""
    exe = shutil.which("docker")
    if exe is None:
        raise fail("docker is not installed")
    return [exe, *args]


def docker(args: Sequence[str], *, timeout: float = 600, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603  (docker with fixed arguments)
        docker_argv(args), capture_output=True, timeout=timeout, check=False
    )
    out = done.stdout.decode("utf-8", "replace")
    if check and done.returncode != 0:
        err = done.stderr.decode("utf-8", "replace")
        raise fail(f"docker {' '.join(args)} exited with {done.returncode}\n{out}\n{err}")
    return out


def user_option() -> list[str]:
    """``--user uid:gid`` where the host has user ids, so files written to /work are the caller's."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:
        return []
    return ["--user", f"{getuid()}:{getgid()}"]


def run_options(platform: str | None, full_sandbox: bool) -> list[str]:
    opts = ["--rm"]
    if platform:
        opts += ["--platform", platform]
    if full_sandbox:
        opts += list(FULL_SANDBOX_OPTIONS)
    return opts


def check_version(image: str, opts: Sequence[str], expected: str | None) -> None:
    out = docker(["run", *opts, image, "citeproof", "--version"]).strip()
    print(f"version: {out}")
    if expected is not None and expected not in out:
        raise fail(f"expected version {expected!r} in {out!r}")


def sandbox_reasons(report: dict[str, Any]) -> list[str]:
    """The reasons ``citeproof engines --json`` gives for an engine or tool it cannot use.

    An engine that falls back to limits-only is still available and carries no reason of its
    own; the reason for the fallback shows in the engines that need the OS sandbox (the
    citeproc-py renderer) and in the bwrap tool row.
    """
    rows = [*report.get("engines", []), *(t for t in report.get("tools", []) if t.get("name") == "bwrap")]
    return [f"{row.get('name')}: {row['reason']}" for row in rows if row.get("reason")]


def check_engines(image: str, opts: Sequence[str], full_sandbox: bool) -> None:
    for style in REQUIRED_STYLES:
        docker(["run", *opts, image, "kpsewhich", f"{style}.bst"])
    report = json.loads(docker(["run", *opts, image, "citeproof", "engines", "--json"]))
    engines = {e["name"]: e for e in report["engines"]}
    expected = "os-sandbox" if full_sandbox else "limits-only"
    for name in ("bibtex", "pandoc"):
        engine = engines.get(name)
        if engine is None or not engine["available"]:
            raise fail(f"engine {name} is not available in the image: {engine}")
        if engine["sandbox_level"] != expected:
            message = f"engine {name} runs at sandbox level {engine['sandbox_level']}, expected {expected}"
            reasons = sandbox_reasons(report)
            if reasons:
                message += "\n" + "\n".join(f"  reason: {r}" for r in reasons)
            raise fail(message)
    versions = f"bibtex {engines['bibtex']['version']}, pandoc {engines['pandoc']['version']}"
    print(f"engines: {versions}, {expected}")


def replay_argv(snapshot: str, out_dir: str) -> list[str]:
    return [
        "check",
        *INPUTS,
        "--replay",
        snapshot,
        "--strict",
        "--as-of",
        AS_OF,
        "--format",
        "json",
        "--out",
        out_dir,
        "--no-store",
        "--quiet",
    ]


def _result_hash(report: Path) -> str:
    return str(json.loads(report.read_bytes())["manifest"]["result_hash"])


def check_replay(image: str, opts: Sequence[str], repo: Path, work: Path) -> str:
    project = work / "project"
    shutil.copytree(repo / PROJECT, project)
    snapshots = (repo / SNAPSHOT_DIR).resolve()
    docker(
        [
            "run",
            *opts,
            *user_option(),
            "-v",
            f"{project}:/work",
            "-v",
            f"{snapshots}:/snapshot:ro",
            image,
            "citeproof",
            *replay_argv(f"/snapshot/{SNAPSHOT_NAME}", "/work/out"),
        ]
    )
    got = _result_hash(project / "out" / "report.json")
    expected = _result_hash(repo / EXPECTED_REPORT)
    print(f"result_hash {got}")
    if got != expected:
        raise fail(f"result_hash {got} differs from the golden {expected}")
    for name in INPUTS:
        if (project / name).read_bytes() != (repo / PROJECT / name).read_bytes():
            raise fail(f"input {name} was changed")
    return got


def check_replay_refused(image: str, opts: Sequence[str], repo: Path, work: Path) -> None:
    """The strict replay must stop with exit status 5 because the recorded bibtex differs."""
    project = work / "foreign-project"
    shutil.copytree(repo / PROJECT, project)
    snapshots = (repo / SNAPSHOT_DIR).resolve()
    done = subprocess.run(  # noqa: S603  (docker with fixed arguments)
        docker_argv(
            [
                "run",
                *opts,
                *user_option(),
                "-v",
                f"{project}:/work",
                "-v",
                f"{snapshots}:/snapshot:ro",
                image,
                "citeproof",
                *replay_argv(f"/snapshot/{SNAPSHOT_NAME}", "/work/out"),
            ]
        ),
        capture_output=True,
        timeout=600,
        check=False,
    )
    err = done.stderr.decode("utf-8", "replace")
    if done.returncode != ENGINE_DIFFERS_EXIT or "differs from the local one" not in err:
        raise fail(
            f"expected the strict replay to refuse the other bibtex (exit 5), not {done.returncode}\n{err}"
        )
    if (project / "out" / "report.json").exists():
        raise fail("a refused replay wrote a report")
    print("replay: refused, the recorded bibtex differs from the image's (as expected)")


def host_replay(exe: str, repo: Path, work: Path) -> str:
    project = work / "host-project"
    shutil.copytree(repo / PROJECT, project)
    home = work / "host-home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CITEPROOF_")}
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "XDG_DATA_HOME": str(home / "share"),
            "NO_COLOR": "1",
        }
    )
    snapshot = str((repo / SNAPSHOT_DIR / SNAPSHOT_NAME).resolve())
    done = subprocess.run(  # noqa: S603  (the installed command under test)
        [exe, *replay_argv(snapshot, str(project / "out"))],
        cwd=project,
        env=env,
        capture_output=True,
        timeout=600,
        check=False,
    )
    if done.returncode != 0:
        raise fail(f"the host run exited with {done.returncode}\n{done.stderr.decode('utf-8', 'replace')}")
    got = _result_hash(project / "out" / "report.json")
    print(f"host result_hash {got}")
    return got


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get(url: str, headers: dict[str, str] | None = None) -> tuple[int, str, bytes]:
    request = urllib.request.Request(url, headers=headers or {})  # noqa: S310  (loopback only)
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:  # noqa: S310  (loopback only)
            return int(resp.status), str(resp.headers.get("content-type", "")), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), str(exc.headers.get("content-type", "")), exc.read()


def _wait_healthy(name: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        state = docker(["inspect", "-f", "{{.State.Status}} {{.State.Health.Status}}", name]).split()
        if state and state[0] != "running":
            raise fail(f"the server container stopped:\n{docker(['logs', name], check=False)}")
        if len(state) > 1 and state[1] == "healthy":
            return
        if time.monotonic() > deadline:
            raise fail(f"the server container did not become healthy:\n{docker(['logs', name], check=False)}")
        time.sleep(1)


def check_serve(image: str, opts: Sequence[str], timeout: float = 120) -> None:
    port = free_port()
    token = secrets.token_hex(16)
    name = f"citeproof-smoke-{secrets.token_hex(4)}"
    detached = [o for o in opts if o != "--rm"]
    docker(["run", "-d", "--name", name, *detached, "-p", f"127.0.0.1:{port}:8000", image])
    base = base_url(port)
    try:
        _wait_healthy(name, timeout)
        status, _, body = _get(f"{base}/api/v1/health")
        if status != 200 or json.loads(body).get("status") != "ok":
            raise fail(f"unexpected health answer {status} {body!r}")
        status, ctype, page = _get(f"{base}/")
        if status != 200 or not ctype.startswith("text/html") or b"CiteProof" not in page:
            raise fail(f"the web UI home page answered {status} {ctype}")
        print("serve: healthy, health endpoint ok, web UI ok")
    finally:
        docker(["rm", "-f", name], check=False)
    # the documented token option: CITEPROOF_SERVE_TOKEN (kept out of the process list)
    port = free_port()
    name = f"citeproof-smoke-{secrets.token_hex(4)}"
    env = dict(os.environ, CITEPROOF_SERVE_TOKEN=token)
    publish = f"127.0.0.1:{port}:8000"
    serve_argv = ["run", "-d", "--name", name, *detached, "-p", publish, "-e", "CITEPROOF_SERVE_TOKEN", image]
    done = subprocess.run(  # noqa: S603  (docker with fixed arguments; the token comes from the environment)
        docker_argv(serve_argv),
        env=env,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if done.returncode != 0:
        raise fail("could not start the server with a token")
    try:
        _wait_healthy(name, timeout)
        without, _, _ = _get(f"{base_url(port)}/api/v1/projects")
        with_token, _, _ = _get(f"{base_url(port)}/api/v1/projects", {"Authorization": f"Bearer {token}"})
        if (without, with_token) != (401, 200):
            raise fail(f"token protection answered {without} without and {with_token} with the token")
        print("serve: token required (401 without, 200 with)")
    finally:
        docker(["rm", "-f", name], check=False)


def base_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("image", help="the image to test, e.g. citeproof:local")
    parser.add_argument("--expect-version", default=None, help="text that --version must contain")
    parser.add_argument("--repo", type=Path, default=REPO, help="repository checkout with the test data")
    parser.add_argument("--platform", default=None, help="docker run --platform (e.g. linux/arm64)")
    parser.add_argument(
        "--full-sandbox", action="store_true", help="run with the options that enable bubblewrap"
    )
    replay = parser.add_mutually_exclusive_group()
    replay.add_argument("--host-exe", default=None, help="also replay with this installed citeproof")
    replay.add_argument(
        "--expect-engine-differs",
        action="store_true",
        help="the image's bibtex is another release than the recorded one: expect a refusal",
    )
    parser.add_argument("--skip-serve", action="store_true", help="do not start the web server")
    args = parser.parse_args(argv)
    docker_argv([])
    opts = run_options(args.platform, args.full_sandbox)
    repo = args.repo.resolve()
    with tempfile.TemporaryDirectory(prefix="citeproof-docker-smoke-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        check_version(args.image, opts, args.expect_version)
        check_engines(args.image, opts, args.full_sandbox)
        if args.expect_engine_differs:
            check_replay_refused(args.image, opts, repo, work)
        else:
            image_hash = check_replay(args.image, opts, repo, work)
            if args.host_exe is not None:
                found = shutil.which(args.host_exe)
                if found is None:
                    raise fail(f"{args.host_exe} is not an executable command")
                host_hash = host_replay(str(Path(found).resolve()), repo, work)
                if host_hash != image_hash:
                    raise fail(f"the image gave {image_hash}, this computer {host_hash}")
                print("result_hash equal in the image and on this computer")
        if not args.skip_serve:
            check_serve(args.image, opts)
    print("docker smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
