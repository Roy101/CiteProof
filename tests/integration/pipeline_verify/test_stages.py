"""Single stages and wiring helpers of the verify slice, on small inputs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.fs.inputs import InputLimits
from citeproof.config.models import CiteProofConfig, RulesConfig, RunOptions
from citeproof.core.rules.checks import builtin_registry
from citeproof.errors import InputError, IntegrityError, SnapshotMissError, UsageError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import InputFormat, RunMode, WorkKind
from citeproof.model.snapshot import DatasetLookup, dataset_fingerprint
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.orchestrator import (
    COMMAND_STAGES,
    STAGE_REQUIRES,
    load_run_rules,
    plan_stages,
    referenced_checks,
    resolve_as_of,
)
from citeproof.pipeline.stages import STAGE_ORDER
from citeproof.pipeline.stages import ingest as ingest_stage
from citeproof.pipeline.stages import normalize as normalize_stage
from citeproof.pipeline.stages import parse as parse_stage
from citeproof.pipeline.wiring import (
    NullDatasetIndex,
    ReplayDatasetIndex,
    ReplayInput,
    load_relevance_table,
    software_versions,
)
from citeproof.plugins import PluginSet
from citeproof.snapshot.recorder import SnapshotBuilder

AS_OF = "2026-12-11"
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


def _ctx(command: str = "verify") -> RunContext:
    return RunContext(
        config=CiteProofConfig(),
        options=RunOptions(command=command, mode=RunMode.OFFLINE),
        as_of_date=AS_OF,
        checks=builtin_registry(),
        plugins=PluginSet(),
        relevance=load_relevance_table(),
    )


def _records(tmp_path: Path, text: str, name: str = "refs.bib") -> dict[str, WorkKind]:
    (tmp_path / name).write_text(text, encoding="utf-8")
    ctx = _ctx()
    ing = ingest_stage.run(ctx, ingest_stage.IngestIn(paths=(name,), root=str(tmp_path)))
    doc = parse_stage.run(ctx, parse_stage.ParseIn(ing.artifacts, ing.contents)).document
    doc = normalize_stage.run(ctx, normalize_stage.NormalizeIn(doc)).document
    return {str(r.key): normalize_stage.entry_work_kind(r) for r in doc.records}


# ----------------------------------------------------------------------------- command table


def test_every_command_is_closed_under_stage_dependencies() -> None:
    for command, stages in COMMAND_STAGES.items():
        planned = plan_stages(command)
        assert planned == tuple(s for s in STAGE_ORDER if s in stages)
        for stage in planned:
            assert set(STAGE_REQUIRES[stage]) <= set(planned), (command, stage)
    assert set(STAGE_REQUIRES) == set(STAGE_ORDER)


def test_verify_stages() -> None:
    assert plan_stages("verify") == (
        "ingest",
        "parse",
        "normalize",
        "retrieve",
        "resolve",
        "verdict",
        "rules",
    )
    assert plan_stages("check") == STAGE_ORDER


def test_unknown_command_is_a_usage_error() -> None:
    with pytest.raises(UsageError):
        plan_stages("snapshot")


def test_as_of_comes_from_options_then_clock() -> None:
    class Clock:
        def now(self) -> datetime:
            return NOW

        def monotonic(self) -> float:
            return 0.0

    opts = RunOptions(command="verify", as_of="2020-02-02")
    assert resolve_as_of(opts, Clock(), None) == "2020-02-02"
    assert resolve_as_of(RunOptions(command="verify"), Clock(), None) == AS_OF
    manifest = SnapshotBuilder().manifest("2019-01-01", tool_version="t", created_at=NOW)
    replay = ReplayInput(manifest=manifest, source=SnapshotBuilder())
    assert (
        resolve_as_of(RunOptions(command="verify", mode=RunMode.REPLAY, snapshot="s"), Clock(), replay)
        == "2019-01-01"
    )
    with pytest.raises(UsageError):
        resolve_as_of(opts, Clock(), replay)


# ----------------------------------------------------------------------------- ingest and parse


BIB = "@article{a, title={One}, journal={J}, year={2020}}\n"


def test_ingest_detects_and_deduplicates_by_content(tmp_path: Path) -> None:
    (tmp_path / "a.bib").write_bytes(BIB.encode())
    (tmp_path / "b.bib").write_bytes(BIB.encode())
    out = ingest_stage.run(_ctx(), ingest_stage.IngestIn(paths=("b.bib", "a.bib"), root=str(tmp_path)))
    assert [a.path for a in out.artifacts] == ["a.bib"]
    art = out.artifacts[0]
    assert art.format in (InputFormat.BIBTEX, InputFormat.BIBLATEX)
    assert art.encoding is not None
    assert out.contents[art.artifact_id] == BIB.encode()


def test_ingest_refuses_paths_outside_the_root(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "out.bib").write_text(BIB)
    with pytest.raises(InputError):
        ingest_stage.run(_ctx(), ingest_stage.IngestIn(paths=("../out.bib",), root=str(tmp_path / "in")))


def test_ingest_enforces_size_limits(tmp_path: Path) -> None:
    (tmp_path / "big.bib").write_text(BIB * 50)
    limits = InputLimits(max_bytes=64, max_pdf_bytes=64)
    with pytest.raises(InputError):
        ingest_stage.run(_ctx(), ingest_stage.IngestIn(paths=("big.bib",), root=str(tmp_path), limits=limits))


def test_parse_orders_records_and_keeps_failed_blocks(tmp_path: Path) -> None:
    text = "@article{z, title={Z}, journal={J}, year={2020}}\n@article{broken, title={x\n"
    (tmp_path / "r.bib").write_text(text)
    (tmp_path / "s.bib").write_text(BIB)
    ctx = _ctx()
    ing = ingest_stage.run(ctx, ingest_stage.IngestIn(paths=("r.bib", "s.bib"), root=str(tmp_path)))
    doc = parse_stage.run(ctx, parse_stage.ParseIn(ing.artifacts, ing.contents)).document
    assert len(doc.bib_files) == 2
    assert {r.key for r in doc.records} >= {"z", "a"}
    assert any(d.code.startswith("bib.") for d in doc.diagnostics)
    again = parse_stage.run(ctx, parse_stage.ParseIn(tuple(reversed(ing.artifacts)), ing.contents)).document
    assert again == doc


def test_parse_reads_latex_citations(tmp_path: Path) -> None:
    (tmp_path / "p.tex").write_text("\\documentclass{article}\\begin{document}\\cite{a}\\end{document}\n")
    ctx = _ctx()
    ing = ingest_stage.run(ctx, ingest_stage.IngestIn(paths=("p.tex",), root=str(tmp_path)))
    doc = parse_stage.run(ctx, parse_stage.ParseIn(ing.artifacts, ing.contents)).document
    assert [c.keys for c in doc.citations] == [("a",)]
    assert doc.records == ()


# ----------------------------------------------------------------------------- work kinds


def test_entry_work_kinds(tmp_path: Path) -> None:
    text = r"""
@article{journal, title={A study}, journal={Nature}, year={2015}}
@article{nojournal, title={A study}, year={2015}}
@article{arxivdoi, title={A study}, journal={Nature}, doi={10.48550/arXiv.1706.03762}}
@article{arxivvenue, title={A study}, journal={arXiv preprint arXiv:1706.03762}}
@misc{eprint, title={A study}, eprint={1706.03762}, archiveprefix={arXiv}}
@article{eprintjournal, title={A study}, journal={Nature}, eprint={1706.03762}, archiveprefix={arXiv}}
@article{retraction, title={Retraction: A study}, journal={Nature}}
@inproceedings{conf, title={A study}, booktitle={Proc. of X}}
@incollection{chapter, title={A study}, booktitle={A book}}
@book{book, title={A book}, publisher={P}}
@proceedings{procs, title={Proc. of X}}
@phdthesis{thesis, title={A study}, school={U}}
@techreport{report, title={A study}, institution={I}}
@misc{web, title={A page}, url={https://example.org/}}
@misc{other, title={Something}}
@online{online, title={A page}, url={https://example.org/}}
"""
    kinds = _records(tmp_path, text)
    assert kinds == {
        "journal": WorkKind.JOURNAL_ARTICLE,
        "nojournal": WorkKind.OTHER,
        "arxivdoi": WorkKind.PREPRINT,
        "arxivvenue": WorkKind.PREPRINT,
        "eprint": WorkKind.PREPRINT,
        "eprintjournal": WorkKind.JOURNAL_ARTICLE,
        "retraction": WorkKind.NOTICE,
        "conf": WorkKind.PROCEEDINGS_ARTICLE,
        "chapter": WorkKind.BOOK_CHAPTER,
        "book": WorkKind.BOOK,
        "procs": WorkKind.EDITED_BOOK,
        "thesis": WorkKind.THESIS,
        "report": WorkKind.REPORT,
        "web": WorkKind.WEBPAGE,
        "other": WorkKind.OTHER,
        "online": WorkKind.WEBPAGE,
    }


def test_normalize_resolves_crossref_parents_across_files(tmp_path: Path) -> None:
    (tmp_path / "a.bib").write_text("@inproceedings{child, title={T}, crossref={parent}}\n")
    (tmp_path / "b.bib").write_text(
        "@proceedings{parent, title={Proc}, booktitle={Proc. of X}, year={2001}}\n"
    )
    ctx = _ctx()
    ing = ingest_stage.run(ctx, ingest_stage.IngestIn(paths=("a.bib", "b.bib"), root=str(tmp_path)))
    doc = parse_stage.run(ctx, parse_stage.ParseIn(ing.artifacts, ing.contents)).document
    doc = normalize_stage.run(ctx, normalize_stage.NormalizeIn(doc)).document
    child = next(r for r in doc.records if r.key == "child")
    assert child.effective_fields()["booktitle"].value == "Proc. of X"
    assert normalize_stage.entry_work_kind(child) is WorkKind.PROCEEDINGS_ARTICLE


# ----------------------------------------------------------------------------- rules


def test_referenced_checks() -> None:
    text = """
rules:
  - id: X-1
    when: {check: a.one}
    also: [{check: {name: b.two, args: {}}}, {all: [{check: a.one}]}]
"""
    assert referenced_checks(text) == ("a.one", "b.two")


def test_built_in_packs_load_and_missing_analyses_are_listed() -> None:
    registry = builtin_registry()
    loaded = load_run_rules(CiteProofConfig(), registry, ".")
    assert loaded.rule_set.rules
    known = set(registry.names())
    for _name, missing in loaded.unavailable_packs:
        assert missing and not set(missing) & known
    off = load_run_rules(CiteProofConfig(rules=RulesConfig(builtin=False)), registry, ".")
    assert off.rule_set.rules == () and off.unavailable_packs == ()


# ----------------------------------------------------------------------------- datasets on replay


def _recorded(builder: SnapshotBuilder, key: str, rows: list[list[list[str]]]) -> str:
    blob = canonical_dumps(rows)
    lookup = DatasetLookup.build(
        fingerprint=dataset_fingerprint("retraction_watch", "2026-12-01", key),
        dataset="retraction_watch",
        dataset_version="2026-12-01",
        dataset_sha256="a" * 64,
        key=key,
        row_count=len(rows),
        rows_sha256=sha256_hex(blob),
        retrieved_at=NOW,
    )
    builder.record_dataset(lookup, blob)
    return lookup.lookup_id


def test_replay_dataset_index() -> None:
    builder = SnapshotBuilder()
    lookup_id = _recorded(builder, "doi:10.1/x", [[["Record ID", "7"], ["RetractionNature", "Retraction"]]])
    versions = {"retraction_watch": "2026-12-01@" + "a" * 64}
    index = ReplayDatasetIndex(builder, versions)
    answer = index.lookup("retraction_watch", "doi:10.1/x")
    assert answer is not None
    assert answer.lookup.lookup_id == lookup_id
    assert answer.rows == ((("Record ID", "7"), ("RetractionNature", "Retraction")),)
    assert index.lookup("retraction_watch", "doi:10.1/other") is None
    assert index.lookup("not_installed", "doi:10.1/x") is None
    with pytest.raises(SnapshotMissError):
        ReplayDatasetIndex(builder, versions, strict=True).lookup("retraction_watch", "doi:10.1/other")
    assert NullDatasetIndex().lookup("retraction_watch", "doi:10.1/x") is None


def test_replay_dataset_index_detects_a_tampered_blob() -> None:
    builder = SnapshotBuilder()
    _recorded(builder, "doi:10.1/x", [])
    sha = next(iter(builder.blobs))
    builder.blobs[sha] = b"[[]]"
    index = ReplayDatasetIndex(builder, {"retraction_watch": "2026-12-01@" + "a" * 64})
    with pytest.raises(IntegrityError):
        index.lookup("retraction_watch", "doi:10.1/x")


def test_software_versions_are_pinned() -> None:
    v = software_versions(PluginSet(), datasets={"retraction_watch": "x@" + "a" * 64})
    assert v.citeproof
    assert v.packages
    assert v.python.count(".") == 2
