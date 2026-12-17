"""``citeproof replay`` gives byte-identical reports with and without credentials in the environment.

``CITEPROOF_CONTACT_EMAIL`` and ``CITEPROOF_OPENALEX_API_KEY`` change only which requests may
be sent and how fast; on a replay of the same snapshot the report files, the ``config_hash``
and the ``result_hash`` are the same as without them, and the values appear in no output.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.e2e.cli_core.helpers import isolated_env, run_cli
from tests.golden.full_check import scenario as full_check
from tests.integration.report_stage.helpers import copy_project

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

EMAIL = "someone@example.invalid"
KEY = "openalex-key-0123456789"


def _replay(tmp_path: Path, extra: dict[str, str]) -> dict[str, bytes]:
    project = copy_project(full_check.PROJECT, tmp_path / "project", full_check.PATHS)
    env = isolated_env(tmp_path / "home", extra)
    args = ["replay", str(full_check.SNAPSHOT), *full_check.PATHS, "--format", "all", "--strict"]
    done = run_cli(args, cwd=project, env=env)
    assert done.code == 0, done.stdout + done.stderr
    assert EMAIL not in done.stdout + done.stderr and KEY not in done.stdout + done.stderr
    out = project / "citeproof-out"
    return {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def test_replay_reports_do_not_depend_on_credentials(tmp_path: Path) -> None:
    plain = _replay(tmp_path / "plain", {})
    keyed = _replay(tmp_path / "keyed", {"CITEPROOF_CONTACT_EMAIL": EMAIL, "CITEPROOF_OPENALEX_API_KEY": KEY})
    assert sorted(keyed) == sorted(plain)
    assert keyed["report.json"] == plain["report.json"]
    assert [name for name in plain if keyed[name] != plain[name]] == []
    manifest = json.loads(keyed["report.json"])["manifest"]
    assert manifest["result_hash"] == json.loads(plain["report.json"])["manifest"]["result_hash"]
    for data in keyed.values():
        assert EMAIL.encode() not in data and KEY.encode() not in data
