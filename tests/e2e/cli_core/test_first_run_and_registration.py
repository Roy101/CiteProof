"""The first-run hint about the optional contact email and API keys, ``--self-check``, and the
registration of the command modules."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from citeproof.adapters.clock import FakeClock
from citeproof.cli.app import COMMAND_MODULES, build_app, registered_modules
from citeproof.cli.common import GlobalOptions, prepare_run, run_and_report
from citeproof.pipeline.service_impl import RunEnvironment
from citeproof.plugins import PluginSet
from citeproof.snapshot.replay import ReplayTransport
from tests.e2e.cli_core.helpers import isolated_env, write_project
from tests.golden.full_check import scenario as full_check

pytestmark = pytest.mark.e2e

CLI_DIR = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "cli"


def test_first_online_run_explains_the_optional_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    env = isolated_env(tmp_path / "home")
    clock = FakeClock(full_check.START)
    # recorded registry answers stand in for the network; unrecorded requests are unavailable
    network = ReplayTransport(full_check.load_bundle(), strict=False)
    store = tmp_path / "home" / "cache" / "citeproof" / "store.sqlite"
    run_env = RunEnvironment(
        clock=clock, sleeper=clock, plugins=PluginSet(), user_store=store, network=network
    )
    g = GlobalOptions(dry_run=True, no_color=True)

    def run() -> str:
        prepared = prepare_run(
            "check", ["refs.bib"], g, cwd=project, env=env, run_env=run_env, plugins=PluginSet()
        )
        result = run_and_report(prepared)
        assert result.outcome.manifest.mode.value == "online"
        return capsys.readouterr().err

    first = run()
    assert "First run: registry lookups work without any account or key." in first
    assert "CITEPROOF_CONTACT_EMAIL" in first and "network.contact_email" in first
    assert "CITEPROOF_SEMANTICSCHOLAR_API_KEY" in first
    hint = [line for line in first.splitlines() if line.startswith(("First run", "Optional"))]
    assert len(hint) <= 2
    # without a terminal the lookup progress is printed as plain lines, the last one complete
    assert "Looked up 2 of 2 reference records." in first, first
    assert "First run" not in run()  # the user store exists now


def test_self_check_replays_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = write_project(tmp_path / "paper")
    monkeypatch.chdir(project)
    env = isolated_env(tmp_path / "home")
    ok = CliRunner().invoke(
        build_app(),
        ["check", "refs.bib", "--offline", "--self-check", "--dry-run", "--fail-on", "off"],
        env=env,
    )
    assert ok.exit_code == 0, ok.output
    refused = CliRunner().invoke(
        build_app(), ["check", "refs.bib", "--offline", "--self-check", "--no-store"], env=env
    )
    assert refused.exit_code == 2
    assert "--self-check" in refused.stderr


def test_every_module_with_register_is_registered() -> None:
    expected = tuple(
        m for m in COMMAND_MODULES if hasattr(importlib.import_module(f"citeproof.cli.{m}"), "register")
    )
    assert registered_modules(build_app()) == expected


def test_all_1_0_commands_registered() -> None:
    """Every 1.0 command module is implemented, provides ``register`` and is registered."""
    stubs = [
        m
        for m in COMMAND_MODULES
        if "Contract stub" in (ast.get_docstring(ast.parse((CLI_DIR / f"{m}.py").read_text("utf-8"))) or "")
    ]
    assert stubs == [], f"command modules that are still contract stubs: {stubs}"
    assert registered_modules(build_app()) == tuple(COMMAND_MODULES)
