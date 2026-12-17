"""Run code in fresh interpreters under different ``PYTHONHASHSEED`` values and compare hashes.

Determinism tests must show that results do not depend on hash
randomization, object identity or anything else that varies between interpreter
processes. This module generalizes ``tests/test_contracts.py::
test_hash_independent_of_pythonhashseed``:

* :func:`run_callable` imports ``"package.module:function"`` in a fresh interpreter, calls
  it without arguments and captures what it returns (``bytes`` or ``str``).
* :func:`run_cli` runs ``python -m citeproof <args>`` (the real CLI entry point).
* :func:`run_command` runs any command; ``output_files`` are hashed after each run.
* :func:`assert_seed_independent` checks that every run succeeded and that stdout and
  output-file hashes agree across seeds; it returns the common stdout hash.

Each run gets ``PYTHONHASHSEED`` set explicitly and the repository root prepended to
``PYTHONPATH`` (so ``tests.*`` helpers are importable in the child).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "DEFAULT_SEEDS",
    "REPO_ROOT",
    "SeedRun",
    "assert_seed_independent",
    "run_callable",
    "run_cli",
    "run_command",
]

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Seeds of the two-process, three-seed determinism tests.
DEFAULT_SEEDS: tuple[int, ...] = (0, 1, 4242)

# The child: import the target, call it, write its bytes to stdout. Errors exit non-zero.
_BOOTSTRAP = """\
import importlib, sys
mod_name, _, fn_name = sys.argv[1].partition(":")
fn = getattr(importlib.import_module(mod_name), fn_name)
out = fn()
if isinstance(out, str):
    out = out.encode("utf-8")
if not isinstance(out, bytes):
    sys.stderr.write("target must return bytes or str, got " + type(out).__name__ + "\\n")
    sys.exit(3)
sys.stdout.buffer.write(out)
"""


@dataclass(frozen=True)
class SeedRun:
    """One fresh-interpreter run under ``PYTHONHASHSEED=seed``."""

    seed: int
    returncode: int
    stdout: bytes
    stderr: bytes
    file_hashes: Mapping[str, str | None] = field(default_factory=dict)

    @property
    def sha256(self) -> str:
        """SHA-256 of stdout."""
        return hashlib.sha256(self.stdout).hexdigest()


def _env(seed: int, extra: Mapping[str, str] | None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(extra or {})
    env["PYTHONHASHSEED"] = str(seed)
    parts = [str(REPO_ROOT), *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]]
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(parts))
    return env


def _hash_file(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def run_command(
    cmd: Sequence[str],
    seeds: Sequence[int] = DEFAULT_SEEDS,
    *,
    cwd: Path | Callable[[int], Path] = REPO_ROOT,
    env: Mapping[str, str] | None = None,
    output_files: Sequence[str] = (),
    timeout_s: float = 300.0,
) -> tuple[SeedRun, ...]:
    """Run ``cmd`` once per seed in a fresh process; hash ``output_files`` (relative to cwd).

    ``cwd`` may be a function of the seed, so every run can write into its own directory.
    A missing output file hashes to ``None`` (and then differs from a present one).
    """
    runs: list[SeedRun] = []
    for seed in seeds:
        workdir = cwd(seed) if callable(cwd) else cwd
        proc = subprocess.run(
            list(cmd),
            cwd=workdir,
            env=_env(seed, env),
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        hashes = {name: _hash_file(workdir / name) for name in sorted(output_files)}
        runs.append(SeedRun(seed, proc.returncode, proc.stdout, proc.stderr, hashes))
    return tuple(runs)


def run_callable(
    target: str,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    *,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 300.0,
) -> tuple[SeedRun, ...]:
    """Call ``"package.module:function"`` (no arguments) in fresh interpreters; stdout = its result."""
    if ":" not in target:
        raise ValueError(f"target must look like 'package.module:function', got {target!r}")
    return run_command([sys.executable, "-c", _BOOTSTRAP, target], seeds, env=env, timeout_s=timeout_s)


def run_cli(
    args: Sequence[str],
    seeds: Sequence[int] = DEFAULT_SEEDS,
    *,
    cwd: Path | Callable[[int], Path] = REPO_ROOT,
    env: Mapping[str, str] | None = None,
    output_files: Sequence[str] = (),
    timeout_s: float = 300.0,
) -> tuple[SeedRun, ...]:
    """Run ``python -m citeproof <args>`` once per seed (the installed CLI entry point)."""
    return run_command(
        [sys.executable, "-m", "citeproof", *args],
        seeds,
        cwd=cwd,
        env=env,
        output_files=output_files,
        timeout_s=timeout_s,
    )


def assert_seed_independent(runs: Sequence[SeedRun], *, expect_returncode: int = 0) -> str:
    """Every run exited with ``expect_returncode`` and stdout/output files agree; return the stdout hash."""
    if not runs:
        raise AssertionError("no runs to compare")
    for r in runs:
        if r.returncode != expect_returncode:
            err = r.stderr.decode("utf-8", "replace")[-2000:]
            raise AssertionError(
                f"PYTHONHASHSEED={r.seed}: exit {r.returncode} (expected {expect_returncode})\n{err}"
            )
    first = runs[0]
    for r in runs[1:]:
        if r.sha256 != first.sha256:
            raise AssertionError(
                f"stdout differs between PYTHONHASHSEED={first.seed} and {r.seed}: "
                f"{first.sha256} != {r.sha256}"
            )
        if dict(r.file_hashes) != dict(first.file_hashes):
            diff = sorted(
                name
                for name in set(r.file_hashes) | set(first.file_hashes)
                if r.file_hashes.get(name) != first.file_hashes.get(name)
            )
            raise AssertionError(f"output files differ between seeds {first.seed} and {r.seed}: {diff}")
    return first.sha256
