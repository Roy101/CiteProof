"""Fresh-interpreter runs under several PYTHONHASHSEED values (tests/support/processes.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.support.processes import (
    DEFAULT_SEEDS,
    SeedRun,
    assert_seed_independent,
    run_callable,
    run_cli,
    run_command,
)


def stable_report_hash() -> str:
    """A model content hash: must not depend on the interpreter's hash seed."""
    from tests.test_contracts import make_report

    return make_report().content_hash()


def set_order_output() -> bytes:
    """Iteration order of a str set depends on PYTHONHASHSEED (the bug class we guard against)."""
    return ",".join({"alpha", "beta", "gamma", "delta", "epsilon", "zeta"}).encode()


def seed_echo() -> str:
    import os

    return os.environ["PYTHONHASHSEED"]


def not_bytes() -> int:
    return 42


def test_contract_hash_is_seed_independent() -> None:
    runs = run_callable("tests.unit.support.test_processes:stable_report_hash")
    assert [r.seed for r in runs] == list(DEFAULT_SEEDS)
    digest = assert_seed_independent(runs)
    from tests.test_contracts import make_report

    assert runs[0].stdout.decode() == make_report().content_hash()
    assert len(digest) == 64


def test_seed_dependence_is_detected() -> None:
    runs = run_callable("tests.unit.support.test_processes:set_order_output", seeds=(0, 1, 2, 3, 4242))
    assert all(r.returncode == 0 for r in runs)
    assert len({r.stdout for r in runs}) > 1, "set iteration order should vary with PYTHONHASHSEED"
    with pytest.raises(AssertionError, match="stdout differs between PYTHONHASHSEED"):
        assert_seed_independent(runs)


def test_each_run_gets_its_seed() -> None:
    runs = run_callable("tests.unit.support.test_processes:seed_echo", seeds=(7, 8))
    assert [r.stdout for r in runs] == [b"7", b"8"]


def test_failures_are_reported() -> None:
    runs = run_callable("tests.unit.support.test_processes:not_bytes", seeds=(0,))
    assert runs[0].returncode == 3 and b"must return bytes or str" in runs[0].stderr
    with pytest.raises(AssertionError, match="exit 3"):
        assert_seed_independent(runs)
    with pytest.raises(ValueError, match=r"package\.module:function"):
        run_callable("no_colon")
    with pytest.raises(AssertionError, match="no runs"):
        assert_seed_independent(())


def test_output_files_are_hashed_per_seed(tmp_path: Path) -> None:
    def workdir(seed: int) -> Path:
        d = tmp_path / f"s{seed}"
        d.mkdir(exist_ok=True)
        return d

    code = "import os; open('out.txt','w').write('fixed'); open('seed.txt','w').write(os.environ['PYTHONHASHSEED'])"
    same = run_command([sys.executable, "-c", code], (0, 1), cwd=workdir, output_files=["out.txt"])
    assert_seed_independent(same)
    assert same[0].file_hashes["out.txt"] is not None
    differ = run_command(
        [sys.executable, "-c", code], (0, 1), cwd=workdir, output_files=["seed.txt", "absent"]
    )
    assert differ[0].file_hashes["absent"] is None
    with pytest.raises(AssertionError, match=r"output files differ .*\['seed.txt'\]"):
        assert_seed_independent(differ)


def test_cli_entry_point_runs_in_fresh_interpreters() -> None:
    runs = run_cli(["--help"], seeds=(0, 1))
    assert isinstance(runs[0], SeedRun)
    # The CLI is implemented elsewhere; whatever it prints, it must not depend on the seed.
    assert len({(r.returncode, r.sha256) for r in runs}) == 1
