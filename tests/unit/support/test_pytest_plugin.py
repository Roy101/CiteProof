"""Marker gating, marker registration and hypothesis profiles (tests/support/pytest_plugin.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import settings

from tests.support.pytest_plugin import MARKERS, NetworkGuard, is_local_address

ROOT = Path(__file__).resolve().parents[3]
PLUGIN_CONFTEST = "pytest_plugins = ('tests.support.pytest_plugin',)\n"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for var in (
        "CITEPROOF_LIVE",
        "CITEPROOF_BENCH",
        "CITEPROOF_REQUIRE_ENGINES",
        "CITEPROOF_UPDATE_GOLDEN",
        "HYPOTHESIS_PROFILE",
    ):
        monkeypatch.delenv(var, raising=False)
    profile = settings.get_current_profile_name()
    yield
    settings.load_profile(profile)  # inner runs load profiles globally


@pytest.fixture
def inner(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeconftest(PLUGIN_CONFTEST)
    return pytester


def _run(p: pytest.Pytester, *args: str) -> pytest.RunResult:
    return p.runpytest(
        "-p", "no:cacheprovider", "--strict-markers", "-W", "error::pytest.PytestUnknownMarkWarning", *args
    )


def test_network_test_skipped_by_default(inner: pytest.Pytester) -> None:
    inner.makepyfile(
        """
        import pytest

        @pytest.mark.network
        def test_live():
            pass
        """
    )
    result = _run(inner, "-rs")
    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines(["*network test: opt in with CITEPROOF_LIVE=1*"])


@pytest.mark.parametrize("value", ["0", "true", "yes", ""])
def test_network_needs_exactly_one(
    inner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", value)
    inner.makepyfile("import pytest\n\n@pytest.mark.network\ndef test_live():\n    pass\n")
    _run(inner).assert_outcomes(skipped=1)


def test_network_test_runs_when_live(inner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    inner.makepyfile(
        """
        import pytest

        @pytest.mark.network
        def test_live():
            pass

        @pytest.mark.network
        def test_live_failure_is_reported():
            assert False
        """
    )
    _run(inner).assert_outcomes(passed=1, failed=1)


def test_benchmark_gating(inner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    inner.makepyfile("import pytest\n\n@pytest.mark.benchmark\ndef test_bench():\n    pass\n")
    _run(inner).assert_outcomes(skipped=1)
    monkeypatch.setenv("CITEPROOF_BENCH", "1")
    _run(inner).assert_outcomes(passed=1)


def test_class_level_marker_is_gated(inner: pytest.Pytester) -> None:
    inner.makepyfile(
        """
        import pytest

        pytestmark = pytest.mark.network

        class TestLive:
            def test_a(self):
                pass
        """
    )
    _run(inner).assert_outcomes(skipped=1)


def test_missing_engine_skipped_then_required(
    inner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    inner.makepyfile(
        """
        import pytest

        @pytest.mark.tex
        def test_needs_bibtex():
            pass

        @pytest.mark.sandbox
        def test_needs_bwrap():
            pass

        def test_plain():
            pass
        """
    )
    result = _run(inner, "-rs")
    result.assert_outcomes(passed=1, skipped=2)
    result.stdout.fnmatch_lines(["*tex engine unavailable: bibtex not found on PATH*"])
    result.stdout.fnmatch_lines(["*sandbox engine unavailable: bwrap not found on PATH*"])

    monkeypatch.setenv("CITEPROOF_REQUIRE_ENGINES", "1")
    result = _run(inner)
    result.assert_outcomes(passed=1, errors=2)
    result.stdout.fnmatch_lines(["*tex engine required (CITEPROOF_REQUIRE_ENGINES=1) but unavailable*"])


@pytest.mark.posix
def test_available_engine_runs(
    inner: pytest.Pytester, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fake TeX on PATH satisfies the tex probe (probes only gate tests)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("bibtex", "kpsewhich"):
        exe = bindir / name
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("CITEPROOF_REQUIRE_ENGINES", "1")
    inner.makepyfile("import pytest\n\n@pytest.mark.tex\ndef test_tex():\n    pass\n")
    _run(inner).assert_outcomes(passed=1)


def test_every_marker_is_registered(inner: pytest.Pytester) -> None:
    body = (
        "import pytest\n\n"
        + "".join(f"@pytest.mark.{m}\n" for m in sorted(MARKERS))
        + "def test_all():\n    pass\n"
    )
    inner.makepyfile(body)
    _run(inner, "-m", "not (network or benchmark or tex or sandbox or pandoc)").assert_outcomes(deselected=1)
    inner.makepyfile(test_unknown="import pytest\n\n@pytest.mark.netwrok\ndef test_typo():\n    pass\n")
    result = _run(inner, "test_unknown.py")
    result.stdout.fnmatch_lines(["*'netwrok' not found in `markers` configuration option*"])
    assert result.ret != 0


def test_markers_match_pyproject() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"][
        "ini_options"
    ]
    declared = dict(line.split(": ", 1) for line in cfg["markers"])
    assert declared == dict(MARKERS)
    for opt in ("-ra", "--strict-markers", "--import-mode=importlib"):
        assert opt in cfg["addopts"].split()
    assert "-m" not in cfg["addopts"].split(), "gating is done by the plugin, not by deselection"


def test_hypothesis_profiles(inner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    inner.makepyfile(
        """
        from hypothesis import settings

        def test_profile():
            import os
            want = os.environ.get("HYPOTHESIS_PROFILE", "ci")
            assert settings.get_current_profile_name() == want
            s = settings()
            if want == "ci":
                assert s.derandomize and s.database is None and s.deadline is None
                assert s.max_examples == 200 and s.print_blob
            else:
                assert s.max_examples == 1000 and not s.derandomize
                assert s.database is not None and s.deadline is not None
        """
    )
    _run(inner).assert_outcomes(passed=1)
    monkeypatch.setenv("HYPOTHESIS_PROFILE", "dev")
    _run(inner).assert_outcomes(passed=1)
    monkeypatch.setenv("HYPOTHESIS_PROFILE", "fast")
    result = _run(inner)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*HYPOTHESIS_PROFILE='fast' is not one of ci, dev*"])


def test_hypothesis_profiles_ignore_ci_environment() -> None:
    # Hypothesis switches its default to a built-in "ci" profile when CI or GITHUB_ACTIONS is
    # set; our profiles must not pick up those settings, so a run on a CI runner and a run on
    # a workstation use the same settings for the same HYPOTHESIS_PROFILE.
    script = (
        "from hypothesis import settings\n"
        "import tests.support.pytest_plugin as plugin\n"
        "for name in plugin.HYPOTHESIS_PROFILES:\n"
        "    p = settings.get_profile(name)\n"
        "    print(name, p.max_examples, p.derandomize, p.database is None, p.deadline,\n"
        "          p.print_blob, [h.name for h in p.suppress_health_check])\n"
    )
    outputs = []
    for extra in ({}, {"CI": "true"}, {"GITHUB_ACTIONS": "true"}):
        env = {k: v for k, v in os.environ.items() if k not in ("CI", "GITHUB_ACTIONS")}
        env.update(extra)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH")]))
        proc = subprocess.run(
            [sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True, check=True
        )
        outputs.append(proc.stdout)
    assert outputs[0].splitlines() == [
        "ci 200 True True None True ['too_slow']",
        "dev 1000 False False 0:00:00.200000 False []",
    ]
    assert outputs[1] == outputs[0]
    assert outputs[2] == outputs[0]


def test_report_header(inner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITEPROOF_LIVE", "1")
    inner.makepyfile("def test_x():\n    pass\n")
    result = _run(inner)
    result.stdout.fnmatch_lines(
        ["citeproof: CITEPROOF_LIVE=1 CITEPROOF_BENCH=0 *", "citeproof: hypothesis profile ci"]
    )


def test_outer_session_uses_ci_profile() -> None:
    assert settings.get_current_profile_name() == "ci"


# ----------------------------------------------------------------------------- socket guard
@pytest.mark.parametrize(
    ("address", "local"),
    [
        (("127.0.0.1", 80), True),
        (("127.8.9.1", 80), True),
        (("::1", 80, 0, 0), True),
        (("localhost", 8000), True),
        (("app.localhost", 8000), True),
        ("/run/app.sock", True),
        (("192.0.2.1", 443), False),
        (("api.crossref.org", 443), False),
        (("10.0.0.1", 80), False),
        (("2001:db8::1", 443, 0, 0), False),
        (None, False),
    ],
)
def test_local_addresses(address: object, local: bool) -> None:
    assert is_local_address(address) is local


def test_offline_test_that_swallows_a_network_error_still_fails(inner: pytest.Pytester) -> None:
    inner.makepyfile(
        """
        import socket

        def test_ping():
            try:
                socket.create_connection(("192.0.2.1", 443), timeout=0.2)
            except OSError:
                pass  # the code under test treats the error as "unavailable"
        """
    )
    result = _run(inner)
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*an offline test tried to reach the network: ('192.0.2.1', 443)*"])


def test_loopback_connections_are_allowed(inner: pytest.Pytester) -> None:
    inner.makepyfile(
        """
        import socket

        def test_local():
            server = socket.socket()
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            client = socket.create_connection(server.getsockname(), timeout=2)
            client.close()
            server.close()
        """
    )
    _run(inner).assert_outcomes(passed=1)


def test_guard_restores_the_socket_methods() -> None:
    import socket

    before = (socket.socket.connect, socket.socket.connect_ex)
    guard = NetworkGuard()
    guard.install()
    assert socket.socket.connect is not before[0]
    with socket.socket() as sock, pytest.raises(OSError, match="blocked in offline tests"):
        sock.connect(("192.0.2.1", 9))
    assert guard.uninstall() == ["('192.0.2.1', 9)"]
    assert (socket.socket.connect, socket.socket.connect_ex) == before
