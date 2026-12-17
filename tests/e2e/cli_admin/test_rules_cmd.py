"""``citeproof rules list | show | validate | schema``: the loader's exact ``file:line:col``
messages, the catalogue with configured severities, and the reference path catalogue."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig
from citeproof.model.rules_context import SCOPE_ROOTS, ref_catalogue
from citeproof.pipeline.admin import rule_catalogue, validate_rule_texts
from tests.e2e.cli_admin.helpers import invoke, isolated_env, write_project
from tests.e2e.cli_core.helpers import run_cli

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[3]
LOADER = ROOT / "tests" / "fixtures" / "rules_engine" / "loader"
CASES = sorted(p.stem for p in LOADER.glob("*.yaml"))

GOOD_PACK = """rules:
  - id: ACME-META-001
    name: acme-title-present
    description: Every entry has a title.
    category: metadata
    severity: warning
    scope: entry
    message: "'${key}' has no title."
    conditions:
      not:
        exists: entry.fields.title
    applicable_formats: [bibtex, biblatex]
    version: 1.0.0
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


def test_every_loader_error_fixture_is_covered() -> None:
    assert len(CASES) == 19


@pytest.mark.parametrize("case", CASES)
def test_validate_prints_the_exact_loader_messages(
    case: str, tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copy(LOADER / f"{case}.yaml", tmp_path / f"{case}.yaml")
    monkeypatch.chdir(tmp_path)
    expected = (LOADER / f"{case}.expected").read_text(encoding="utf-8").rstrip("\n")
    result = invoke(["rules", "validate", f"{case}.yaml"], env)
    assert result.exit_code == 2, result.output
    assert result.stdout.rstrip("\n") == expected
    assert "problem" in result.stderr and "citeproof rules schema" in result.stderr


def test_validate_messages_in_a_subprocess(tmp_path: Path, env: dict[str, str]) -> None:
    """The console script prints the same lines (no colour, no reformatting)."""
    shutil.copy(LOADER / "schema_field.yaml", tmp_path / "schema_field.yaml")
    result = run_cli(["rules", "validate", "schema_field.yaml"], cwd=tmp_path, env=env)
    assert result.code == 2
    expected = (LOADER / "schema_field.expected").read_text(encoding="utf-8").rstrip("\n")
    assert result.stdout.rstrip("\n") == expected


def test_validate_names_files_by_the_path_given(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "rules").mkdir()
    shutil.copy(LOADER / "top_level.yaml", tmp_path / "rules" / "acme.yaml")
    monkeypatch.chdir(tmp_path)
    result = invoke(["rules", "validate", "rules/acme.yaml"], env)
    assert result.exit_code == 2
    assert result.stdout.startswith("rules/acme.yaml:1:1: rules: ")


def test_validate_accepts_a_good_pack_and_finds_clashes_with_built_in_rules(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "acme.yaml").write_text(GOOD_PACK, encoding="utf-8")
    (tmp_path / "clash.yaml").write_text(
        GOOD_PACK.replace("ACME-META-001", "ACME-META-002").replace(
            "acme-title-present", "missing-required-field"
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    ok = invoke(["rules", "validate", "acme.yaml"], env)
    assert ok.exit_code == 0, ok.output
    assert ok.stdout.strip() == "acme.yaml: valid (1 rule)"
    clash = invoke(["rules", "validate", "clash.yaml"], env)
    assert clash.exit_code == 2
    assert "duplicate rule name 'missing-required-field'" in clash.stdout
    # two files validated together: their ids must be unique across both
    both = invoke(["rules", "validate", "acme.yaml", "acme.yaml"], env)
    assert both.exit_code == 2 and "duplicate rule id" in both.stdout
    missing = invoke(["rules", "validate", "nope.yaml"], env)
    assert missing.exit_code == 3 and "does not exist" in missing.stderr


def test_validate_rule_texts_matches_the_command() -> None:
    text = (LOADER / "unknown_check.yaml").read_text(encoding="utf-8")
    check = validate_rule_texts([("unknown_check.yaml", text)])
    assert not check.ok
    assert check.errors == tuple(
        (LOADER / "unknown_check.expected").read_text(encoding="utf-8").rstrip("\n").splitlines()
    )


def test_list_shows_the_catalogue_with_configured_severities(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    (project / "citeproof.toml").write_text(
        '[rules]\ndisabled = ["CP-COV-002"]\n\n[rules.severity_overrides]\n"CP-SYN-004" = "warning"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    result = invoke(["rules", "list"], env)
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["ID", "SEVERITY", "CATEGORY", "SCOPE", "NAME"]
    syn4 = next(line for line in lines if line.startswith("CP-SYN-004"))
    assert syn4.split()[1] == "warning*"
    assert not any(line.startswith("CP-COV-002") for line in lines)
    assert "--all" in lines[-1]
    every = invoke(["rules", "list", "--all"], env)
    cov2 = next(line for line in every.stdout.splitlines() if line.startswith("CP-COV-002"))
    assert cov2.split()[1] == "disabled"
    ids = [line.split()[0] for line in every.stdout.splitlines()[1:-1]]
    catalogue = rule_catalogue(CiteProofConfig(), project_root=str(project))
    assert ids == [r.rule.id for r in catalogue.rules]
    assert ids == sorted(ids)


def test_list_filters(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = invoke(["rules", "list", "--category", "syntax", "--severity", "error"], env)
    assert result.exit_code == 0, result.output
    rows = result.stdout.splitlines()[1:-1]
    assert rows and all(r.split()[1] == "error" and r.split()[2] == "syntax" for r in rows)
    bad = invoke(["rules", "list", "--category", "nonsense"], env)
    assert bad.exit_code == 2 and "unknown category" in bad.stderr


def test_list_includes_user_rule_packs(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    (project / "acme.yaml").write_text(GOOD_PACK, encoding="utf-8")
    (project / "citeproof.toml").write_text('[rules]\npaths = ["acme.yaml"]\n', encoding="utf-8")
    monkeypatch.chdir(project)
    result = invoke(["rules", "show", "acme-meta-001"], env)
    assert result.exit_code == 0, result.output
    assert "ACME-META-001  acme-title-present" in result.stdout
    assert "user:acme.yaml" in result.stdout


def test_show_prints_a_rule_and_its_json(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = invoke(["rules", "show", "CP-SYN-004"], env)
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("CP-SYN-004  missing-required-field")
    assert "bibtex.required_fields" in result.stdout
    as_json = invoke(["rules", "show", "CP-SYN-004", "--json"], env)
    data = json.loads(as_json.stdout)
    assert data["id"] == "CP-SYN-004" and data["severity"] == "error"
    unknown = invoke(["rules", "show", "CP-SYN-999"], env)
    assert unknown.exit_code == 2
    assert "CP-SYN-004" in unknown.stderr  # rules of that area are suggested
    assert "citeproof rules show --help" in unknown.stderr


def test_schema_emits_the_ref_catalogue(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = invoke(["rules", "schema"], env)
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert set(doc["ref_catalogue"]) == set(SCOPE_ROOTS)
    for scope in SCOPE_ROOTS:
        assert doc["ref_catalogue"][scope] == list(ref_catalogue(scope))
    assert "entry.fields.title" in doc["ref_catalogue"]["entry"] or any(
        p.startswith("entry.fields") for p in doc["ref_catalogue"]["entry"]
    )
    assert doc["rule_file_schema"]["required"] == ["rules"]
    entry = invoke(["rules", "schema", "--scope", "entry"], env)
    assert entry.stdout.splitlines() == list(ref_catalogue("entry"))
    bad = invoke(["rules", "schema", "--scope", "nowhere"], env)
    assert bad.exit_code == 2
    # deterministic output
    assert invoke(["rules", "schema"], env).stdout == result.stdout
