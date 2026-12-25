"""The country table: one committed copy, in the package, read by the website build and by
the server's usage summary."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from citeproof.pipeline.countries import (
    CONTINENTS,
    ContinentGroup,
    CountryRow,
    continent_groups,
    load_countries,
    parse_countries,
)

ROOT = Path(__file__).resolve().parents[3]


def test_there_is_exactly_one_country_table() -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    tracked = subprocess.run(
        [git, "ls-files", "*countries.csv"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if tracked.returncode != 0:
        pytest.skip("not a git checkout")
    assert tracked.stdout.split() == ["src/citeproof/pipeline/countries.csv"]
    assert not (ROOT / "docs" / "site" / "data" / "countries.csv").exists()


def test_the_table_is_complete() -> None:
    table = load_countries()
    assert len(table) >= 249
    assert {c.continent for c in table.values()} == set(CONTINENTS)
    assert table["CA"].name == "Canada" and table["CA"].continent == "North America"
    assert "ZZ" not in table
    table.pop("CA")
    assert "CA" in load_countries()  # a fresh copy each time


@pytest.mark.parametrize(
    "text",
    [
        "code,name,continent\nca,Canada,North America\n",
        "code,name,continent\nCA,Canada,Atlantis\n",
        "code,name,continent\nCA,Canada,North America\nCA,Canada,North America\n",
        "code,name,continent\nCA,,North America\n",
    ],
)
def test_bad_rows_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="bad row"):
        parse_countries(text)


def test_continent_groups_sort_and_leave_out_unknown_codes() -> None:
    known = load_countries()
    groups = continent_groups({"US": 4, "CA": 4, "DE": 9, "ZZ": 50, "IN": 0, "QQ": 3}, known)
    assert groups == (
        ContinentGroup("Europe", 9, (CountryRow("DE", "Germany", 9),)),
        ContinentGroup(
            "North America", 8, (CountryRow("CA", "Canada", 4), CountryRow("US", "United States", 4))
        ),
    )
    # ties of continents go by name
    tie = continent_groups({"DE": 2, "CA": 2}, known)
    assert [g.continent for g in tie] == ["Europe", "North America"]


def test_the_build_script_uses_the_package_table() -> None:
    text = (ROOT / "scripts" / "build_site.py").read_text(encoding="utf-8")
    assert "from citeproof.pipeline.countries import" in text
    assert "def load_countries" not in text and "class ContinentRow" not in text
