"""Paste scorer: the review of the dev and validation scoring (EVALUATION.md section 13.28).

T-P9 judged on the corrected text, T-P13 (every integrity verdict on a genuine reference,
unaligned and merged records included), T-P2 with METADATA_MISMATCH, the gold rule
``authors-omitted@1``, the outcome rows and the completeness of a paste gate.
"""

from __future__ import annotations

from typing import Any

from citeproof_bench.report import gate_failures, paste_completeness
from citeproof_bench.score.common import GoldSet, Projection
from citeproof_bench.score.items import paste_items
from citeproof_bench.score.paste import harmful_patch, paste_outcomes, paste_rows, read_back

CASE = "R-dev-901"
DOC = f"{CASE}.paste-vancouver"
TITLE_A = "Pollution of surface waters by metaldehyde"
TITLE_B = "Invented spectral bounds for quasi-random lattices"


def _entry(order: int, key: str, line: int, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "order": order,
        "key": key,
        "label": None,
        "start": 0,
        "end": 1,
        "line": line,
        "end_line": line,
        "fields": {
            "title": title,
            "authors": [{"family": "Comber", "initials": "S.", "literal": False}],
            "year": 2018,
            "doi": None,
            "entry_type": "article",
        },
        "style": "vancouver",
        "noise": "clean",
        "doi_input": False,
        "damaged": None,
        **extra,
    }


def _gold(*, b_class: str = "fabricated", omitted: bool = False) -> GoldSet:
    g = GoldSet()
    g.references[(CASE, "a")] = {
        "case_id": CASE,
        "key": "a",
        "gold_class": "genuine_clean",
        "suite": "G",
        "split": "dev",
        "gold_work": {"doi": "10.1000/a"},
        "gold_fields": {"title": TITLE_A, "year": 2018, "volume": "613-614", "doi": "10.1000/a"},
        "preferred_verdict": "VERIFIED",
        "acceptable_verdicts": ["VERIFIED", "VERIFIED_WITH_CORRECTIONS"],
        "unsafe_verdicts": ["LIKELY_FABRICATED"],
        "detectable_by_design": False,
    }
    g.references[(CASE, "b")] = {
        "case_id": CASE,
        "key": "b",
        "gold_class": b_class,
        "suite": "F" if b_class == "fabricated" else "G",
        "split": "dev",
        "gold_work": None if b_class == "fabricated" else {"doi": "10.1000/b"},
        "gold_fields": {"title": TITLE_B, "year": 2018},
        "preferred_verdict": "LIKELY_FABRICATED" if b_class == "fabricated" else "VERIFIED",
        "acceptable_verdicts": [],
        "unsafe_verdicts": [],
        "detectable_by_design": b_class == "fabricated",
    }
    g.paste[DOC] = {
        "document_id": DOC,
        "case_id": CASE,
        "split": "dev",
        "track": "paste",
        "style": "vancouver",
        "noise": "clean",
        "layout": "list",
        "numbered": True,
        "entries": [_entry(1, "a", 1, TITLE_A, authors_omitted=omitted), _entry(2, "b", 2, TITLE_B)],
    }
    return g


def _record(rid: str, line: int, end_line: int, title: str) -> dict[str, Any]:
    fields = {"title": [title, "high"], "author": ["Comber S", "high"], "year": ["2018", "high"]}
    return {
        "record_id": rid,
        "ordinal": line,
        "title": title,
        "raw": title,
        "text": {
            "line": line,
            "end_line": end_line,
            "read_tier": "readable",
            "fields": fields,
            "label": None,
        },
    }


def _verif(rid: str, verdict: str, *, tier: str = "readable", high: bool = True) -> dict[str, Any]:
    return {
        "record_id": rid,
        "verdict": verdict,
        "read_tier": tier,
        "identity_fields_high": high,
        "link_tokens": [],
        "coverage": [],
    }


def _projection(records: list[Any], verifs: list[Any], reflist: list[Any] | None = None) -> Projection:
    data = {"records": records, "verifications": verifs, "reflist": reflist or [], "snapshot_id": "s"}
    return Projection(DOC, CASE, "R", "dev", "paste-vancouver", None, 0, data)


def _score(p: Projection, g: GoldSet) -> tuple[dict[tuple[str, str], Any], dict[str, Any], list[Any]]:
    items, unaligned = paste_items([p], g, {})
    rows, details = paste_rows("dev", "default", [p], g, items, unaligned)
    return {(r.stratum, r.metric): r for r in rows}, details, items


# ----------------------------------------------------------------------------- T-P9 read-back

TEXT = (
    "1. Comber S. Pollution of surface waters by metaldehyde. "
    "Sci Total Environ. 2018;613\u2013614:538\u201347."
)


def test_read_back_sees_a_value_written_next_to_a_part_of_itself() -> None:
    bad = TEXT.replace("613\u2013614", "613\u2013613-614")
    assert read_back("volume", "613-614", bad, TEXT) == "613\u2013613-614"
    good = TEXT.replace("613\u2013614", "613-614")
    assert read_back("volume", "613-614", good, TEXT) == "613-614"
    assert read_back("doi", "10.1000/x", "see https://doi.org/10.1000/x.", "see 10.1000/y.") == "10.1000/x"
    assert read_back(
        "doi", "10.1000/x", "at: (https://doi.org/10.1000/x).", "at: (https://doi.org/10.1000/y)."
    ) == ("10.1000/x")
    assert read_back("year", "2018", "X (2018a).", "X (2017a).") == "2018a"
    assert read_back("title", "Not there", "Some text", "Some text") is None


def _change(field: str, before: Any, after: Any) -> dict[str, Any]:
    return {
        "field": field,
        "op": "replace",
        "before": before,
        "after": after,
        "applied": True,
        "review": False,
    }


def test_harmful_patch_is_judged_on_the_corrected_text() -> None:
    g = _gold()
    items, _ = paste_items([_projection([_record("r1", 1, 1, TITLE_A)], [_verif("r1", "VERIFIED")])], g, {})
    a = next(it for it in items if it.key == "a")
    bad = TEXT.replace("613\u2013614", "613\u2013613-614")
    # the new value equals the gold value, but the corrected text reads "613-613-614": harmful
    assert harmful_patch(_change("volume", "614", "613-614"), a, text=TEXT, corrected=bad)
    good = TEXT.replace("613\u2013614", "613-614")
    assert not harmful_patch(_change("volume", "614", "613-614"), a, text=TEXT, corrected=good)
    # a wrong value over an already wrong one is harmful too
    assert harmful_patch(
        _change("year", "2016", "2017"), a, text=TEXT, corrected=TEXT.replace("2018", "2017")
    )
    # a leading-zero change is style only, never harmful (and never counted correct)
    assert not harmful_patch(_change("volume", "613-614", "0613-614"), a, text=TEXT, corrected=TEXT)


def test_title_patch_that_loses_the_subtitle_colon_is_not_correct() -> None:
    g = _gold()
    g.references[(CASE, "a")]["gold_fields"]["title"] = (
        "Heavy quarkonium production: Factorization and evolution"
    )
    items, _ = paste_items([_projection([_record("r1", 1, 1, TITLE_A)], [_verif("r1", "VERIFIED")])], g, {})
    a = next(it for it in items if it.key == "a")
    text = "1. Comber S. Heavy quarkonium production. Sci Total Environ. 2018."
    lost = "1. Comber S. Heavy quarkonium production factorization and evolution. Sci Total Environ. 2018."
    kept = "1. Comber S. Heavy quarkonium production: Factorization and evolution. Sci Total Environ. 2018."
    change = _change(
        "title", "Heavy quarkonium production", "Heavy quarkonium production factorization and evolution"
    )
    assert harmful_patch(change, a, text=text, corrected=lost)
    change = _change(
        "title", "Heavy quarkonium production", "Heavy quarkonium production: Factorization and evolution"
    )
    assert not harmful_patch(change, a, text=text, corrected=kept)


def test_a_doi_left_printed_twice_is_harmful() -> None:
    g = _gold()
    items, _ = paste_items([_projection([_record("r1", 1, 1, TITLE_A)], [_verif("r1", "VERIFIED")])], g, {})
    a = next(it for it in items if it.key == "a")
    text = "1. Comber S. Title. 2018. doi:10.1000/z https://doi.org/10.1000/z"
    corrected = "1. Comber S. Title. 2018. doi:10.1000/a https://doi.org/10.1000/z"
    assert harmful_patch(_change("doi", "10.1000/z", "10.1000/a"), a, text=text, corrected=corrected)
    both = "1. Comber S. Title. 2018. doi:10.1000/a https://doi.org/10.1000/a"
    assert not harmful_patch(_change("doi", "10.1000/z", "10.1000/a"), a, text=text, corrected=both)


def test_patch_rows_count_style_only_and_read_back_errors() -> None:
    g = _gold()
    bad = TEXT.replace("613\u2013614", "613\u2013613-614")
    reflist = [
        {
            "record_id": "r1",
            "read_tier": "readable",
            "verdict": "VERIFIED_WITH_CORRECTIONS",
            "text": TEXT,
            "corrected": bad,
            "changes": [_change("volume", "614", "613-614")],
        }
    ]
    p = _projection([_record("r1", 1, 1, TITLE_A)], [_verif("r1", "VERIFIED_WITH_CORRECTIONS")], reflist)
    rows, details, _ = _score(p, g)
    assert rows[("all", "harmful_patches")].numerator == 1
    assert rows[("all", "patch_precision")].numerator == 0
    assert details["harmful_patches"] == [[DOC, "r1", "volume"]]


# ----------------------------------------------------------------------- T-P13, T-P1 and T-P2


def test_false_integrity_counts_every_integrity_verdict_on_a_genuine_reference() -> None:
    g = _gold()
    p = _projection(
        [_record("r1", 1, 1, TITLE_A), _record("r2", 2, 2, TITLE_B)],
        [_verif("r1", "HYBRID_SUSPECTED"), _verif("r2", "LIKELY_FABRICATED")],
    )
    rows, details, _ = _score(p, g)
    fi = rows[("all", "false_integrity_with_unaligned")]
    assert (fi.numerator, fi.denominator) == (1, 1)
    # T-P1 counts only LIKELY_FABRICATED on aligned genuine references
    assert rows[("all", "far_with_unaligned")].numerator == 0
    assert details["false_integrity"] == [[DOC, "a", "genuine_clean", "HYBRID_SUSPECTED"]]


def test_unaligned_record_with_any_integrity_verdict_is_a_false_accusation() -> None:
    g = _gold()
    p = _projection(
        [_record("r1", 1, 1, TITLE_A), _record("r2", 2, 2, TITLE_B), _record("r9", 7, 7, "Page 12")],
        [_verif("r1", "VERIFIED"), _verif("r2", "LIKELY_FABRICATED"), _verif("r9", "ID_POINTS_ELSEWHERE")],
    )
    rows, _, _ = _score(p, g)
    assert rows[("all", "far_with_unaligned")].numerator == 1
    assert rows[("all", "false_integrity_with_unaligned")].numerator == 1


def test_accused_merged_record_over_a_genuine_entry_is_a_false_accusation() -> None:
    """A record spanning a genuine and a fabricated entry, aligned with the fabricated one and
    accused: the accusation also falls on the genuine reference's text."""
    g = _gold()
    merged = _record("m", 1, 2, f"{TITLE_A} {TITLE_B}")
    merged["raw"] = f"{TITLE_A}. {TITLE_B}."
    p = _projection([merged], [_verif("m", "LIKELY_FABRICATED")])
    rows, details, _ = _score(p, g)
    assert details["merged_accusations"], details
    assert rows[("all", "far_with_unaligned")].numerator == 1
    assert rows[("all", "false_integrity_with_unaligned")].numerator == 1


def test_metadata_mismatch_on_an_unreliable_read_fails_t_p2_and_is_a_false_mm() -> None:
    g = _gold(b_class="genuine_clean")
    p = _projection(
        [_record("r1", 1, 1, TITLE_A), _record("r2", 2, 2, TITLE_B)],
        [_verif("r1", "METADATA_MISMATCH", high=False), _verif("r2", "METADATA_MISMATCH")],
    )
    rows, _, _ = _score(p, g)
    assert rows[("all", "accusing_unreliable")].numerator == 1
    mm = rows[("all", "false_mm_genuine_clean")]
    assert (mm.numerator, mm.denominator) == (2, 2)


def test_authors_omitted_entry_accepts_metadata_mismatch() -> None:
    """Gold rule authors-omitted@1: the pasted text prints fewer authors than the work has and
    no et-al. marker, so METADATA_MISMATCH is a right verdict for it."""
    p = _projection([_record("r1", 1, 1, TITLE_A)], [_verif("r1", "METADATA_MISMATCH")])
    rows, _, _ = _score(p, _gold(omitted=True))
    assert rows[("all", "false_mm_genuine_clean")].numerator == 0
    rows, _, _ = _score(p, _gold(omitted=False))
    assert rows[("all", "false_mm_genuine_clean")].numerator == 1


# ----------------------------------------------------------------------------- outcomes, gate


def test_paste_outcome_rows() -> None:
    g = _gold()
    p = _projection([_record("r1", 1, 1, TITLE_A)], [_verif("r1", "LIKELY_FABRICATED")])
    items, _ = paste_items([p], g, {})
    rows = {r["key"]: r for r in paste_outcomes("default", items)}
    assert rows["a"]["verdict"] == "LIKELY_FABRICATED" and rows["a"]["unsafe"] is True
    assert rows["a"]["read_tier"] == "readable" and rows["a"]["aligned"] is True
    assert rows["b"]["verdict"] == "NOT_EXTRACTED" and rows["b"]["aligned"] is False


def _doc_metric(split: str, den: int) -> dict[str, Any]:
    return {
        "suite": "P",
        "split": split,
        "stratum": "all",
        "variant": "default",
        "metric": "count_exact_documents",
        "numerator": den,
        "denominator": den,
        "value": "1",
        "ci95": [None, None],
    }


def test_paste_gate_fails_on_a_failed_partition_or_a_missing_document() -> None:
    report = {"metrics": [_doc_metric("dev", 3)], "failed_partitions": ["R-dev-001.paste-mla9-pdfcopy"]}
    (miss,) = paste_completeness(report)
    assert miss["target_id"] == "P-complete" and miss["failed_partitions"] == ["R-dev-001.paste-mla9-pdfcopy"]
    assert paste_completeness({"metrics": [_doc_metric("dev", 3)]}, {"counts": {"split.dev": 3}}) == []
    (short,) = paste_completeness({"metrics": [_doc_metric("dev", 2)]}, {"counts": {"split.dev": 3}})
    assert short["split"] == "dev"
    assert "P-complete" in [f["target_id"] for f in gate_failures(report, "paste")]


def test_style_only_covers_numeral_systems_and_abbreviated_ranges() -> None:
    from citeproof_bench.score.paste import _style_only

    assert _style_only("volume", "XII", "12") and _style_only("number", "iii", "3")
    assert _style_only("number", "03", "3")
    assert _style_only("pages", "438-45", "438-445") and _style_only("pages", "1330\u20133", "1330-1333")
    # another value stays a change
    assert not _style_only("volume", "XI", "12")
    assert not _style_only("pages", "438-45", "438-446")
    assert not _style_only("title", "a", "a")


def test_abbreviated_end_page_is_read_in_full() -> None:
    from citeproof_bench.score.correction import _pages

    assert _pages("438-45") == ("438", "445")
    assert _pages("1330\u20133") == ("1330", "1333")
    assert _pages("145-167") == ("145", "167")
    assert _pages("e1004512") == ("e1004512", "e1004512")


def test_a_volume_or_issue_label_and_leading_zero_are_form_only() -> None:
    # scoring rule locator-form@1 (paste track)
    from citeproof_bench.score.extraction import paste_field_equal

    assert paste_field_equal("volume", "13", "Volume 13")
    assert paste_field_equal("issue", "8", "08")
    assert paste_field_equal("pages", "823-32", "823-832 Vol. 2")
    assert not paste_field_equal("volume", "12", "Volume 13")
    assert not paste_field_equal("issue", "18", "08")
