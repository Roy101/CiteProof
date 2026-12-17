"""Partition planning, command lines, profiles, evidence summaries and the semantic projection."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from citeproof_bench.gold import GoldCase, load_gold
from citeproof_bench.snapshots import (
    CORPUS_DIR,
    EXTERNAL_DIR,
    PROFILES,
    PUBLIC_PROVIDERS,
    PUBLIC_TRACK_SETTINGS,
    Deposit,
    InputIntegrityError,
    Partition,
    availability_table,
    check_arguments,
    env_fingerprint,
    fill_sources,
    first_difference,
    merge_counts,
    plan_partitions,
    provider_counts,
    select_partitions,
    semantic_projection,
    stage_inputs,
)

from citeproof.model.base import sha256_hex

needs_corpus = pytest.mark.skipif(
    not (CORPUS_DIR / "gold" / "cases.jsonl").is_file(), reason="the corpus has not been built"
)


@needs_corpus
def test_partitions_cover_every_case_once_per_track() -> None:
    parts = plan_partitions(CORPUS_DIR, EXTERNAL_DIR, None)
    ids = [p.partition_id for p in parts]
    assert len(ids) == len(set(ids))
    cases = [c for c in load_gold(CORPUS_DIR / "gold" / "cases.jsonl", "case") if isinstance(c, GoldCase)]
    families = Counter(c.case_id.split("-", 1)[0] for c in cases)
    tracks = Counter(p.track for p in parts)
    assert tracks["bib"] == families["R"] + families["D"] + families["SYN"]
    assert tracks["bbl-ieeetran"] == tracks["bbl-plainnat"] == families["R"]
    assert tracks["tex"] == families["K"]
    assert tracks["bbl"] == families["S"] + (3 if (EXTERNAL_DIR / "MANIFEST.json").is_file() else 0)
    assert not any(p.track.startswith("pdf") for p in parts)
    # primary tracks are recorded first
    priorities = [p.priority for p in parts]
    assert priorities == sorted(priorities)


@needs_corpus
def test_partition_inputs_match_the_case_rows() -> None:
    parts = {p.partition_id: p for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, None)}
    s = next(p for p in parts.values() if p.case_id.startswith("S-"))
    assert [i.name for i in s.inputs] == ["refs.bib", "actual.bbl"]
    assert s.style is not None and ":" not in s.style
    k = next(p for p in parts.values() if p.track == "tex")
    assert [i.name for i in k.inputs] == ["main.tex", "refs.bib", "main.bbl"]
    for p in parts.values():
        assert "expected.bbl" not in [i.name for i in p.inputs]
    x = [p for p in parts.values() if p.suite == "X"]
    if x:
        assert {p.licence for p in x} == {"CC-BY-4.0"} and {p.split for p in x} == {"external"}


@needs_corpus
def test_pdf_tracks_come_from_the_deposit_manifest(tmp_path: Path) -> None:
    pdf_dir = tmp_path / "corpus-v1" / "pdf"
    pdf_dir.mkdir(parents=True)
    files = {
        "pdf/R-dev-001.ieeetran.pdf": "a" * 64,
        "pdf/K-dev-002.pdf": "b" * 64,
        "pdf/unknown.pdf": "c" * 64,
    }
    (tmp_path / "corpus-v1" / "deposit-manifest.json").write_text(json.dumps({"files": files}))
    parts = {p.partition_id: p for p in plan_partitions(CORPUS_DIR, None, pdf_dir)}
    assert parts["R-dev-001.pdf-ieeetran"].inputs[0].sha256 == "a" * 64
    assert parts["K-dev-002.pdf"].inputs[0].source == "pdf:K-dev-002.pdf"
    assert parts["K-dev-002.pdf"].style is None
    assert not any(p.suite == "X" for p in parts.values())


@needs_corpus
def test_stage_inputs_checks_hashes(tmp_path: Path) -> None:
    part = next(
        p for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, None) if p.partition_id.startswith("SYN-")
    )
    paths = stage_inputs(
        part, tmp_path / "run", corpus_dir=CORPUS_DIR, external_dir=EXTERNAL_DIR, pdf_dir=None
    )
    assert [p.name for p in paths] == ["refs.bib"]
    assert sha256_hex(paths[0].read_bytes()) == part.inputs[0].sha256
    fake_corpus = tmp_path / "corpus"
    target = fake_corpus / part.inputs[0].source.split(":", 1)[1]
    target.parent.mkdir(parents=True)
    target.write_bytes(b"@misc{x}\n")
    with pytest.raises(InputIntegrityError):
        stage_inputs(part, tmp_path / "run2", corpus_dir=fake_corpus, external_dir=EXTERNAL_DIR, pdf_dir=None)
    with pytest.raises(InputIntegrityError):
        stage_inputs(
            part, tmp_path / "run3", corpus_dir=tmp_path / "nowhere", external_dir=EXTERNAL_DIR, pdf_dir=None
        )


def _partition(style: str | None = None) -> Partition:
    from citeproof_bench.snapshots import InputFile

    return Partition(
        "K-x.tex", "K-x", "K", "dev", "tex", (InputFile("main.tex", "corpus:x", "0" * 64),), style=style
    )


def test_check_and_replay_arguments(tmp_path: Path) -> None:
    run, out = tmp_path / "in", tmp_path / "out"
    args = check_arguments(
        _partition("unsrt"),
        as_of="2026-12-15",
        settings=("a=1", "b=2"),
        run_dir=run,
        out_dir=out,
        self_check=True,
    )
    assert args[:2] == ["check", str(run / "main.tex")]
    assert "--self-check" in args and "--strict" not in args
    assert args[args.index("--style") + 1] == "unsrt"
    assert args[args.index("--project-root") + 1] == str(run)
    assert args[args.index("--fail-on") + 1] == "off"
    assert [args[i + 1] for i, a in enumerate(args) if a == "--set"] == ["a=1", "b=2"]
    replay = check_arguments(
        _partition(), as_of="2026-12-15", settings=(), run_dir=run, out_dir=out, snapshot="ab" * 32
    )
    assert replay[:4] == ["check", str(run / "main.tex"), "--replay", "ab" * 32]
    assert "--strict" in replay and "--style" not in replay and "--self-check" not in replay
    lenient = check_arguments(
        _partition(), as_of="2026-12-15", settings=(), run_dir=run, out_dir=out, snapshot="x", strict=False
    )
    assert "--strict" not in lenient


def test_profiles() -> None:
    assert PROFILES["public"].settings == PUBLIC_TRACK_SETTINGS
    assert all(s.endswith("=false") for s in PUBLIC_TRACK_SETTINGS)
    for name in PUBLIC_PROVIDERS:
        fill = PROFILES[f"a5-fill-{name}"]
        assert f"providers.{name}.enabled=false" in fill.settings
        assert set(PUBLIC_TRACK_SETTINGS) <= set(fill.settings)
        gap = PROFILES[f"a5-gap-{name}"]
        assert f"providers.{name}.max_requests_per_run=0" in gap.settings
        assert "providers.openalex.max_requests_per_run=0" in gap.settings
        assert len(gap.settings) == len(set(gap.settings))
        assert not any(s.startswith(f"providers.{name}.enabled") for s in gap.settings)
    a8 = PROFILES["a8-title-medium"]
    assert a8.applies(Partition("R.pdf-x", "R", "G", "dev", "pdf-ieeetran", ()))
    assert not a8.applies(Partition("R.bib", "R", "G", "dev", "bib", ()))
    planned = PROFILES["planned-providers"]
    assert not any("pubmed" in s for s in planned.settings)
    assert not planned.applies(Partition("K.tex", "K", "K", "dev", "tex", ()))
    parts = [
        Partition("R-1.bib", "R-1", "G", "dev", "bib", ()),
        Partition("R-2.bib", "R-2", "G", "test", "bib", ()),
        Partition("K-1.tex", "K-1", "K", "dev", "tex", ()),
    ]
    public = PROFILES["public"]
    assert [p.partition_id for p in select_partitions(parts, public, splits=["dev"])] == [
        "R-1.bib",
        "K-1.tex",
    ]
    assert [p.partition_id for p in select_partitions(parts, public, suites=["K"])] == ["K-1.tex"]
    assert [p.partition_id for p in select_partitions(parts, public, ids=["R-2"])] == ["R-2.bib"]
    assert [p.partition_id for p in select_partitions(parts, public, tracks=["tex"])] == ["K-1.tex"]


EVIDENCE: dict[str, Any] = {
    "evidence": [
        {"kind": "http", "provider": "crossref", "outcome": "found", "unavailable_reason": None},
        {"kind": "http", "provider": "crossref", "outcome": "not_found", "unavailable_reason": None},
        {
            "kind": "http",
            "provider": "openalex",
            "outcome": "unavailable",
            "unavailable_reason": "rate_limited",
        },
        {
            "kind": "http",
            "provider": "openalex",
            "outcome": "unavailable",
            "unavailable_reason": "budget_exhausted",
        },
        {
            "kind": "http",
            "provider": "dblp",
            "outcome": "unavailable",
            "unavailable_reason": "privacy_blocked",
        },
        {"kind": "render", "provider": "bibtex", "outcome": "found", "unavailable_reason": None},
    ]
}


def test_provider_counts_and_table() -> None:
    counts = provider_counts(EVIDENCE)
    assert list(counts) == ["crossref", "dblp", "openalex"]
    assert counts["crossref"] == {"found": 1, "not_found": 1, "unavailable": 0, "not_sent": 0, "reasons": {}}
    assert counts["openalex"]["unavailable"] == 2
    assert counts["openalex"]["reasons"] == {"budget_exhausted": 1, "rate_limited": 1}
    assert counts["dblp"]["not_sent"] == 1 and counts["dblp"]["unavailable"] == 0
    total = merge_counts([counts, counts])
    assert total["crossref"]["found"] == 2 and total["openalex"]["reasons"]["rate_limited"] == 2
    table = availability_table(total)
    assert "| openalex | 0 | 0 | 4 | 0 | budget_exhausted 2, rate_limited 2 |" in table
    assert "| dblp | 0 | 0 | 0 | 2 | - |" in table


def test_env_fingerprint_is_order_free() -> None:
    a = env_fingerprint({"citeproof": "1", "packages": {"x": "1", "y": "2"}})
    b = env_fingerprint({"packages": {"y": "2", "x": "1"}, "citeproof": "1"})
    assert a == b and len(a) == 64
    assert a != env_fingerprint({"citeproof": "2", "packages": {"x": "1", "y": "2"}})


def _report(verdict: str = "VERIFIED", evidence_id: str = "e1") -> dict[str, Any]:
    return {
        "manifest": {"result_hash": evidence_id},
        "result": {
            "records": [
                {"record_id": "r0", "key": "k0", "logical_key": "key:k0"},
                {"record_id": "r1", "key": "k1"},
            ],
            "verifications": [
                {"record_id": "r1", "verdict": "UNRESOLVED", "best_match": None},
                {
                    "record_id": "r0",
                    "verdict": verdict,
                    "best_match": {
                        "candidate_id": "crossref:10.1/x",
                        "decision": "match",
                        "evidence": [evidence_id],
                    },
                },
            ],
            "corrections": [
                {
                    "diffs": [
                        {
                            "logical_key": "key:k0",
                            "field": "year",
                            "op": "change",
                            "before": "1",
                            "after": "2",
                            "evidence": [evidence_id],
                        }
                    ]
                }
            ],
            "issues": [
                {
                    "rule_id": "CP-META-001",
                    "fingerprints": {"citeproofIdentity/v1": "i", "citeproofValue/v1": "v"},
                    "evidence": [evidence_id],
                }
            ],
        },
    }


def test_semantic_projection_ignores_evidence_ids() -> None:
    a = semantic_projection(_report(evidence_id="e1"))
    b = semantic_projection(_report(evidence_id="e2"))
    assert a == b
    assert a["verifications"] == [
        ["k1", "UNRESOLVED", None, None],
        ["key:k0", "VERIFIED", "crossref:10.1/x", "match"],
    ]
    assert a["diffs"] == [["key:k0", "year", "change", "1", "2"]]
    assert a["issues"] == [["CP-META-001", "i", "v"]]
    c = semantic_projection(_report(verdict="METADATA_MISMATCH"))
    assert first_difference(a, c) == "$.verifications[1][1]"
    assert first_difference(a, b) is None


def test_first_difference_shapes() -> None:
    assert first_difference({"a": 1}, {"a": 1, "b": 2}) == "$.b"
    assert first_difference([1, 2], [1]) == "$[1]"
    assert first_difference({"a": [1]}, {"a": "1"}) == "$.a"
    assert first_difference(None, None) is None


def test_exchange_summary_separates_sent_and_held_back(exchange_factory: Any, bundle_factory: Any) -> None:
    from citeproof_bench.snapshots import exchange_summary, merge_exchange_summaries, wire_table

    from citeproof.model.enums import UnavailableReason

    ok = exchange_factory("openalex", "a", b"{}")
    limited = exchange_factory("openalex", "b", b"", status=429)
    held_ex, _ = exchange_factory("openalex", "c", None, status=None, error=UnavailableReason.RATE_LIMITED)
    held = (held_ex.model_copy(update={"attempts": 0}), None)
    cached_ex, body = exchange_factory("crossref", "d", b"[]")
    cached = (cached_ex.model_copy(update={"from_cache": True}), body)
    summary = exchange_summary(bundle_factory([ok, limited, held, cached]))
    assert summary["openalex"] == {
        "from_cache": 0,
        "held_back": 1,
        "outcomes": {"http_200": 1, "http_429": 1, "rate_limited": 1},
        "sent": 2,
    }
    assert summary["crossref"]["from_cache"] == 1 and summary["crossref"]["sent"] == 0
    total = merge_exchange_summaries([summary, summary])
    assert total["openalex"]["held_back"] == 2
    assert "| openalex | 4 | 2 | 0 | http_200 2, http_429 2, rate_limited 2 |" in wire_table(total)


def test_fill_sources_prefer_the_dedicated_recordings(tmp_path: Path) -> None:
    dep = Deposit(tmp_path)
    paths = {
        "public": dep.recorded_bundle("public", "A.bib"),
        "gap": dep.recorded_bundle("a5-gap-crossref", "B.bib"),
        "fill": dep.recorded_bundle("a5-fill-crossref", "C.bib"),
        "other": dep.recorded_bundle("a5-fill-dblp", "A.bib"),
    }
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    order = fill_sources(dep, "crossref")
    assert order[:2] == [paths["fill"], paths["gap"]]
    assert sorted(order[2:]) == sorted([paths["public"], paths["other"]])
    assert len(order) == len(set(order)) == 4
