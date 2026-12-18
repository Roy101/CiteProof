"""Every module imports on a system without POSIX-only APIs (as on Windows).

The check runs in a fresh interpreter in which the POSIX-only modules (``resource``,
``fcntl``, ``pwd``, ``grp``, ``termios``), signals (``SIGKILL``, ``SIGXCPU`` ...) and ``os``
functions and flags (``fork``, ``killpg``, ``O_NOFOLLOW`` ...) are hidden before CiteProof is
imported. A module that touches one of them at import time would make the command-line tool
fail to start on Windows. Standard-library modules whose import itself depends on the host
(``ctypes`` on macOS) are loaded before the APIs are hidden.
"""

from __future__ import annotations

import subprocess
import sys

_SCRIPT = r"""
import importlib, os, pkgutil, signal, sys
# The standard library's own platform code loads first: on macOS ``ctypes`` reads os.uname()
# at import time, which is not something a CiteProof module does.
import ctypes
for name in ("resource", "fcntl", "pwd", "grp", "termios"):
    sys.modules[name] = None
for attr in ("SIGKILL", "SIGXCPU", "SIGXFSZ", "SIGHUP", "SIGQUIT", "SIGALRM", "SIGUSR1",
             "SIGUSR2", "SIGPIPE", "SIGCHLD"):
    if hasattr(signal, attr):
        delattr(signal, attr)
for attr in ("O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK", "O_DIRECTORY", "fork", "killpg",
             "setsid", "getuid", "geteuid", "getpgid", "uname", "pipe2", "mkfifo"):
    if hasattr(os, attr):
        delattr(os, attr)
import citeproof
failed = []
for info in sorted(pkgutil.walk_packages(citeproof.__path__, "citeproof."), key=lambda i: i.name):
    try:
        importlib.import_module(info.name)
    except Exception as exc:
        failed.append(f"{info.name}: {type(exc).__name__}: {exc}")
print("\n".join(failed))
print(f"failures={len(failed)}")
"""


def test_every_module_imports_without_posix_only_apis() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().endswith("failures=0"), done.stdout
