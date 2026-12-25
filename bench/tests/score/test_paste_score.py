"""Paste-track scoring (EVALUATION.md section 2.17) on hand-made outcomes.

Alignment of records with pasted entries (merges and splits), the E1/E2/E4/E7 counts, an
unaligned accused fragment counted as a false accusation, a harmful corrected-list change, the
docx parity and the paste gate, including T-P11 against a baseline report.
"""

from __future__ import annotations

from typing import Any

from citeproof_bench.report import gate_failures, paste_targets
from citeproof_bench.score.common import GoldSet, Projection, align_paste_records, project_report
from citeproof_bench.score.extraction import paste_document_scores, paste_field_equal, paste_reading
from citeproof_bench.score.items import paste_items
from citeproof_bench.score.paste import harmful_patch, paste_rows

CASE = "R-dev-900"
DOC = f"{CASE}.paste-apa7"

TITLES = {
    "k1": "Strong gravitational lensing by a charged black hole",
    "k2": "Quantum annealing of invented lattice gauges",
    "k3": "A quantitative modulus of continuity for the two phase Stefan problem",
}


def _entry(order: int, key: str, line: int, end_line: int, **fields: Any) -> dict[str, Any]:
    return {
        "order": order,
        "key": key,
        "label": None,
        "start": 0,
        "end": 1,
        "line": line,
        "end_line": end_line,
        "fields": {
            "title": TITLES[key],
            "authors": [{"family": "Smith", "initials": "J.", "literal": False}],
            "year": 2019,
            "doi": fields.get("doi"),
            "entry_type": "article",
        },
        "style": "apa7",
        "noise": "clean",
        "doi_input": fields.get("doi") is not None,
        "damaged": fields.get("damaged"),
    }


def _gold() -> GoldSet:
    g = GoldSet()
    for key, cls, suite in (
        ("k1", "genuine_clean", "G"),
        ("k2", "fabricated", "F"),
        ("k3", "genuine_clean", "G"),
    ):
        g.references[(CASE, key)] = {
            "case_id": CASE,
            "key": key,
            "gold_class": cls,
            "suite": suite,
            "split": "dev",
            "gold_work": None if cls == "fabricated" else {"doi": f"10.1000/{key}"},
            "gold_fields": {"title": TITLES[key], "year": 2019, "doi": f"10.1000/{key}"},
            "detectable_by_design": cls == "fabricated",
        }
    g.paste[DOC] = {
        "document_id": DOC,
        "case_id": CASE,
        "split": "dev",
        "track": "paste",
        "style": "apa7",
        "noise": "clean",
        "layout": "list",
        "numbered": False,
        "entries": [
            _entry(1, "k1", 1, 1, doi="10.1000/k1"),
            _entry(2, "k2", 3, 3, doi="10.1000/k2"),
            _entry(3, "k3", 5, 6),
        ],
    }
    return g


def _record(
    rid: str, line: int, end_line: int, title: str, *, tier: str = "readable", **fields: Any
) -> dict[str, Any]:
    text_fields = {"title": [title, "high"], "author": ["Smith, J.", "high"], "year": ["2019", "high"]}
    for k, v in fields.items():
        text_fields[k] = v
    return {
        "record_id": rid,
        "ordinal": line,
        "title": title,
        "raw": title,
        "text": {"line": line, "end_line": end_line, "read_tier": tier, "fields": text_fields, "label": None},
    }


def _verif(
    rid: str, verdict: str, *, tier: str = "readable", high: bool = True, doi: str | None = None
) -> dict[str, Any]:
    return {
        "record_id": rid,
        "verdict": verdict,
        "read_tier": tier,
        "identity_fields_high": high,
        "link_tokens": [f"doi:{doi}"] if doi else [],
        "coverage": [],
    }


def _projection(
    records: list[dict[str, Any]], verifs: list[dict[str, Any]], reflist: list[dict[str, Any]]
) -> Projection:
    data = {"records": records, "verifications": verifs, "reflist": reflist, "snapshot_id": "s"}
    return Projection(DOC, CASE, "R", "dev", "paste-apa7", None, 0, data)


def _split_case() -> Projection:
    """k3 printed on lines 5-6 is read as two records; the second, a fragment, is accused."""
    records = [
        _record("r1", 1, 1, TITLES["k1"], doi=["10.1000/k1", "high"]),
        _record("r2", 3, 3, TITLES["k2"], doi=["10.1000/k2", "high"]),
        _record("r3", 5, 5, TITLES["k3"]),
        _record("r4", 6, 6, "Stefan problem", tier="identifier_only"),
    ]
    verifs = [
        _verif("r1", "VERIFIED_WITH_CORRECTIONS", doi="10.1000/k1"),
        _verif("r2", "LIKELY_FABRICATED"),
        _verif("r3", "VERIFIED", doi="10.1000/k3"),
        _verif("r4", "LIKELY_FABRICATED", tier="identifier_only", high=False),
    ]
    reflist = [
        {
            "record_id": "r1",
            "read_tier": "readable",
            "verdict": "VERIFIED_WITH_CORRECTIONS",
            "changes": [
                {
                    "field": "year",
                    "op": "replace",
                    "before": "2019",
                    "after": "2020",
                    "applied": True,
                    "review": False,
                },
                {
                    "field": "title",
                    "op": "replace",
                    "before": "x",
                    "after": TITLES["k1"],
                    "applied": False,
                    "review": True,
                },
            ],
        },
        {
            "record_id": "r3",
            "read_tier": "readable",
            "verdict": "VERIFIED",
            "changes": [
                {
                    "field": "doi",
                    "op": "add",
                    "before": None,
                    "after": "10.1000/k3",
                    "applied": True,
                    "review": True,
                }
            ],
        },
    ]
    return _projection(records, verifs, reflist)


# ---------------------------------------------------------------------------------- alignment


def test_alignment_with_a_split_entry_keeps_the_fragment_unaligned() -> None:
    p = _split_case()
    m = align_paste_records(p.data["records"], _gold().paste[DOC]["entries"])
    assert m == {"r1": "k1", "r2": "k2", "r3": "k3"}


def test_alignment_with_a_merged_entry() -> None:
    entries = _gold().paste[DOC]["entries"]
    merged = _record("m", 1, 3, f"{TITLES['k1']} {TITLES['k2']}")
    merged["raw"] = f"{TITLES['k1']}. {TITLES['k2']}."
    m = align_paste_records([merged, _record("r3", 5, 6, TITLES["k3"])], entries)
    assert m["r3"] == "k3"
    assert list(m.values()).count("k1") + list(m.values()).count("k2") == 1
    scores = paste_document_scores(_gold().paste[DOC], [merged, _record("r3", 5, 6, TITLES["k3"])], m)
    assert scores["merged"] == 1 and scores["merged_readable"] == 1
    assert scores["count_exact"] is False


def test_alignment_needs_overlapping_spans_and_breaks_ties_by_exact_span() -> None:
    entries = _gold().paste[DOC]["entries"]
    far = _record("x", 9, 9, TITLES["k1"])
    assert align_paste_records([far], entries) == {}
    # two records with the same title text: the one with k3's exact span wins
    a = _record("a", 5, 5, TITLES["k3"])
    b = _record("b", 5, 6, TITLES["k3"])
    assert align_paste_records([a, b], entries) == {"b": "k3"}


# ---------------------------------------------------------------------------------- E-metrics


def test_document_scores_strict_lenient_fragments_and_silent_doi() -> None:
    p = _split_case()
    doc = _gold().paste[DOC]
    m = align_paste_records(p.data["records"], doc["entries"])
    sc = paste_document_scores(doc, p.data["records"], m)
    assert (sc["entries"], sc["records"], sc["strict"], sc["lenient"], sc["fragments"]) == (3, 4, 2, 3, 1)
    assert sc["silent_doi"] == []
    wrong = _record("r1", 1, 1, TITLES["k1"], doi=["10.1000/k9", "high"])
    sc2 = paste_document_scores(doc, [wrong], {"r1": "k1"})
    assert sc2["silent_doi"] == ["k1"] and sc2["core_wrong"] == ["k1"]
    assert sc2["asserted"]["doi"] == [1, 1]
    # a DOI read where none is printed is a silent error too
    sc3 = paste_document_scores(
        doc, [_record("r3", 5, 6, TITLES["k3"], doi=["10.1000/k3", "high"])], {"r3": "k3"}
    )
    assert sc3["silent_doi"] == ["k3"]


def test_author_rule_accepts_et_al_and_long_prefixes() -> None:
    reading = paste_reading({"author": ["Chen, Y.-K. and others", "high"], "year": ["2021a", "high"]})
    assert reading["authors"][0] == ("Chen, Y.-K.", "others")
    assert reading["year"] == (2021, "high")
    gold = ("Chen", "Shen", "Alemi", "Torra")
    assert paste_field_equal("authors", reading["authors"][0], gold)
    assert not paste_field_equal("authors", ("Chen, Y.",), gold)
    assert paste_field_equal("authors", ("Chen", "Shen", "Alemi"), gold)
    assert not paste_field_equal("authors", ("Shen",), gold)


# ---------------------------------------------------------------------------------- scorer


def _rows() -> tuple[dict[tuple[str, str], Any], dict[str, Any]]:
    g = _gold()
    p = _split_case()
    items, unaligned = paste_items([p], g, {})
    rows, details = paste_rows("dev", "default", [p], g, items, unaligned)
    return {(r.stratum, r.metric): r for r in rows}, details


def test_unaligned_accused_fragment_is_a_false_accusation() -> None:
    rows, details = _rows()
    far = rows[("all", "far_with_unaligned")]
    assert (far.numerator, far.denominator) == (1, 3)  # k1 and k3 genuine, plus the fragment
    assert rows[("all", "far")].numerator == 0  # the aligned-only FAR does not see it
    assert rows[("unit=reference", "far_with_unaligned")].numerator == 1
    assert rows[("all", "unaligned_accusations")].numerator == 1
    assert rows[("all", "accusing_unreliable")].numerator == 1  # identifier_only, not readable
    assert [u["record_id"] for u in details["unaligned_accusations"]] == ["r4"]
    assert rows[("all", "accusations_any_class")].numerator == 2


def test_harmful_patch_and_patch_precision() -> None:
    rows, details = _rows()
    assert rows[("all", "harmful_patches")].numerator == 1
    pp = rows[("all", "patch_precision")]
    assert (pp.numerator, pp.denominator) == (1, 2)  # year 2019 -> 2020 is wrong; the DOI is right
    assert details["harmful_patches"] == [[DOC, "r1", "year"]]
    assert harmful_patch({"field": "year", "before": "2019", "after": "2020"}, None)


def test_segmentation_unreadable_and_fabricated_rows() -> None:
    rows, _ = _rows()
    seg = rows[("all", "segmentation_strict")]
    assert (seg.numerator, seg.denominator) == (2, 3)
    assert rows[("all", "segmentation_lenient")].numerator == 3
    assert rows[("all", "unreadable_rate")].numerator == 0
    assert rows[("all", "fabricated_recall")].numerator == 1
    assert rows[("style=apa7|noise=clean", "readable_core_wrong")].denominator == 3


def test_paste_items_keep_entries_without_a_record() -> None:
    g = _gold()
    p = _projection([_record("r1", 1, 1, TITLES["k1"])], [_verif("r1", "VERIFIED")], [])
    items, unaligned = paste_items([p], g, {})
    assert [(it.key, it.verdict) for it in items] == [("k1", "VERIFIED"), ("k2", None), ("k3", None)]
    assert unaligned == []
    rows, _ = paste_rows("dev", "default", [p], g, items, unaligned)
    by = {(r.stratum, r.metric): r for r in rows}
    assert by[("all", "unreadable_rate")].numerator == 2


def test_docx_parity() -> None:
    g = _gold()
    docx = dict(g.paste[DOC], document_id=f"{CASE}.docx-apa7", track="docx")
    g.paste[docx["document_id"]] = docx
    text = _split_case()
    word = Projection(
        f"{CASE}.docx-apa7",
        CASE,
        "R",
        "dev",
        "docx-apa7",
        None,
        0,
        dict(text.data, verifications=[dict(v, verdict="VERIFIED") for v in text.data["verifications"]]),
    )
    items, unaligned = paste_items([text, word], g, {})
    rows, _ = paste_rows("dev", "default", [text, word], g, items, unaligned)
    by = {(r.stratum, r.metric): r for r in rows}
    assert by[("noise=clean", "docx_parity")].denominator == 3
    assert by[("noise=clean", "docx_parity_mismatches")].numerator == 2  # r1 and r2 differ


def test_text_facts_are_projected_only_for_text_references() -> None:
    report = {
        "result": {
            "records": [
                {
                    "record_id": "a",
                    "source_format": "bibtex",
                    "fields": {"title": {"value": "T", "uncertainty": {"confidence": "exact"}}},
                },
                {
                    "record_id": "b",
                    "source_format": "text_reference",
                    "read_tier": "readable",
                    "location": {"line": 3, "end_line": 4},
                    "fields": {"title": {"value": "U", "uncertainty": {"confidence": "high"}}},
                },
            ],
            "verifications": [],
        },
        "manifest": {},
    }
    out = project_report(report, None)
    recs = {r["record_id"]: r for r in out["records"]}
    assert "text" not in recs["a"]
    assert recs["b"]["text"]["line"] == 3 and recs["b"]["text"]["fields"]["title"] == ["U", "high"]
    assert "reflist" not in out


# ---------------------------------------------------------------------------------- gate


TARGETS: dict[str, Any] = {
    "split": "test",
    "targets": [
        {
            "id": "T1",
            "title": "FAR",
            "level": "gate",
            "checks": [
                {
                    "suite": "GFCWH",
                    "stratum": "all",
                    "metric": "far",
                    "field": "numerator",
                    "op": "==",
                    "threshold": 0,
                }
            ],
        }
    ],
    "paste": {
        "splits": ["dev"],
        "targets": [
            {
                "id": "T-P1",
                "title": "no false accusation",
                "level": "gate",
                "checks": [
                    {
                        "suite": "P",
                        "stratum": "all",
                        "metric": "far_with_unaligned",
                        "field": "numerator",
                        "op": "==",
                        "threshold": 0,
                    }
                ],
            },
            {"id": "T-P11", "title": "unchanged", "level": "gate", "baseline_targets": ["T1"], "checks": []},
        ],
    },
}


def _metric(suite: str, split: str, metric: str, num: int, den: int) -> dict[str, Any]:
    return {
        "suite": suite,
        "split": split,
        "stratum": "all",
        "variant": "default",
        "metric": metric,
        "numerator": num,
        "denominator": den,
        "value": str(num / den),
        "ci95": [None, None],
    }


def test_paste_gate_and_baseline_comparison() -> None:
    bib = _metric("GFCWH", "test", "far", 0, 100)
    metrics = [_metric("P", "dev", "far_with_unaligned", 1, 3), bib]
    rows = {r["target_id"]: r for r in paste_targets(TARGETS, metrics, baseline=[bib])}
    assert rows["T-P1"]["status"] == "miss" and rows["T-P1"]["split"] == "dev"
    assert rows["T-P11"]["status"] == "pass"
    changed = dict(bib, numerator=1, value="0.01")
    assert {r["target_id"]: r["status"] for r in paste_targets(TARGETS, metrics, baseline=[changed])}[
        "T-P11"
    ] == "miss"
    assert {r["target_id"]: r["status"] for r in paste_targets(TARGETS, metrics)}["T-P11"] == "not_measured"
    report = {"metrics": metrics}
    assert [f["target_id"] for f in gate_failures(report, "paste", TARGETS, baseline=[bib])] == ["T-P1"]


def test_committed_targets_v3_have_the_paste_section() -> None:
    from citeproof_bench.report import load_targets

    t = load_targets()
    assert t["version"] == 3
    assert [x["id"] for x in t["targets"]] == [f"T{i}" for i in range(1, 29)]
    assert [x["id"] for x in t["paste"]["targets"]] == [f"T-P{i}" for i in range(1, 15)]
    levels = {x["id"]: x["level"] for x in t["paste"]["targets"]}
    assert levels["T-P12"] == "tracked"
    assert all(levels[f"T-P{i}"] == "gate" for i in (*range(1, 12), 13, 14))
    assert t["paste"]["targets"][10]["baseline_targets"] == ["T1", "T2", "T3", "T4", "T5", "T6"]


# ---------------------------------------------------------------------- gold rules printed-doi@3, @4


def test_printed_doi_rule_3_strips_a_resolver_url_from_the_gold() -> None:
    from citeproof_bench.score.extraction import PRINTED_DOI_RULE, printed_doi_gold

    assert PRINTED_DOI_RULE == "printed-doi@4"
    assert printed_doi_gold("https://doi.org/10.1109/tip.2004.840685") == "10.1109/tip.2004.840685"
    assert printed_doi_gold("http://dx.doi.org/10.1000/x") == "10.1000/x"
    assert printed_doi_gold("doi: 10.1000/x") == "10.1000/x"
    assert printed_doi_gold("10.1000/x") == "10.1000/x"
    assert printed_doi_gold(None) is None and printed_doi_gold("") is None
    # only a resolver in front of a DOI is removed
    assert printed_doi_gold("https://example.org/10.1000/x") == "https://example.org/10.1000/x"


def test_printed_doi_rule_4_strips_www_and_schemeless_resolvers_and_decodes_the_slash() -> None:
    from citeproof_bench.generators.paste import bare_doi
    from citeproof_bench.score.extraction import printed_doi_gold

    for printed in (
        "https://www.doi.org/10.9999/ab.12",
        "doi.org/10.9999/ab.12",
        "www.doi.org/10.9999/ab.12",
        "10.9999%2Fab.12",
        "https://doi.org/10.9999%2fab.12",
    ):
        assert printed_doi_gold(printed) == "10.9999/ab.12", printed
        assert bare_doi(printed) == "10.9999/ab.12", printed
    # the generator and the scorer apply the same rule; nothing else is touched
    assert bare_doi("https://example.org/10.9999%2Fx") == "https://example.org/10.9999%2Fx"
    assert printed_doi_gold("notadoi%2Fx") == "notadoi%2Fx"


def test_a_gold_doi_kept_as_resolver_url_scores_the_bare_doi_reading_as_right() -> None:
    """A build written under printed-doi@2 kept the URL of a ``doi`` field that held one; the
    reader's bare DOI is the printed DOI, so it is neither a silent DOI error nor core-wrong."""
    doc = _gold().paste[DOC]
    doc["entries"][0]["fields"]["doi"] = "https://doi.org/10.1000/k1"
    rec = _record("r1", 1, 1, TITLES["k1"], doi=["10.1000/k1", "high"])
    sc = paste_document_scores(doc, [rec], {"r1": "k1"})
    assert sc["silent_doi"] == [] and sc["core_wrong"] == []
    assert sc["fields"]["doi"][0] == 1 and sc["asserted"]["doi"] == [0, 1]
    # a different DOI is still a silent error
    bad = _record("r1", 1, 1, TITLES["k1"], doi=["10.1000/k9", "high"])
    assert paste_document_scores(doc, [bad], {"r1": "k1"})["silent_doi"] == ["k1"]


# ------------------------------------------------------------------------- paste-diagnose


def test_paste_diagnosis_lists_every_miss_with_the_scorers_definitions(tmp_path: Any) -> None:
    from citeproof_bench.score.paste_diag import diagnose_projections, write

    p = _split_case()
    # k1 read with a wrong year at high confidence: core wrong (T-P4)
    p.data["records"][0]["text"]["fields"]["year"] = ["2018", "high"]
    result = diagnose_projections([p], _gold(), {})
    (cell,) = result["cells"]
    assert (cell["split"], cell["style"], cell["noise"]) == ("dev", "apa7", "clean")
    assert cell["refs"] == 3 and cell["readable"] == 3 and cell["unreadable"] == 0
    assert cell["core_wrong"] == 1 and cell["accused_genuine"] == 0
    assert cell["unaligned_integrity"] == 1  # the accused fragment
    assert cell["patches"] == 2
    (core,) = result["core_wrong"]
    assert core["key"] == "k1" and core["diff"] == [
        {"confidence": "high", "field": "year", "gold": 2019, "read": 2018}
    ]
    assert [a["verdict"] for a in result["accusing"]] == ["LIKELY_FABRICATED"]
    assert result["accusing"][0]["key"] is None  # an unaligned record
    assert {h["field"] for h in result["harmful_patches"]} == {"year"}
    write(result, tmp_path / "d")
    names = sorted(x.name for x in (tmp_path / "d").iterdir())
    assert names == [
        "accusing.jsonl",
        "authors-strict.jsonl",
        "basis-wrong.jsonl",
        "core-wrong.jsonl",
        "harmful-patches.jsonl",
        "harmful-suggestions.jsonl",
        "summary.json",
        "tables.md",
        "unreadable.jsonl",
        "wrong-links.jsonl",
    ]
    assert "core wrong (T-P4)" in (tmp_path / "d" / "tables.md").read_text(encoding="utf-8")


def test_measure_summary_marks_every_internal_target(tmp_path: Any) -> None:
    import json

    from citeproof_bench.devtools.measure_summary import evaluate, summary_markdown

    cells = [
        {
            "split": "dev",
            "style": "apa7",
            "noise": "clean",
            "refs": 100,
            "readable": 90,
            "unreadable": 4,
            "core_wrong": 0,
            "silent_doi": 0,
            "integrity_genuine": 0,
            "accused_genuine": 0,
            "accusing_unreliable": 0,
            "merged_readable": 0,
            "false_mm_clean": 0,
            "patches_harmful": 0,
            "unaligned_integrity": 0,
        },
        {
            "split": "dev",
            "style": "ieee",
            "noise": "clean",
            "refs": 100,
            "readable": 80,
            "unreadable": 6,
            "core_wrong": 1,
            "silent_doi": 0,
            "integrity_genuine": 1,
            "accused_genuine": 0,
            "accusing_unreliable": 0,
            "merged_readable": 0,
            "false_mm_clean": 0,
            "patches_harmful": 0,
            "unaligned_integrity": 0,
        },
    ]
    rows = dict(evaluate(cells, reader=False, group="style"))
    assert rows["apa7"]["T-P4"] == (True, "0/90") and rows["apa7"]["T-P7"] == (True, "4/100")
    assert rows["ieee"]["T-P4"] == (False, "1/80") and rows["ieee"]["T-P7"] == (False, "6/100")
    assert rows["ieee"]["T-P13"] == (False, "1") and rows["all"]["T-P13"] == (False, "1")
    d = tmp_path / "v1-diag"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"cells": cells, "partitions": 2, "failed_partitions": []}))
    s = tmp_path / "stress"
    s.mkdir()
    (s / "cells.json").write_text(
        json.dumps(
            [
                {
                    "part": "stress-tune",
                    "style": "nature",
                    "noise": "clean",
                    "entries": 40,
                    "readable": 30,
                    "unreadable_all": 1,
                    "core_wrong": 0,
                    "silent_doi": 0,
                    "merged_readable": 0,
                }
            ]
        )
    )
    text = summary_markdown([("v1", d)], s, None)
    assert "| v1 | PASS 0 | FAIL 1 (1 styles, 1 noises fail)" in text
    # the later paste targets (ACC-gen, SUG, LINK, T-P4b, T-P4s): not on stress sets
    row = "| stress-tune | - | - | - | PASS 0 | PASS 0 | - | - | - | - | - | - | PASS 0/30 | - | - | PASS 1/40 |"  # noqa: E501
    assert row in text
    # the failing style x noise cells are listed
    assert "- T-P4: ieee/clean 1/80" in text and "- T-P13: ieee/clean 1" in text


def test_measure_summary_t_p14_real_sets_and_grammars(tmp_path: Any) -> None:
    import json

    from citeproof_bench.devtools.measure_summary import evaluate, main

    base = {"split": "dev", "noise": "clean", "refs": 10, "readable": 9, "unreadable": 0, "core_wrong": 0}
    cells = [
        {**base, "style": "real-a", "accusing_gen": 0, "false_mm_clean": 1},
        {**base, "style": "real-b", "noise": "nodoi", "accusing_gen": 0, "false_mm_clean": 0},
    ]
    rows = dict(evaluate(cells, reader=False, group="style"))
    assert rows["real-a"]["T-P14"] == (False, "1") and rows["real-b"]["T-P14"] == (True, "0")
    assert rows["all"]["ACC-gen"] == (True, "0")
    d = tmp_path / "rd2-diag"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"cells": cells, "partitions": 2, "failed_partitions": []}))
    r = tmp_path / "reader"
    r.mkdir()
    (r / "summary.json").write_text(
        json.dumps(
            {
                "counts": {
                    "all": {"strings": 20, "unreadable_all": 1, "readable_with_record": 18, "core_wrong": 0},
                    "pub-a": {
                        "strings": 20,
                        "unreadable_all": 1,
                        "readable_with_record": 18,
                        "core_wrong": 0,
                    },
                },
                "grammars": {"all": {"apa": 3, "vancouver": 1}, "pub-a": {"apa": 3, "vancouver": 1}},
            }
        )
    )
    out = tmp_path / "summary.md"
    assert main(["--out", str(out), "--diag", f"real-dev-2={d}", "--real-set", "real-dev-2",
                 "--real-dev", f"real-dev-2={r}"]) == 0  # fmt: skip
    text = out.read_text(encoding="utf-8")
    assert "are upper bounds" in text
    assert "| real-dev-2 (reader) |" in text
    assert (
        "4 lists: apa 3 (75.0%), vancouver 1 (25.0%)" in text and "| pub-a | 4 | apa 3, vancouver 1 |" in text
    )
    assert "- T-P14: real-a/clean 1" in text


def test_read_back_takes_the_whole_joined_token() -> None:
    from citeproof_bench.score.paste import read_back

    before = "Quantum Information and Computation 12, 7&8 (2012), 575-588."
    after = "Quantum Information and Computation 12, 7&12 (2012), 575-588."
    assert read_back("volume", "12", after, before) == "7&12"
    assert read_back("number", "12", "J 11/12(3), 1-5.", "J 11/13(3), 1-5.") == "11/12"


def test_a_change_that_removes_another_gold_value_is_harmful() -> None:
    from citeproof_bench.score.paste import lost_gold_values

    gold = {"volume": "30", "issue": "7", "pages": "105", "year": "2019"}
    text = "Nucl. Sci. Tech. 30, 105 (2019)."
    assert lost_gold_values("number", gold, text, "Nucl. Sci. Tech. 30, 7 (2019).") == ["pages"]
    # the changed field itself is judged by its read-back value, not here
    assert lost_gold_values("pages", gold, text, "Nucl. Sci. Tech. 30, 104 (2019).") == []
    # a value that was not printed is not lost
    assert lost_gold_values("volume", {"volume": "12", "issue": "3"}, "J 13, 1-5.", "J 12, 1-5.") == []


def test_read_back_stops_at_the_full_stop_after_a_page_range() -> None:
    from citeproof_bench.score.paste import read_back

    corrected = "Journal of Manufacturing, 27(6), 1299\u20131308. https://doi.org/10.9999/x"
    text = "Journal of Manufacturing, 27(6), 1307\u20131308. https://doi.org/10.9999/x"
    assert read_back("pages", "1299\u20131308", corrected, text) == "1299\u20131308"


# --------------------------------------------------------- scoring rules of the later targets


def test_a_change_on_a_merged_record_is_harmful_even_when_it_matches_one_entry() -> None:
    """``paste-merged-patch@1``: a record spanning k1 and k2 whose DOI is rewritten to k1's
    DOI destroys k2's printed DOI; the change is harmful whatever entry it aligned with."""
    g = _gold()
    merged = _record("m", 1, 3, f"{TITLES['k1']} {TITLES['k2']}", doi=["10.1000/k2", "high"])
    merged["raw"] = f"{TITLES['k1']}. {TITLES['k2']}. https://doi.org/10.1000/k2"
    reflist = [
        {
            "record_id": "m",
            "read_tier": "readable",
            "verdict": "ID_POINTS_ELSEWHERE",
            "text": merged["raw"],
            "corrected": f"{TITLES['k1']}. {TITLES['k2']}. https://doi.org/10.1000/k1",
            "changes": [
                {
                    "field": "doi",
                    "op": "replace",
                    "before": "10.1000/k2",
                    "after": "10.1000/k1",
                    "applied": True,
                    "review": False,
                }
            ],
        }
    ]
    p = _projection([merged], [_verif("m", "ID_POINTS_ELSEWHERE")], reflist)
    items, unaligned = paste_items([p], g, {})
    rows, details = paste_rows("dev", "default", [p], g, items, unaligned)
    by = {(r.stratum, r.metric): r for r in rows}
    assert by[("all", "harmful_patches")].numerator == 1
    assert details["harmful_patches"] == [[DOC, "m", "doi"]]


def test_accusing_gen_counts_aligned_genuine_and_unaligned_records() -> None:
    """``paste-accusing-gen@1`` (T-P14): any accusing verdict or METADATA_MISMATCH on a genuine
    reference the gold does not accept, and any on a record no reference aligned with."""
    g = _gold()
    p = _split_case()
    p.data["verifications"][0]["verdict"] = "METADATA_MISMATCH"
    items, unaligned = paste_items([p], g, {})
    rows, _ = paste_rows("dev", "default", [p], g, items, unaligned)
    by = {(r.stratum, r.metric): r for r in rows}
    assert by[("all", "accusing_gen")].numerator == 2  # k1 (MM) and the fragment r4 (LF)
    # the fabricated k2 accused is not counted
    assert by[("all", "false_mm_genuine_clean")].numerator == 1


def test_gate_prints_each_empty_stratum_with_its_not_readable_share() -> None:
    from citeproof_bench.report import empty_stratum_lines

    target = {"split": "test", "checks": [{"empty_strata": ["style=ieee|noise=word"]}]}
    metrics = [
        _metric("P", "test", "unreadable_rate", 30, 38) | {"stratum": "style=ieee|noise=word"},
        _metric("P", "test", "identifier_only_rate", 8, 38) | {"stratum": "style=ieee|noise=word"},
    ]
    assert empty_stratum_lines(target, metrics) == [
        "     empty stratum style=ieee|noise=word: not read readable 38/38"
    ]
    assert empty_stratum_lines({"split": "test", "checks": [{}]}, metrics) == []
    # two checks of one target (T-P4 and T-P4s) naming the same stratum print it once
    twice = {"split": "test", "checks": [{"empty_strata": ["style=ieee|noise=word"]}] * 2}
    assert len(empty_stratum_lines(twice, metrics)) == 1


def test_paste_diagnosis_denominator_leaves_damaged_entries_out_and_counts_unaligned() -> None:
    from citeproof_bench.score.paste_diag import diagnose_projections

    g = _gold()
    g.paste[DOC]["entries"][2]["damaged"] = "ocr"
    result = diagnose_projections([_split_case()], g, {})
    (cell,) = result["cells"]
    # k3 is damaged: read readable, outside the T-P4 denominator, as the official scorer has it
    assert cell["readable"] == 2 and cell["damaged_readable"] == 1
    # the fragment r4 (identifier_only, LIKELY_FABRICATED): T-P2 and ACC-gen count it
    assert cell["accusing_unreliable"] == 1 and cell["accusing_gen"] == 1


def test_a_doi_suggested_for_a_reference_printed_without_one_is_judged_against_the_gold_work() -> None:
    from citeproof_bench.score.paste_diag import diagnose_projections

    def run(after: str, work: dict[str, Any] | None) -> dict[str, Any]:
        g = _gold()
        g.references[(CASE, "k3")]["gold_fields"]["doi"] = None
        g.references[(CASE, "k3")]["gold_work"] = work
        p = _split_case()
        p.data["reflist"][1]["changes"] = [
            {"field": "doi", "op": "add", "before": None, "after": after, "applied": False, "review": True}
        ]
        (cell,) = diagnose_projections([p], g, {})["cells"]
        return cell

    assert run("10.1000/k3", {"doi": "10.1000/k3"})["suggestions_wrong"] == 0
    assert run("10.1000/other", {"doi": "10.1000/k3"})["suggestions_wrong"] == 1
    cell = run("10.1000/other", {"dblp": "conf/x/Smith19"})
    assert cell["suggestions_wrong"] == 0 and cell["suggestions_doi_unknown"] == 1


def test_strict_author_rule_keeps_real_misreads_and_skips_gold_forms() -> None:
    from citeproof_bench.score.extraction import _strict_authors_wrong

    def g(family: str, initials: str = "", literal: bool = False) -> dict[str, object]:
        return {"family": family, "initials": initials, "literal": literal}

    # a family word moved into the given name is wrong
    assert _strict_authors_wrong(["Carter, Helen Bonham"], [g("Bonham Carter", "H.")])
    assert _strict_authors_wrong(["de la Fuente, Ines Rodriguez"], [g("Rodriguez de la Fuente", "I.")])
    assert _strict_authors_wrong(["Climate, Oskarsen A."], [g("Oskarsen", "A.")])
    # a literal one-part gold name printed in direct order holds the same words
    assert not _strict_authors_wrong(["Richard, Tavne"], [g("Tavne Richard", literal=True)])
    assert not _strict_authors_wrong(["Ho, Lin-Mei"], [g("Lin-Mei Ho", literal=True)])
    # a particle the gold stored among the initials
    assert not _strict_authors_wrong(["da Velha, M. C."], [g("Velha", "M. C. d.")])
    assert not _strict_authors_wrong(["van den Brook, A."], [g("Brook", "A. v. d.")])
    assert _strict_authors_wrong(["da Velha, M. C."], [g("Velha", "M. C.")])
    # a longer reading than the gold is wrong; a correct prefix is not
    assert _strict_authors_wrong(["Arne, K.", "Bolt, P."], [g("Arne", "K.")])
    assert not _strict_authors_wrong(["Arne, K."], [g("Arne", "K."), g("Bolt", "P.")])


def test_strict_author_rule_accepts_a_gold_family_that_opens_with_an_initial() -> None:
    from citeproof_bench.score.extraction import _strict_authors_wrong

    def g(family: str, initials: str = "") -> dict[str, object]:
        return {"family": family, "initials": initials, "literal": False}

    # ``strict-authors@2``: the registry stored a middle initial in the family slot
    assert not _strict_authors_wrong(["Orvanto, S. L."], [g("L. Orvanto", "S.")])
    assert not _strict_authors_wrong(["Orvanto, Sanna L."], [g("L. Orvanto", "S.")])
    # the read given names do not end with that initial: another name
    assert _strict_authors_wrong(["Orvanto, S. K."], [g("L. Orvanto", "S.")])
    assert _strict_authors_wrong(["Belquist, S. L."], [g("L. Orvanto", "S.")])


def test_measure_summary_t_p14_counts_each_reference_once() -> None:
    from citeproof_bench.devtools.measure_summary import evaluate

    base = {"split": "dev", "noise": "clean", "refs": 10, "readable": 9, "unreadable": 0, "core_wrong": 0}
    # one reference counted by ACC-gen and MM-clean both
    cells = [{**base, "style": "real-a", "accusing_gen": 1, "false_mm_clean": 1, "tp14_refs": 1}]
    rows = dict(evaluate(cells, reader=False, group="style"))
    assert rows["real-a"]["T-P14"] == (False, "1")
    # a listing made before the count existed: the sum
    old = [{**base, "style": "real-a", "accusing_gen": 1, "false_mm_clean": 1}]
    assert dict(evaluate(old, reader=False, group="style"))["real-a"]["T-P14"] == (False, "2")


def test_excluded_identities_hold_the_works_that_cite_the_pool_works(tmp_path: Any) -> None:
    import json
    from pathlib import Path

    from citeproof_bench.generators.sources import realstrings

    pools = Path(__file__).resolve().parents[2] / "data" / "pools-v3" / "genuine" / "humanities.jsonl"
    src = next(line for line in pools.read_text(encoding="utf-8").splitlines() if '"citing_work"' in line)
    work = json.loads(src)
    pool = tmp_path / "pool-x" / "genuine"
    pool.mkdir(parents=True)
    (pool / "w.jsonl").write_text(src + "\n", encoding="utf-8")
    keys = realstrings.excluded_identities(tmp_path, tmp_path, ["pool-x"], [])
    assert work["citing"]["citing_work"].lower() in keys


def test_t_p14_counts_a_reference_once_whatever_counts_it() -> None:
    from citeproof_bench.score.paste_diag import diagnose_projections

    p = _split_case()
    # k1, a genuine reference, accused with METADATA_MISMATCH: ACC-gen and MM-clean both count it
    p.data["verifications"][0]["verdict"] = "METADATA_MISMATCH"
    (cell,) = diagnose_projections([p], _gold(), {})["cells"]
    assert cell["accusing_gen"] >= 2  # k1 and the unaligned fragment r4
    # k1 once, and the fragment r4, which no reference aligned with, once
    assert cell["tp14_refs"] == 2


def test_t_p14_counts_a_genuine_reference_inside_a_record_whose_own_accusation_is_accepted() -> None:
    from citeproof_bench.score.paste_diag import diagnose_projections

    gold = _gold()
    # k1 prints a wrong DOI for a real work: its gold accepts ID_POINTS_ELSEWHERE
    gold.references[(CASE, "k1")].update(
        gold_class="wrong_doi",
        describes_real_work=True,
        preferred_verdict="ID_POINTS_ELSEWHERE",
        acceptable_verdicts=["ID_POINTS_ELSEWHERE"],
    )
    gold.references[(CASE, "k2")].update(
        gold_class="genuine_clean", suite="G", gold_work={"doi": "10.1000/k2"}, detectable_by_design=False
    )
    # one record runs k1 and k2 together and aligns with k1, whose gold accepts the verdict;
    # k2, a genuine reference, is accused all the same
    merged = _record("m", 1, 3, TITLES["k1"])
    merged["raw"] = f"{TITLES['k1']}. {TITLES['k2']}."
    records = [merged, _record("r3", 5, 6, TITLES["k3"])]
    verifs = [_verif("m", "ID_POINTS_ELSEWHERE"), _verif("r3", "VERIFIED", doi="10.1000/k3")]
    (cell,) = diagnose_projections([_projection(records, verifs, [])], gold, {})["cells"]
    assert cell["tp14_refs"] == 1
