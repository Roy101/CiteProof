"""The container image files: Dockerfile, .dockerignore, compose.yaml, the docker workflow, the
entry point, the health check, the release compose writer and the smoke-test script."""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import re
import shlex
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar

import pytest
from ruamel.yaml import YAML

from citeproof.api.app import API_PREFIX
from citeproof.render.styles import STYLE_FAMILIES

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = ROOT / "Dockerfile"
COMPOSE = ROOT / "compose.yaml"
WORKFLOW = ROOT / ".github" / "workflows" / "docker.yml"
DOCS = ROOT / "docs" / "docker.md"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def healthcheck() -> ModuleType:
    return _load("citeproof_docker_healthcheck", ROOT / "docker" / "healthcheck.py")


@pytest.fixture(scope="module")
def release() -> ModuleType:
    return _load("citeproof_docker_release_compose", ROOT / "docker" / "release_compose.py")


@pytest.fixture(scope="module")
def smoke() -> ModuleType:
    return _load("citeproof_docker_smoke", ROOT / "scripts" / "docker_smoke.py")


def _yaml(path: Path) -> dict[str, Any]:
    data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _instructions() -> list[tuple[str, str]]:
    """``(INSTRUCTION, arguments)`` of the Dockerfile, continuation lines joined."""
    out: list[tuple[str, str]] = []
    current = ""
    for raw in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not current and (not line or line.startswith("#")):
            continue
        if current and line.startswith("#"):
            continue
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        current += line
        word, _, rest = current.partition(" ")
        out.append((word.upper(), rest.strip()))
        current = ""
    assert not current, "the Dockerfile ends inside a continued line"
    return out


def _final_stage() -> list[tuple[str, str]]:
    ins = _instructions()
    last_from = max(i for i, (word, _) in enumerate(ins) if word == "FROM")
    return ins[last_from:]


# -- Dockerfile ------------------------------------------------------------------------------------


def test_base_images_are_pinned_by_digest() -> None:
    ins = _instructions()
    args = {
        rest.split("=", 1)[0]: rest.split("=", 1)[1] for word, rest in ins if word == "ARG" and "=" in rest
    }
    for name in ("PYTHON_IMAGE", "UV_IMAGE"):
        assert re.fullmatch(r"[\w./:-]+:[\w.-]+@sha256:[0-9a-f]{64}", args[name]), name
    assert args["PYTHON_IMAGE"].startswith("python:3.12-slim")
    for word, rest in ins:
        if word == "FROM":
            image = rest.split()[0]
            # "scratch" is no image: only the website's placeholder stage, which holds files
            if image == "scratch":
                assert rest.split()[1:] == ["AS", "site"], rest
                continue
            assert image in ("${PYTHON_IMAGE}", "${UV_IMAGE}"), image


def test_final_image_runs_as_a_non_root_user_with_data_volume() -> None:
    final = _final_stage()
    users = [rest for word, rest in final if word == "USER"]
    assert users == ["citeproof"]
    useradd = next(rest for word, rest in final if word == "RUN" and "useradd" in rest)
    assert "--uid" in useradd and "--system" in useradd
    assert ("VOLUME", '["/data"]') in final
    assert ("WORKDIR", "/work") in final
    assert ("EXPOSE", "8000") in final
    env = " ".join(rest for word, rest in final if word == "ENV")
    for needle in ("HOME=/data", "XDG_CONFIG_HOME=/data/config", "XDG_CACHE_HOME=/data/cache"):
        assert needle in env


def test_default_command_serves_on_all_interfaces_explicitly() -> None:
    final = _final_stage()
    cmd = json.loads(next(rest for word, rest in final if word == "CMD"))
    assert cmd == ["citeproof", "serve", "--host", "0.0.0.0", "--port", "8000"]  # noqa: S104
    entry = json.loads(next(rest for word, rest in final if word == "ENTRYPOINT"))
    assert entry == ["/usr/local/bin/citeproof-entrypoint"]


def test_healthcheck_calls_the_health_endpoint(healthcheck: ModuleType) -> None:
    final = _final_stage()
    hc = next(rest for word, rest in final if word == "HEALTHCHECK")
    assert "/usr/local/bin/citeproof-healthcheck" in hc and '"-I"' in hc
    assert healthcheck.health_url({}) == f"http://127.0.0.1:8000{API_PREFIX}/health"


def test_healthcheck_ignores_proxy_settings(healthcheck: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    import http.server
    import threading

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Health)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    try:
        monkeypatch.setenv("CITEPROOF_HEALTH_PORT", str(httpd.server_address[1]))
        for name in ("http_proxy", "HTTP_PROXY"):
            monkeypatch.setenv(name, "http://127.0.0.1:9")
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        assert healthcheck.main() == 0
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_dependencies_come_from_the_lock_file_with_hashes() -> None:
    run = " ".join(rest for word, rest in _instructions() if word == "RUN")
    assert "uv export --frozen" in run
    assert "--extra pandoc" in run  # the pinned pandoc build, the same as every install
    assert "--require-hashes" in run
    assert "bubblewrap" in run
    # TeX Live comes from the shared install script, which verifies the installer archive.
    assert "bash /tmp/install_texlive.sh /usr/local/texlive/dist" in run
    script = (ROOT / "scripts" / "install_texlive_ci.sh").read_text(encoding="utf-8")
    assert "sha512sum -c install-tl-unx.tar.gz.sha512" in script
    assert "tlpdbopt_install_docfiles 0" in script


def test_image_checks_every_named_bst_style_of_the_registry() -> None:
    final = _final_stage()
    check = next(rest for word, rest in final if word == "RUN" and "kpsewhich" in rest)
    listed = set(re.search(r"for style in (.*?); do", check, re.S).group(1).split())  # type: ignore[union-attr]
    wanted = {bst for fam in STYLE_FAMILIES for bst in fam.bst}
    assert wanted, "the style registry names no .bst style"
    assert wanted <= listed, sorted(wanted - listed)
    assert "citeproof --version" in check and "bibtex --version" in check


def test_no_secret_or_remote_add_in_the_dockerfile() -> None:
    for word, rest in _instructions():
        if word in ("ARG", "ENV"):
            assert not re.search(r"(TOKEN|SECRET|PASSWORD|API_KEY|EMAIL)\w*=", rest, re.I), rest
        assert word != "ADD", "use COPY; never ADD a URL"
        assert not re.search(r"\|\s*(ba)?sh\b", rest), "never pipe a download into a shell"


# -- .dockerignore -----------------------------------------------------------------------------------


def _ignore_rules() -> list[tuple[bool, str]]:
    rules: list[tuple[bool, str]] = []
    for raw in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        rules.append((line.startswith("!"), line.lstrip("!").rstrip("/")))
    return rules


def _ignored(path: str) -> bool:
    """Docker's rule: the last matching pattern decides; a directory pattern covers its files."""
    ignored = False
    for allow, pattern in _ignore_rules():
        pat = pattern.removeprefix("**/")
        parts = path.split("/")
        hit = any(
            fnmatch.fnmatchcase("/".join(parts[: i + 1]), pattern)
            or (pattern.startswith("**/") and fnmatch.fnmatchcase(parts[i], pat))
            for i in range(len(parts))
        )
        if hit:
            ignored = not allow
    return ignored


def test_build_context_holds_only_what_the_build_copies() -> None:
    rules = _ignore_rules()
    assert rules[0] == (False, "*")
    sources: list[str] = []
    for word, rest in _instructions():
        if word == "COPY" and "--from=" not in rest:
            tokens = [t for t in shlex.split(rest) if not t.startswith("--")]
            sources.extend(tokens[:-1])
    assert sources
    for src in sources:
        assert (ROOT / src).exists(), src
        assert not _ignored(src), src
    assert not _ignored("src/citeproof/__init__.py")
    for private in (
        ".env",
        ".venv/bin/python",
        ".citeproof/project.sqlite",
        "tests/conftest.py",
        ".git/config",
    ):
        assert _ignored(private), private
    assert _ignored("src/citeproof/__pycache__/x.cpython-312.pyc")
    assert _ignored("src/.citeproof/store.sqlite")


# -- entry point -------------------------------------------------------------------------------------


@pytest.fixture
def entry_env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "citeproof"
    stub.write_text('#!/bin/sh\nprintf "citeproof"\nprintf " %s" "$@"\nprintf "\\nHOME=%s\\n" "$HOME"\n')
    stub.chmod(0o755)
    data = tmp_path / "data"
    data.mkdir()
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(data),
        "CITEPROOF_DATA_DIR": str(data),
        "TMPDIR": str(scratch),
    }


def _entry(args: list[str], env: dict[str, str]) -> str:
    import subprocess

    sh = "/bin/sh"
    done = subprocess.run(
        [sh, str(ROOT / "docker" / "entrypoint.sh"), *args],
        env=env,
        capture_output=True,
        check=True,
        timeout=30,
    )
    return done.stdout.decode()


@pytest.mark.posix
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], "citeproof serve --host 0.0.0.0 --port 8000"),
        (["check", "/work/paper.tex"], "citeproof check /work/paper.tex"),
        (["citeproof", "check", "paper.tex"], "citeproof check paper.tex"),
        (["--version"], "citeproof --version"),
        (["serve", "--host", "0.0.0.0"], "citeproof serve --host 0.0.0.0"),  # noqa: S104
    ],
)
def test_entrypoint_runs_citeproof_commands(
    args: list[str], expected: str, entry_env: dict[str, str]
) -> None:
    if not Path("/bin/sh").exists():
        pytest.skip("no POSIX shell")
    out = _entry(args, entry_env).splitlines()
    assert out[0] == expected
    assert out[1] == f"HOME={entry_env['HOME']}"


@pytest.mark.posix
def test_entrypoint_runs_other_programs_unchanged(entry_env: dict[str, str]) -> None:
    if not Path("/bin/sh").exists():
        pytest.skip("no POSIX shell")
    assert _entry(["echo", "hello"], entry_env) == "hello\n"
    assert _entry(["/bin/echo", "hi"], entry_env) == "hi\n"


@pytest.mark.posix
@pytest.mark.skipif(getattr(__import__("os"), "geteuid", lambda: 0)() == 0, reason="root can write anywhere")
def test_entrypoint_moves_home_when_data_is_not_writable(entry_env: dict[str, str], tmp_path: Path) -> None:
    import os

    data = Path(entry_env["CITEPROOF_DATA_DIR"])
    data.chmod(0o555)
    try:
        out = _entry(["check", "x.bib"], entry_env).splitlines()
    finally:
        data.chmod(0o755)
    home = Path(entry_env["TMPDIR"]) / f"citeproof-home-{os.getuid()}"
    assert out == ["citeproof check x.bib", f"HOME={home}"]
    assert home.is_dir()
    assert home.stat().st_mode & 0o777 == 0o700


# -- health check ------------------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    answer: ClassVar[tuple[int, bytes]] = (200, b'{"status": "ok"}')

    def do_GET(self) -> None:
        status, body = self.answer
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def server() -> Iterator[HTTPServer]:
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((200, b'{"status": "ok", "version": "1"}'), 0),
        ((200, b'{"status": "starting"}'), 1),
        ((200, b"not json"), 1),
        ((503, b'{"status": "ok"}'), 1),
    ],
)
def test_healthcheck_exit_status(
    healthcheck: ModuleType,
    server: HTTPServer,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[int, bytes],
    code: int,
) -> None:
    monkeypatch.setattr(_Handler, "answer", answer)
    monkeypatch.setenv("CITEPROOF_HEALTH_PORT", str(server.server_address[1]))
    assert healthcheck.main() == code


def test_healthcheck_fails_without_a_server(healthcheck: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    httpd.server_close()
    monkeypatch.setenv("CITEPROOF_HEALTH_PORT", str(port))
    assert healthcheck.main() == 1


@pytest.mark.parametrize(
    ("value", "port"), [("9000", 9000), ("", 8000), ("0", 8000), ("70000", 8000), ("x", 8000)]
)
def test_health_port_setting(healthcheck: ModuleType, value: str, port: int) -> None:
    assert (
        healthcheck.health_url({"CITEPROOF_HEALTH_PORT": value}) == f"http://127.0.0.1:{port}/api/v1/health"
    )


# -- compose.yaml ------------------------------------------------------------------------------------


def test_compose_serves_locally_with_a_data_volume(smoke: ModuleType) -> None:
    compose = _yaml(COMPOSE)
    svc = compose["services"]["citeproof"]
    assert svc["command"] == ["citeproof", "serve", "--host", "0.0.0.0", "--port", "8000"]  # noqa: S104
    assert svc["ports"] == ["127.0.0.1:${CITEPROOF_PORT:-8000}:8000"]
    assert "citeproof-data:/data" in svc["volumes"]
    assert "citeproof-data" in compose["volumes"]
    assert svc["environment"] == {
        "CITEPROOF_SERVE_TOKEN": "${CITEPROOF_SERVE_TOKEN:-}",
        "CITEPROOF_ALLOWED_HOSTS": "${CITEPROOF_ALLOWED_HOSTS:-localhost,127.0.0.1,[::1]}",
    }
    assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
    # Docker's default confinement: no option that loosens it in the default file
    assert svc["security_opt"] == ["no-new-privileges:true"]
    assert "unconfined" not in COMPOSE.read_text(encoding="utf-8").split("services:", 1)[1]
    assert svc["build"] == {"context": "."}


def test_the_full_sandbox_is_an_opt_in_override(smoke: ModuleType) -> None:
    override = _yaml(ROOT / "compose.sandbox.yaml")
    assert list(override["services"]) == ["citeproof"]
    svc = override["services"]["citeproof"]
    assert list(svc) == ["security_opt"]
    full = [o for o in smoke.FULL_SANDBOX_OPTIONS if o != "--security-opt"]
    assert [o for o in svc["security_opt"] if o in full] == full
    # Compose appends the override's options to compose.yaml's list: no-new-privileges comes
    # from there, and an option given twice is rejected by current Compose versions.
    merged = _yaml(COMPOSE)["services"]["citeproof"]["security_opt"] + svc["security_opt"]
    assert merged.count("no-new-privileges:true") == 1
    assert len(merged) == len(set(merged))


def test_the_image_limits_host_names_without_a_token() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert 'CITEPROOF_ALLOWED_HOSTS="localhost,127.0.0.1,[::1]"' in text
    assert "CITEPROOF_IN_CONTAINER=1" in text


def test_release_compose_runs_the_published_image(release: ModuleType) -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    out = release.release_compose(text, "ghcr.io/Some-Owner/citeproof:1.2.3")
    data = YAML(typ="safe").load(out)
    svc = data["services"]["citeproof"]
    assert svc["image"] == "${CITEPROOF_IMAGE:-ghcr.io/some-owner/citeproof:1.2.3}"
    assert "build" not in svc
    assert "--no-build" not in out
    rest = {k: v for k, v in svc.items() if k != "image"}
    original = {
        k: v for k, v in _yaml(COMPOSE)["services"]["citeproof"].items() if k not in ("image", "build")
    }
    assert rest == original


@pytest.mark.parametrize(
    "image", ["citeproof", "ghcr.io/owner/citeproof", "ghcr.io/owner/citeproof:", "ghcr.io/a b/c:1", "a:1"]
)
def test_release_compose_refuses_bad_image_references(release: ModuleType, image: str) -> None:
    with pytest.raises(release.ComposeError):
        release.release_compose(COMPOSE.read_text(encoding="utf-8"), image)


def test_release_compose_notices_a_changed_compose_file(release: ModuleType, tmp_path: Path) -> None:
    text = COMPOSE.read_text(encoding="utf-8").replace("      context: .\n", "      context: ./x\n")
    with pytest.raises(release.ComposeError, match="build"):
        release.release_compose(text, "ghcr.io/o/citeproof:1.0.0")
    source = tmp_path / "compose.yaml"
    source.write_text(text, encoding="utf-8")
    assert release.main(["ghcr.io/o/citeproof:1.0.0", str(source), str(tmp_path / "out.yaml")]) == 1
    assert release.main(["only-one"]) == 2
    good = tmp_path / "good.yaml"
    assert release.main(["ghcr.io/o/citeproof:1.0.0", str(COMPOSE), str(good)]) == 0
    assert "ghcr.io/o/citeproof:1.0.0" in good.read_text(encoding="utf-8")


# -- workflow ----------------------------------------------------------------------------------------


def test_workflow_pins_actions_and_is_least_privilege() -> None:
    wf = _yaml(WORKFLOW)
    assert wf["permissions"] == {"contents": "read"}
    text = WORKFLOW.read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)(.*)", text)
    assert uses
    for ref, comment in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.search(r"#\s*v\d+", comment), f"{ref} needs a version comment"
    assert set(re.findall(r"secrets\.(\w+)", text)) == {"GITHUB_TOKEN"}
    jobs = wf["jobs"]
    assert jobs["publish"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["compose"]["permissions"] == {"contents": "write"}
    assert "permissions" not in jobs["test"]
    for job in jobs.values():
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False
            # values from the event go through env, never straight into a script
            assert "${{" not in str(step.get("run", "")), step.get("name")


def test_workflow_pushes_only_for_version_tags() -> None:
    wf = _yaml(WORKFLOW)
    triggers: dict[str, Any] = wf["on"]  # the safe loader keeps "on" as a string key
    assert triggers["push"] == {"tags": ["v*"]}
    assert "pull_request" in triggers
    jobs = wf["jobs"]
    tag_only = "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
    assert jobs["publish"]["if"] == tag_only
    assert jobs["compose"]["if"] == tag_only
    assert jobs["publish"]["needs"] == ["test", "site"]
    # the image with the website is checked by hand without being pushed
    assert jobs["site-image"]["if"] == "github.event_name == 'workflow_dispatch'"
    checked = next(s for s in jobs["site-image"]["steps"] if "build-push-action" in str(s.get("uses", "")))
    assert checked["with"]["push"] is False and checked["with"]["load"] is True
    assert "site=" in checked["with"]["build-contexts"]
    test_build = next(s for s in jobs["test"]["steps"] if "build-push-action" in str(s.get("uses", "")))
    assert test_build["with"]["push"] is False
    pushed = next(s for s in jobs["publish"]["steps"] if "build-push-action" in str(s.get("uses", "")))
    assert pushed["with"]["push"] is True
    assert pushed["with"]["platforms"] == "linux/amd64,linux/arm64"
    platforms = [m["platform"] for m in jobs["test"]["strategy"]["matrix"]["include"]]
    assert platforms == ["linux/amd64", "linux/arm64"]
    meta = next(s for s in jobs["publish"]["steps"] if s.get("id") == "meta")
    assert meta["with"]["images"] == "ghcr.io/${{ github.repository }}"


def test_workflow_allows_user_namespaces_before_the_full_sandbox_test() -> None:
    steps = _yaml(WORKFLOW)["jobs"]["test"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    full = next(i for i, r in enumerate(runs) if "--full-sandbox" in r)
    sysctl = next(i for i, r in enumerate(runs) if "kernel.apparmor_restrict_unprivileged_userns=0" in r)
    assert sysctl < full


# -- docs --------------------------------------------------------------------------------------------


def test_docs_cover_every_way_to_run_the_image(smoke: ModuleType) -> None:
    text = DOCS.read_text(encoding="utf-8")
    for needle in (
        "docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data IMAGE",
        'docker run --rm -v "$PWD:/work" IMAGE citeproof check paper.tex',
        '--user "$(id -u):$(id -g)"',
        "docker compose up",
        "CITEPROOF_SERVE_TOKEN",
        "--allow-unsandboxed-styles",
        "limits-only",
        "os-sandbox",
        "result_hash",
        "CITEPROOF_HEALTH_PORT",
    ):
        assert needle in text, needle
    for value in smoke.FULL_SANDBOX_OPTIONS[1::2]:
        assert f"--security-opt {value}" in text, value
    for word in ("TODO", "TBD", "<owner>", "lorem"):
        assert word not in text


# -- smoke-test script -------------------------------------------------------------------------------


def test_smoke_script_builds_the_replay_command(smoke: ModuleType) -> None:
    argv = smoke.replay_argv("/snapshot/snapshot.cpsnap", "/work/out")
    assert argv[0] == "check"
    assert argv[argv.index("--replay") + 1] == "/snapshot/snapshot.cpsnap"
    assert "--strict" in argv and "--no-store" in argv
    assert argv[argv.index("--as-of") + 1] == smoke.AS_OF
    assert (ROOT / smoke.SNAPSHOT_DIR / smoke.SNAPSHOT_NAME).is_file()
    assert (ROOT / smoke.EXPECTED_REPORT).is_file()
    for name in smoke.INPUTS:
        assert (ROOT / smoke.PROJECT / name).is_file()


def test_smoke_script_run_options(smoke: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    assert smoke.run_options(None, False) == ["--rm"]
    opts = smoke.run_options("linux/arm64", True)
    assert opts[:3] == ["--rm", "--platform", "linux/arm64"]
    assert tuple(opts[3:]) == smoke.FULL_SANDBOX_OPTIONS
    monkeypatch.setattr(smoke.os, "getuid", lambda: 1234, raising=False)
    monkeypatch.setattr(smoke.os, "getgid", lambda: 99, raising=False)
    assert smoke.user_option() == ["--user", "1234:99"]
    monkeypatch.delattr(smoke.os, "getuid", raising=False)
    assert smoke.user_option() == []


def test_smoke_script_requires_the_styles_of_the_registry(smoke: ModuleType) -> None:
    wanted = {bst for fam in STYLE_FAMILIES for bst in fam.bst}
    assert wanted <= set(smoke.REQUIRED_STYLES)


def test_smoke_script_reports_why_the_sandbox_falls_back(smoke: ModuleType) -> None:
    why = "bubblewrap cannot create namespaces (unprivileged user namespaces may be disabled)"
    report = {
        "engines": [
            {"name": "bibtex", "available": True, "sandbox_level": "limits-only", "reason": None},
            {
                "name": "citeproc_py",
                "available": False,
                "sandbox_level": None,
                "reason": f"none is available ({why})",
            },
        ],
        "tools": [
            {"name": "bwrap", "available": True, "reason": None},
            {"name": "biber", "available": False, "reason": "biber not installed"},
        ],
    }
    assert smoke.sandbox_reasons(report) == [f"citeproc_py: none is available ({why})"]
    assert smoke.sandbox_reasons({"engines": [], "tools": []}) == []
