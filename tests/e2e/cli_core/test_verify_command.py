"""``citeproof verify``: replayed over the ``verify_bib`` golden snapshot it gives the golden
result; ``--providers`` limits the queried registries."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from citeproof.cli.app import build_app
from citeproof.cli.common import GlobalOptions, prepare_run
from citeproof.config.models import CiteProofConfig
from citeproof.errors import UsageError
from citeproof.model.enums import ProviderRole
from citeproof.pipeline.service_impl import provider_roles, restrict_providers
from citeproof.plugins import PluginSet
from citeproof.report.json_report import parse_json_report
from tests.e2e.cli_core.helpers import isolated_env, write_project
from tests.golden.verify_bib import scenario as verify_bib

pytestmark = [pytest.mark.e2e, pytest.mark.golden]


def test_verify_replay_gives_the_golden_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(verify_bib.GOLDEN_DIR / verify_bib.BIB, project / verify_bib.BIB)
    monkeypatch.chdir(project)
    args = ["verify", verify_bib.BIB, "--replay", str(verify_bib.SNAPSHOT), "--strict", "--fail-on", "off"]
    result = CliRunner().invoke(build_app(), args, env=isolated_env(tmp_path / "home"))
    assert result.exit_code == 0, result.output
    out = project / "citeproof-out"
    assert sorted(p.name for p in out.iterdir()) == ["evidence.json", "report.html", "report.json"]
    report = parse_json_report((out / "report.json").read_bytes())
    assert report.manifest.command == "verify"
    assert report.result.canonical_json() == verify_bib.EXPECTED.read_bytes()
    # the summary leads with the fabricated and misidentified references of the golden file
    assert "Likely fabricated" in result.stdout
    assert "Identifier points elsewhere" in result.stdout
    assert "elsewhere2018pmid" in result.stdout


def test_verify_refuses_formats_that_need_the_full_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper")
    monkeypatch.chdir(project)
    result = CliRunner().invoke(
        build_app(),
        ["verify", "refs.bib", "--offline", "--no-store", "--format", "diff"],
        env=isolated_env(tmp_path / "home"),
    )
    assert result.exit_code == 2
    assert "use 'citeproof check'" in result.stderr
    # 'all' quietly leaves them out
    ok = CliRunner().invoke(
        build_app(),
        ["verify", "refs.bib", "--offline", "--no-store", "--format", "all", "--fail-on", "off"],
        env=isolated_env(tmp_path / "home"),
    )
    assert ok.exit_code == 0, ok.output
    names = sorted(p.name for p in (project / "citeproof-out").iterdir())
    assert "report.sarif" in names and "changes.diff" not in names and "refs.corrected.bib" not in names
    sarif = json.loads((project / "citeproof-out" / "report.sarif").read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"


def test_providers_restricts_registries_only() -> None:
    roles = provider_roles(PluginSet())
    flags = restrict_providers(CiteProofConfig(), ["crossref", " OpenAlex "], roles)
    assert flags["providers.crossref.enabled"] is True
    assert flags["providers.openalex.enabled"] is True
    assert flags["providers.dblp.enabled"] is False
    # the registration agency check and local datasets are not registries: they stay on
    assert "providers.doi_ra.enabled" not in flags
    assert "providers.retraction_watch.enabled" not in flags
    assert roles["doi_ra"] is ProviderRole.REGISTRATION_AGENCY
    with pytest.raises(UsageError, match="not an enabled registry"):
        restrict_providers(CiteProofConfig(), ["doi_ra"], roles)
    with pytest.raises(UsageError, match="at least one"):
        restrict_providers(CiteProofConfig(), [" ", ""], roles)


def test_providers_flag_reaches_the_configuration(tmp_path: Path) -> None:
    project = write_project(tmp_path / "paper")
    env = isolated_env(tmp_path / "home")
    roles = provider_roles(PluginSet())
    prepared = prepare_run(
        "verify",
        ["refs.bib"],
        GlobalOptions(offline=True),
        cwd=project,
        env=env,
        configure=lambda config: restrict_providers(config, ["crossref"], roles),
    )
    enabled = sorted(n for n, pc in prepared.config.providers.items() if pc.enabled)
    assert enabled == ["crossref", "doi_ra", "retraction_watch"]
