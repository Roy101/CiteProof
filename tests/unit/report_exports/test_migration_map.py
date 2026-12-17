"""The key migration map as JSON (the model itself) and CSV."""

from __future__ import annotations

import csv

import pytest

from citeproof.formats.latex.keymigrate import build_key_map, key_map_from_migration_map, migrate_tex
from citeproof.model.duplicates import KeyMigrationMap
from citeproof.report.bib_exports import (
    MIGRATION_CSV_COLUMNS,
    csv_bytes,
    migration_map,
    migration_map_csv,
    migration_map_json,
)
from tests.unit.report_exports.conftest import Project

pytestmark = [pytest.mark.integration]


def _rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(data.decode("utf-8").splitlines(keepends=True)))


def test_json_is_the_run_map_and_validates_back(dedupe: Project) -> None:
    result_map = dedupe.report.result.key_migration_map
    assert result_map is not None and result_map.migrations
    data = migration_map_json(dedupe.report)
    again = KeyMigrationMap.model_validate_json(data)
    # the exported map names the run's snapshot; everything else is the run's map
    assert again.snapshot_id == dedupe.report.manifest.snapshot_id
    expected = (
        result_map
        if result_map.snapshot_id is not None
        else result_map.model_copy(update={"snapshot_id": dedupe.report.manifest.snapshot_id})
    )
    assert again == expected
    assert data == again.export_json()
    assert data.endswith(b"\n")


def test_json_is_accepted_by_key_migration(dedupe: Project) -> None:
    loaded = KeyMigrationMap.model_validate_json(migration_map_json(dedupe.report))
    key_map = key_map_from_migration_map(loaded)
    assert key_map.comparison == loaded.key_comparison
    assert {key_map.lookup(m.from_key) for m in loaded.migrations} == {m.to_key for m in loaded.migrations}
    tex = (dedupe.root / "paper.tex").read_bytes()
    migrated = migrate_tex(tex, key_map, path="paper.tex")
    assert migrated.changed
    plain = build_key_map({m.from_key: m.to_key for m in loaded.migrations}, loaded.key_comparison)
    assert migrate_tex(tex, plain, path="paper.tex").migrated == migrated.migrated


def test_csv_rows_follow_the_map(dedupe: Project) -> None:
    rows = _rows(migration_map_csv(dedupe.report))
    assert tuple(rows[0]) == MIGRATION_CSV_COLUMNS
    the_map = migration_map(dedupe.report)
    assert len(rows) == len(the_map.migrations) + 1
    for row, m in zip(rows[1:], the_map.migrations, strict=True):
        assert row[:6] == [m.from_key, m.to_key, m.cls.value, m.group_id, m.from_record_id, m.key_comparison]
        assert row[6] == ";".join(sorted({e.evidence_id for e in m.evidence}))
    assert migration_map_csv(dedupe.report).count(b"\r\n") == len(rows)


def test_a_run_without_duplicates_gives_an_empty_map(latex_planted: Project) -> None:
    assert latex_planted.report.result.key_migration_map is None
    the_map = KeyMigrationMap.model_validate_json(migration_map_json(latex_planted.report))
    manifest = latex_planted.report.manifest
    assert the_map.migrations == ()
    assert the_map.config_hash == manifest.config_hash
    assert the_map.snapshot_id == manifest.snapshot_id
    assert the_map.tool_version == manifest.versions.citeproof
    assert _rows(migration_map_csv(latex_planted.report)) == [list(MIGRATION_CSV_COLUMNS)]


def test_csv_bytes_quotes_per_rfc_4180() -> None:
    data = csv_bytes(("a", "b"), [("x,y", 'say "hi"'), ("line\nbreak", "")])
    assert data == b'a,b\r\n"x,y","say ""hi"""\r\n"line\nbreak",\r\n'
    assert list(csv.reader(data.decode().splitlines(keepends=True))) == [
        ["a", "b"],
        ["x,y", 'say "hi"'],
        ["line\nbreak", ""],
    ]
