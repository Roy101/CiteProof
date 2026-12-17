"""A journal article whose DOI resolves to another work is not a preprint of its copies.

Minimised from benchmark item D-dev-006: ``sundar20164jlb`` is the journal article "Multiple
depot ring star problem" (Journal of Global Optimization 67(3)) with the arXiv DOI of an
unrelated paper. The DOI resolved to a preprint, the verification matched no record
(ID_POINTS_ELSEWHERE) and still carried the resolved kind ``preprint``, so the duplicate
analysis called the entry a preprint of the two other copies of the article and CP-DUP-005
and CP-STAT-003 said "Preprint 'sundar20164jlb' and its published version ...".
"""

from __future__ import annotations

from citeproof.core.duplicates.linkage import PREPRINT_HEURISTIC_RULE, classify, dup_record
from citeproof.core.duplicates.relations import evidence_for
from citeproof.model.enums import RelatedKind, Verdict, WorkKind
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.stages.normalize import entry_work_kind
from tests.unit.duplicates.helpers import DCFG, MCFG, by_key, records

SUNDAR = r"""
@article{sundar2016dhnl,
  author = {Sundar, Kaarthik and Rathinam, Sivakumar},
  title = {Multiple depot ring star problem: a polyhedral study and an exact algorithm},
  journal = {Journal of Global Optimization}, volume = {67}, number = {3}, pages = {527-551},
  year = {2016}, doi = {10.1007/s10898-016-0431-7}}
@article{sundar20164jlb,
  author = {Sundar, Kaarthik and Rathinam, Sivakumar},
  title = {Multiple depot ring star problem: a polyhedral study and an exact algorithm},
  journal = {Journal of Global Optimization}, volume = {67}, number = {3}, pages = {527-551},
  year = {2016}, doi = {10.48550/arxiv.1801.04320}}
@misc{klein2018,
  author = {Sundar, Kaarthik and Rathinam, Sivakumar},
  title = {Multiple depot ring star problem: a polyhedral study and an exact algorithm},
  year = {2016}, eprint = {1801.04320}, archiveprefix = {arXiv}}
"""


def test_kind_of_an_unmatched_verification_is_not_used() -> None:
    rec = by_key(records(SUNDAR))["sundar20164jlb"]
    elsewhere = VerificationResult(
        record_id=rec.record_id,
        verdict=Verdict.ID_POINTS_ELSEWHERE,
        policy_version="1.0.0",
        work_kind=WorkKind.PREPRINT,
    )
    ev = evidence_for(rec.record_id, WorkKind.JOURNAL_ARTICLE, (), elsewhere, {})
    assert ev.work_kind is WorkKind.JOURNAL_ARTICLE


def test_entry_naming_a_journal_is_never_the_preprint_side() -> None:
    recs = by_key(records(SUNDAR))
    published = dup_record(recs["sundar2016dhnl"], entry_work_kind(recs["sundar2016dhnl"]))
    # even when its kind says preprint (an arXiv DOI), an entry that names a journal describes
    # the published article
    wrong = dup_record(recs["sundar20164jlb"], WorkKind.PREPRINT)
    out = classify(published, wrong, DCFG, MCFG)
    assert out.decision.related_kind is not RelatedKind.PREPRINT_OF
    assert PREPRINT_HEURISTIC_RULE not in out.decision.rule_ids


def test_a_real_preprint_entry_is_still_related() -> None:
    recs = by_key(records(SUNDAR))
    published = dup_record(recs["sundar2016dhnl"], entry_work_kind(recs["sundar2016dhnl"]))
    preprint = dup_record(recs["klein2018"], WorkKind.PREPRINT)
    out = classify(published, preprint, DCFG, MCFG)
    assert out.decision.related_kind is RelatedKind.PREPRINT_OF
