"""Paste-track partitions (EVALUATION.md section 2.17): planning, staging, seeding and the dry
plan's request accounting. No network: the dry plan itself runs only from the command line."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from citeproof_bench.gold import GoldFields, GoldPasteDocument, GoldPasteEntry, dumps_lines
from citeproof_bench.score.items import track_family
from citeproof_bench.snapshots import (
    CORPUS_DIR,
    TRACKS,
    DryPlan,
    Partition,
    _request_kind,
    paste_family,
    plan_partitions,
    seed_partition_ids,
    stage_inputs,
)

needs_corpus = pytest.mark.skipif(
    not (CORPUS_DIR / "gold" / "cases.jsonl").is_file(), reason="the corpus has not been built"
)


def _paste_dir(tmp: Path) -> Path:
    root = tmp / "paste"
    data = b"Smith, J. (2019). A title. Journal, 1(2), 3-4.\n"
    (root / "cases" / "R-dev-001").mkdir(parents=True)
    (root / "cases" / "R-dev-001" / "paste-apa7.txt").write_bytes(data)
    entry = GoldPasteEntry(
        order=1,
        key="k",
        label=None,
        start=0,
        end=len(data) - 1,
        line=1,
        end_line=1,
        fields=GoldFields(title="A title", entry_type="article"),
        style="apa7",
        noise="clean",
        doi_input=False,
    )
    docs = [
        GoldPasteDocument(
            document_id=f"{case}.paste-apa7",
            case_id=case,
            split="dev",
            track="paste",
            style="apa7",
            noise="clean",
            layout="list",
            file="paste-apa7.txt",
            sha256=hashlib.sha256(data).hexdigest(),
            encoding="utf-8",
            numbered=False,
            entries=(entry,),
            generator="paste@1.0",
            seed=1,
        )
        for case in ("R-dev-001", "R-dev-999")  # the second case is not in the corpus
    ]
    (root / "gold").mkdir()
    (root / "gold" / "paste.jsonl").write_bytes(dumps_lines(docs))
    return root


def test_track_families() -> None:
    assert {"paste", "docx"} <= set(TRACKS)
    assert paste_family("paste-apa7-pdfcopy") == "paste"
    assert paste_family("docx-ieee") == "docx"
    assert paste_family("bib") is None and paste_family("pdf-ieeetran") is None
    assert track_family("paste-mla9-essay") == "paste" and track_family("bbl-plainnat") == "bbl"


@needs_corpus
def test_paste_partitions_are_planned_from_the_paste_gold(tmp_path: Path) -> None:
    root = _paste_dir(tmp_path)
    base = plan_partitions(CORPUS_DIR, None, None, None)
    parts = plan_partitions(CORPUS_DIR, None, None, root)
    added = [p for p in parts if p not in base]
    assert [p.partition_id for p in added] == ["R-dev-001.paste-apa7"]
    p = added[0]
    assert (p.track, p.split, p.suite) == ("paste-apa7", "dev", "G")
    assert p.inputs[0].source == "paste:cases/R-dev-001/paste-apa7.txt"
    assert parts[-1] == p  # recorded after every corpus track
    staged = stage_inputs(
        p, tmp_path / "stage", corpus_dir=CORPUS_DIR, external_dir=CORPUS_DIR, pdf_dir=None, paste_dir=root
    )
    assert [s.name for s in staged] == ["paste-apa7.txt"]


def test_paste_partitions_are_seeded_by_their_case_tracks() -> None:
    p = Partition("R-dev-001.docx-ieee", "R-dev-001", "G", "dev", "docx-ieee", ())
    assert seed_partition_ids(p) == [
        "R-dev-001.docx-ieee",
        "R-dev-001.bib",
        "R-dev-001.bbl-ieeetran",
        "R-dev-001.bbl-plainnat",
        "R-dev-001.pdf-ieeetran",
        "R-dev-001.pdf-plainnat",
    ]
    bib = Partition("R-dev-001.bib", "R-dev-001", "G", "dev", "bib", ())
    assert seed_partition_ids(bib) == ["R-dev-001.bib"]


def test_request_kinds_and_openalex_pricing() -> None:
    assert _request_kind("openalex", "https://api.openalex.org/works?filter=title.search:x") == "list"
    assert _request_kind("openalex", "https://api.openalex.org/works/doi:10.1/x") == "singleton"
    assert _request_kind("doi_ra", "https://doi.org/ra/10.1000") == "doi_ra"
    assert DryPlan().jsonable()["openalex_cost_usd_lower_bound"] == "0.000"
    plan = DryPlan(missing={}, budget_held={})
    search = "https://api.openalex.org/works?filter=title.search:x"
    evidence = {
        "evidence": [
            {
                "kind": "http",
                "outcome": "unavailable",
                "unavailable_reason": "offline",
                "provider": "openalex",
                "request_fingerprint": "a",
                "sanitized_url": search,
            },
            {
                "kind": "http",
                "outcome": "unavailable",
                "unavailable_reason": "offline",
                "provider": "openalex",
                "request_fingerprint": "a",
                "sanitized_url": search,
            },
            {
                "kind": "http",
                "outcome": "unavailable",
                "unavailable_reason": "offline",
                "provider": "crossref",
                "request_fingerprint": "b",
                "sanitized_url": "https://api.crossref.org/works?query.bibliographic=x",
            },
            {"kind": "http", "outcome": "ok", "provider": "crossref", "request_fingerprint": "c"},
            {
                "kind": "http",
                "outcome": "unavailable",
                "unavailable_reason": "budget_exhausted",
                "provider": "openalex",
                "request_fingerprint": "d",
            },
        ]
    }
    plan.add_evidence(evidence)
    plan.add_evidence(evidence)  # the same request in another partition counts once
    out = plan.jsonable()
    assert out["new_requests_lower_bound"]["per_provider"] == {"crossref": 1, "openalex": 1}
    assert out["new_requests_lower_bound"]["per_kind"]["crossref"] == {"search": 1}
    assert out["openalex_list_requests"] == 1 and out["openalex_cost_usd_lower_bound"] == "0.001"
    assert out["budget_held_requests"] == {"openalex": 1}
