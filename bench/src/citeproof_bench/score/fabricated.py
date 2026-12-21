"""Fabricated-reference, wrong-identifier and hybrid detection (EVALUATION.md sections 6.3 and 10).

* ``P_fab`` / ``R_fab``: positives are ``gold_class = fabricated``; predicted positive iff
  ``LIKELY_FABRICATED``. Scope: every reference of the reference suites (hybrids count as
  negatives). ``R_fab@design`` uses only the track instances that are detectable by design
  (:func:`detectable_on_track`); the ceiling ``|design| / |fabricated|`` is reported beside
  them. The per-item gold flag alone (``fabricated_design_ceiling_gold_flag``) ignores the track
  and is kept only for comparison with earlier reports.
* the suspicion operating point (secondary): flags ``LIKELY_FABRICATED``, ``HYBRID_SUSPECTED``,
  ``ID_POINTS_ELSEWHERE`` and ``IDENTIFIER_CONFLICT``; positives are fabricated, hybrid,
  wrong-DOI and identifier-conflict items;
* wrong DOI (T8): recall of ``ID_POINTS_ELSEWHERE`` or ``IDENTIFIER_CONFLICT`` on ``wrong_doi``
  items, and the precision of ``ID_POINTS_ELSEWHERE`` (predicted ``ID_POINTS_ELSEWHERE`` whose
  item is ``wrong_doi`` or ``identifier_conflict``, or an ``H-TA/VI`` hybrid whose donor DOI is
  in the input: :func:`ipe_true`); as a diagnostic, the recall restricted to
  inputs that carry a DOI, and the share of identifier-error items whose input carries none
  (a style such as IEEEtran drops the DOI);
* hybrids (T9): recall and precision of ``HYBRID_SUSPECTED`` excluding ``H-COAUTH``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Final

from citeproof_bench.score.common import MetricRow, ratio_row
from citeproof_bench.score.items import ScoredRef

__all__ = ["DONOR_IDENTIFIER_HYBRIDS", "detectable_on_track", "fabricated_rows", "ipe_true"]

SUSPICION: Final = frozenset(
    {"LIKELY_FABRICATED", "HYBRID_SUSPECTED", "ID_POINTS_ELSEWHERE", "IDENTIFIER_CONFLICT"}
)
SUSPICION_POSITIVE: Final = frozenset({"fabricated", "hybrid", "wrong_doi", "identifier_conflict"})


def detectable_on_track(it: ScoredRef) -> bool:
    """EVALUATION.md section 6.3 for one track instance: the item is detectable by design (gold
    flag: a syntactically valid, unregistered DOI and at least two relevant search registries for
    its work kind), *and* (a) the rendered input of this track carries the DOI (IEEEtran and
    some entry types in plainnat do not print it; on the paste track the generator's
    ``doi_input``), *and* (c) on the bbl, pdf and paste tracks the record's title was read with
    ``high`` or ``exact`` confidence (the corpus has no per-track
    extraction gold, so the confidence the parser reports for the input record is used; a
    reference the PDF path did not extract is not detectable)."""
    if not it.gold.get("detectable_by_design"):
        return False
    if it.doi_in_input is not True:
        return False
    if it.track in ("bbl", "pdf", "paste", "docx"):
        return it.title_confidence in ("high", "exact")
    return True


#: Hybrid generators whose identifier is taken from the donor work (title and authors of one
#: work, venue and identifier of another).
DONOR_IDENTIFIER_HYBRIDS: Final = frozenset({"H-TA/VI"})


def ipe_true(it: ScoredRef) -> bool:
    """Whether ``ID_POINTS_ELSEWHERE`` ("the identifier points to another work") is a true
    statement about the item: a ``wrong_doi`` or ``identifier_conflict`` item, or a hybrid whose
    DOI was taken from the donor work and is printed in this track's input (scoring rule
    ``ipe-donor-identifier@1``, EVALUATION.md section 13)."""
    if it.gold_class in ("wrong_doi", "identifier_conflict"):
        return True
    return (
        it.gold_class == "hybrid"
        and it.gold.get("generator_type") in DONOR_IDENTIFIER_HYBRIDS
        and it.doi_in_input is True
    )


def fabricated_rows(
    suite: str,
    split: str,
    variant: str,
    strata: Sequence[tuple[str, Callable[[ScoredRef], bool]]],
    items: Sequence[ScoredRef],
) -> list[MetricRow]:
    rows: list[MetricRow] = []
    for name, pred in strata:
        sel = [it for it in items if pred(it)]
        if not sel:
            continue
        fab = [it for it in sel if it.gold_class == "fabricated"]
        accused = [it for it in sel if it.verdict == "LIKELY_FABRICATED"]
        tp = sum(1 for it in accused if it.gold_class == "fabricated")
        rows.append(ratio_row(suite, split, name, variant, "fabricated_precision", tp, len(accused)))
        if fab:
            rows.append(ratio_row(suite, split, name, variant, "fabricated_recall", tp, len(fab)))
            flagged_items = [it for it in fab if it.gold.get("detectable_by_design")]
            rows.append(
                ratio_row(
                    suite,
                    split,
                    name,
                    variant,
                    "fabricated_design_ceiling_gold_flag",
                    len(flagged_items),
                    len(fab),
                )
            )
            design = [it for it in fab if detectable_on_track(it)]
            rows.append(
                ratio_row(suite, split, name, variant, "fabricated_design_ceiling", len(design), len(fab))
            )
            tpd = sum(1 for it in design if it.verdict == "LIKELY_FABRICATED")
            rows.append(
                ratio_row(suite, split, name, variant, "fabricated_recall_at_design", tpd, len(design))
            )
        flagged = [it for it in sel if it.verdict in SUSPICION]
        pos = [it for it in sel if it.gold_class in SUSPICION_POSITIVE]
        tps = sum(1 for it in flagged if it.gold_class in SUSPICION_POSITIVE)
        rows.append(ratio_row(suite, split, name, variant, "suspicion_precision", tps, len(flagged)))
        if pos:
            rows.append(ratio_row(suite, split, name, variant, "suspicion_recall", tps, len(pos)))
        wrong = [it for it in sel if it.gold_class == "wrong_doi"]
        if wrong:
            hit = sum(1 for it in wrong if it.verdict in ("ID_POINTS_ELSEWHERE", "IDENTIFIER_CONFLICT"))
            rows.append(ratio_row(suite, split, name, variant, "wrong_doi_recall", hit, len(wrong)))
            # Some styles (IEEEtran) do not print the DOI: the wrong identifier is then not in
            # the input at all. Diagnostic restriction to inputs that carry a DOI.
            vis = [it for it in wrong if it.input_doi]
            vis_hit = sum(1 for it in vis if it.verdict in ("ID_POINTS_ELSEWHERE", "IDENTIFIER_CONFLICT"))
            rows.append(
                ratio_row(suite, split, name, variant, "wrong_doi_recall_doi_in_input", vis_hit, len(vis))
            )
        id_err = [it for it in sel if it.gold_class in ("wrong_doi", "identifier_conflict")]
        if id_err:
            rows.append(
                ratio_row(
                    suite,
                    split,
                    name,
                    variant,
                    "identifier_error_without_doi_in_input",
                    sum(1 for it in id_err if it.extracted and not it.input_doi),
                    len(id_err),
                )
            )
        ipe = [it for it in sel if it.verdict == "ID_POINTS_ELSEWHERE"]
        ipe_ok = sum(1 for it in ipe if ipe_true(it))
        rows.append(ratio_row(suite, split, name, variant, "id_points_elsewhere_precision", ipe_ok, len(ipe)))
        hyb_scope = [it for it in sel if it.gold.get("generator_type") != "H-COAUTH"]
        hyb = [it for it in hyb_scope if it.gold_class == "hybrid"]
        hs = [it for it in hyb_scope if it.verdict == "HYBRID_SUSPECTED"]
        hs_ok = sum(1 for it in hs if it.gold_class == "hybrid")
        if hyb:
            rows.append(ratio_row(suite, split, name, variant, "hybrid_recall", hs_ok, len(hyb)))
        rows.append(ratio_row(suite, split, name, variant, "hybrid_precision", hs_ok, len(hs)))
    return rows
