"""Suite E scoring: boundaries, fields, citations, silent errors and aggregation (hand-computed)."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest
from citeproof_bench.score.extraction import (
    DocGold,
    GoldAnchor,
    GoldCitation,
    GoldEntry,
    GoldFields,
    PageFrame,
    PredEntry,
    Prediction,
    aggregate,
    alnum_fold,
    fields_equal,
    jaccard,
    lenient_matches,
    parse_prediction,
    score_document,
    strict_matches,
    strip_label,
)
from citeproof_bench.score.extraction import PredCitation as PC


def anchor(k: int, top: float, page: int = 2, x: float = 72.0) -> GoldAnchor:
    return GoldAnchor(name=f"cite.k{k}", key=f"k{k}", page=page, x=x, top=top)


def gold(n: int = 3, *, anchors: bool = True, texts: bool = True, **kw: Any) -> DocGold:
    entries = tuple(
        GoldEntry(
            index=i,
            key=f"k{i}",
            text=f"Author{i} A. Title number {i} about things. Journal {i}, 2020." if texts else None,
            fields=GoldFields(title=f"Title number {i} about things", authors=(f"Author{i}",), year=2020),
            field_method="bib",
            anchor=anchor(i, 100.0 + 30 * i) if anchors else None,
        )
        for i in range(1, n + 1)
    )
    base: dict[str, Any] = {
        "doc_id": "d",
        "group": "synthetic",
        "split": "dev",
        "entries_source": "fixture:bbl+bib",
        "entries": entries,
        "anchors_valid": anchors,
    }
    base.update(kw)
    return DocGold(**base)


def pred(
    ordinal: int,
    top: float,
    text: str,
    *,
    page: int = 2,
    x0: float = 74.0,
    conf: str = "high",
    values: dict[str, Any] | None = None,
    reasons: tuple[str, ...] = (),
) -> PredEntry:
    vals = {
        "title": None,
        "authors": None,
        "year": None,
        "container": None,
        "volume": None,
        "issue": None,
        "pages": None,
        "doi": None,
        "arxiv": None,
    }
    vals.update(values or {})
    return PredEntry(
        ordinal=ordinal,
        record_id=f"r:{ordinal}",
        text=text,
        page=page,
        x0=x0,
        top=top,
        values=vals,
        confidence=dict.fromkeys(vals, conf),
        reasons=reasons,
        field_reasons={k: () for k in vals},
    )


def gtext(i: int) -> str:
    return f"[{i}] Author{i} A. Title number {i} about things. Journal {i}, 2020."


# -- helpers --------------------------------------------------------------------------------------


def test_text_helpers() -> None:
    assert alnum_fold("Müller, J.-P. (2020)") == "mullerjp2020"
    assert strip_label("[12] Foo") == "Foo"
    assert strip_label("[Abc12] Foo") == "Foo"
    assert strip_label("3. Foo") == "Foo"
    assert strip_label("1.5 is a number") == "1.5 is a number"
    assert jaccard("a b c", "a b d") == Fraction(2, 4)
    assert jaccard("", "") == 0
    # URL scaffolding is ignored on both sides
    assert jaccard("x y https://doi.org/10.1/z", "x y 10.1/z") == 1


@pytest.mark.parametrize(
    ("name", "p", "g", "ok"),
    [
        ("title", "Attention is all you need", "Attention Is All You Need.", True),
        ("title", "Attention is all", "Attention is all you need", False),
        ("authors", ("Vaswani", "van der Maaten"), ("VASWANI", "Maaten"), True),
        ("authors", ("Vaswani",), ("Vaswani", "Shazeer"), False),
        ("authors", (), (), False),
        ("year", 2017, 2017, True),
        ("year", 2016, 2017, False),
        ("pages", "5998\u20136008", "5998--6008", True),
        ("pages", "5998", "5998-6008", False),
        ("pages", "583-9", "583\u2013589", True),
        ("pages", "583-9", "583-599", False),
        ("doi", "10.1/ABC", "10.1/abc", True),
        ("arxiv", "1706.03762v5", "1706.03762", True),
        ("container", "Proc. NeurIPS", "Proc NeurIPS", True),
        ("volume", None, "3", False),
    ],
)
def test_fields_equal(name: str, p: Any, g: Any, ok: bool) -> None:
    assert fields_equal(name, p, g) is ok


# -- E2 boundaries --------------------------------------------------------------------------------


def test_strict_all_correct() -> None:
    g = gold()
    p = [pred(i, 100.0 + 30 * i + 6, gtext(i)) for i in (1, 2, 3)]
    assert strict_matches(p, g) == {1: 1, 2: 2, 3: 3}


def test_strict_split_entry_breaks_it_and_its_predecessor_end() -> None:
    g = gold()
    # entry 2 is split in two: the second piece starts 20 pt below its anchor, beyond the reach
    p = [pred(1, 136, gtext(1)), pred(2, 166, gtext(2)), pred(3, 182, "more of 2"), pred(4, 196, gtext(3))]
    # piece 3 has no anchor: entry 2's end is wrong, entry 1 and 3 are right
    assert strict_matches(p, g) == {1: 1, 4: 3}


def test_strict_merged_entries() -> None:
    g = gold()
    p = [pred(1, 136, gtext(1) + gtext(2)), pred(2, 196, gtext(3))]
    # entry 1 swallowed entry 2: its successor starts at anchor 3, not 2
    assert strict_matches(p, g) == {2: 3}


def test_strict_trailing_junk_and_wrong_column_or_page() -> None:
    g = gold()
    p = [pred(1, 136, gtext(1)), pred(2, 166, gtext(2)), pred(3, 196, gtext(3)), pred(4, 400, "Appendix")]
    assert strict_matches(p, g) == {1: 1, 2: 2}
    q = [pred(1, 136, gtext(1), x0=330.0), pred(2, 166, gtext(2), page=3), pred(3, 196, gtext(3))]
    assert strict_matches(q, g) == {3: 3}


def test_lenient_matching_is_one_to_one() -> None:
    g = gold()
    p = [
        pred(1, 0, gtext(1)),  # exact after folding
        pred(2, 0, gtext(1)),  # a duplicate of the same gold entry: unmatched
        pred(3, 0, "Author3 A. Title number 3 about things. Journal 3, 2020. extra"),  # Jaccard 10/11
        pred(4, 0, "Author2 B. something else entirely"),
    ]
    assert lenient_matches(p, g) == {1: 1, 3: 3}


# -- whole documents ------------------------------------------------------------------------------


def test_score_document_hand_computed() -> None:
    g = gold(
        link_citations=(
            GoldCitation(page=1, index=1),
            GoldCitation(page=1, index=1),
            GoldCitation(page=2, index=3),
        ),
        source_citations=(GoldCitation(page=None, index=1), GoldCitation(page=None, index=2)),
        source_citation_kind="aux",
    )
    entries = (
        pred(
            1,
            136,
            gtext(1),
            values={"title": "Title number 1 about things", "authors": ("Author1",), "year": 2020},
        ),
        pred(
            2,
            166,
            gtext(2),
            values={"title": "Wrong title", "authors": ("Author2",), "year": 2019},
            conf="medium",
        ),
        pred(3, 196, gtext(3), values={"title": "Wrong", "year": 2020}),
    )
    cits = (
        PC(page=1, ordinals=(1,), unresolved=0, via_link=False),
        PC(page=1, ordinals=(1, 2), unresolved=0, via_link=False),
        PC(page=2, ordinals=(), unresolved=1, via_link=False),
    )
    p = Prediction(entries=entries, citations=cits, diagnostics=("pdf.x",), result_hash="h", exit_code=0)
    blind = score_document(g, p, "blind")
    assert (blind.n_gold, blind.n_pred, blind.strict_tp, blind.lenient_tp) == (3, 3, 3, 3)
    assert blind.count_exact
    t = blind.fields_cond["title"]
    assert (t.correct, t.predicted, t.gold) == (1, 3, 3)
    a = blind.fields_cond["authors"]
    assert (a.correct, a.predicted, a.gold) == (2, 2, 3)
    # asserted (high) fields: entry 1 title/authors/year (right), entry 3 title (wrong), year (right)
    assert (blind.silent_wrong, blind.asserted, blind.unexplained_silent) == (1, 5, 1)
    assert blind.by_level["medium"] == [1, 3]
    # E5 against the links (page level): pred {(1,1)x2, (1,2)} and one unresolved citation on page
    # 2, which names no entry (an abstention, not a predicted instance); gold {(1,1)x2, (2,3)}
    assert blind.e5_source == "hyperref-links"
    assert (blind.e5_tp, blind.e5_fp, blind.e5_fn, blind.e5_unresolved) == (2, 1, 1, 1)
    assisted = score_document(g, p, "assisted")
    assert not assisted.strict_available and assisted.lenient_tp == 3
    # E5 against the aux (no pages): pred {1x2, 2} plus one unresolved; gold {1, 2}
    assert assisted.e5_source == "aux"
    assert (assisted.e5_tp, assisted.e5_fp, assisted.e5_fn, assisted.e5_unresolved) == (2, 1, 0, 1)


def test_unmatched_entries_count_end_to_end() -> None:
    g = gold()
    p = Prediction(
        entries=(pred(1, 136, gtext(1), values={"year": 2020}), pred(2, 400, "junk", values={"year": 1999})),
        citations=(),
        diagnostics=(),
        result_hash=None,
        exit_code=0,
    )
    s = score_document(g, p, "assisted")
    y = s.fields_e2e["year"]
    assert (y.correct, y.predicted, y.gold) == (1, 2, 3)
    yc = s.fields_cond["year"]
    assert (yc.correct, yc.predicted, yc.gold) == (1, 1, 1)
    assert s.unexplained_boundary == [2]


def test_no_gold_and_negative_documents() -> None:
    nogold = DocGold(
        doc_id="x",
        group="arxiv",
        split="test",
        entries_source="none",
        entries=(),
        anchors_valid=False,
        notes=("pdfpages",),
    )
    empty = Prediction((), (), (), None, 0)
    s = score_document(nogold, empty, "blind")
    assert not s.gold_available and s.notes == ["no gold: pdfpages"]
    neg = DocGold(
        doc_id="n",
        group="negative",
        split="dev",
        entries_source="none-expected",
        entries=(),
        anchors_valid=False,
        expect_no_references=True,
    )
    ok = score_document(neg, Prediction((), (), (), None, 3), "blind")
    assert ok.n_pred == 0 and ok.explicit_outcome
    silent = score_document(neg.model_copy(update={"doc_id": "n2"}), Prediction((), (), (), "h", 0), "blind")
    assert not silent.explicit_outcome
    rows = aggregate([ok, silent, s])
    by = {(r["stratum"], r["split"], r["metric"]): r for r in rows}
    assert by[("negative", "all", "negative.explicit_outcome")]["numerator"] == 1
    assert by[("negative", "all", "negative.explicit_outcome")]["denominator"] == 2
    assert not any(r["stratum"] == "arxiv" for r in rows)


def test_aggregate_micro_macro_and_zero_denominators() -> None:
    g = gold()
    good = Prediction(tuple(pred(i, 100.0 + 30 * i + 6, gtext(i)) for i in (1, 2, 3)), (), (), "h", 0)
    bad = Prediction((pred(1, 136, gtext(1) + gtext(2)),), (), (), "h", 0)
    s1 = score_document(g, good, "blind")
    s2 = score_document(g.model_copy(update={"doc_id": "e", "split": "test"}), bad, "blind")
    rows = aggregate([s1, s2])
    by = {(r["stratum"], r["split"], r["metric"], r["method"]): r for r in rows}
    f1 = by[("synthetic", "all", "E2.strict.f1", "micro")]
    # micro: TP 3 + 0, |pred| 3 + 1, |gold| 3 + 3 -> 6 / 10
    assert (f1["numerator"], f1["denominator"], f1["value"]) == (6, 10, "0.600000")
    macro = by[("synthetic", "all", "E2.strict.f1", "macro")]
    # macro: (6/6 + 0/4) / 2 = 1/2
    assert (macro["numerator"], macro["denominator"]) == (1, 2)
    exact = by[("synthetic", "all", "E1.count_exact", "micro")]
    assert (exact["numerator"], exact["denominator"]) == (1, 2)
    silent = by[("synthetic", "all", "E7.silent_error_rate", "micro")]
    assert silent["denominator"] == 0 and silent["value"] is None
    assert ("synthetic", "test", "E2.strict.f1", "micro") in by and (
        "all",
        "all",
        "E2.strict.f1",
        "micro",
    ) in by
    assert rows == sorted(
        rows, key=lambda r: (r["stratum"], r["split"], r["variant"], r["metric"], r["method"])
    )


# -- report parsing -------------------------------------------------------------------------------


def _field(value: Any, conf: str = "high", reasons: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"value": value, "uncertainty": {"confidence": conf, "reasons": list(reasons), "alternatives": []}}


def test_parse_prediction() -> None:
    report = {
        "manifest": {"result_hash": "abc"},
        "result": {
            "records": [
                {
                    "source_format": "pdf_reference",
                    "ordinal": 1,
                    "record_id": "a:1",
                    "raw_text": "[2] B",
                    "fields": {
                        "title": _field("B", "medium", ("dehyphenation_ambiguous",)),
                        "journal": _field("J"),
                    },
                    "authors": [
                        {"family": "Roe", "is_others": False},
                        {"family": None, "literal": None, "is_others": True},
                    ],
                    "issued": {"year": 2001},
                    "identifiers": {"doi": "10.1/x", "arxiv": None},
                    "view_uncertainty": {
                        "authors": {"confidence": "low", "reasons": []},
                        "issued": {"confidence": "exact", "reasons": []},
                    },
                    "uncertainty": {"reasons": ["entry_split_by_indent"]},
                    "location": {"pdf_page": 3, "regions": [{"page": 3, "bbox": {"x0": 7200, "top": 10050}}]},
                },
                {
                    "source_format": "pdf_reference",
                    "ordinal": 0,
                    "record_id": "a:0",
                    "raw_text": "[1] A",
                    "fields": {},
                    "authors": [],
                    "issued": {},
                    "identifiers": {},
                    "uncertainty": {},
                    "location": {"pdf_page": 3, "regions": []},
                },
                {"source_format": "bibtex", "ordinal": 0, "record_id": "b:0"},
            ],
            "citations": [
                {
                    "location": {"pdf_page": 1},
                    "resolved_record_ids": ["a:1", "a:0"],
                    "labels": ["1", "2"],
                    "via": "pdf_text",
                },
                {"location": {"pdf_page": 1}, "resolved_record_ids": [], "labels": ["9"], "via": "pdf_link"},
                {"location": {"pdf_page": None, "regions": []}, "resolved_record_ids": ["a:0"]},
            ],
            "diagnostics": [{"code": "pdf.b"}, {"code": "pdf.a"}, {"code": "pdf.b"}],
        },
    }
    p = parse_prediction(report, 0)
    assert [e.ordinal for e in p.entries] == [0, 1]
    e = p.entries[1]
    assert (e.page, e.x0, e.top) == (3, 72.0, 100.5)
    assert e.values["title"] == "B" and e.confidence["title"] == "medium"
    assert e.field_reasons["title"] == ("dehyphenation_ambiguous",)
    assert e.values["container"] == "J" and e.values["authors"] == ("Roe",)
    assert e.values["year"] == 2001 and e.confidence["year"] == "exact"
    assert e.confidence["authors"] == "low" and e.values["doi"] == "10.1/x"
    assert p.entries[0].page == 3 and p.entries[0].top is None
    assert [(c.page, c.ordinals, c.unresolved, c.via_link) for c in p.citations] == [
        (1, (0, 1), 0, False),
        (1, (), 1, True),
    ]
    assert p.diagnostics == ("pdf.a", "pdf.b") and p.result_hash == "abc"
    assert parse_prediction(None, 3) == Prediction((), (), (), None, 3)


# -- page geometry --------------------------------------------------------------------------------


def test_page_frame_maps_visible_regions_back_to_the_text_frame() -> None:
    plain = PageFrame(page=1, rotation=0, mediabox=(0, 0, 612, 792), cropbox=(150, 150, 520, 700))
    # no rotation: the visible frame and the text frame share the CropBox origin
    assert plain.visible_to_text(10, 20, 30, 40) == (10, 20)
    turned = PageFrame(page=2, rotation=90, mediabox=(0, 0, 612, 792), cropbox=(0, 0, 612, 792))
    # user point (x=125.8, y=592.6) is at visible (592.6, 125.8) on a page turned a quarter
    # turn; a line starting there and running down the visible page maps back to its start
    assert turned.visible_to_text(580.0, 125.8, 592.6, 400.0) == (125.8, 199.4)
    upside = PageFrame(page=3, rotation=180, mediabox=(0, 0, 612, 792), cropbox=(0, 0, 612, 792))
    assert upside.visible_to_text(100, 100, 200, 110) == (412.0, 682.0)


def test_strict_matching_on_a_rotated_page() -> None:
    frame = PageFrame(page=2, rotation=90, mediabox=(0, 0, 612, 792), cropbox=(0, 0, 612, 792))
    g = gold(2).model_copy(
        update={
            "pages": (frame,),
            "entries": tuple(
                e.model_copy(
                    update={
                        "anchor": GoldAnchor(
                            name=f"cite.k{e.index}",
                            key=f"k{e.index}",
                            page=2,
                            x=125.8,
                            top=147.06 if e.index == 1 else 199.4,
                        )
                    }
                )
                for e in gold(2).entries
            ),
        }
    )
    # regions as reported in the visible (rotated) frame
    p1 = pred(1, 125.8, gtext(1), x0=540.0, page=2)
    p2 = pred(2, 125.8, gtext(2), x0=500.0, page=2)
    p1 = replace(p1, x1=640.0, bottom=480.0)
    p2 = replace(p2, x1=587.0, bottom=480.0)
    assert strict_matches([p1, p2], g) == {1: 1, 2: 2}


def test_summary_markdown_lists_counts_runtime_and_silent_errors() -> None:
    from citeproof_bench.score.extraction import _percentile, summary_markdown

    assert _percentile([5, 1, 3, 2, 4], 50) == 3
    assert _percentile([5, 1, 3, 2, 4], 95) == 5
    g = gold()
    p = Prediction(
        entries=(pred(1, 136, gtext(1), values={"year": 1999}),),
        citations=(),
        diagnostics=(),
        result_hash="h",
        exit_code=0,
    )
    s = score_document(g, p, "assisted")
    runtime = [{"doc_id": "d", "condition": "assisted", "wall_ns": [2_000_000_000] * 5, "cpu_ns": [1] * 5,
                "result_hashes_distinct": 1}]  # fmt: skip
    text = summary_markdown(aggregate([s]), [s], runtime, {"d": g})
    assert "| E1.count_exact | 0/1 = 0.000000 |" in text
    assert "| d | assisted | 1 | year | 1999 | 2020 | bib | none |" in text
    assert "| d | assisted | 5 | 2.00 | 2.00 | - | 1 |" in text
    assert text == summary_markdown(aggregate([s]), [s], runtime, {"d": g})
