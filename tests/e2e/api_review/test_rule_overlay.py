"""The project's stored rule configuration as a configuration layer.

The rule configuration set through ``PUT /projects/{pid}/rule-config`` lives in the project
state. Every way of loading a project's configuration applies it (the API, the web UI and the
command line read the same state), above the configuration files and below ``--set``
overrides and flag values, and ``citeproof config show`` names it as a source.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.adapters.storage.project_store import ProjectStore, RuleConfigEntry
from citeproof.adapters.storage.sqlite import PROJECT_STORE_SCHEMA, open_database, project_store_path
from citeproof.model.enums import Severity
from citeproof.pipeline.service_impl import (
    RULE_CONFIG_LABEL,
    apply_rule_config,
    load_project_config,
    project_rule_config,
)
from citeproof.plugins import PluginSet
from tests.e2e.cli_admin.helpers import invoke, isolated_env, write_project

pytestmark = pytest.mark.e2e


def _store(root: Path, *entries: tuple[str, Severity | None, bool]) -> None:
    path = project_store_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_database(path, PROJECT_STORE_SCHEMA)
    try:
        store = ProjectStore(conn)
        for rule_id, severity, disabled in entries:
            store.set_rule_config(rule_id, severity=severity, disabled=disabled)
    finally:
        conn.close()


def test_no_store_no_change(tmp_path: Path) -> None:
    assert project_rule_config(tmp_path) == ()
    loaded = load_project_config(tmp_path, plugins=PluginSet(), env={})
    assert RULE_CONFIG_LABEL not in loaded.sources
    assert loaded.config.rules.severity_overrides == {} and loaded.config.rules.disabled == ()


def test_stored_entries_are_applied_above_the_project_file(tmp_path: Path) -> None:
    (tmp_path / "citeproof.toml").write_text(
        '[rules]\ndisabled = ["CP-COV-001", "CP-COV-002"]\n'
        '[rules.severity_overrides]\n"CP-DUP-008" = "info"\n"CP-SYN-002" = "warning"\n',
        encoding="utf-8",
    )
    plain = load_project_config(tmp_path, plugins=PluginSet(), env={})
    _store(
        tmp_path,
        ("CP-DUP-008", Severity.ERROR, False),
        ("CP-COV-002", None, False),
        ("CP-STYLE-005", None, True),
    )
    loaded = load_project_config(tmp_path, plugins=PluginSet(), env={})
    rules = loaded.config.rules
    assert rules.severity_overrides == {"CP-DUP-008": Severity.ERROR, "CP-SYN-002": Severity.WARNING}
    assert rules.disabled == ("CP-COV-001", "CP-STYLE-005")
    assert loaded.config.config_hash() != plain.config.config_hash()
    labels = loaded.sources
    assert labels.index(RULE_CONFIG_LABEL) == labels.index("citeproof.toml") + 1
    off = load_project_config(tmp_path, plugins=PluginSet(), env={}, rule_overlay=False)
    assert off.config == plain.config and RULE_CONFIG_LABEL not in off.sources


def test_set_overrides_and_flags_win(tmp_path: Path) -> None:
    _store(tmp_path, ("CP-DUP-008", Severity.ERROR, False), ("CP-COV-002", None, True))
    one = load_project_config(
        tmp_path, plugins=PluginSet(), env={}, overrides=('rules.severity_overrides.CP-DUP-008="info"',)
    )
    assert one.config.rules.severity_overrides == {"CP-DUP-008": Severity.INFO}
    assert one.config.rules.disabled == ("CP-COV-002",)
    two = load_project_config(tmp_path, plugins=PluginSet(), env={}, flag_values={"rules.disabled": []})
    assert two.config.rules.disabled == ()
    assert two.config.rules.severity_overrides == {"CP-DUP-008": Severity.ERROR}
    three = load_project_config(
        tmp_path, plugins=PluginSet(), env={}, overrides=("rules.severity_overrides={}",)
    )
    assert three.config.rules.severity_overrides == {}


def test_entries_without_effect_leave_the_configuration_alone(tmp_path: Path) -> None:
    loaded = load_project_config(tmp_path, plugins=PluginSet(), env={})
    same = apply_rule_config(loaded, (RuleConfigEntry("CP-COV-002", None, False),))
    assert same is loaded


def test_config_show_and_check_use_the_stored_configuration(tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "home")
    root = write_project(tmp_path / "p")
    _store(root, ("CP-COV-002", Severity.ERROR, False))
    shown = invoke(["config", "show", "--project-root", str(root)], env)
    assert shown.exit_code == 0, shown.output
    assert RULE_CONFIG_LABEL in shown.stdout
    assert '[rules.severity_overrides]\nCP-COV-002 = "error"' in shown.stdout
