"""The corrections stage: input assembly (adopted clusters, key references) and its output."""

from __future__ import annotations

from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.rules.checks import builtin_registry
from citeproof.model.enums import CorrectionMode, DiffOp, RetrievalMode, Verdict
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.corrections import (
    CorrectionsIn,
    adopted_records,
    cluster_retrievals,
    key_references,
    run,
)
from citeproof.pipeline.wiring import load_relevance_table
from citeproof.plugins import PluginSet
from tests.support.factories import make_bib_record, make_candidate, make_provider_record
from tests.unit.corrections.helpers import (
    by_key,
    issue,
    packaged_rules,
    provider_record,
    read,
    registry_diff,
    verification,
)
from tests.unit.duplicates.helpers import run as dup_run


def ctx() -> RunContext:
    return RunContext(
        config=CiteProofConfig(),
        options=RunOptions(command="check", as_of="2026-12-13"),
        as_of_date="2026-12-13",
        checks=builtin_registry(),
        plugins=PluginSet(),
        relevance=load_relevance_table(),
    )


def test_adopted_records_are_the_best_cluster_only() -> None:
    record = make_bib_record()
    same = make_candidate(record, make_provider_record())
    other = make_candidate(
        record, make_provider_record(doi="10.1000/other", provider_record_id="10.1000/other")
    )
    v = verification(record, Verdict.VERIFIED).model_copy(
        update={"best_match": verification(record, Verdict.VERIFIED).best_match.model_copy(  # type: ignore[union-attr]
            update={"work_cluster_id": same.work_cluster_id}
        )}
    )  # fmt: skip
    adopted = adopted_records([v], [other, same])
    assert adopted == {record.record_id: (same.provider_record,)}
    assert adopted_records([], [same]) == {}


DUP = r"""@article{he2016,
  author = {He, Kaiming and Zhang, Xiangyu},
  title  = {Deep Residual Learning},
  year   = {2016},
  doi    = {10.1109/cvpr.2016.90}
}
@article{HeZRS16,
  author = {He, Kaiming and Zhang, Xiangyu},
  title  = {Deep Residual Learning},
  year   = {2016},
  doi    = {10.1109/CVPR.2016.90},
  pages  = {770--778}
}
@misc{user,
  title   = {Uses it},
  related = {he2016, other}
}
"""


def test_key_references_follow_the_migration_map() -> None:
    records = read(DUP)
    result, _ = dup_run(records, citations={"he2016": 1, "HeZRS16": 3})
    refs = key_references(records, result.migration_map)
    keys = by_key(records)
    assert [(r.record_id, r.field, r.after, r.rule_id) for r in refs] == [
        (keys["user"].record_id, "related", "HeZRS16, other", "CP-DUP-001")
    ]
    assert key_references(records, None) == ()


def test_run_plans_attaches_fixes_and_reports_orphans() -> None:
    records = read(DUP)
    keys = by_key(records)
    result, _ = dup_run(records, citations={"he2016": 1, "HeZRS16": 3})
    r = keys["HeZRS16"]
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(r, "volume", "1")])
    out = run(
        ctx(),
        CorrectionsIn(
            issues=(issue("CP-META-006", r),),
            groups=result.groups,
            approvals={"a" * 64: "approved"},
            records=records,
            verifications=(v,),
            rules=packaged_rules(),
            migration_map=result.migration_map,
            key_renames=result.renames,
            ascii_artifacts={r.artifact_id: True},
        ),
    )
    reasons = sorted(c.reason.split(":")[0] for c in out.corrections)
    assert reasons == ["downgraded", "key_migration"]
    by_reason = {c.reason.split(":")[0]: c for c in out.corrections}
    # the volume is added from no retrieved record of the cluster: not a safe fill
    assert by_reason["downgraded"].reason == "downgraded:conflict_unknown; fill:source"
    assert by_reason["key_migration"].diffs[0].op is DiffOp.CHANGE
    assert all(c.mode is CorrectionMode.SUGGEST for c in out.corrections)
    assert out.issues[0].fix == by_reason["downgraded"]
    assert out.orphaned_approvals == ("a" * 64,)
    assert set(out.stage_findings) == {"engine.approval_orphaned"}
    assert {x.key for x in out.review_required} == {"he2016", "HeZRS16", "user"}


def test_run_with_adopted_cluster_allows_autofix() -> None:
    record = make_bib_record(
        key="lecun2015", fields={"title": "Deep learning", "doi": "10.1000/x"}, entry_type="article"
    )
    cand = make_candidate(record, provider_record(volume="521"))
    v = verification(record, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(record, "volume", "521")])
    v = v.model_copy(
        update={"best_match": v.best_match.model_copy(update={"work_cluster_id": cand.work_cluster_id})}  # type: ignore[union-attr]
    )
    out = run(
        ctx(),
        CorrectionsIn(
            issues=(issue("CP-META-006", record),),
            groups=(),
            approvals={},
            records=(record,),
            verifications=(v,),
            candidates=(cand,),
            rules=packaged_rules(),
        ),
    )
    (c,) = out.corrections
    assert c.mode is CorrectionMode.AUTOFIX


def test_cluster_retrievals_prefer_the_identifier_lookup() -> None:
    record = make_bib_record()
    pr = make_provider_record()
    by_search = make_candidate(record, pr).model_copy(update={"retrieval": RetrievalMode.SEARCH})
    by_lookup = make_candidate(record, pr).model_copy(
        update={"retrieval": RetrievalMode.IDENTIFIER_LOOKUP, "candidate_id": "zz:1"}
    )
    other = make_candidate(record, make_provider_record(doi="10.1000/o", provider_record_id="10.1000/o"))
    base = verification(record, Verdict.VERIFIED)
    v = base.model_copy(
        update={
            "best_match": base.best_match.model_copy(update={"work_cluster_id": by_search.work_cluster_id})
        }  # type: ignore[union-attr]
    )
    eid = pr.evidence.evidence_id
    for order in ([by_search, by_lookup, other], [by_lookup, by_search, other]):
        got = cluster_retrievals([v], order)
        assert got[record.record_id][eid] is RetrievalMode.IDENTIFIER_LOOKUP
    assert cluster_retrievals([], [by_search]) == {}


def test_contract_defaults_still_work() -> None:
    """The original three-argument input still runs (no records: nothing to plan)."""
    out = run(ctx(), CorrectionsIn((), (), {}))
    assert out.corrections == () and out.orphaned_approvals == ()
