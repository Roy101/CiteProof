"""Gold and scoring corrections of adjudication log version 4 (EVALUATION.md 13.24): the preferred
verdict stays acceptable in procedural adjudications, a hyphen-only title difference is
correctable, printed citations missing from the citation gold, and the E5 lenient fallback."""

from __future__ import annotations

import re

from citeproof_bench.adjudicate import PROBE, VISIBILITY, load_adjudications
from citeproof_bench.score.common import ADJUDICATIONS_DIR, DATA_DIR, GoldSet
from citeproof_bench.score.extraction import (
    DocGold,
    GoldCitation,
    GoldEntry,
    GoldFields,
    PredCitation,
    PredEntry,
    Prediction,
    apply_extraction_adjudications,
    load_extraction_adjudications,
    score_document,
)


def test_every_adjudicated_row_keeps_its_preferred_verdict_acceptable() -> None:
    # identifier-visibility@2 and unindexed-registry-probe@1 left the preferred verdict out
    assert VISIBILITY == "identifier-visibility@3"
    assert PROBE == "unindexed-registry-probe@3"
    for entry in load_adjudications(ADJUDICATIONS_DIR):
        changes = entry["changes"]
        if "acceptable_verdicts" in changes:
            assert changes["preferred_verdict"] in changes["acceptable_verdicts"], entry["key"]
    gold = GoldSet.load()
    assert gold.adjudications["stale"] == 0
    rows = [*gold.references.values(), *gold.track_references.values()]
    for row in rows:
        if row.get("preferred_verdict"):
            assert row["preferred_verdict"] in row["acceptable_verdicts"], row["key"]


def test_a_title_that_differs_by_a_deleted_hyphen_is_correctable() -> None:
    # comber2018h2ld (R-dev-012): "waste-water" in the reference, "wastewater" in the deposit
    gold = GoldSet.load()
    row = gold.references[("R-dev-012", "comber2018h2ld")]
    assert row["gold_class"] == "genuine_correctable"
    assert row["preferred_verdict"] == "VERIFIED_WITH_CORRECTIONS"
    assert "METADATA_MISMATCH" not in row["acceptable_verdicts"]
    expected = {d["field"]: d["expected"] for d in row["expected_diffs"]}
    assert expected == {"title": "required", "volume": "required"}
    bib = (DATA_DIR / "corpus" / "cases" / "R-dev-012" / "refs.bib").read_text(encoding="utf-8")
    entry = bib.split("@article{comber2018h2ld,", 1)[1].split("\n}", 1)[0]
    cited = re.search(r"title = \{(.*)\}", entry)
    assert cited is not None
    assert cited.group(1).replace("-", "") == row["gold_fields"]["title"].replace("-", "")
    assert cited.group(1) != row["gold_fields"]["title"]


def test_narrative_citation_rows_are_rechecked_against_main_tex() -> None:
    rows = [r for r in load_extraction_adjudications() if r["procedure"] == "generator-narrative-citation@1"]
    assert len(rows) == 12
    for r in rows:
        tex = (DATA_DIR / "corpus" / "cases" / r["doc_id"][4:] / "main.tex").read_text(encoding="utf-8")
        printed = r["evidence"][0]["main_tex"]
        assert printed in tex
        assert printed.startswith("As ") and "showed~\\citep{" in printed
        assert r["field"] == "citations" and r["source"] == "generator" and r["page"] is None
        assert r["value"] == r["previous"] + 1


def _doc(**kw: object) -> DocGold:
    base: dict[str, object] = {
        "doc_id": "d",
        "group": "arxiv",
        "split": "dev",
        "entries_source": "bbl",
        "entries": (
            GoldEntry(index=1, key="a", text="A. One title.", fields=GoldFields(), field_method="bbl"),
            GoldEntry(index=2, key="b", text="B. Another title.", fields=GoldFields(), field_method="bbl"),
        ),
        "anchors_valid": False,
        "source_citation_kind": "jats-xref",
        "source_citations": (GoldCitation(page=None, index=1),),
    }
    base.update(kw)
    return DocGold.model_validate(base)


def test_a_citation_row_adds_one_instance_and_is_stale_on_a_count_mismatch() -> None:
    # glossa-25426: "Fukui (1986, 1995)" has an xref for 1986 only
    row = {"doc_id": "d", "field": "citations", "gold_index": 1, "page": None, "source": "jats-xref"}
    new, applied, stale = apply_extraction_adjudications(_doc(), [{**row, "previous": 1, "value": 2}])
    assert (applied, stale) == (1, 0)
    assert sum(1 for c in new.source_citations if c.index == 1) == 2
    _, applied, stale = apply_extraction_adjudications(_doc(), [{**row, "previous": 0, "value": 1}])
    assert (applied, stale) == (0, 1)
    wrong_source = {**row, "source": "aux", "previous": 1, "value": 2}
    assert apply_extraction_adjudications(_doc(), [wrong_source])[1:] == (0, 1)
    # page-level link gold (arxiv-2101.07428 page 1: abstract citations without a link)
    links = _doc(link_citations=(GoldCitation(page=16, index=2),))
    linked = {"doc_id": "d", "field": "citations", "gold_index": 2, "page": 1, "source": "hyperref-links"}
    new, applied, _ = apply_extraction_adjudications(links, [{**linked, "previous": 0, "value": 1}])
    assert applied == 1 and GoldCitation(page=1, index=2) in new.link_citations


def _pred_entry(ordinal: int, text: str, page: int) -> PredEntry:
    return PredEntry(
        ordinal=ordinal,
        record_id=f"r:{ordinal}",
        text=text,
        page=page,
        x0=None,
        top=None,
        values={},
        confidence={},
        reasons=(),
        field_reasons={},
    )


def test_e5_maps_a_strictly_unaligned_entry_by_its_text() -> None:
    # arxiv-2102.07263: the hyperref anchor of entries 7-9 sits one line before a page break,
    # so the strict alignment leaves them unmapped although their text equals the gold entry
    gold = _doc(
        anchors_valid=True,
        source_citation_kind=None,
        source_citations=(),
        link_citations=(GoldCitation(page=2, index=2),),
    )
    pred = Prediction(
        entries=(_pred_entry(0, "A. One title.", 9), _pred_entry(1, "B. Another title.", 9)),
        citations=(PredCitation(page=2, ordinals=(1,), unresolved=0, via_link=False),),
        diagnostics=(),
        result_hash=None,
        exit_code=0,
    )
    score = score_document(gold, pred, "blind")
    assert score.strict_tp == 0
    assert (score.e5_tp, score.e5_fp, score.e5_fn) == (1, 0, 0)
    # an entry whose text matches no gold entry stays unmapped: its citation is still false
    odd = Prediction(
        entries=(_pred_entry(0, "Something else entirely.", 9),),
        citations=(PredCitation(page=2, ordinals=(0,), unresolved=0, via_link=False),),
        diagnostics=(),
        result_hash=None,
        exit_code=0,
    )
    score = score_document(gold, odd, "blind")
    assert (score.e5_tp, score.e5_fp, score.e5_fn) == (0, 1, 1)


def test_citation_rows_name_their_procedures() -> None:
    names = {r["procedure"] for r in load_extraction_adjudications() if r["field"] == "citations"}
    assert names == {"generator-narrative-citation@1", "citation-gold-review@1"}
