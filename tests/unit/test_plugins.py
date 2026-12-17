"""Entry-point discovery over a temporary installed distribution."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.plugins import GROUPS, PluginSet, discover

_ENTRY_POINTS = """\
[citeproof.checks]
zeta = cp_fake_plugin:ZETA
alpha = cp_fake_plugin:ALPHA

[citeproof.providers]
fakeprov = cp_fake_plugin:Provider

[unrelated.group]
ignored = cp_fake_plugin:ALPHA
"""


@pytest.fixture
def fake_distribution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    (tmp_path / "cp_fake_plugin.py").write_text(
        'ALPHA = "alpha-check"\nZETA = "zeta-check"\n\n\nclass Provider:\n    name = "fakeprov"\n'
    )
    info = tmp_path / "cp_fake_plugin-1.2.3.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: cp-fake-plugin\nVersion: 1.2.3\n")
    (info / "entry_points.txt").write_text(_ENTRY_POINTS)
    monkeypatch.syspath_prepend(str(tmp_path))
    yield tmp_path
    sys.modules.pop("cp_fake_plugin", None)


def test_discover_loads_entry_points_in_deterministic_order(fake_distribution: Path) -> None:
    found = discover()
    mine = [p for p in found.plugins if p.distribution == "cp-fake-plugin"]
    # sorted by group (GROUPS order), then entry-point name; other groups are ignored
    assert [(p.group, p.name, p.obj) for p in mine[:2]] == [
        ("citeproof.checks", "alpha", "alpha-check"),
        ("citeproof.checks", "zeta", "zeta-check"),
    ]
    assert mine[2].group == "citeproof.providers" and mine[2].obj.name == "fakeprov"
    assert len(mine) == 3 and all(p.version == "1.2.3" for p in mine)
    assert [p.name for p in found.group("citeproof.checks") if p.distribution == "cp-fake-plugin"] == [
        "alpha",
        "zeta",
    ]
    assert found.versions()["cp-fake-plugin:citeproof.providers:fakeprov"] == "1.2.3"
    assert [g for g in GROUPS if found.group(g)] == sorted({p.group for p in found.plugins})
    assert discover() == found  # same environment, same value


def test_discover_disabled_loads_nothing(fake_distribution: Path) -> None:
    assert discover(False) == PluginSet()
    assert "cp_fake_plugin" not in sys.modules
