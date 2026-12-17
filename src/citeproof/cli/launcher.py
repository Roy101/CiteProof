"""The desktop launcher: start the local web UI and open it in the default browser.

This is what runs when someone double-clicks the standalone CiteProof program (or runs
``python -m citeproof.cli.launcher``). It

1. listens on ``127.0.0.1`` (this computer only) on a free port chosen by the system;
2. starts the same web UI and REST API as ``citeproof serve`` in a background thread;
3. waits until ``GET /api/v1/health`` answers ``{"status": "ok"}``;
4. opens the address in the default browser (unless ``CITEPROOF_NO_BROWSER`` is set, for
   machines without a desktop) and prints a short, plain message with the address and how to
   stop the program;
5. stops the server cleanly on Ctrl+C, on Ctrl+Break (Windows), on ``SIGTERM`` (Linux and
   macOS) and when the console window is closed.

The standalone program is also the full command-line tool: :func:`frozen_main` hands every
invocation that has arguments to the normal ``citeproof`` command, so ``citeproof --version``
or ``citeproof check refs.bib`` work as usual. With no arguments it starts the launcher.

A standalone program has no separate Python interpreter, but the CSL fallback renderer runs
``<python> -I -B -c <worker source>`` as a sandboxed subprocess of the running interpreter
(``sys.executable``). In the standalone program :func:`frozen_main` therefore also accepts that
exact interpreter command line and runs the given source; it never does so in a normal
installation, where ``sys.executable`` is the real Python.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import Any, Final, Protocol, TextIO

from citeproof import __version__
from citeproof.adapters.platform import SystemName, current_system
from citeproof.errors import CiteProofError

__all__ = [
    "HEALTH_PATH",
    "HOST",
    "NO_BROWSER_ENV",
    "Launcher",
    "LauncherError",
    "frozen_main",
    "health_ok",
    "is_frozen",
    "listening_socket",
    "main",
    "python_command",
    "run_python_command",
    "strip_system_arguments",
    "wait_for_health",
]

HOST: Final = "127.0.0.1"
HEALTH_PATH: Final = "/api/v1/health"
#: Set to any non-empty value to print the address without opening a browser.
NO_BROWSER_ENV: Final = "CITEPROOF_NO_BROWSER"
#: How long the server may take to answer its health check after starting.
STARTUP_TIMEOUT: Final = 120.0
#: How long open connections may take to finish after a stop request.
GRACEFUL_SHUTDOWN: Final = 5
#: How long a stop request may take before the program gives up waiting.
SHUTDOWN_TIMEOUT: Final = 20.0

#: Interpreter options accepted before ``-c`` in the standalone program (all of them are
#: implied there: the bundled interpreter is always isolated and never writes bytecode).
_PYTHON_FLAGS: Final = frozenset({"-I", "-B", "-E", "-s", "-S", "-u"})


class LauncherError(Exception):
    """The web UI could not be started; the message is meant for the person at the computer."""


# -- the standalone program's command line -----------------------------------------------------


def is_frozen() -> bool:
    """True inside the standalone program (a PyInstaller bundle), False in a normal install."""
    return bool(getattr(sys, "frozen", False))


def strip_system_arguments(argv: Sequence[str], system: SystemName) -> list[str]:
    """``argv`` without arguments the operating system adds when a program is double-clicked.

    Older macOS versions pass a process serial number (``-psn_0_12345``) to programs started
    from the Finder; it is not a CiteProof option.
    """
    if system == "macos":
        return [a for a in argv if not a.startswith("-psn_")]
    return list(argv)


def python_command(argv: Sequence[str]) -> tuple[str, list[str]] | None:
    """The source and ``sys.argv`` of an interpreter command line ``[flags...] -c SOURCE [args]``.

    Only interpreter flags from a small fixed set may come before ``-c``; anything else is not
    an interpreter command line and gives ``None`` (it is then a CiteProof command).
    """
    i = 0
    while i < len(argv) and argv[i] in _PYTHON_FLAGS:
        i += 1
    if i >= len(argv) - 1 or argv[i] != "-c":
        return None
    return argv[i + 1], ["-c", *argv[i + 2 :]]


def run_python_command(source: str, args: Sequence[str]) -> int:
    """Run ``source`` the way ``python -c`` does and return its exit status."""
    saved = sys.argv
    sys.argv = list(args)
    try:
        code = compile(source, "<string>", "exec")
        exec(code, {"__name__": "__main__", "__builtins__": __builtins__})  # noqa: S102
    except SystemExit as stop:
        return _exit_status(stop.code)
    finally:
        sys.argv = saved
    return 0


def _exit_status(code: object) -> int:
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    print(code, file=sys.stderr)
    return 1


def frozen_main(argv: Sequence[str] | None = None, *, system: SystemName | None = None) -> int:
    """Entry point of the standalone program.

    No arguments: start the launcher. An interpreter command line (only in the standalone
    program): run it. Anything else: the ``citeproof`` command line.
    """
    raw = list(sys.argv[1:] if argv is None else argv)
    args = strip_system_arguments(raw, system if system is not None else current_system())
    if not args:
        return main()
    command = python_command(args) if is_frozen() else None
    if command is not None:
        return run_python_command(*command)
    from citeproof.cli.app import app
    from citeproof.cli.common import configure_stdio

    configure_stdio()
    try:
        app(args=args, prog_name="citeproof")
    except SystemExit as stop:
        return _exit_status(stop.code)
    return 0


# -- server start-up ---------------------------------------------------------------------------


def listening_socket(host: str = HOST) -> socket.socket:
    """A socket bound to a free port of ``host`` (the system picks the port).

    Binding before the server starts means no other program can take the port in between; the
    server takes this socket over.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, 0))
        sock.listen(128)
        sock.set_inheritable(False)
    except OSError:
        sock.close()
        raise
    return sock


# Loopback requests never go through a proxy: ``urlopen`` would honour ``http_proxy`` and the
# system proxy settings, send the local address to the proxy and never reach this server.
_LOOPBACK_OPENER: Final = urllib.request.build_opener(urllib.request.ProxyHandler({}))

#: How long the launcher waits for the browser call before carrying on.
BROWSER_OPEN_WAIT: Final = 5.0


def health_ok(base_url: str, timeout: float = 2.0) -> bool:
    """True when ``GET <base_url>/api/v1/health`` answers 200 with ``{"status": "ok"}``."""
    if not base_url.startswith(f"http://{HOST}:"):
        raise ValueError("the health check only talks to this computer")
    try:
        with _LOOPBACK_OPENER.open(base_url.rstrip("/") + HEALTH_PATH, timeout=timeout) as resp:
            if int(resp.status) != 200:
                return False
            body = json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return isinstance(body, dict) and body.get("status") == "ok"


def wait_for_health(
    base_url: str,
    *,
    alive: Callable[[], bool],
    timeout: float = STARTUP_TIMEOUT,
    interval: float = 0.2,
    check: Callable[[str], bool] = health_ok,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Wait until the server at ``base_url`` is healthy.

    Raises :class:`LauncherError` when the server stops (``alive()`` turns false) or does not
    answer within ``timeout`` seconds.
    """
    deadline = clock() + timeout
    while True:
        if check(base_url):
            return
        if not alive():
            raise LauncherError("the web server stopped while starting")
        if clock() >= deadline:
            raise LauncherError(f"the web server did not answer within {int(timeout)} seconds")
        sleep(interval)


class ServerHandle(Protocol):
    """What the launcher needs of a server (a ``uvicorn.Server``)."""

    should_exit: bool
    force_exit: bool

    def run(self, sockets: list[socket.socket] | None = None) -> None: ...


def _uvicorn_server(app: Any) -> ServerHandle:
    import uvicorn

    config = uvicorn.Config(
        app,
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
        lifespan="on",
        # a browser tab that keeps a connection open must not keep the program running
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN,
    )
    server: ServerHandle = uvicorn.Server(config)
    return server


def _web_app(port: int, cwd: Path) -> Any:
    from citeproof.cli.serve import build_app, looks_like_project

    roots = [cwd.resolve()] if looks_like_project(cwd) else []
    return build_app(
        roots=roots,
        token=None,
        host=HOST,
        port=port,
        host_explicit=False,
        workspace=None,
        offline=False,
    )


def has_display(system: SystemName, environ: Mapping[str, str]) -> bool:
    """False on Linux and other Unix systems without a graphical session.

    Without ``DISPLAY`` or ``WAYLAND_DISPLAY`` the only browsers available are console ones
    (w3m, lynx), which would take over the terminal; the address is printed instead.
    """
    if system in ("windows", "macos"):
        return True
    return bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))


def _open_in_browser(url: str, wait: float = BROWSER_OPEN_WAIT) -> bool:
    """Ask the system to open ``url``; never blocks start-up for longer than ``wait`` seconds."""
    result: list[bool] = []

    def target() -> None:
        try:
            result.append(bool(webbrowser.open(url, new=2)))
        except webbrowser.Error:
            result.append(False)

    thread = threading.Thread(target=target, name="citeproof-browser", daemon=True)
    thread.start()
    thread.join(wait)
    return bool(result and result[0])


@contextlib.contextmanager
def _stop_signals(stop: Callable[[], None], system: SystemName) -> Iterator[None]:
    """Route the signals that ask a console program to stop to ``stop`` (main thread only)."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    names = ["SIGINT", "SIGTERM"] + (["SIGBREAK"] if system == "windows" else ["SIGHUP"])
    saved: list[tuple[int, Any]] = []

    def handler(signum: int, frame: FrameType | None) -> None:
        stop()

    for name in names:
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            saved.append((number, signal.signal(number, handler)))
        except (OSError, ValueError):
            continue
    try:
        yield
    finally:
        for number, previous in saved:
            with contextlib.suppress(OSError, ValueError, TypeError):
                signal.signal(number, previous)


@dataclass
class Launcher:
    """Starts the web UI, opens the browser and stops cleanly; every effect is replaceable."""

    out: TextIO = field(default_factory=lambda: sys.stdout)
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    system: SystemName = field(default_factory=current_system)
    cwd: Callable[[], Path] = Path.cwd
    make_app: Callable[[int, Path], Any] = _web_app
    make_server: Callable[[Any], ServerHandle] = _uvicorn_server
    open_browser: Callable[[str], bool] = _open_in_browser
    check: Callable[[str], bool] = health_ok
    startup_timeout: float = STARTUP_TIMEOUT
    #: Set once the server answers its health check (useful to whoever embeds the launcher).
    ready: threading.Event = field(default_factory=threading.Event)
    _stop: threading.Event = field(default_factory=threading.Event)
    _server: ServerHandle | None = None
    _error: list[BaseException] = field(default_factory=list)

    def request_stop(self) -> None:
        """Ask the running server to stop (safe to call from a signal handler or any thread).

        A second request (pressing Ctrl+C again) stops it without waiting for open connections.
        """
        again = self._stop.is_set()
        self._stop.set()
        if self._server is not None:
            if again and self._server.should_exit:
                self._server.force_exit = True
            self._server.should_exit = True

    def _say(self, text: str = "") -> None:
        with contextlib.suppress(OSError, ValueError):
            self.out.write(text + "\n")
            self.out.flush()

    def _serve(self, server: ServerHandle, sock: socket.socket) -> None:
        try:
            server.run(sockets=[sock])
        except BaseException as exc:  # reported by run(); the thread must not die silently
            self._error.append(exc)

    def run(self) -> int:
        """Start, wait until stopped, and return the exit status (0 after a clean stop)."""
        sock = listening_socket(HOST)
        port = int(sock.getsockname()[1])
        url = f"http://{HOST}:{port}/"
        try:
            app = self.make_app(port, self.cwd())
            server = self.make_server(app)
        except BaseException:
            sock.close()
            raise
        self._server = server
        if self._stop.is_set():
            server.should_exit = True
        thread = threading.Thread(target=self._serve, args=(server, sock), name="citeproof-web", daemon=True)
        with _stop_signals(self.request_stop, self.system):
            thread.start()
            try:
                wait_for_health(
                    url,
                    alive=lambda: thread.is_alive() and not self._stop.is_set(),
                    timeout=self.startup_timeout,
                    check=self.check,
                )
            except LauncherError:
                if self._stop.is_set():
                    return self._finish(thread, sock)
                self._finish(thread, sock)
                raise
            self.ready.set()
            self._announce(url)
            while thread.is_alive() and not self._stop.wait(0.25):
                pass
            return self._finish(thread, sock)

    def _announce(self, url: str) -> None:
        self._say(f"CiteProof {__version__} is running at {url}")
        if self.environ.get(NO_BROWSER_ENV) or not has_display(self.system, self.environ):
            self._say("Open that address in your web browser.")
        elif self.open_browser(url):
            self._say("It has opened in your web browser. If it did not, open that address yourself.")
        else:
            self._say("Open that address in your web browser.")
        self._say("Only this computer can reach it. Your files stay on this computer.")
        self._say("To stop CiteProof, close this window or press Ctrl+C.")

    def _finish(self, thread: threading.Thread, sock: socket.socket) -> int:
        self._stop.set()
        if self._server is not None:
            self._server.should_exit = True
        thread.join(SHUTDOWN_TIMEOUT)
        with contextlib.suppress(OSError):
            sock.close()
        if thread.is_alive():
            self._say("CiteProof did not stop in time; closing anyway.")
            return 1
        if self._error and not isinstance(self._error[0], (KeyboardInterrupt, SystemExit)):
            raise LauncherError(f"the web server stopped with an error: {self._error[0]}") from self._error[0]
        if self.ready.is_set():
            self._say("CiteProof has stopped.")
        return 0


def _pause_before_closing(system: SystemName) -> None:
    """Keep a double-clicked console window open so that an error can be read."""
    if system != "windows" or not is_frozen():
        return
    stdin = sys.stdin
    if stdin is None or not stdin.isatty():
        return
    with contextlib.suppress(EOFError, OSError, KeyboardInterrupt):
        input("Press Enter to close this window.")


def main(launcher: Launcher | None = None) -> int:
    """Start the web UI on this computer and open it in the browser; return the exit status."""
    from citeproof.cli.common import configure_stdio

    configure_stdio()
    runner = launcher if launcher is not None else Launcher()
    try:
        return runner.run()
    except KeyboardInterrupt:
        return 0
    except (LauncherError, OSError) as exc:
        print(f"CiteProof could not start: {exc}", file=sys.stderr)
        _pause_before_closing(runner.system)
        return 1
    except CiteProofError as exc:
        print(f"CiteProof could not start: {exc}", file=sys.stderr)
        _pause_before_closing(runner.system)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
