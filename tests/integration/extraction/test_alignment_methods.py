"""Alignment methods on small synthetic record sets: key, hyperref anchor, printed label,
fixed-weight metadata with abstention, list order; anchor disagreement findings."""

from __future__ import annotations

import pytest

from citeproof.config.models import MatchingConfig
from citeproof.core.consistency.alignment import (
    ANCHOR_MISMATCH,
    align_records,
    anchor_key_of,
    label_key,
    link_sort_key,
)
from citeproof.core.diagnostics import diagnostic
from citeproof.model.enums import Confidence, LinkMethod, RecordSourceFormat
from citeproof.model.links import RecordLink
from citeproof.model.record import BibRecord
from tests.integration.extraction.helpers import (
    BBL_ID,
    BIB_ID,
    PDF_ID,
    WORKS,
    normalized,
    printed,
    record,
)

pytestmark = pytest.mark.integration

BIB = RecordSourceFormat.BIBTEX_ENTRY
BBL = RecordSourceFormat.BBL_BIBITEM
PDF = RecordSourceFormat.PDF_REFERENCE
CFG = MatchingConfig()
KEYS = ("he2016deep", "vaswani2017attention", "lecun2015deep", "shannon1948mathematical")


def bib(*keys: str, artifact: str = BIB_ID) -> list[BibRecord]:
    return [record(artifact, i, BIB, key=k, fields=WORKS[k]) for i, k in enumerate(keys)]


def pairs(links: tuple[RecordLink, ...], recs: tuple[BibRecord, ...]) -> set[tuple[str, str, str]]:
    """(left key or label, right ordinal, method) for compact assertions."""
    by_id = {r.record_id: r for r in recs}
    out = set()
    for link in links:
        left, right = by_id[link.left_record_id], by_id[link.right_record_id]
        out.add(
            (left.key or left.label or "", f"{right.source_format.value}#{right.ordinal}", link.method.value)
        )
    return out


# -- helpers ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("[3]", "3"),
        ("3.", "3"),
        ("3", "3"),
        ("[Knu84]", "knu84"),
        ("Bahdanau et~al., 2015", "bahdanau et al., 2015"),
        ("[Bahdanau et al.,  2015]", "bahdanau et al., 2015"),
        ("  ", None),
        (None, None),
    ],
)
def test_label_key(label: str | None, expected: str | None) -> None:
    assert label_key(label) == expected


def test_anchor_key_only_for_pdf_references() -> None:
    ref = record(PDF_ID, 0, PDF, anchor="he2016deep", fields=printed("he2016deep"))
    assert anchor_key_of(ref) == "he2016deep"
    assert anchor_key_of(record(PDF_ID, 1, PDF, fields=printed("he2016deep"))) is None
    assert anchor_key_of(bib("he2016deep")[0]) is None


# -- key ------------------------------------------------------------------------------------------


def test_key_links_rendered_items_to_bib_entries() -> None:
    items = [
        record(BBL_ID, i, BBL, key=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS[:2])
    ]
    recs = normalized([*bib(*KEYS), *items])
    result = align_records(recs, CFG)
    assert pairs(result.links, recs) == {
        ("he2016deep", "bbl_bibitem#0", "key"),
        ("vaswani2017attention", "bbl_bibitem#1", "key"),
    }
    assert all(link.uncertainty.confidence is Confidence.EXACT for link in result.links)
    assert result.links == tuple(sorted(result.links, key=link_sort_key))


def test_key_match_ignores_case_only_when_unique() -> None:
    items = [record(BBL_ID, 0, BBL, key="HE2016DEEP", fields=printed("he2016deep"))]
    recs = normalized([*bib("he2016deep"), *items])
    (link,) = align_records(recs, CFG).links
    assert link.method is LinkMethod.KEY
    assert "case differs" in link.trace[0].detail


# -- hyperref anchors -------------------------------------------------------------------------------


def test_anchor_links_pdf_references_to_bib_and_bbl() -> None:
    refs = [
        record(PDF_ID, i, PDF, anchor=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS)
    ]
    items = [record(BBL_ID, i, BBL, key=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS)]
    recs = normalized([*bib(*reversed(KEYS)), *refs, *items])
    result = align_records(recs, CFG)
    got = pairs(result.links, recs)
    for i, k in enumerate(KEYS):
        assert (k, f"pdf_reference#{i}", "hyperref_anchor") in got
        assert (k, f"bbl_bibitem#{i}", "key") in got
    assert len(result.links) == 3 * len(KEYS)  # bib->bbl, bib->pdf, bbl->pdf
    assert result.findings == {}


def test_anchor_wins_over_metadata_even_when_the_text_differs() -> None:
    refs = [record(PDF_ID, 0, PDF, anchor="he2016deep", fields=printed("vaswani2017attention"))]
    recs = normalized([*bib(*KEYS), *refs])
    (link,) = align_records(recs, CFG).links
    assert link.method is LinkMethod.HYPERREF_ANCHOR
    assert link.uncertainty.confidence is Confidence.EXACT


# -- printed labels ------------------------------------------------------------------------------


def test_label_links_through_the_rendered_item_key() -> None:
    refs = [record(PDF_ID, i, PDF, label=f"{i + 1}.", fields={"title": "x"}) for i in range(2)]
    items = [
        record(BBL_ID, i, BBL, key=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS[:2])
    ]
    recs = normalized([*bib(*KEYS), *refs, *items])
    result = align_records(recs, CFG)
    got = pairs(result.links, recs)
    assert ("he2016deep", "pdf_reference#0", "label") in got
    assert ("vaswani2017attention", "pdf_reference#1", "label") in got
    by_id = {r.record_id: r for r in recs}
    bbl_side = sorted(
        (by_id[link.left_record_id].key, by_id[link.right_record_id].ordinal)
        for link in result.links
        if link.left_record_id.startswith(BBL_ID[:16]) and link.right_record_id.startswith(PDF_ID[:16])
    )
    assert bbl_side == [("he2016deep", 0), ("vaswani2017attention", 1)]
    label_links = [link for link in result.links if link.method is LinkMethod.LABEL]
    assert len(label_links) == 4
    for link in label_links:
        assert link.uncertainty.confidence is Confidence.HIGH
        assert link.uncertainty.reasons == ("link_by_label_only",)
        assert link.trace[0].rule == "align.label@1"
    bib_links = [link for link in label_links if link.left_record_id.startswith(BIB_ID[:16])]
    assert all(len(link.trace) == 2 and link.trace[1].step == "key" for link in bib_links)


def test_duplicate_labels_are_not_used() -> None:
    refs = [record(PDF_ID, i, PDF, label="[1]", fields={"title": "x"}) for i in range(2)]
    items = [record(BBL_ID, 0, BBL, key="he2016deep", label="[1]", fields={"title": "y"})]
    recs = normalized([*refs, *items])
    assert align_records(recs, CFG).links == ()


# -- metadata -------------------------------------------------------------------------------------


def test_metadata_links_every_rendering_one_to_one() -> None:
    refs = [record(PDF_ID, i, PDF, fields=printed(k)) for i, k in enumerate(KEYS)]
    recs = normalized([*bib(*KEYS), *refs])
    result = align_records(recs, CFG)
    assert pairs(result.links, recs) == {(k, f"pdf_reference#{i}", "metadata") for i, k in enumerate(KEYS)}
    for link in result.links:
        (step,) = link.trace
        assert step.rule == "align.metadata@1"
        assert "title=exact" in step.detail and f"upper={CFG.upper}" in step.detail
        assert link.uncertainty.confidence is Confidence.HIGH


def test_metadata_abstains_when_two_entries_describe_the_same_work() -> None:
    twins = [
        record(BIB_ID, 0, BIB, key="he2016deep", fields=WORKS["he2016deep"]),
        record(BIB_ID, 1, BIB, key="he2016resnet", fields=WORKS["he2016deep"]),
        record(BIB_ID, 2, BIB, key="lecun2015deep", fields=WORKS["lecun2015deep"]),
    ]
    refs = [
        record(PDF_ID, 0, PDF, fields=printed("he2016deep")),
        record(PDF_ID, 1, PDF, fields=printed("lecun2015deep")),
    ]
    recs = normalized([*twins, *refs])
    assert pairs(align_records(recs, CFG).links, recs) == {("lecun2015deep", "pdf_reference#1", "metadata")}


def test_metadata_never_links_different_works_or_conflicting_dois() -> None:
    other = {**WORKS["he2016deep"], "doi": "10.1109/CVPR.2016.90"}
    refs = [
        record(PDF_ID, 0, PDF, fields={**printed("he2016deep"), "doi": "10.9999/elsewhere.1"}),
        record(PDF_ID, 1, PDF, fields=printed("shannon1948mathematical")),
    ]
    recs = normalized([record(BIB_ID, 0, BIB, key="he2016deep", fields=other), *refs])
    assert align_records(recs, CFG).links == ()


def test_metadata_near_the_threshold_is_medium() -> None:
    weak = {"title": WORKS["lecun2015deep"]["title"], "year": "2015"}
    recs = normalized([record(BIB_ID, 0, BIB, key="k", fields=weak), record(PDF_ID, 0, PDF, fields=weak)])
    (link,) = align_records(recs, CFG).links
    assert link.method is LinkMethod.METADATA
    assert link.uncertainty.confidence is Confidence.HIGH  # 10814 + 4087 = 14901 >= upper + margin
    tight = MatchingConfig(upper=14000, lower=4000)
    (link,) = align_records(recs, tight).links
    assert link.uncertainty.confidence is Confidence.MEDIUM
    assert link.uncertainty.reasons == ("link_metadata_near_threshold",)
    assert align_records(recs, MatchingConfig(upper=15000, lower=4000)).links == ()


def test_metadata_needs_title_or_author_agreement() -> None:
    venue_only = {"journal": "Nature", "year": "2015", "volume": "521", "pages": "436--444"}
    recs = normalized(
        [record(BIB_ID, 0, BIB, key="k", fields=venue_only), record(PDF_ID, 0, PDF, fields=venue_only)]
    )
    assert align_records(recs, CFG).links == ()


# -- order ----------------------------------------------------------------------------------------


def _unreadable(n: int, *, labels: bool = False) -> list[BibRecord]:
    return [
        record(PDF_ID, i, PDF, label=f"[{i + 1}]" if labels else None, fields={"title": f"zz{i} qq"})
        for i in range(n)
    ]


def test_order_links_equal_length_lists_as_the_weakest_method() -> None:
    items = [
        record(BBL_ID, i, BBL, key=k, fields={"title": f"item {i} text"}) for i, k in enumerate(KEYS[:3])
    ]
    recs = normalized([*bib(*KEYS), *_unreadable(3), *items])
    result = align_records(recs, CFG)
    got = pairs(result.links, recs)
    for i, k in enumerate(KEYS[:3]):
        assert (k, f"pdf_reference#{i}", "order") in got
        assert (k, f"bbl_bibitem#{i}", "key") in got
    order = [link for link in result.links if link.method is LinkMethod.ORDER]
    assert len(order) == 6
    assert all(link.uncertainty.reasons == ("link_by_order_only",) for link in order)
    assert all(link.uncertainty.confidence is Confidence.MEDIUM for link in order)


def test_order_is_not_used_for_lists_of_different_length() -> None:
    items = [record(BBL_ID, i, BBL, key=k, fields={"title": f"item {i}"}) for i, k in enumerate(KEYS[:3])]
    recs = normalized([*_unreadable(2), *items])
    assert align_records(recs, CFG).links == ()


def test_order_is_not_used_when_labels_contradict() -> None:
    items = [
        record(BBL_ID, i, BBL, key=k, label=f"[{3 - i}]", fields={"title": f"item {i}"})
        for i, k in enumerate(KEYS[:3])
    ]
    refs = [record(PDF_ID, i, PDF, label=f"[{i + 1}]", fields={"title": f"zz{i}"}) for i in range(3)]
    refs[1] = record(PDF_ID, 1, PDF, label="[9]", fields={"title": "zz1"})
    recs = normalized([*refs, *items])
    links = align_records(recs, CFG).links
    assert {link.method for link in links} == {LinkMethod.LABEL}  # [1] <-> [1] and [3] <-> [3] only


def test_order_is_not_used_when_an_earlier_link_crosses_positions() -> None:
    items = [record(BBL_ID, i, BBL, key=k, fields=printed(k)) for i, k in enumerate(KEYS[:2])]
    items.append(record(BBL_ID, 2, BBL, key="x", fields={"title": "unreadable item"}))
    refs = [
        record(PDF_ID, 0, PDF, fields=printed(KEYS[1])),
        record(PDF_ID, 1, PDF, fields=printed(KEYS[0])),
        record(PDF_ID, 2, PDF, fields={"title": "zz"}),
    ]
    recs = normalized([*refs, *items])
    links = align_records(recs, CFG).links
    assert {link.method for link in links} == {LinkMethod.METADATA}
    assert len(links) == 2


# -- anchor disagreement ----------------------------------------------------------------------------


def test_anchor_disagreeing_with_the_printed_label_is_a_finding() -> None:
    refs = [
        record(PDF_ID, 0, PDF, anchor="he2016deep", label="[1]", fields=printed("he2016deep")),
        record(
            PDF_ID, 1, PDF, anchor="vaswani2017attention", label="[2]", fields=printed("vaswani2017attention")
        ),
    ]
    stale = [  # a .bbl from an older compile: the numbers changed hands
        record(
            BBL_ID, 0, BBL, key="vaswani2017attention", label="[1]", fields=printed("vaswani2017attention")
        ),
        record(BBL_ID, 1, BBL, key="he2016deep", label="[2]", fields=printed("he2016deep")),
    ]
    recs = normalized([*refs, *stale])
    result = align_records(recs, CFG)
    findings = result.findings[ANCHOR_MISMATCH]
    assert [f.discriminator for f in findings] == [
        "he2016deep\x1fvaswani2017attention",
        "vaswani2017attention\x1fhe2016deep",
    ]
    assert "cite.he2016deep" in findings[0].message_args["detail"]
    assert findings[0].location is not None and findings[0].location.logical == "cite.he2016deep"
    # the anchors still decide the links
    assert {link.method for link in result.links} == {LinkMethod.HYPERREF_ANCHOR}


def test_anchor_disagreeing_with_list_order_is_a_finding_without_labels() -> None:
    refs = [record(PDF_ID, i, PDF, anchor=k, fields=printed(k)) for i, k in enumerate(KEYS[:2])]
    items = [record(BBL_ID, i, BBL, key=k, fields=printed(k)) for i, k in enumerate(reversed(KEYS[:2]))]
    findings = align_records(normalized([*refs, *items]), CFG).findings[ANCHOR_MISMATCH]
    assert len(findings) == 2
    assert "list position 1" in findings[0].message_args["detail"]


def test_agreeing_anchors_give_no_finding() -> None:
    refs = [
        record(PDF_ID, i, PDF, anchor=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS)
    ]
    items = [record(BBL_ID, i, BBL, key=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS)]
    assert align_records(normalized([*refs, *items]), CFG).findings == {}


def test_extractor_anchor_mismatch_diagnostics_become_findings() -> None:
    d = diagnostic("pdf.anchor_mismatch", {"detail": "2 entries, 3 anchors"})
    result = align_records((), CFG, diagnostics=(d, d))
    (finding,) = result.findings[ANCHOR_MISMATCH]
    assert finding.message_args == {"detail": "2 entries, 3 anchors"}


# -- invariants -----------------------------------------------------------------------------------


def test_result_does_not_depend_on_input_order() -> None:
    refs = [record(PDF_ID, i, PDF, fields=printed(k)) for i, k in enumerate(KEYS)]
    items = [record(BBL_ID, i, BBL, key=k, label=f"[{i + 1}]", fields=printed(k)) for i, k in enumerate(KEYS)]
    recs = normalized([*bib(*KEYS), *refs, *items])
    first = align_records(recs, CFG)
    again = align_records(tuple(reversed(recs)), CFG)
    assert first == again


def test_a_shuffled_bib_aligns_by_key_and_metadata_not_by_order() -> None:
    refs = [record(PDF_ID, i, PDF, fields=printed(k)) for i, k in enumerate(KEYS)]
    items = [record(BBL_ID, i, BBL, key=k, fields=printed(k)) for i, k in enumerate(KEYS)]
    for order in (KEYS, tuple(reversed(KEYS)), (KEYS[2], KEYS[0], KEYS[3], KEYS[1])):
        recs = normalized([*bib(*order), *refs, *items])
        got = pairs(align_records(recs, CFG).links, recs)
        bib_side = {(k, r) for k, r, m in got if k in KEYS}
        assert bib_side == {(k, f"pdf_reference#{i}") for i, k in enumerate(KEYS)} | {
            (k, f"bbl_bibitem#{i}") for i, k in enumerate(KEYS)
        }
        assert all(m in ("key", "metadata", "order") for _, _, m in got)
        assert not any(m == "order" for k, _, m in got if k in KEYS)


def test_at_most_one_link_per_right_record_and_left_artifact() -> None:
    refs = [record(PDF_ID, 0, PDF, anchor="he2016deep", fields=printed("he2016deep"))]
    other_bib = "e" * 64
    recs = normalized([*bib(*KEYS), *bib("he2016deep", artifact=other_bib), *refs])
    links = align_records(recs, CFG).links
    assert len(links) == 2  # one per .bib artifact
    assert len({(link.right_record_id, link.left_record_id[:16]) for link in links}) == 2
