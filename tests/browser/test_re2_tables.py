"""The Unicode tables of the RE2 fallback equal what the installed google-re2 knows.

With ``CITEPROOF_UPDATE_GOLDEN=1`` the module is regenerated (and formatted with ruff) instead.
"""

from __future__ import annotations

import importlib.metadata as md
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import re2

from citeproof.model import re2_tables
from tests.browser.re2_tables_gen import build_tables, render_module

MODULE = Path(re2_tables.__file__)


def _source() -> str:
    return f"google-re2 {md.version('google-re2')}"


def test_tables_match_installed_re2() -> None:
    if os.environ.get("CITEPROOF_UPDATE_GOLDEN") == "1":
        MODULE.write_text(render_module(re2, _source()), encoding="utf-8")
        ruff = shutil.which("ruff") or str(Path(sys.executable).with_name("ruff"))
        subprocess.run([ruff, "format", str(MODULE)], check=True)
        pytest.skip("re2_tables.py regenerated")
    groups, orbits = build_tables(re2)
    assert set(re2_tables.GROUPS) == set(groups)
    for name, ranges in groups.items():
        assert re2_tables.group(name) == tuple(ranges), name
    assert re2_tables.fold_orbits() == tuple(orbits)
    assert _source() == re2_tables.SOURCE, "google-re2 changed: rerun with CITEPROOF_UPDATE_GOLDEN=1"


def test_unknown_group_is_none() -> None:
    assert re2_tables.group("NoSuchScript") is None
    assert re2_tables.group("Greek") is not None
