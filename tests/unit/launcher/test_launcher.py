"""The desktop launcher: command-line dispatch, the health wait, start-up and a clean stop."""

from __future__ import annotations

import io
import json
import signal
import socket
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from citeproof.cli import launcher
from citeproof.cli import launcher as launcher_module
from citeproof.cli.launcher import (
    HOST,
    NO_BROWSER_ENV,
    Launcher,
    LauncherError,
    frozen_main,
    health_ok,
    listening_socket,
    python_command,
    run_python_command,
    strip_system_arguments,
    wait_for_health,
)
from citeproof.errors import UsageError

# -- the standalone program's command line ------------------------------------------------------


def test_macos_process_serial_number_is_dropped() -> None:
    assert strip_system_arguments(["-psn_0_12345"], "macos") == []
    assert strip_system_arguments(["check", "-psn_0_1", "refs.bib"], "macos") == ["check", "refs.bib"]
    # only macOS adds it; elsewhere the argument is left for the command line to judge
    assert strip_system_arguments(["-psn_0_1"], "linux") == ["-psn_0_1"]
    assert strip_system_arguments(["-psn_0_1"], "windows") == ["-psn_0_1"]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["-I", "-B", "-c", "print(1)"], ("print(1)", ["-c"])),
        (["-c", "x = 1", "a", "b"], ("x = 1", ["-c", "a", "b"])),
        (["-I", "-c", "pass", "-I"], ("pass", ["-c", "-I"])),
        (["-u", "-E", "-s", "-S", "-c", "pass"], ("pass", ["-c"])),
    ],
)
def test_python_command_lines_are_recognised(argv: list[str], expected: tuple[str, list[str]]) -> None:
    assert python_command(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["-c"],
        ["-I", "-B"],
        ["check", "-c", "x"],
        ["-m", "citeproof"],
        ["-X", "dev", "-c", "pass"],
        ["--version"],
        ["-I", "script.py"],
    ],
)
def test_other_command_lines_are_not_python(argv: list[str]) -> None:
    assert python_command(argv) is None


def test_run_python_command_runs_the_source_with_its_argv(capsys: pytest.CaptureFixture[str]) -> None:
    saved = list(sys.argv)
    source = "import sys\nprint('ran', __name__, sys.argv)\n"
    assert run_python_command(source, ["-c", "one"]) == 0
    assert capsys.readouterr().out == "ran __main__ ['-c', 'one']\n"
    assert sys.argv == saved


@pytest.mark.parametrize(
    ("source", "status"),
    [
        ("raise SystemExit(3)", 3),
        ("raise SystemExit", 0),
        ("raise SystemExit(None)", 0),
        ("raise SystemExit('bad input')", 1),
    ],
)
def test_run_python_command_returns_the_exit_status(source: str, status: int) -> None:
    assert run_python_command(source, ["-c"]) == status


def test_run_python_command_lets_errors_propagate() -> None:
    with pytest.raises(ZeroDivisionError):
        run_python_command("1 / 0", ["-c"])


def test_frozen_main_without_arguments_starts_the_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(launcher, "main", lambda: calls.append("launch") or 0)
    assert frozen_main([], system="linux") == 0
    assert frozen_main(["-psn_0_99"], system="macos") == 0
    assert calls == ["launch", "launch"]


def test_frozen_main_runs_the_command_line(capsys: pytest.CaptureFixture[str]) -> None:
    from citeproof import __version__

    assert frozen_main(["--version"], system="linux") == 0
    assert capsys.readouterr().out.splitlines()[0] == f"citeproof {__version__}"
    assert frozen_main(["no-such-command"], system="linux") == 2


def test_frozen_main_only_runs_python_inside_the_standalone_program(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["-I", "-B", "-c", "print('from the bundled interpreter')"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert frozen_main(argv, system="linux") == 0
    assert capsys.readouterr().out == "from the bundled interpreter\n"
    monkeypatch.delattr(sys, "frozen")
    # a normal installation has a real interpreter: the arguments go to the command line
    assert frozen_main(argv, system="linux") == 2
    assert "from the bundled interpreter" not in capsys.readouterr().out


# -- health checks -------------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_wait_for_health_returns_once_healthy() -> None:
    answers = iter([False, False, True])
    clock = _Clock()
    wait_for_health(
        "http://127.0.0.1:1/",
        alive=lambda: True,
        check=lambda url: next(answers),
        clock=clock,
        sleep=clock.sleep,
        interval=0.5,
    )
    assert clock.now == 1.0


def test_wait_for_health_gives_up_after_the_timeout() -> None:
    clock = _Clock()
    with pytest.raises(LauncherError, match="did not answer within 3 seconds"):
        wait_for_health(
            "http://127.0.0.1:1/",
            alive=lambda: True,
            check=lambda url: False,
            clock=clock,
            sleep=clock.sleep,
            timeout=3,
        )


def test_wait_for_health_notices_a_server_that_stopped() -> None:
    clock = _Clock()
    with pytest.raises(LauncherError, match="stopped while starting"):
        wait_for_health(
            "http://127.0.0.1:1/",
            alive=lambda: False,
            check=lambda url: False,
            clock=clock,
            sleep=clock.sleep,
        )


def test_health_ok_only_talks_to_this_computer() -> None:
    with pytest.raises(ValueError, match="this computer"):
        health_ok("http://example.org/")


def test_health_ok_is_false_when_nothing_listens() -> None:
    sock = listening_socket()
    port = sock.getsockname()[1]
    sock.close()
    assert health_ok(f"http://{HOST}:{port}/", timeout=0.5) is False


def test_listening_socket_binds_a_free_loopback_port() -> None:
    sock = listening_socket()
    try:
        host, port = sock.getsockname()
        assert host == HOST
        assert 0 < port < 65536
        assert sock.get_inheritable() is False
        with socket.create_connection((HOST, port), timeout=2):
            pass
    finally:
        sock.close()


# -- start-up and stop with a fake server ---------------------------------------------------------


class FakeServer:
    """Stands in for uvicorn.Server: 'serves' until should_exit is set."""

    def __init__(self, *, fail: BaseException | None = None) -> None:
        self.should_exit = False
        self.force_exit = False
        self.fail = fail
        self.sockets: list[socket.socket] = []
        self.stopped = threading.Event()

    def run(self, sockets: list[socket.socket] | None = None) -> None:
        self.sockets = list(sockets or [])
        try:
            if self.fail is not None:
                raise self.fail
            while not self.should_exit:
                time.sleep(0.01)
        finally:
            self.stopped.set()


def _launcher(server: FakeServer, *, environ: dict[str, str] | None = None, healthy: bool = True) -> Launcher:
    opened: list[str] = []
    made: list[tuple[int, Path]] = []

    def make_app(port: int, cwd: Path) -> object:
        made.append((port, cwd))
        return object()

    runner = Launcher(
        out=io.StringIO(),
        environ=environ if environ is not None else {"DISPLAY": ":0"},
        system="linux",
        cwd=lambda: Path("/nonexistent-project"),
        make_app=make_app,
        make_server=lambda app: server,
        open_browser=lambda url: opened.append(url) or True,
        check=lambda url: healthy,
        startup_timeout=2,
    )
    runner.opened = opened  # type: ignore[attr-defined]
    runner.made = made  # type: ignore[attr-defined]
    return runner


def _run_in_thread(runner: Launcher) -> tuple[threading.Thread, list[Any]]:
    result: list[Any] = []

    def target() -> None:
        try:
            result.append(runner.run())
        except BaseException as exc:
            result.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result


def test_launcher_opens_the_browser_and_stops_cleanly() -> None:
    server = FakeServer()
    runner = _launcher(server)
    thread, result = _run_in_thread(runner)
    assert runner.ready.wait(5)
    port, cwd = runner.made[0]  # type: ignore[attr-defined]
    assert cwd == Path("/nonexistent-project")
    url = f"http://{HOST}:{port}/"
    assert runner.opened == [url]  # type: ignore[attr-defined]
    assert server.sockets and server.sockets[0].getsockname() == (HOST, port)
    runner.request_stop()
    thread.join(5)
    assert result == [0]
    assert server.should_exit and not server.force_exit
    text = runner.out.getvalue()  # type: ignore[attr-defined]
    assert f"is running at {url}" in text
    assert "It has opened in your web browser." in text
    assert "To stop CiteProof, close this window or press Ctrl+C." in text
    assert text.rstrip().endswith("CiteProof has stopped.")
    assert server.sockets[0].fileno() == -1  # the listening socket is closed


def test_launcher_without_browser_only_prints_the_address() -> None:
    server = FakeServer()
    runner = _launcher(server, environ={NO_BROWSER_ENV: "1"})
    thread, result = _run_in_thread(runner)
    assert runner.ready.wait(5)
    runner.request_stop()
    thread.join(5)
    assert result == [0]
    assert runner.opened == []  # type: ignore[attr-defined]
    assert "Open that address in your web browser." in runner.out.getvalue()  # type: ignore[attr-defined]


def test_launcher_without_a_display_does_not_start_a_console_browser() -> None:
    server = FakeServer()
    runner = _launcher(server, environ={"TERM": "xterm"})
    thread, result = _run_in_thread(runner)
    assert runner.ready.wait(5)
    runner.request_stop()
    thread.join(5)
    assert result == [0]
    assert runner.opened == []  # type: ignore[attr-defined]
    text = runner.out.getvalue()  # type: ignore[attr-defined]
    assert "Open that address in your web browser." in text
    assert "To stop CiteProof" in text


@pytest.mark.parametrize(
    ("system", "environ", "expected"),
    [
        ("linux", {}, False),
        ("linux", {"DISPLAY": ":0"}, True),
        ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, True),
        ("windows", {}, True),
        ("macos", {}, True),
    ],
)
def test_has_display(system: str, environ: dict[str, str], expected: bool) -> None:
    assert launcher_module.has_display(system, environ) is expected  # type: ignore[arg-type]


def test_opening_the_browser_never_blocks_start_up(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow_open(url: str, new: int = 0) -> bool:
        release.wait(30)  # a console browser holding the terminal
        return True

    monkeypatch.setattr(launcher_module.webbrowser, "open", slow_open)
    started = time.monotonic()
    assert launcher_module._open_in_browser("http://127.0.0.1:1/", wait=0.2) is False
    assert time.monotonic() - started < 5
    release.set()


def test_opening_the_browser_reports_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher_module.webbrowser, "open", lambda url, new=0: True)
    assert launcher_module._open_in_browser("http://127.0.0.1:1/") is True

    def broken(url: str, new: int = 0) -> bool:
        raise launcher_module.webbrowser.Error("no runnable browser")

    monkeypatch.setattr(launcher_module.webbrowser, "open", broken)
    assert launcher_module._open_in_browser("http://127.0.0.1:1/") is False


def test_health_ok_ignores_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.server

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    httpd = http.server.HTTPServer((HOST, 0), Health)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    try:
        for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
            monkeypatch.setenv(name, "http://127.0.0.1:9")  # nothing listens there
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        assert health_ok(f"http://{HOST}:{httpd.server_address[1]}/", timeout=5) is True
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_launcher_says_so_when_the_browser_cannot_be_opened() -> None:
    server = FakeServer()
    runner = _launcher(server)
    runner.open_browser = lambda url: False
    thread, _ = _run_in_thread(runner)
    assert runner.ready.wait(5)
    runner.request_stop()
    thread.join(5)
    assert "Open that address in your web browser." in runner.out.getvalue()  # type: ignore[attr-defined]


def test_a_second_stop_request_does_not_wait_for_open_connections() -> None:
    server = FakeServer()
    runner = _launcher(server)
    runner._server = server
    runner.request_stop()
    assert server.should_exit and not server.force_exit
    runner.request_stop()
    assert server.force_exit


def test_launcher_reports_a_server_that_never_becomes_healthy() -> None:
    server = FakeServer()
    runner = _launcher(server, healthy=False)
    runner.startup_timeout = 0.3
    with pytest.raises(LauncherError, match="did not answer"):
        runner.run()
    assert server.stopped.wait(5)
    assert not runner.ready.is_set()
    assert "has stopped" not in runner.out.getvalue()  # type: ignore[attr-defined]


def test_launcher_reports_a_server_that_fails_to_start() -> None:
    server = FakeServer(fail=OSError("address in use"))
    runner = _launcher(server, healthy=False)
    with pytest.raises(LauncherError, match="stopped with an error: address in use") as info:
        runner.run()
    assert isinstance(info.value.__cause__, OSError)


def test_launcher_stop_before_ready_is_not_an_error() -> None:
    server = FakeServer()
    runner = _launcher(server, healthy=False)
    runner.request_stop()
    assert runner.run() == 0
    assert server.should_exit


def test_main_prints_a_plain_error_and_returns_1(capsys: pytest.CaptureFixture[str]) -> None:
    runner = _launcher(FakeServer(), healthy=False)
    runner.startup_timeout = 0.2
    assert launcher.main(runner) == 1
    assert "CiteProof could not start: the web server did not answer" in capsys.readouterr().err


def test_main_returns_the_exit_code_of_a_citeproof_error(capsys: pytest.CaptureFixture[str]) -> None:
    runner = _launcher(FakeServer())

    def refuse(port: int, cwd: Path) -> object:
        raise UsageError("there is no place for the project workspace")

    runner.make_app = refuse
    assert launcher.main(runner) == UsageError.exit_code
    assert "there is no place for the project workspace" in capsys.readouterr().err


def test_windows_console_stays_open_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    launcher._pause_before_closing("linux")
    assert asked == []
    launcher._pause_before_closing("windows")
    assert asked == ["Press Enter to close this window."]
    monkeypatch.delattr(sys, "frozen")
    launcher._pause_before_closing("windows")
    assert len(asked) == 1


# -- signals ---------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="sends SIGTERM to the test process")
def test_stop_signals_are_routed_and_restored() -> None:
    before = signal.getsignal(signal.SIGTERM)
    stops: list[int] = []
    with launcher._stop_signals(lambda: stops.append(1), "linux"):
        signal.raise_signal(signal.SIGTERM)
    assert stops == [1]
    assert signal.getsignal(signal.SIGTERM) == before


def test_windows_routes_ctrl_break(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: dict[int, Any] = {}
    monkeypatch.setattr(signal, "SIGBREAK", 21, raising=False)
    real_signal = signal.signal

    def fake_signal(number: int, handler: Any) -> Any:
        if number == 21:
            installed[number] = handler
            return signal.SIG_DFL
        return real_signal(number, handler)

    monkeypatch.setattr(signal, "signal", fake_signal)
    stops: list[int] = []
    with launcher._stop_signals(lambda: stops.append(1), "windows"):
        handler = installed[21]
        handler(21, None)
    assert stops == [1]
    assert installed[21] == signal.SIG_DFL  # restored


def test_signals_are_left_alone_outside_the_main_thread() -> None:
    before = signal.getsignal(signal.SIGINT)
    seen: list[Any] = []

    def target() -> None:
        with launcher._stop_signals(lambda: None, "linux"):
            seen.append(signal.getsignal(signal.SIGINT))

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(5)
    assert seen == [before]


# -- the real web UI --------------------------------------------------------------------------------


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    for name in ("config", "cache", "data"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / "cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
    yield home


@pytest.mark.integration
@pytest.mark.e2e
def test_launcher_serves_the_real_web_ui(isolated_home: Path, tmp_path: Path) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "refs.bib").write_bytes(b"@article{a, title={A}, year={2020}}\n")
    opened: list[str] = []
    runner = Launcher(
        out=io.StringIO(),
        environ={"DISPLAY": ":0"},
        cwd=lambda: project,
        open_browser=lambda url: opened.append(url) or True,
    )
    thread, result = _run_in_thread(runner)
    try:
        assert runner.ready.wait(60), runner.out.getvalue()  # type: ignore[attr-defined]
        (url,) = opened
        assert url.startswith(f"http://{HOST}:") and url.endswith("/")
        with urllib.request.urlopen(url + "api/v1/health", timeout=10) as resp:  # noqa: S310
            assert json.loads(resp.read())["status"] == "ok"
        with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310
            page = resp.read()
            assert resp.headers["content-type"].startswith("text/html")
        assert b"CiteProof" in page
        assert b"paper" in page  # the folder it was started in holds a paper and is served
    finally:
        runner.request_stop()
        thread.join(30)
    assert result == [0]
    assert runner.out.getvalue().rstrip().endswith("CiteProof has stopped.")  # type: ignore[attr-defined]
    assert (project / "refs.bib").read_bytes() == b"@article{a, title={A}, year={2020}}\n"
