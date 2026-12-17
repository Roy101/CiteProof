"""Gold and scoring corrections of adjudication log version 3 (EVALUATION.md 13.23): LaTeX
text macros in the comparison form, DOI removals that name another work, identical printed
duplicates, unresolved citations, NUL-terminated link destinations and the version-3 gold rows."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from citeproof_bench.score import consistency
from citeproof_bench.score.common import DATA_DIR, GoldSet, Projection, norm_text
from citeproof_bench.score.correction import diff_correct, removes_wrong_doi
from citeproof_bench.score.extraction import (
    UNRESOLVED_TARGET,
    DocGold,
    GoldCitation,
    GoldEntry,
    GoldFields,
    PredCitation,
    Prediction,
    apply_extraction_adjudications,
    score_document,
)


def test_text_macros_are_not_read_as_letter_accents() -> None:
    # real cases: rodriguezmorales2021sc6e, bulian2014nols, reisz2021xxc7, obrien20103mqj
    assert norm_text("{\\textquotedblleft}A Compact") == norm_text("\u201cA Compact")
    assert norm_text("Cytometry{\\textendash}Based") == norm_text("Cytometry\u2013Based")
    assert norm_text("Bowlby{\\textquoteright}s") == norm_text("Bowlby\u2019s")
    assert norm_text("\\url{x}") == "x"
    # accents still decode
    assert norm_text("Fran\\c{c}ois Erd\\H{o}s \\v{s} \\'Ecole") == "francois erdos s ecole"
    gold = {"authors": [{"family": "O\u2019Brien", "initials": "H. L.", "literal": False}]}
    assert diff_correct("author", "{O{\\textquoteright}Brien, Heather Lynn}", gold)


def test_removing_a_doi_of_another_work_is_precise_but_never_a_recall_hit() -> None:
    gold = {"gold_fields": {"doi": "10.1109/tse.2007.18"}, "alternate_dois": ["10.1/alt"]}
    removal = {"field": "doi", "op": "remove", "before": "{10.1016/j.ins.2003.06.010}", "after": None}
    assert removes_wrong_doi(removal, gold)
    assert diff_correct("doi", None, gold["gold_fields"]) is False  # recall needs the gold DOI
    assert not removes_wrong_doi({**removal, "before": "10.1109/TSE.2007.18"}, gold)
    assert not removes_wrong_doi({**removal, "before": "10.1/alt"}, gold)
    assert not removes_wrong_doi({**removal, "after": "10.1/x"}, gold)
    assert not removes_wrong_doi(removal, {"gold_fields": {"doi": None}})


def _proj(data: dict[str, Any]) -> Projection:
    return Projection("K-validation-003.pdf", "K-validation-003", "K", "validation", "pdf", None, 0, data)


def test_identical_printed_duplicates_map_member_by_member(monkeypatch: pytest.MonkeyPatch) -> None:
    # real case: K-validation-003.pdf prints sheridan2014w422 and sheridan2014py62 identically
    monkeypatch.setattr(consistency, "record_key_map", lambda _p, _g: {"r13": "w422", "r14": "py62"})
    data = {
        "records": [
            {"record_id": "r13", "logical_key": "pdf:426d"},
            {"record_id": "r14", "logical_key": "pdf:426d"},
        ],
        "duplicate_groups": [
            {
                "members": ["pdf:426d", "pdf:426d"],
                "member_records": [["pdf:426d", "r13"], ["pdf:426d", "r14"]],
            }
        ],
        "issues": [{"rule_id": "CP-DUP-001", "logical_key": "group:pdf:426d,pdf:426d", "record_id": None}],
    }
    got = consistency.normalized_issues(_proj(data), GoldSet())
    assert got[0]["logical_key"] == "group:key:py62,key:w422"


def _gold() -> DocGold:
    return DocGold(
        doc_id="d",
        group="arxiv",
        split="dev",
        entries_source="bbl",
        entries=(GoldEntry(index=1, key="a", text="A. Title.", fields=GoldFields(), field_method="bbl"),),
        anchors_valid=False,
        source_citation_kind="aux",
        source_citations=(GoldCitation(page=None, index=1), GoldCitation(page=None, index=1)),
    )


def test_an_unresolved_citation_is_an_abstention_not_a_false_link() -> None:
    pred = Prediction(
        entries=(),
        citations=(
            PredCitation(page=1, ordinals=(), unresolved=1, via_link=False),
            PredCitation(page=2, ordinals=(), unresolved=2, via_link=False),
        ),
        diagnostics=(),
        result_hash=None,
        exit_code=0,
    )
    score = score_document(_gold(), pred, "assisted")
    assert (score.e5_tp, score.e5_fp, score.e5_fn, score.e5_unresolved) == (0, 0, 2, 3)
    assert UNRESOLVED_TARGET < 0


def test_gold_text_adjudication_replaces_a_split_accent() -> None:
    gold = DocGold(
        doc_id="gen-R-dev-001.plainnat",
        group="generated",
        split="dev",
        entries_source="generator",
        entries=(
            GoldEntry(
                index=27, key="k", text="R. Rocha. Apresenta\u00e7 ao.", fields=GoldFields(), field_method="g"
            ),
        ),
        anchors_valid=True,
    )
    rows = [
        {"doc_id": gold.doc_id, "gold_index": 27, "field": "text", "previous": "x", "value": "y"},
        {
            "doc_id": gold.doc_id,
            "gold_index": 27,
            "field": "text",
            "previous": "R. Rocha. Apresenta\u00e7 ao.",
            "value": "R. Rocha. Apresenta\u00e7\u00e3o.",
        },
    ]
    new, applied, stale = apply_extraction_adjudications(gold, rows)
    assert (applied, stale) == (1, 1)
    assert new.entries[0].text == "R. Rocha. Apresenta\u00e7\u00e3o."


def test_round2_reference_rows_apply_and_follow_the_printed_reference() -> None:
    gold = GoldSet.load()
    assert gold.adjudications["stale"] == 0
    holmberg = gold.references[("R-dev-009", "holmberganders20166vvb")]
    assert holmberg["gold_class"] == "genuine_clean"
    assert holmberg["gold_work"]["doi"] == "10.1093/acprof:oso/9780198701859.001.0001"
    kihlstrom = gold.references[("R-dev-003", "kihlstrom2000ejaf")]
    assert [a["family"] for a in kihlstrom["gold_fields"]["authors"]] == [
        "Kihlstrom",
        "Mulvaney",
        "Tobias",
        "Tobis",
    ]
    assert kihlstrom["adjudication"]["history"] == [
        "unindexed-registry-probe@3",
        "registry-evidence-review@2",
    ]
    # the krifka volume is not accepted: the source cites the chapter that starts on page 257
    assert gold.references[("R-validation-001", "krifkamanfredturnerk1999vpc4")]["gold_class"] == (
        "genuine_unindexed"
    )
    # anon2008el3t: the IEEEtran reference names the book; the chapter DOI and ISBN are not printed
    bbl = (DATA_DIR / "corpus" / "cases" / "R-validation-005" / "refs.ieeetran.bbl").read_text(
        encoding="utf-8"
    )
    item = re.split(r"\\bibitem", bbl)
    mine = [it for it in item if it.startswith("{anon2008el3t}")]
    assert len(mine) == 1 and "10.1484" not in mine[0] and "9782503524719" not in mine[0]
    for track in ("bbl-ieeetran", "pdf-ieeetran"):
        row = gold.references_of("R-validation-005", track)["anon2008el3t"]
        assert row["gold_work"]["doi"] == "10.1484/m.mwtc-eb.5.106974"
    assert gold.references_of("R-validation-005", "bbl-plainnat")["anon2008el3t"]["gold_class"] == (
        "genuine_identity_error"
    )


def test_round2_extraction_rows_are_printed_values() -> None:
    path = DATA_DIR / "adjudications" / "extraction" / "extraction-gold-review.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    mine = [r for r in rows if r["procedure"] == "extraction-gold-review@2"]
    assert len(mine) == 10
    for r in mine:
        printed = " ".join(str(e.get("printed_in_pdf") or "") for e in r["evidence"])
        if r["field"] == "text":
            # every word that changed appears composed in the printed text
            changed = set(str(r["value"]).split()) - set(str(r["previous"]).split())
            assert changed and all(w.strip(".,") in printed for w in changed)
        elif r["field"] in ("title", "pages"):
            assert str(r["value"]).replace("-", "\u2013") in printed or str(r["value"]) in printed
