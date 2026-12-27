"""Correction planning: sources of diffs, writing values, modes, approvals, review rows."""

from __future__ import annotations

import pytest

from citeproof.core.corrections.planner import (
    CorrectionPlan,
    KeyReference,
    autofix_gate,
    plan_corrections,
    select_applicable,
)
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.duplicates import DuplicateGroup, KeyRename
from citeproof.model.enums import (
    ApprovalState,
    Confidence,
    CorrectionKind,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    RecordSourceFormat,
    RetractionStatus,
    Verdict,
    WorkKind,
)
from citeproof.model.fields import Uncertainty
from citeproof.model.issue import Issue
from citeproof.model.person import Person
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.rules import CorrectionPolicy
from citeproof.model.verdict import RetractionReport, VerificationResult
from tests.unit.corrections.helpers import (
    by_key,
    evidence,
    issue,
    looked_up,
    packaged_rules,
    plan,
    provider_record,
    read,
    registry_diff,
    rule,
    verification,
)

BIB = r"""@string{nat = "Nature"}
% A comment that stays.
@article{lecun2015,
  author   = {LeCun, Yann and Bengio, Yoshua},
  title    = {Deep learning for {DNA}},
  journal  = nat,
  year     = 2015,
  month    = {January},
  pages    = {436--444},
  doi      = {10.1000/x},
  x-custom = {keep me}
}

@article{child,
  author   = {Doe, Jane},
  title    = {A paper},
  year     = {2020},
  crossref = {jparent}
}

@article{jparent,
  title     = {Journal issue},
  journal   = {Journal of Tests},
  volume    = {5},
  publisher = {ACM},
  year      = {2020}
}

@misc{nodoi,
  author = {Roe, Rick},
  title  = {Something},
  url    = {https://doi.org/10.1000/y},
  year   = {2019}
}
"""


def _records() -> tuple[BibRecord, ...]:
    return read(BIB)


# -- registry differences claimed by rules ---------------------------------------------------


def volume_case() -> tuple[tuple[BibRecord, ...], BibRecord, VerificationResult, Issue]:
    records = _records()
    r = by_key(records)["lecun2015"]
    d = registry_diff(r, "volume", "521")
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [d], work_kind=WorkKind.JOURNAL_ARTICLE)
    i = issue("CP-META-006", r, expected="521")
    return records, r, v, i


def test_autofix_when_every_gate_holds() -> None:
    records, r, v, i = volume_case()
    adopted = {r.record_id: [provider_record(volume="521", work_kind=WorkKind.JOURNAL_ARTICLE)]}
    out = plan(records, [i], verifications=[v], adopted=adopted, retrievals=looked_up(adopted))
    (c,) = out.corrections
    assert c.mode is CorrectionMode.AUTOFIX
    assert c.reason == "rule:CP-META-006"
    # the missing volume, from the record of the entry's own DOI: a safe fill
    assert c.kind is CorrectionKind.FILL and c.safe and c.added_from == "crossref"
    (d,) = c.diffs
    assert (d.field, d.op, d.before, d.after) == ("volume", DiffOp.ADD, None, "{521}")
    assert d.rule_id == "CP-META-006" and d.basis is DiffBasis.IDENTIFIER_LOOKUP
    assert d.agreeing_lineages == ("crossref",) and d.evidence
    (fixed,) = out.issues
    assert fixed.fix == c
    assert out.review_required == ()  # autofix proposals need no review row


@pytest.mark.parametrize(
    ("adopted", "verdict", "basis", "agreeing", "gate"),
    [
        ([provider_record(volume="521"), provider_record(provider="dblp", volume="52")], None, None, None,
         "conflict"),
        (None, None, None, None, "conflict_unknown"),
        ([provider_record(volume="521")], Verdict.METADATA_MISMATCH, None, None, "verdict"),
        ([provider_record(volume="521")], None, DiffBasis.SEARCH_MATCH, None, "identifier_lookup"),
        ([provider_record(volume="521")], None, None, (), "agreement"),
    ],
)  # fmt: skip
def test_autofix_downgraded_with_the_failing_gate(
    adopted: list[ProviderRecord] | None,
    verdict: Verdict | None,
    basis: DiffBasis | None,
    agreeing: tuple[str, ...] | None,
    gate: str,
) -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    d = registry_diff(
        r,
        "volume",
        "521",
        basis=basis or DiffBasis.IDENTIFIER_LOOKUP,
        agreeing=("crossref",) if agreeing is None else agreeing,
    )
    v = verification(r, verdict or Verdict.VERIFIED_WITH_CORRECTIONS, [d])
    out = plan(
        records,
        [issue("CP-META-006", r)],
        verifications=[v],
        adopted=None if adopted is None else {r.record_id: adopted},
    )
    (c,) = out.corrections
    assert c.mode is CorrectionMode.SUGGEST
    # the fill gates rule the added volume out too (first failing gate as a note); on an entry
    # that is not verified it is not even labelled a fill
    head, _, note = c.reason.partition("; ")
    assert head == f"downgraded:{gate}" and note.startswith("fill:")
    assert not c.safe
    record_level = note in ("fill:verdict", "fill:retraction")
    assert c.kind is (CorrectionKind.FIX if record_level else CorrectionKind.FILL)
    pending = "correction:pending" if record_level else "fill:pending"
    expected = (pending,) if verdict is None else (pending, f"verdict:{verdict.value}")
    assert [x.reasons for x in out.review_required] == [expected]


def test_identity_field_from_search_is_a_suggestion_with_protection() -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    d = registry_diff(r, "title", "Deep learning for dna and rna", basis=DiffBasis.SEARCH_MATCH)
    v = verification(r, Verdict.METADATA_MISMATCH, [d])
    out = plan(records, [issue("CP-META-002", r)], verifications=[v])
    (c,) = out.corrections
    assert c.mode is CorrectionMode.SUGGEST
    (diff,) = c.diffs
    assert diff.before == "{Deep learning for {DNA}}"
    assert diff.after == "{Deep learning for {DNA} and rna}"
    assert diff.rule_id == "CP-META-002"
    assert out.review_required[0].reasons == ("correction:pending", "verdict:METADATA_MISMATCH")


def test_dropped_protection_blocks_autofix_and_is_reported() -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    d = registry_diff(r, "title", "Deep learning")
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [d])
    out = plan(records, [], verifications=[v])
    (c,) = out.corrections
    assert c.diffs[0].after == "{Deep learning}"
    assert "protection_dropped:{DNA}" in c.reason


def test_inherited_value_targets_the_parent() -> None:
    records = _records()
    keys = by_key(records)
    child, parent = keys["child"], keys["jparent"]
    assert "volume" in child.inherited
    d = registry_diff(child, "volume", "6")
    v = verification(child, Verdict.VERIFIED_WITH_CORRECTIONS, [d])
    out = plan(
        records,
        [issue("CP-META-006", child)],
        verifications=[v],
        adopted={child.record_id: [provider_record(volume="6")]},
    )
    (c,) = out.corrections
    (diff,) = c.diffs
    assert c.record_id == child.record_id
    assert diff.target_record_id == parent.record_id
    assert diff.logical_key == "key:jparent"
    assert (diff.field, diff.before, diff.after) == ("volume", "{5}", "{6}")
    assert c.mode is CorrectionMode.SUGGEST and c.reason == "downgraded:inherited"
    pending = {x.record_id for x in out.review_required}
    assert pending == {child.record_id, parent.record_id}


def test_unclaimed_differences_form_a_verdict_correction() -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    a = registry_diff(r, "author", "LeCun, Yann and Hinton, Geoffrey", basis=DiffBasis.SEARCH_MATCH)
    t = registry_diff(r, "@type", "inproceedings", basis=DiffBasis.SEARCH_MATCH)
    v = verification(r, Verdict.METADATA_MISMATCH, [a, t])
    author_issue = issue("CP-META-003", r, discriminator="hinton")
    out = plan(records, [author_issue], verifications=[v])
    (c,) = out.corrections
    assert c.reason == "verdict:METADATA_MISMATCH"
    assert c.mode is CorrectionMode.SUGGEST
    assert [(d.field, d.after, d.rule_id) for d in c.diffs] == [
        ("@type", "inproceedings", None),
        ("author", "{LeCun, Yann and Hinton, Geoffrey}", None),
    ]
    assert out.issues[0].fix == c


@pytest.mark.parametrize(
    "verdict",
    [Verdict.HYBRID_SUSPECTED, Verdict.UNVERIFIED, Verdict.UNRESOLVED, Verdict.NOT_CHECKED],
)
def test_no_registry_correction_without_an_identified_work(verdict: Verdict) -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    d = registry_diff(r, "volume", "521")
    best = verdict is Verdict.HYBRID_SUSPECTED
    v = (
        verification(r, verdict, [d])
        if best
        else verification(r, Verdict.VERIFIED, []).model_copy(
            update={"verdict": verdict, "best_match": None, "field_differences": (d,)}
        )
    )
    out = plan(records, [issue("CP-META-006", r)], verifications=[v])
    assert out.corrections == ()
    assert out.review_required[0].reasons == (f"verdict:{verdict.value}",)


def test_suppressed_issue_proposes_nothing() -> None:
    records, r, v, _ = volume_case()
    out = plan(records, [issue("CP-META-006", r, suppressed=True)], verifications=[v])
    assert out.corrections == ()


def test_points_elsewhere_removal_is_never_autofix() -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    d = registry_diff(r, "doi", None, op=DiffOp.REMOVE)
    v = verification(r, Verdict.ID_POINTS_ELSEWHERE, [d])
    out = plan(records, [issue("CP-INT-002", r)], verifications=[v])
    (c,) = out.corrections
    assert c.mode is CorrectionMode.SUGGEST
    assert (c.diffs[0].op, c.diffs[0].before, c.diffs[0].after) == (DiffOp.REMOVE, "{10.1000/x}", None)
    assert c.diffs[0].evidence


def test_evidence_field_outside_the_verdict_comparison() -> None:
    """A field the verdict policy does not compare may take a rule's evidence value."""
    records = _records()
    r = by_key(records)["lecun2015"]
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(r, "volume", "521")])
    custom = rule("CP-META-007").model_copy(update={"id": "X-ISSN-001"})
    i = issue("CP-META-007", r, expected="0028-0836", evidence_refs=(v.field_differences[0].evidence))
    i = i.model_copy(update={"rule_id": custom.id, "field": "issn"})
    policy = custom.correction_policy.model_copy(update={"field": "issn"})
    rules = (*packaged_rules(), custom.model_copy(update={"correction_policy": policy}))
    out = plan_corrections(records=records, issues=[i], verifications=[v], rules=rules)
    issn = [c for c in out.corrections if c.diffs[0].field == "issn"]
    assert len(issn) == 1
    assert issn[0].diffs[0].after == "{0028-0836}"
    assert issn[0].diffs[0].evidence


# -- rule repairs ----------------------------------------------------------------------------


def test_month_macro_repair_is_bare() -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    out = plan(records, [issue("CP-SYN-008", r, expected="jan", original="{January}")])
    (c,) = out.corrections
    (d,) = c.diffs
    assert (d.field, d.op, d.before, d.after, d.basis, d.rule_id) == (
        "month",
        DiffOp.CHANGE,
        "{January}",
        "jan",
        DiffBasis.RULE,
        "CP-SYN-008",
    )
    assert not d.evidence and c.mode is CorrectionMode.SUGGEST


def test_doi_from_url_is_added() -> None:
    records = _records()
    r = by_key(records)["nodoi"]
    out = plan(records, [issue("CP-INT-010", r, expected="10.1000/y")])
    (c,) = out.corrections
    assert (c.diffs[0].op, c.diffs[0].after, c.diffs[0].basis) == (DiffOp.ADD, "{10.1000/y}", DiffBasis.RULE)


def test_advisory_rule_without_expected_value_proposes_nothing() -> None:
    records = _records()
    r = by_key(records)["lecun2015"]
    out = plan(records, [issue("CP-SYN-008", r, expected=None)])
    assert out.corrections == ()


# -- approvals -------------------------------------------------------------------------------


def _single(text: str = BIB, *, evidence_n: int = 1, value: str = "521") -> Correction:
    records = read(text)
    r = by_key(records)["lecun2015"]
    d = registry_diff(r, "volume", value, evidence_n=evidence_n)
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [d])
    adopted = {r.record_id: [provider_record(volume=value)]}
    out = plan(records, [issue("CP-META-006", r)], verifications=[v], adopted=adopted)
    (c,) = out.corrections
    return c


def test_approval_survives_unrelated_edits_elsewhere() -> None:
    edited = BIB.replace("% A comment that stays.", "% An edited comment.\n@misc{new, title={New}}").replace(
        "{Something}", "{Something else}"
    )
    assert _single().correction_id == _single(edited).correction_id
    assert _single().record_id != _single(edited).record_id  # the display id moved


def test_approval_survives_a_provider_refresh_with_the_same_value() -> None:
    assert _single(evidence_n=1).correction_id == _single(evidence_n=2).correction_id


def test_changed_proposed_value_invalidates_the_approval() -> None:
    old = _single(value="521")
    records = read(BIB)
    r = by_key(records)["lecun2015"]
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(r, "volume", "522")])
    out = plan(
        records,
        [issue("CP-META-006", r)],
        verifications=[v],
        approvals={old.correction_id: "approved"},
    )
    (c,) = out.corrections
    assert c.correction_id != old.correction_id
    assert c.state is ApprovalState.PROPOSED
    assert out.orphaned_approvals == (old.correction_id,)
    (finding,) = out.stage_findings["engine.approval_orphaned"]
    assert finding.discriminator == old.correction_id
    assert finding.message_args["detail"] == f"correction {old.correction_id[:12]} (approved)"


def test_stored_state_is_applied_and_applied_approvals_are_not_orphans() -> None:
    c = _single()
    records = read(BIB)
    r = by_key(records)["lecun2015"]
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(r, "volume", "521")])
    gone = "f" * 64
    out = plan(
        records,
        [issue("CP-META-006", r)],
        verifications=[v],
        approvals={c.correction_id: "rejected", gone: "applied"},
    )
    assert out.corrections[0].state is ApprovalState.REJECTED
    assert out.orphaned_approvals == ()
    assert out.stage_findings == {}


# -- duplicates ------------------------------------------------------------------------------

DUP_BIB = r"""@string{nat = "Nature"}
@article{he2016,
  author = {He, Kaiming and Zhang, Xiangyu},
  title  = {Deep Residual Learning},
  year   = {2016},
  pages  = {770--778},
  doi    = {10.1109/cvpr.2016.90}
}
@article{HeZRS16,
  author  = {He, Kaiming and Zhang, Xiangyu},
  title   = {Deep Residual Learning},
  year    = {2016},
  doi     = {10.1109/CVPR.2016.90},
  journal = nat,
  note    = {cited often}
}
@misc{user,
  title   = {Uses it},
  related = {he2016}
}
"""


def _dup_plan(
    **verdicts: Verdict,
) -> tuple[CorrectionPlan, DuplicateGroup, BibRecord, dict[str, BibRecord]]:
    from tests.unit.duplicates.helpers import run as dup_run

    records = read(DUP_BIB)
    keys = by_key(records)
    result, _ = dup_run(records, citations={"he2016": 1, "HeZRS16": 5})
    (group,) = result.groups
    canonical = keys[next(m.key for m in group.members if m.record_id == group.canonical_record_id) or ""]
    vs = [verification(keys[k], v) for k, v in verdicts.items()]
    logical = "group:" + ",".join(sorted(m.logical_key for m in group.members))
    gi = issue("CP-DUP-001", None, logical_key=logical)
    out = plan(records, [gi], groups=[group], verifications=vs)
    return out, group, canonical, keys


def test_consolidation_keeps_donor_raw_values_and_needs_approval() -> None:
    out, group, canonical, _keys = _dup_plan()
    assert canonical.key == "HeZRS16"
    (c,) = [c for c in out.corrections if c.reason.startswith("consolidation:")]
    assert c.mode is CorrectionMode.SUGGEST and c.record_id == canonical.record_id
    assert all(d.basis is DiffBasis.CONSOLIDATION and d.rule_id == "CP-DUP-001" for d in c.diffs)
    assert out.issues[0].fix == c
    other = next(m.record_id for m in group.members if m.record_id != group.canonical_record_id)
    assert ("duplicate:confirmed",) in [x.reasons for x in out.review_required if x.record_id == other]


def test_consolidation_from_a_member_of_doubtful_identity_is_withheld() -> None:
    out, group, _canonical, _keys = _dup_plan()
    donated = {d.field for c in out.corrections for d in c.diffs}
    other_key = next(m.key for m in group.members if m.record_id != group.canonical_record_id)
    assert other_key is not None
    doubtful, _, _, _ = _dup_plan(**{other_key: Verdict.IDENTIFIER_CONFLICT})
    assert donated  # something was donated by the trusted member
    assert not [c for c in doubtful.corrections if c.reason.startswith("consolidation:")]


def test_key_reference_rewrite() -> None:
    records = read(DUP_BIB)
    keys = by_key(records)
    ref = KeyReference(
        record_id=keys["user"].record_id, field="related", after="HeZRS16", rule_id="CP-DUP-001"
    )
    out = plan(records, key_references=[ref])
    (c,) = out.corrections
    (d,) = c.diffs
    assert (d.field, d.op, d.before, d.after, d.basis, d.rule_id) == (
        "related",
        DiffOp.CHANGE,
        "{he2016}",
        "{HeZRS16}",
        DiffBasis.CONSOLIDATION,
        "CP-DUP-001",
    )


# -- review rows, selection, gates -----------------------------------------------------------


def test_review_required_reasons() -> None:
    records = _records()
    keys = by_key(records)
    r = keys["lecun2015"]
    retracted = verification(
        r,
        Verdict.VERIFIED,
        retraction=RetractionReport(status=RetractionStatus.RETRACTED, sources_checked=("crossref",)),
    )
    unresolved = verification(keys["nodoi"], Verdict.VERIFIED).model_copy(
        update={"verdict": Verdict.UNRESOLVED, "best_match": None}
    )
    low = keys["child"].model_copy(
        update={"uncertainty": Uncertainty(confidence=Confidence.LOW, reasons=("field_boundary_ambiguous",))}
    )
    records = tuple(low if x.record_id == low.record_id else x for x in records)
    rename = KeyRename(record_id=keys["jparent"].record_id, from_key="jparent", to_key="jparent_2")
    out = plan(records, verifications=[retracted, unresolved], key_renames=[rename])
    reasons = {x.key: x.reasons for x in out.review_required}
    assert reasons == {
        "lecun2015": ("retraction:retracted",),
        "nodoi": ("verdict:UNRESOLVED",),
        "child": ("extraction:low",),
        "jparent": ("key:rename",),
    }
    # Unresolved entries are kept: every record is still there, none is touched.
    assert out.corrections == ()


def test_select_applicable() -> None:
    c = _single()
    assert c.mode is CorrectionMode.AUTOFIX
    approved = c.model_copy(update={"state": ApprovalState.APPROVED})
    rejected = c.model_copy(update={"state": ApprovalState.REJECTED})
    assert select_applicable([c]) == ()
    assert select_applicable([c], approve_autofix=True) == (c,)
    assert select_applicable([rejected], approve_autofix=True) == ()
    assert select_applicable([approved]) == (approved,)


def test_gate_order_for_non_bib_records() -> None:
    c = _single()
    policy = rule("CP-META-006").correction_policy
    gate = autofix_gate(
        c.diffs[0],
        policy,
        verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
        source_format=RecordSourceFormat.PDF_REFERENCE,
        adopted=[provider_record(volume="521")],
    )
    assert gate == "source_format"


def test_plan_is_deterministic_under_input_order() -> None:
    records = _records()
    keys = by_key(records)
    r, child = keys["lecun2015"], keys["child"]
    vs = [
        verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(r, "volume", "521")]),
        verification(child, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(child, "volume", "6")]),
    ]
    issues = [issue("CP-META-006", r), issue("CP-META-006", child), issue("CP-SYN-008", r, expected="jan")]
    a = plan(records, issues, verifications=vs)
    b = plan(tuple(reversed(records)), list(reversed(issues)), verifications=list(reversed(vs)))
    assert a.corrections == b.corrections
    assert a.review_required == b.review_required
    assert [c.correction_id for c in a.corrections] == sorted(c.correction_id for c in a.corrections)


# -- remaining autofix gates and the adopted-set conflict check -------------------------------


def _diff(**values: object) -> FieldDiff:
    base: dict[str, object] = {
        "record_id": "cd:1",
        "logical_key": "key:x",
        "key": "x",
        "field": "volume",
        "op": "change",
        "before": "{5}",
        "after": "{6}",
        "basis": "identifier_lookup",
        "evidence": (evidence(),),
        "agreeing_lineages": ("crossref",),
    }
    base.update(values)
    return FieldDiff.model_validate(base)


#: A user rule's autofix policy without ``basis: identifier_lookup`` (packaged autofix rules all
#: have it, so only user rule packs reach the later gates).
USER_POLICY = CorrectionPolicy(mode=CorrectionMode.AUTOFIX, field="volume", from_ref="evidence.best.volume")


def _gate(diff: FieldDiff, adopted: list[ProviderRecord] | None = None) -> str | None:
    return autofix_gate(
        diff,
        USER_POLICY,
        verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
        source_format=RecordSourceFormat.BIBTEX_ENTRY,
        adopted=adopted if adopted is not None else [provider_record(volume="6")],
    )


def test_removal_is_never_autofixed() -> None:
    assert _gate(_diff(op="remove", after=None)) == "removal"


@pytest.mark.parametrize("basis", ["consolidation", "user", "rule"])
def test_consolidation_user_and_rule_diffs_are_never_autofixed(basis: str) -> None:
    values: dict[str, object] = {"basis": basis, "rule_id": "CP-DUP-001"}
    if basis == "rule":
        values.update(evidence=(), agreeing_lineages=())
    assert _gate(_diff(**values)) == "basis"


@pytest.mark.parametrize("name", ["doi", "title", "author"])
def test_identity_field_found_by_search_is_never_autofixed(name: str) -> None:
    diff = _diff(field=name, before="{a}", after="{b}", basis="search_match")
    assert _gate(diff) == "identity_field"


@pytest.mark.parametrize(
    ("name", "after", "agree", "disagree"),
    [
        ("title", "{Deep learning}", {"title": "Deep Learning"}, {"title": "Shallow learning"}),
        (
            "author",
            "{LeCun, Yann and Bengio, Yoshua}",
            {"authors": (Person(raw="Y LeCun", family="LeCun"), Person(raw="Y Bengio", family="Bengio"))},
            {"authors": (Person(raw="Y LeCun", family="LeCun"),)},
        ),
        ("year", "2015", {"year_set": (2015,)}, {"year_set": (2016,)}),
        ("date", "2015", {"year_set": (2015,)}, {"year_set": (2014,)}),
    ],
)
def test_conflict_check_covers_identity_fields(
    name: str, after: str, agree: dict[str, object], disagree: dict[str, object]
) -> None:
    policy = CorrectionPolicy(
        mode=CorrectionMode.AUTOFIX, field="title", from_ref="evidence.best.title", basis="identifier_lookup"
    )

    def gate(adopted: list[ProviderRecord]) -> str | None:
        return autofix_gate(
            _diff(field=name, before="{x}", after=after),
            policy,
            verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
            source_format=RecordSourceFormat.BIBTEX_ENTRY,
            adopted=adopted,
        )

    assert gate([provider_record(**agree)]) is None
    assert gate([provider_record(**agree), provider_record(provider="dblp", **disagree)]) == "conflict"


# -- shared crossref parents ------------------------------------------------------------------

SHARED = r"""
@inproceedings{c1, title = {Paper one}, author = {Doe, J.}, crossref = {proc}}
@inproceedings{c2, title = {Paper two}, author = {Roe, R.}, crossref = {proc}}
@proceedings{proc, booktitle = {Proc. of WIDGETS 2020}, year = {2020}, publisher = {ACM}}
"""


def test_registry_difference_on_a_shared_parent_is_withheld() -> None:
    records = read(SHARED)
    keys = by_key(records)
    c1 = keys["c1"]
    diffs = [registry_diff(c1, "booktitle", "Proc. of GADGETS 2021"), registry_diff(c1, "year", "2021")]
    out = plan(records, verifications=[verification(c1, Verdict.VERIFIED_WITH_CORRECTIONS, diffs)])
    assert all(d.effective_target != keys["proc"].record_id for c in out.corrections for d in c.diffs)
    rows = {x.key: x.reasons for x in out.review_required}
    assert rows == {
        "c1": ("correction:shared_parent",),
        "c2": ("correction:shared_parent",),
        "proc": ("correction:shared_parent",),
    }


def test_registry_difference_on_a_parent_with_one_child_targets_the_parent() -> None:
    records = read(
        SHARED.replace("crossref = {proc}}\n@proceedings", "}\n@proceedings").replace(
            "@inproceedings{c2, title = {Paper two}, author = {Roe, R.}, crossref = {proc}}", ""
        )
    )
    keys = by_key(records)
    c1 = keys["c1"]
    out = plan(
        records,
        verifications=[
            verification(c1, Verdict.VERIFIED_WITH_CORRECTIONS, [registry_diff(c1, "year", "2021")])
        ],
    )
    (c,) = out.corrections
    (d,) = c.diffs
    assert d.target_record_id == keys["proc"].record_id
    assert "shared_parent" not in c.reason


# -- consolidation donors with macros ----------------------------------------------------------

DONORS = r"""@string{nat = "Nature"}
@article{canon, title = {Robust widget estimation}, author = {Doe, Jane and Roe, Richard}, year = {2020},
  doi = {10.1000/w}, volume = {3}, pages = {1--20}}
@article{donor, title = {Robust widget estimation}, author = {Doe, Jane and Roe, Richard}, year = {2020},
  doi = {10.1000/w}, journal = nat # " Physics", publisher = {Evil Press}}
"""


def _donor_plan(verdict: Verdict | None) -> CorrectionPlan:
    from tests.unit.duplicates.helpers import run as run_duplicates

    records = read(DONORS)
    result, _ = run_duplicates(records)
    donor = by_key(records)["donor"]
    vs = [verification(donor, verdict)] if verdict is not None else []
    return plan(records, groups=result.groups, verifications=vs)


def test_macro_value_of_an_untrusted_donor_is_withheld() -> None:
    """The decoded value of ``nat # " Physics"`` is matched to its donor, so the trust check
    applies to it like to the donor's plain values."""
    out = _donor_plan(Verdict.ID_POINTS_ELSEWHERE)
    assert out.corrections == ()


def test_macro_value_of_a_trusted_donor_keeps_the_macro() -> None:
    out = _donor_plan(None)
    (c,) = out.corrections
    journal = next(d for d in c.diffs if d.field == "journal")
    assert journal.after == 'nat # " Physics"'
