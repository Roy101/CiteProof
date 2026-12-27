"""Read-only review endpoints through the TestClient: duplicates and the migration map, corrections,
citations and coverage, render and style comparisons, statistics and metric definitions, rules,
snapshots and exports. Every JSON answer is schema-valid export JSON without PRIVATE fields, and
the exported report files are byte-identical to the files of the same run outside the API."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from citeproof.api.routes.citations import RULE_MISSING, RULE_UNCITED, CoverageView
from citeproof.api.routes.corrections import CorrectionView
from citeproof.api.routes.duplicates import DuplicateGroupDetail, MigrationMapView
from citeproof.api.routes.exports import EXPORT_FORMATS, ExportList, zip_archive
from citeproof.api.routes.render import RenderView, differs
from citeproof.api.routes.rules import RuleDetail, RuleValidation, RuleView
from citeproof.api.routes.snapshots import SnapshotView
from citeproof.config.models import CiteProofConfig
from citeproof.model.citation import CitationOccurrence
from citeproof.model.duplicates import DuplicateGroup
from citeproof.model.enums import DuplicateClass, Population
from citeproof.model.metrics import MetricDefinition, MetricValue
from citeproof.model.render import StyleComparison
from citeproof.model.snapshot import SnapshotManifest
from citeproof.pipeline.admin import rule_catalogue
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.pipeline.stages.stats import load_metric_definitions
from tests.e2e.api_core.helpers import assert_export, assert_page, isolated_environment
from tests.e2e.api_review.helpers import (
    API,
    ReviewWorld,
    all_pages,
    bundle_as_written_here,
    exported,
    open_review_world,
)
from tests.golden.full_check import scenario as full_check

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReviewWorld]:
    base = tmp_path_factory.mktemp("review")
    with isolated_environment(base / "home"):
        w = open_review_world(base)
        try:
            yield w
        finally:
            w.close()


@pytest.fixture(scope="module")
def direct() -> RunOutcome:
    """The same run outside the API: what ``citeproof check --format all`` writes."""
    return full_check.run_replay()


# ----------------------------------------------------------------------------- duplicates
def test_duplicate_groups_and_filters(world: ReviewWorld) -> None:
    client = world.client
    url = f"{API}/runs/{world.dedupe_run}/duplicates"
    report = world.report(world.dedupe_run)
    first = client.get(url, params={"limit": 2}).json()
    assert_page(first, DuplicateGroup)
    every = all_pages(client, url, limit=1)
    assert every == [exported(g) for g in report.result.duplicate_groups]
    assert sorted(sorted(m["key"] for m in g["members"]) for g in every) == [
        ["HeZRS16", "he2016deep"],
        ["beethovenL", "vanbeethoven"],
        ["doe2020a", "doe2020b"],
        ["sparseY", "sparseZ"],
    ]
    confirmed = all_pages(client, url, {"class": "confirmed"})
    assert [g["class"] for g in confirmed] == [DuplicateClass.CONFIRMED.value]
    probable = all_pages(client, url, {"class": "PROBABLE"})
    assert len(probable) == 3 and all(g["class"] == "probable" for g in probable)
    by_key = all_pages(client, url, {"key": "hezrs16"})
    assert [sorted(m["key"] for m in g["members"]) for g in by_key] == [["HeZRS16", "he2016deep"]]
    bad = client.get(url, params={"class": "related"})
    assert bad.status_code == 400 and "confirmed" in bad.json()["detail"]
    assert client.get(url, params={"class": "probable", "cursor": first["next_cursor"]}).status_code == 400
    assert client.get(f"{API}/runs/{world.paper_run}/duplicates").json()["total"] == 0


def test_duplicate_group_detail(world: ReviewWorld) -> None:
    client = world.client
    report = world.report(world.dedupe_run)
    group = next(g for g in report.result.duplicate_groups if g.cls is DuplicateClass.CONFIRMED)
    resp = client.get(f"{API}/runs/{world.dedupe_run}/duplicates/{group.group_id}")
    detail = assert_export(resp.json(), DuplicateGroupDetail)
    assert isinstance(detail, DuplicateGroupDetail)
    assert detail.group == group
    members = {m.record_id for m in group.members}
    expected = tuple(
        i for i in report.result.issues if i.rule_id.startswith("CP-DUP-") and i.record_id in members
    )
    assert detail.issues == expected and {i.rule_id for i in expected} >= {"CP-DUP-003"}
    refs = members | {f"group:{group.group_id}"}
    assert detail.related_links and all(li.a in refs or li.b in refs for li in detail.related_links)
    missing = client.get(f"{API}/runs/{world.dedupe_run}/duplicates/{'0' * 64}")
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"


def test_migration_map(world: ReviewWorld) -> None:
    client = world.client
    report = world.report(world.dedupe_run)
    view = assert_export(client.get(f"{API}/runs/{world.dedupe_run}/migration-map").json(), MigrationMapView)
    assert isinstance(view, MigrationMapView)
    assert view.migration_map == report.result.key_migration_map
    assert view.migration_map is not None
    assert sorted((m.from_key, m.to_key) for m in view.migration_map.migrations) == [
        ("beethovenL", "vanbeethoven"),
        ("he2016deep", "HeZRS16"),
        ("sparseZ", "sparseY"),
    ]
    assert [(r.from_key, r.to_key) for r in view.key_renames] == [("doe2020b", "doe2020b_2")]
    empty = client.get(f"{API}/runs/{world.paper_run}/migration-map").json()
    assert empty == {"key_renames": [], "migration_map": None}
    assert client.get(f"{API}/runs/{world.paper}-99/migration-map").status_code == 404


# ----------------------------------------------------------------------------- corrections
def test_correction_listing(world: ReviewWorld) -> None:
    client = world.client
    url = f"{API}/runs/{world.paper_run}/corrections"
    report = world.report(world.paper_run)
    every = all_pages(client, url, limit=3)
    assert len(every) == 3
    for item in every:
        view = assert_export(item, CorrectionView)
        assert isinstance(view, CorrectionView)
        assert view.project_id == world.paper and view.decision is None
    assert [i["correction"] for i in every] == [exported(c) for c in report.result.corrections]
    assert all_pages(client, url, {"state": "proposed", "mode": "suggest"}) == every
    assert all_pages(client, url, {"state": "approved"}) == []
    keyed = [c for c in report.result.corrections if c.key is not None]
    for c in keyed:
        found = all_pages(client, url, {"key": c.key.upper() if c.key else ""})
        assert c.correction_id in [i["correction"]["correction_id"] for i in found]
    assert all_pages(client, url, {"key": "no-such-key"}) == []
    assert client.get(url, params={"state": "maybe"}).status_code == 400
    assert client.get(url, params={"mode": "always"}).status_code == 400
    cid = report.result.corrections[0].correction_id
    one = assert_export(client.get(f"{API}/corrections/{cid}").json(), CorrectionView)
    assert isinstance(one, CorrectionView) and one.correction == report.result.corrections[0]
    assert client.get(f"{API}/corrections/{'f' * 64}").status_code == 404


# ----------------------------------------------------------------------------- citations
def test_citation_occurrences(world: ReviewWorld) -> None:
    client = world.client
    url = f"{API}/runs/{world.paper_run}/citations"
    report = world.report(world.paper_run)
    first = client.get(url, params={"limit": 2}).json()
    assert_page(first, CitationOccurrence)
    every = all_pages(client, url, limit=2)
    assert every == [exported(c) for c in report.result.citations] and len(every) == 5
    key = report.result.citations[0].keys[0]
    by_key = all_pages(client, url, {"key": key.upper()})
    assert by_key and all(key in c["keys"] for c in by_key)
    target = report.result.citations[0].resolved_record_ids[0]
    assert all(target in c["resolved_record_ids"] for c in all_pages(client, url, {"record_id": target}))
    via = report.result.citations[0].via.value
    assert all(c["via"] == via for c in all_pages(client, url, {"via": via}))
    unresolved = all_pages(client, url, {"resolved": "false"})
    assert unresolved == [exported(c) for c in report.result.citations if not c.resolved_record_ids]
    assert client.get(url, params={"via": "telepathy"}).status_code == 400


def test_coverage_matrix(world: ReviewWorld) -> None:
    client = world.client
    report = world.report(world.paper_run)
    resp = client.get(f"{API}/runs/{world.paper_run}/citations/coverage")
    view = assert_export(resp.json(), CoverageView)
    assert isinstance(view, CoverageView)
    assert view.has_manuscript and view.occurrences == len(report.result.citations)
    assert [r.record_id for r in view.rows] == [r.record_id for r in report.result.records]
    expected_uncited = {i.record_id for i in report.result.issues if i.rule_id == RULE_UNCITED}
    assert {r.record_id for r in view.rows if r.uncited} == expected_uncited
    assert view.counts == {
        "listed": len(report.result.records),
        "cited": sum(1 for r in view.rows if r.citations),
        "uncited": len(expected_uncited),
        "missing": len({i.key for i in report.result.issues if i.rule_id == RULE_MISSING}),
    }
    for row in view.rows:
        cites = [c for c in report.result.citations if row.record_id in c.resolved_record_ids]
        assert row.citations == len(cites)
        assert row.cited_at == tuple(c.location for c in cites)
    # a run over the planted duplicates: missing keys are reported with their locations
    dedupe = CoverageView.model_validate(
        client.get(f"{API}/runs/{world.dedupe_run}/citations/coverage").json()
    )
    dd_report = world.report(world.dedupe_run)
    assert {m.key for m in dedupe.missing} == {
        str(i.key) for i in dd_report.result.issues if i.rule_id == RULE_MISSING
    }


# ----------------------------------------------------------------------------- render
def test_render_and_comparisons(world: ReviewWorld) -> None:
    client = world.client
    report = world.report(world.paper_run)
    view = assert_export(client.get(f"{API}/runs/{world.paper_run}/render").json(), RenderView)
    assert isinstance(view, RenderView)
    assert view.rendered and view.style == report.manifest.style and view.style is not None
    assert view.renders == report.result.renders and len(view.renders) == 1
    comparisons = report.result.style_comparisons
    assert view.comparisons.total == len(comparisons) == 4
    assert view.comparisons.by_level == {"loose": 0, "strict": 4}
    assert view.comparisons.differing["strict"] == sum(1 for c in comparisons if differs(c))
    url = f"{API}/runs/{world.paper_run}/render/comparisons"
    first = client.get(url, params={"limit": 3}).json()
    assert_page(first, StyleComparison)
    assert all_pages(client, url, limit=3) == [exported(c) for c in comparisons]
    assert all_pages(client, url, {"level": "loose"}) == []
    assert len(all_pages(client, url, {"level": "STRICT"})) == 4
    key = comparisons[0].key
    assert [c["key"] for c in all_pages(client, url, {"key": key})] == [key]
    assert all_pages(client, url, {"differs": "true"}) == [exported(c) for c in comparisons if differs(c)]
    assert client.get(url, params={"level": "medium"}).status_code == 400
    dedupe = RenderView.model_validate(client.get(f"{API}/runs/{world.dedupe_run}/render").json())
    assert not dedupe.rendered and dedupe.renders == () and dedupe.comparisons.total == 0


# ----------------------------------------------------------------------------- statistics
def test_stats(world: ReviewWorld) -> None:
    client = world.client
    report = world.report(world.paper_run)
    url = f"{API}/runs/{world.paper_run}/stats"
    first = client.get(url, params={"limit": 10}).json()
    assert_page(first, MetricValue)
    every = all_pages(client, url, limit=25)
    # 81 rows: the arXiv DOI of the merged OpenAlex work is a location (openalex.mixed_versions@1),
    # so DataCite is no longer asked to confirm it and has no provider-outcome row; DBLP, asked to
    # confirm the merged work's published version (section 9.4), has one
    assert every == [exported(m) for m in report.result.metrics] and len(every) == 81
    ratio = all_pages(client, url, {"metric": "verified_ratio"})
    assert ratio and {m["key"] for m in ratio} == {"verified_ratio"}
    unique = all_pages(client, url, {"population": "unique_publications"})
    assert unique and all(m["population"] == Population.UNIQUE_PUBLICATIONS.value for m in unique)
    totals = all_pages(client, url, {"total": "true"})
    assert totals and all(m["stratum"] == "" for m in totals)
    stratum = next(m.stratum for m in report.result.metrics if m.stratum)
    assert all(m["stratum"] == stratum for m in all_pages(client, url, {"stratum": stratum}))
    assert client.get(url, params={"metric": "no_such_metric"}).status_code == 404
    assert client.get(url, params={"population": "everyone"}).status_code == 400


def test_metric_definitions(world: ReviewWorld) -> None:
    client = world.client
    first = client.get(f"{API}/metrics", params={"limit": 5}).json()
    assert_page(first, MetricDefinition)
    every = all_pages(client, f"{API}/metrics", limit=5)
    definitions = load_metric_definitions()
    assert every == [exported(d) for d in definitions] and len(every) == 23
    one = assert_export(client.get(f"{API}/metrics/VERIFIED_RATIO").json(), MetricDefinition)
    assert isinstance(one, MetricDefinition) and one.key == "verified_ratio"
    assert client.get(f"{API}/metrics/nothing").status_code == 404


# ----------------------------------------------------------------------------- rules
def test_rule_catalogue(world: ReviewWorld) -> None:
    client = world.client
    catalogue = rule_catalogue(CiteProofConfig(), project_root=".")
    first = client.get(f"{API}/rules", params={"limit": 10})
    assert first.headers["x-citeproof-rules-hash"] == catalogue.rules_hash
    assert_page(first.json(), RuleView)
    every = all_pages(client, f"{API}/rules", limit=40)
    assert [r["id"] for r in every] == [e.rule.id for e in catalogue.rules]
    assert all(r["effective_severity"] == r["default_severity"] for r in every)
    coverage = all_pages(client, f"{API}/rules", {"category": "coverage"})
    assert {r["id"] for r in coverage} >= {RULE_MISSING, RULE_UNCITED}
    assert all(r["category"] == "coverage" for r in coverage)
    errors = all_pages(client, f"{API}/rules", {"severity": "error", "active": "true"})
    assert errors and all(r["effective_severity"] == "error" and r["active"] for r in errors)
    found = all_pages(client, f"{API}/rules", {"q": "never cited"})
    assert RULE_UNCITED in [r["id"] for r in found]
    project = all_pages(client, f"{API}/rules", {"project": world.paper}, limit=200)
    assert [r["id"] for r in project] == [r["id"] for r in every]
    assert client.get(f"{API}/rules", params={"category": "nonsense"}).status_code == 400
    assert client.get(f"{API}/rules", params={"project": "0" * 16}).status_code == 404


def test_rule_detail_and_schema(world: ReviewWorld) -> None:
    client = world.client
    detail = assert_export(client.get(f"{API}/rules/cp-cov-001").json(), RuleDetail)
    assert isinstance(detail, RuleDetail)
    assert detail.rule.id == RULE_MISSING and detail.builtin and detail.active
    assert detail.pack.endswith("manuscript-coverage.yaml")
    assert client.get(f"{API}/rules/CP-XYZ-999").status_code == 404
    schema = client.get(f"{API}/rules/schema").json()
    assert set(schema) == {"ref_catalogue", "rule_file_schema"}
    assert "entry" in schema["ref_catalogue"] and schema["rule_file_schema"]["required"] == ["rules"]


_GOOD_RULE = """rules:
  - id: LAB-TTL-001
    name: title-mentions-draft
    description: The title still says DRAFT.
    category: syntax
    severity: warning
    message: "Entry '${key}' has DRAFT in its title."
    conditions:
      matches: {ref: entry.fields.title, pattern: "DRAFT"}
    applicable_formats: [bibtex]
    version: "1.0.0"
"""


def test_rule_validation(world: ReviewWorld) -> None:
    client = world.client
    url = f"{API}/rules/validate"
    ok = client.post(url, content=_GOOD_RULE.encode(), headers={"content-type": "application/yaml"})
    assert ok.status_code == 200, ok.text
    result = assert_export(ok.json(), RuleValidation)
    assert isinstance(result, RuleValidation)
    assert result.ok and result.errors == () and result.rule_counts == {"rules.yaml": 1}
    named = client.post(url, params={"name": "lab.yaml"}, content=_GOOD_RULE.replace("\n", "\r\n").encode())
    assert named.json()["rule_counts"] == {"lab.yaml": 1}
    as_json = client.post(url, json={"name": "lab.yaml", "text": _GOOD_RULE})
    assert as_json.json()["ok"] is True
    broken = _GOOD_RULE.replace("    category: syntax\n", "").replace("LAB-TTL-001", "CP-COV-001")
    bad = RuleValidation.model_validate(client.post(url, content=broken.encode()).json())
    assert not bad.ok and bad.errors
    assert all(e.file == "rules.yaml" and e.line is not None and e.column is not None for e in bad.errors)
    assert any(e.location == "rules/0/category" and e.line == 2 and e.column == 5 for e in bad.errors)
    assert all(e.text.startswith(f"{e.file}:{e.line}:{e.column}: ") for e in bad.errors)
    clash = _GOOD_RULE.replace("title-mentions-draft", "uncited-reference").encode()
    with_builtin = RuleValidation.model_validate(client.post(url, content=clash).json())
    assert not with_builtin.ok and any("uncited-reference" in e.message for e in with_builtin.errors)
    alone = RuleValidation.model_validate(client.post(url, params={"builtin": "false"}, content=clash).json())
    assert alone.ok
    yaml_error = RuleValidation.model_validate(client.post(url, content=b"rules: [\n").json())
    assert not yaml_error.ok and yaml_error.errors[0].line == 2
    assert client.post(url, content=b"   ").status_code == 400
    assert client.post(url, json={"text": 5}).status_code == 400
    assert client.post(url, params={"name": "../x.yaml"}, content=_GOOD_RULE.encode()).status_code == 400
    too_big = client.post(url, content=b"#" * (1024 * 1024 + 1))
    assert too_big.status_code == 422


# ----------------------------------------------------------------------------- snapshots
def test_snapshot_listing_and_manifest(world: ReviewWorld) -> None:
    client = world.client
    page = client.get(f"{API}/snapshots").json()
    items = assert_page(page, SnapshotView)
    sids = [s["snapshot_id"] for s in items]
    assert world.snapshot_id in sids
    mine = next(s for s in items if s["snapshot_id"] == world.snapshot_id)
    assert sum(mine["entries_by_kind"].values()) == mine["entries"] > 0
    manifest = assert_export(client.get(f"{API}/snapshots/{world.snapshot_id[:10]}").json(), SnapshotManifest)
    assert isinstance(manifest, SnapshotManifest) and manifest.snapshot_id == world.snapshot_id
    assert client.get(f"{API}/snapshots/{world.snapshot_id[:5]}").status_code == 400
    assert client.get(f"{API}/snapshots/{'0' * 64}").status_code == 404
    assert client.get(f"{API}/snapshots/not-hex-at-all").status_code == 400


def test_snapshot_export_is_the_committed_bundle(world: ReviewWorld) -> None:
    client = world.client
    resp = client.get(f"{API}/snapshots/{world.snapshot_id}/export")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert resp.headers["content-disposition"] == f'attachment; filename="{world.snapshot_id[:16]}.cpsnap"'
    assert resp.content == bundle_as_written_here(full_check.SNAPSHOT.read_bytes())
    assert client.get(f"{API}/snapshots/{world.snapshot_id[:8]}/export").content == resp.content


# ----------------------------------------------------------------------------- exports
def test_export_listing(world: ReviewWorld) -> None:
    listing = assert_export(world.client.get(f"{API}/runs/{world.paper_run}/exports").json(), ExportList)
    assert isinstance(listing, ExportList)
    assert [f.format for f in listing.formats] == list(EXPORT_FORMATS)
    by_name = {f.format: f for f in listing.formats}
    assert by_name["bib-corrected"].files == ("refs.corrected.bib",)
    assert by_name["json"].main_file == "report.json" and by_name["csv"].main_file is None


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        assert names == sorted(names)
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in zf.infolist())
        return {n: zf.read(n) for n in names}


def test_reference_list_export_of_a_bib_run_is_not_found(world: ReviewWorld) -> None:
    """The ``reflist`` format writes files only for a run that read a plain-text list
    (tests/e2e/web_core/test_reference_list.py checks one that did)."""
    response = world.client.get(f"{API}/runs/{world.paper_run}/exports/reflist")
    assert response.status_code == 404


@pytest.mark.parametrize("fmt", [f for f in EXPORT_FORMATS if f != "reflist"])
def test_exports_equal_the_files_of_the_run(world: ReviewWorld, direct: RunOutcome, fmt: str) -> None:
    """Every format, through the API, equals the report files written for the same run."""
    from citeproof.pipeline.stages.report import FORMAT_FILES

    client = world.client
    url = f"{API}/runs/{world.paper_run}/exports/{fmt}"
    assert world.report(world.paper_run).manifest.result_hash == direct.manifest.result_hash
    names = sorted(FORMAT_FILES[fmt]) if fmt != "bib-corrected" else ["refs.corrected.bib"]
    if fmt == "json":
        names = ["report.json"]  # the replay stores no evidence: evidence.json is left out
    archive = client.get(url, params={"archive": "true"})
    assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
    files = _unzip(archive.content)
    assert sorted(files) == names
    for name in names:
        assert files[name] == direct.outputs[name], name
        single = client.get(url, params={"file": name})
        assert single.status_code == 200 and single.content == direct.outputs[name]
        assert single.headers["content-disposition"] == f'attachment; filename="{name}"'
    plain = client.get(url)
    assert plain.status_code == 200
    if len(names) == 1 or fmt in ("json", "sarif", "migration-map", "suggestions"):
        main = {
            "json": "report.json",
            "migration-map": "migration-map.json",
            "suggestions": "suggestions.json",
        }
        assert plain.content == direct.outputs[main.get(fmt, names[0])]
    else:
        assert plain.headers["content-type"] == "application/zip" and plain.content == archive.content
    assert client.get(url, params={"archive": "true"}).content == archive.content  # deterministic


def test_export_media_types_and_errors(world: ReviewWorld) -> None:
    client = world.client
    url = f"{API}/runs/{world.paper_run}/exports"
    media = {
        "json": "application/json",
        "sarif": "application/sarif+json",
        "html": "text/html; charset=utf-8",
        "diff": "text/x-diff; charset=utf-8",
        "bib-review": "application/x-bibtex; charset=utf-8",
        "suggestions": "application/json",
    }
    for fmt, expected in media.items():
        resp = client.get(f"{url}/{fmt}")
        assert resp.headers["content-type"] == expected, fmt
        assert resp.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{url}/suggestions", params={"file": "suggestions.md"}).headers["content-type"] == (
        "text/markdown; charset=utf-8"
    )
    omitted = client.get(f"{url}/json", params={"archive": "true"})
    assert omitted.headers["x-citeproof-omitted"] == "evidence.json"
    missing = client.get(f"{url}/json", params={"file": "evidence.json"})
    assert missing.status_code == 404 and "evidence store" in missing.json()["detail"]
    assert client.get(f"{url}/pdf").status_code == 404
    assert client.get(f"{url}/json", params={"file": "other.json"}).status_code == 404
    both = client.get(f"{url}/json", params={"file": "report.json", "archive": "true"})
    assert both.status_code == 400
    assert client.get(f"{API}/runs/{world.paper}-42/exports/json").status_code == 404


def test_zip_archive_is_deterministic() -> None:
    files = {"b.csv": b"2\n", "a.csv": b"1\n"}
    assert zip_archive(files) == zip_archive(dict(reversed(list(files.items()))))
    assert _unzip(zip_archive(files)) == {"a.csv": b"1\n", "b.csv": b"2\n"}


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)


def test_review_answers_hold_no_private_fields(world: ReviewWorld) -> None:
    from tests.e2e.api_core.helpers import private_field_names

    client = world.client
    run = world.paper_run
    urls = [
        f"{API}/runs/{run}/corrections",
        f"{API}/runs/{run}/citations/coverage",
        f"{API}/runs/{run}/render",
        f"{API}/runs/{run}/stats",
        f"{API}/runs/{run}/exports",
        f"{API}/runs/{run}/exports/json",
        f"{API}/runs/{world.dedupe_run}/duplicates",
        f"{API}/runs/{world.dedupe_run}/migration-map",
        f"{API}/snapshots",
        f"{API}/projects/{world.paper}/suppressions",
        f"{API}/projects/{world.paper}/baseline",
        f"{API}/projects/{world.paper}/rule-config",
        f"{API}/rules",
    ]
    private = private_field_names()
    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 200, (url, resp.text)
        assert not set(_keys(resp.json())) & private, url


def test_written_project_files_are_left_alone(world: ReviewWorld) -> None:
    """Reading and exporting never touches the project's inputs."""
    for name in full_check.PATHS:
        assert (world.paper_root / name).read_bytes() == (full_check.PROJECT / name).read_bytes()
    assert not (Path(world.paper_root) / ".citeproof" / "baseline.json").exists()
    json.loads((world.paper_root / "citeproof-out" / "report.json").read_bytes())
