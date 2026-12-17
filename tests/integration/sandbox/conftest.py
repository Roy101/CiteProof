"""Fixtures for the sandbox tests: runner factories with a private temp root."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.adapters.sandbox.runner import SandboxRunner
from citeproof.config.models import SandboxConfig
from tests.integration.sandbox.helpers import RunnerFactory


@pytest.fixture
def sandbox_tmp(tmp_path: Path) -> Path:
    root = tmp_path / "sandbox-tmp"
    root.mkdir()
    return root


@pytest.fixture
def make_runner(sandbox_tmp: Path) -> RunnerFactory:
    """Build a runner whose work directories live under ``sandbox_tmp`` (checked for cleanup)."""

    def factory(**config: object) -> SandboxRunner:
        options: dict[str, object] = {"wall_timeout_s": 5.0}
        runner_keys = ("bwrap", "prlimit", "sandbox_exec", "win32", "os_name")
        options.update({k: v for k, v in config.items() if k not in runner_keys})
        kwargs: dict[str, object] = {"temp_root": str(sandbox_tmp)}
        for key in runner_keys:
            if key in config:
                kwargs[key] = config[key]
        return SandboxRunner(SandboxConfig.model_validate(options), **kwargs)  # type: ignore[arg-type]

    return factory
