"""Pytest hooks for CiteProof: markers, environment gating and hypothesis profiles .

``tests/conftest.py`` loads this module as a plugin. It is a separate module so the
marker-gating self-tests can load the very same hooks into ``pytester`` runs.

Environment switches:

====================================  ===============================================
``CITEPROOF_LIVE=1``                  run ``network`` (live registry) tests; skipped otherwise
``CITEPROOF_BENCH=1``                 run ``benchmark`` tests; skipped otherwise
``CITEPROOF_REQUIRE_ENGINES=1``       a ``tex``/``sandbox``/``pandoc`` test whose engine is
                                      missing FAILS instead of being skipped (gate machines)
``CITEPROOF_UPDATE_GOLDEN=1``         golden helpers rewrite expected files (``golden.py``)
``HYPOTHESIS_PROFILE=ci|dev``         hypothesis settings profile; default ``ci``
====================================  ===============================================

Outside ``network`` tests a socket guard is active: a connection to any address other than
the loopback interface or a Unix socket is refused with an ``OSError`` and the test fails
in its teardown, so a request to the internet (a registry, a usage ping, an update check)
cannot pass unnoticed even when the code under test swallows the error.

The ``ci`` profile is derandomized and database-free, so a property-test run is itself
reproducible; ``dev`` explores with random seeds and a local example database.
"""

from __future__ import annotations

import errno
import ipaddress
import os
import socket
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from hypothesis import HealthCheck, settings

from tests.support.engines import ENGINE_MARKERS, EngineStatus, probe_engine

__all__ = [
    "HYPOTHESIS_PROFILES",
    "MARKERS",
    "NetworkGuard",
    "env_flag",
    "is_local_address",
    "pytest_configure",
    "pytest_report_header",
    "pytest_runtest_setup",
    "pytest_runtest_teardown",
]

#: Every marker the suite may use (``--strict-markers`` rejects others). Kept equal to the
#: ``markers`` list in pyproject.toml by ``tests/unit/support/test_pytest_plugin.py``.
MARKERS: Mapping[str, str] = {
    "network": "the live marker; talks to a real registry (skipped unless CITEPROOF_LIVE=1)",
    "tex": "needs a TeX Live installation (bibtex, kpsewhich)",
    "sandbox": "needs bubblewrap (bwrap) able to create namespaces",
    "pandoc": "needs the pandoc binary",
    "integration": "crosses a layer boundary or uses SQLite or the filesystem",
    "golden": "compares output bytes against committed files",
    "e2e": "CLI subprocess, API TestClient or web pages",
    "property": "hypothesis-based",
    "benchmark": "evaluation runs (skipped unless CITEPROOF_BENCH=1)",
    "slow": "takes more than 5 s",
    "posix": (
        "relies on POSIX file semantics (mode bits, symlinks, FIFOs, shell scripts, POSIX paths); "
        "skipped on Windows"
    ),
}

#: Opt-in markers: marker -> environment variable that must be "1".
_OPT_IN: Mapping[str, str] = {"network": "CITEPROOF_LIVE", "benchmark": "CITEPROOF_BENCH"}

HYPOTHESIS_PROFILES: tuple[str, ...] = ("ci", "dev")
# Both profiles derive from hypothesis' own "default" profile, not from whichever profile is
# active at import time: hypothesis loads its built-in "ci" profile (derandomized, no database,
# too_slow suppressed) whenever it sees CI or GITHUB_ACTIONS in the environment, and a profile
# registered without a parent would silently inherit those settings on a CI runner only.
# ``ci`` suppresses the too_slow health check itself, as that check depends on machine speed.
_HYPOTHESIS_BASE = settings.get_profile("default")
settings.register_profile(
    "ci",
    parent=_HYPOTHESIS_BASE,
    derandomize=True,
    database=None,
    deadline=None,
    max_examples=200,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile("dev", parent=_HYPOTHESIS_BASE, max_examples=1000)

_ENGINE_CACHE = pytest.StashKey[dict[str, EngineStatus]]()


def env_flag(name: str) -> bool:
    """True iff the environment variable is exactly ``"1"`` (no truthy guessing)."""
    return os.environ.get(name) == "1"


def pytest_configure(config: pytest.Config) -> None:
    for name, help_text in MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {help_text}")
    config.stash[_ENGINE_CACHE] = {}
    # An explicit --hypothesis-profile wins over the environment.
    if config.getoption("hypothesis_profile", default=None) is None:
        profile = os.environ.get("HYPOTHESIS_PROFILE", "ci")
        if profile not in HYPOTHESIS_PROFILES:
            raise pytest.UsageError(
                f"HYPOTHESIS_PROFILE={profile!r} is not one of {', '.join(HYPOTHESIS_PROFILES)}"
            )
        settings.load_profile(profile)


def _engine_status(config: pytest.Config, marker: str) -> EngineStatus:
    cache = config.stash[_ENGINE_CACHE]
    if marker not in cache:
        cache[marker] = probe_engine(marker)
    return cache[marker]


def is_local_address(address: Any) -> bool:
    """True for a Unix socket path or a loopback host (``127.0.0.0/8``, ``::1``, ``localhost``)."""
    if isinstance(address, (str, bytes)):
        return True  # AF_UNIX
    if not isinstance(address, tuple) or not address:
        return False
    host = address[0]
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    name = host.strip("[]").lower()
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


class NetworkGuard:
    """Refuses socket connections to non-loopback addresses and remembers the attempts."""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._saved: tuple[Callable[..., Any], Callable[..., Any]] | None = None

    def install(self) -> None:
        if self._saved is not None:
            return
        connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
        self._saved = (connect, connect_ex)
        guard = self

        def _check(address: Any) -> None:
            if not is_local_address(address):
                guard.attempts.append(repr(address))
                raise OSError(errno.ENETUNREACH, f"network access is blocked in offline tests: {address!r}")

        def guarded_connect(sock: socket.socket, address: Any) -> None:
            _check(address)
            connect(sock, address)

        def guarded_connect_ex(sock: socket.socket, address: Any) -> int:
            _check(address)
            return connect_ex(sock, address)

        socket.socket.connect = guarded_connect  # type: ignore[method-assign,assignment]
        socket.socket.connect_ex = guarded_connect_ex  # type: ignore[method-assign,assignment]

    def uninstall(self) -> list[str]:
        if self._saved is not None:
            socket.socket.connect, socket.socket.connect_ex = self._saved  # type: ignore[method-assign]
            self._saved = None
        attempts, self.attempts = self.attempts, []
        return attempts


_GUARD = pytest.StashKey[NetworkGuard]()


def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.get_closest_marker("network") is None:
        guard = NetworkGuard()
        item.stash[_GUARD] = guard
        guard.install()
    for marker, var in _OPT_IN.items():
        if item.get_closest_marker(marker) is not None and not env_flag(var):
            pytest.skip(f"{marker} test: opt in with {var}=1")
    if item.get_closest_marker("posix") is not None and os.name == "nt":
        pytest.skip("posix test: needs POSIX file semantics (not available on Windows)")
    for marker in sorted(ENGINE_MARKERS):
        if item.get_closest_marker(marker) is None:
            continue
        status = _engine_status(item.config, marker)
        if status.available:
            continue
        if env_flag("CITEPROOF_REQUIRE_ENGINES"):
            pytest.fail(
                f"{marker} engine required (CITEPROOF_REQUIRE_ENGINES=1) but unavailable: {status.reason}",
                pytrace=False,
            )
        pytest.skip(f"{marker} engine unavailable: {status.reason}")


@pytest.hookimpl(trylast=True)  # after the fixtures are torn down
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    guard = item.stash.get(_GUARD, None)
    if guard is None:
        return
    del item.stash[_GUARD]
    attempts = guard.uninstall()
    if attempts:
        pytest.fail(
            "an offline test tried to reach the network: " + ", ".join(sorted(set(attempts))), pytrace=False
        )


def pytest_report_header(config: pytest.Config) -> list[str]:
    flags = [
        f"{v}={'1' if env_flag(v) else '0'}"
        for v in ("CITEPROOF_LIVE", "CITEPROOF_BENCH", "CITEPROOF_REQUIRE_ENGINES", "CITEPROOF_UPDATE_GOLDEN")
    ]
    return [
        "citeproof: " + " ".join(flags),
        f"citeproof: hypothesis profile {settings.get_current_profile_name()}",
    ]
