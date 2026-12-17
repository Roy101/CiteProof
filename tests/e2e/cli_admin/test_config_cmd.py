"""``citeproof config show | validate | hash``: secrets are never printed, problems name their
file and line, and the hash is the one recorded in run manifests."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig
from tests.e2e.cli_admin.helpers import AS_OF, invoke, isolated_env, write_project

pytestmark = pytest.mark.e2e

EMAIL = "secret.person@example.org"
KEY = "s2-key-0123456789abcdef"
FILE_KEY = "crossref-key-in-file-987654"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(
        tmp_path / "home",
        {"CITEPROOF_CONTACT_EMAIL": EMAIL, "CITEPROOF_SEMANTICSCHOLAR_API_KEY": KEY},
    )


def test_show_never_prints_a_secret(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    (project / "citeproof.toml").write_text(
        f'[providers.crossref]\napi_key = "{FILE_KEY}"\n\n[ci]\nfail_on = "warning"\n', encoding="utf-8"
    )
    monkeypatch.chdir(project)
    result = invoke(["config", "show"], env)
    assert result.exit_code == 0, result.output
    everything = result.stdout + result.stderr
    for secret in (EMAIL, KEY, FILE_KEY, "secret.person", "0123456789abcdef"):
        assert secret not in everything
    assert "# contact_email = <set, hidden>" in result.stdout
    assert "# api_key = <set, hidden>" in result.stdout
    assert 'fail_on = "warning"' in result.stdout
    assert "citeproof.toml" in result.stdout  # the sources are listed
    # a secret in a project file is reported (it may end up in version control)
    assert "holds a secret" in result.stderr
    # the output is TOML that loads again
    body = "\n".join(line for line in result.stdout.splitlines() if not line.startswith("#"))
    data = tomllib.loads(body)
    assert data["ci"]["fail_on"] == "warning"


def test_show_with_set_override(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(write_project(tmp_path / "p"))
    result = invoke(["config", "show", "--set", "ci.fail_on=info"], env)
    assert result.exit_code == 0, result.output
    assert 'fail_on = "info"' in result.stdout
    assert "command line" in result.stdout or "--set" in result.stdout


def test_validate_reports_file_and_line(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    (project / "citeproof.toml").write_text('[ci]\nfail_on = "error"\nbogus = 1\n', encoding="utf-8")
    monkeypatch.chdir(project)
    result = invoke(["config", "validate"], env)
    assert result.exit_code == 2
    assert "citeproof.toml:3" in result.stderr
    assert "bogus" in result.stderr
    assert "citeproof config show" in result.stderr  # what to do next


def test_validate_a_named_file(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    project = write_project(tmp_path / "p")
    (project / "other.toml").write_text('[ci]\nfail_on = "warning"\n', encoding="utf-8")
    monkeypatch.chdir(project)
    ok = invoke(["config", "validate", "other.toml"], env)
    assert ok.exit_code == 0, ok.output
    assert "Configuration is valid" in ok.stdout
    assert "other.toml" in ok.stdout
    missing = invoke(["config", "validate", "nope.toml"], env)
    assert missing.exit_code == 3
    assert "does not exist" in missing.stderr


def test_hash_matches_the_configuration_and_the_run_manifest(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    monkeypatch.chdir(project)
    result = invoke(["config", "hash"], env)
    assert result.exit_code == 0, result.output
    shown = result.stdout.strip()
    assert len(shown) == 64
    # secrets contribute only their presence; the environment above sets two of them
    other = invoke(["config", "hash", "--set", "ci.fail_on=warning"], env)
    assert other.stdout.strip() != shown
    run = invoke(
        ["check", "refs.bib", "--offline", "--fail-on", "off", "--as-of", AS_OF, "--format", "json"], env
    )
    assert run.exit_code == 0, run.output
    manifest = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))["manifest"]
    same = invoke(["config", "hash", "--set", "ci.fail_on=off"], env)  # what --fail-on off sets
    assert manifest["config_hash"] == same.stdout.strip()
    plain = invoke(["config", "hash"], isolated_env(tmp_path / "home2"))
    assert plain.stdout.strip() == CiteProofConfig().config_hash()
