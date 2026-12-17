"""The setting behind ``--allow-unsandboxed-styles``, the CLI flags, and the runner on other
platforms."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from citeproof.adapters.sandbox.probe import ToolProbe
from citeproof.adapters.sandbox.runner import Isolation, SandboxJob, SandboxRunner, SandboxStatus
from citeproof.cli.app import app
from citeproof.cli.check import ALLOW_UNSANDBOXED_KEY
from citeproof.config.loader import load_config
from citeproof.config.models import CiteProofConfig, SandboxConfig
from citeproof.model.enums import RunMode
from citeproof.pipeline.engines import build_engines
from citeproof.providers.registry import builtin_names


def _load(root: Path, **kw: object) -> CiteProofConfig:
    root.mkdir(exist_ok=True)
    loaded = load_config(
        project_root=root,
        known_providers=builtin_names(),
        user_file=None,
        env={},
        **kw,  # type: ignore[arg-type]
    )
    return loaded.config


def test_default_does_not_allow_unsandboxed_styles(tmp_path: Path) -> None:
    assert _load(tmp_path / "p").sandbox.allow_unisolated is False


def test_set_override_accepts_the_new_key(tmp_path: Path) -> None:
    config = _load(tmp_path / "p", overrides=["sandbox.allow_unsandboxed_styles=true"])
    assert config.sandbox.allow_unisolated is True


def test_cli_flag_value_uses_the_new_key(tmp_path: Path) -> None:
    config = _load(tmp_path / "p", flag_values={ALLOW_UNSANDBOXED_KEY: True})
    assert config.sandbox.allow_unisolated is True


def test_project_file_accepts_the_new_key(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "citeproof.toml").write_text("[sandbox]\nallow_unsandboxed_styles = true\n", encoding="utf-8")
    assert _load(root).sandbox.allow_unisolated is True


def test_both_spellings_give_the_same_config_hash(tmp_path: Path) -> None:
    a = _load(tmp_path / "a", overrides=["sandbox.allow_unsandboxed_styles=true"])
    b = _load(tmp_path / "b", overrides=["sandbox.allow_unisolated=true"])
    assert a.config_hash() == b.config_hash()
    assert a.config_hash() != CiteProofConfig().config_hash()


def test_model_accepts_both_spellings() -> None:
    assert SandboxConfig.model_validate({"allow_unsandboxed_styles": True}).allow_unisolated
    assert SandboxConfig(allow_unisolated=True).allow_unisolated


def test_engines_of_a_run_share_the_configured_runner() -> None:
    config = CiteProofConfig.model_validate({"sandbox": {"allow_unsandboxed_styles": True}})
    engines = build_engines(config, mode=RunMode.OFFLINE)
    assert engines.bibtex.runner.allows_unsandboxed


@pytest.mark.parametrize("command", ["check", "render"])
def test_cli_help_lists_the_flag(command: str) -> None:
    result = CliRunner().invoke(app, [command, "--help"], env={"COLUMNS": "200", "NO_COLOR": "1"})
    assert result.exit_code == 0, result.output
    assert "--allow-unsandboxed-styles" in result.output
    text = " ".join(result.output.replace("\u2502", " ").split())
    assert "with resource limits only" in text


# -- other platforms -------------------------------------------------------------------------------


@pytest.mark.posix
def test_other_posix_systems_run_with_rlimits_only(tmp_path: Path) -> None:
    runner = SandboxRunner(SandboxConfig(), os_name="other", temp_root=str(tmp_path))
    assert runner.isolation() == (Isolation.RLIMITS_ONLY, "no OS sandbox on this platform")
    assert not runner.bwrap.available and not runner.prlimit.available
    sh = ToolProbe(name="sh", available=True, executable="/bin/sh", resolved="/bin/sh", version="x")
    assert runner.run(SandboxJob(engine=sh, args=("-c", "echo hi"))).stdout == b"hi\n"
    refused = runner.run(SandboxJob(engine=sh, args=("-c", "true"), untrusted="x"))
    assert refused.status is SandboxStatus.UNAVAILABLE
    assert refused.reason is not None and "(no OS sandbox on this platform)" in refused.reason


def test_untrusted_job_needs_a_description() -> None:
    with pytest.raises(ValueError, match="untrusted"):
        SandboxJob(engine=ToolProbe.unavailable("e", "r"), untrusted="  ")
