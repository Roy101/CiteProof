"""Context builder: rule facts from real stage outputs, then a full engine run over them."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.context import (
    build_engine_input,
    citation_facts,
    citing_context,
    ctx_facts,
    document_facts,
    entry_facts,
    evidence_view,
    group_facts,
    provider_facts,
    record_logical_key,
)
from citeproof.core.rules.engine import run_rules
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import Document, InputArtifact
from citeproof.model.duplicates import DuplicateGroup, GroupMember, PairDecision, RelatedLink
from citeproof.model.enums import (
    CitationVia,
    DuplicateClass,
    InputFormat,
    InputRole,
    MatchDecision,
    Outcome,
    ProviderRole,
    RecordSourceFormat,
    RelatedKind,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.identifiers import Identifier, IdentifierType
from citeproof.model.matching import MatchResult
from citeproof.model.person import Person
from citeproof.model.provider import Relation
from citeproof.model.record import BibRecord
from citeproof.model.render import EngineFinding
from citeproof.model.rules_context import SubFinding
from citeproof.model.verdict import ProviderCoverage, VerificationResult
from tests.support.factories import (
    ARTIFACT_ID,
    DOI,
    make_bib_record,
    make_candidate,
    make_evidence,
    make_evidence_ref,
    make_location,
    make_provider_record,
)
from tests.unit.rules_engine.helpers import AS_OF, full_registry, rule

R0 = f"{ARTIFACT_ID[:16]}:0"
R1 = f"{ARTIFACT_ID[:16]}:1"
R2 = f"{ARTIFACT_ID[:16]}:2"


def cov(provider: str, outcome: Outcome, reason: UnavailableReason | None = None) -> ProviderCoverage:
    return ProviderCoverage(
        provider=provider,
        role=ProviderRole.SEARCH_REGISTRY,
        relevant_to_work_kind=True,
        outcome=outcome,
        unavailable_reason=reason,
        requests=1,
    )


def match(cand: str, decision: MatchDecision = MatchDecision.MATCH, w: int = 15000) -> MatchResult:
    return MatchResult(
        record_id=R0,
        candidate_id=cand,
        work_cluster_id=f"doi:{DOI}",
        comparisons=(),
        constraints=(),
        total_weight=w,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=decision,
        trace=(),
    )


def scenario() -> dict[str, Any]:
    he = make_bib_record(0, "he2016deep")
    he_dup = make_bib_record(1, "He2016Deep")
    pre = make_bib_record(
        2,
        "he2015arxiv",
        fields={"title": "Deep Residual Learning for Image Recognition", "eprint": "1512.03385"},
        authors=(
            Person(raw="He, Kaiming", given="Kaiming", family="He"),
            Person(raw="others", is_others=True),
        ),
    )
    cr_ev = make_evidence()
    cr = make_candidate(he, make_provider_record(cr_ev))
    pre_prec = make_provider_record(
        doi="10.48550/arxiv.1512.03385",
        work_kind=WorkKind.PREPRINT,
        relations=(
            Relation(
                type="is-preprint-of",
                target=Identifier(type=IdentifierType.DOI, value=DOI),
                evidence=make_evidence_ref(cr_ev),
            ),
        ),
    )
    pre_cand = make_candidate(pre, pre_prec)
    verification = VerificationResult(
        record_id=he.record_id,
        verdict=Verdict.VERIFIED,
        policy_version="1",
        work_kind=WorkKind.PROCEEDINGS_ARTICLE,
        best_match=match(cr.candidate_id),
        coverage=(
            cov("crossref", Outcome.FOUND),
            cov("dblp", Outcome.NOT_FOUND),
            cov("openalex", Outcome.UNAVAILABLE, UnavailableReason.RATE_LIMITED),
        ),
    )
    group = DuplicateGroup(
        group_id=DuplicateGroup.compute_id([he.record_id, he_dup.record_id]),
        cls=DuplicateClass.CONFIRMED,
        members=(
            GroupMember(record_id=he.record_id, key=he.key, logical_key=he.logical_key or "", raw_text="x"),
            GroupMember(
                record_id=he_dup.record_id, key=he_dup.key, logical_key=he_dup.logical_key or "", raw_text="y"
            ),
        ),
        cannot_link_checked_all_pairs=True,
        canonical_record_id=he.record_id,
    )
    link = RelatedLink(
        a=pre.record_id, b=f"group:{group.group_id}", kind=RelatedKind.PREPRINT_OF, direction="a_to_b"
    )
    near = PairDecision(
        a=he.record_id,
        b=pre.record_id,
        cls=DuplicateClass.UNRELATED,
        fs_weight=14000,
        cannot_links=("eprint",),
    )
    cites = (
        CitationOccurrence(
            occurrence_id=f"{ARTIFACT_ID[:16]}:c1",
            via=CitationVia.LATEX_COMMAND,
            command="cite",
            keys=("he2016deep", "missing2020"),
            resolved_record_ids=(he.record_id,),
            context="sentence",
            location=make_location(path="paper.tex", line=12),
        ),
        CitationOccurrence(
            occurrence_id=f"{ARTIFACT_ID[:16]}:c2",
            via=CitationVia.LATEX_COMMAND,
            command="citep",
            keys=("he2015arxiv",),
            resolved_record_ids=(pre.record_id,),
            location=make_location(path="paper.tex", line=40),
        ),
    )
    doc = Document(
        artifacts=(
            InputArtifact(
                artifact_id=ARTIFACT_ID,
                path="refs.bib",
                format=InputFormat.BIBTEX,
                role=InputRole.BIBLIOGRAPHY,
                size=1,
            ),
        ),
        records=(he, he_dup, pre),
        citations=cites,
    )
    return {
        "doc": doc,
        "he": he,
        "he_dup": he_dup,
        "pre": pre,
        "verification": verification,
        "candidates": (cr, pre_cand),
        "group": group,
        "link": link,
        "near": near,
    }


def test_ctx_facts_use_as_of_date_and_sorted_sets() -> None:
    c = ctx_facts("2026-12-11", input_formats=["latex", "bibtex", "latex"], style_fields=["title", "author"])
    assert c.as_of_year == 2026 and c.input_formats == ("bibtex", "latex")
    assert c.style_fields == ("author", "title")
    with pytest.raises(ValueError, match="ISO date"):
        ctx_facts("2026")


def test_provider_facts_from_a_record() -> None:
    prec = make_provider_record(flags=("is_retracted",), pages=None, article_number="e12")
    pf = provider_facts(prec, MatchDecision.MATCH)
    assert pf.outcome is Outcome.FOUND and pf.decision is MatchDecision.MATCH
    assert pf.doi == DOI and pf.year == 2016 and pf.author_families == ("He",)
    assert pf.pages == "e12" and pf.is_retracted is True
    assert provider_facts(make_provider_record()).is_retracted is None  # unknown, never False


def test_evidence_view_is_tri_state_per_provider() -> None:
    s = scenario()
    view = evidence_view(s["verification"], [s["candidates"][0]])
    assert view.facts["crossref"].outcome is Outcome.FOUND
    assert view.facts["crossref"].decision is MatchDecision.MATCH
    assert view.facts["dblp"].outcome is Outcome.NOT_FOUND and view.facts["dblp"].title is None
    assert view.facts["openalex"].outcome is Outcome.UNAVAILABLE
    assert view.facts["openalex"].unavailable_reason is UnavailableReason.RATE_LIMITED
    assert "arxiv" not in view.facts  # not consulted: absent, so unresolvable for rules
    assert view.facts["best"].doi == DOI and view.best_provider == "crossref"
    assert view.refs["crossref"] == (s["candidates"][0].provider_record.evidence,)
    # every registry unreachable and no candidate: best is unavailable, never not_found
    down = VerificationResult(
        record_id=R0,
        verdict=Verdict.UNRESOLVED,
        policy_version="1",
        coverage=(cov("crossref", Outcome.UNAVAILABLE, UnavailableReason.TIMEOUT),),
    )
    assert evidence_view(down).facts["best"].outcome is Outcome.UNAVAILABLE
    assert evidence_view(None).facts == {}


def test_entry_facts_from_stage_outputs() -> None:
    s = scenario()
    by_id = {r.record_id: r for r in s["doc"].records}
    he = entry_facts(
        s["he"],
        verification=s["verification"],
        candidates=s["candidates"][:1],
        groups=(s["group"],),
        related=(s["link"],),
        near_duplicate_pairs=(s["near"],),
        near_duplicate_upper=12000,
        records_by_id=by_id,
        citations=s["doc"].citations,
        render_findings=(EngineFinding(code="bibtex.warning.empty_field", key="he2016deep"),),
    )
    assert he.logical_key == "key:he2016deep" and he.type == "inproceedings"
    assert he.original_type == "InProceedings" and he.fields["doi"].value == DOI
    assert he.verdict is Verdict.VERIFIED and he.work_kind is WorkKind.PROCEEDINGS_ARTICLE
    assert he.duplicate_class is DuplicateClass.CONFIRMED and he.is_canonical is True
    assert he.related_keys == {RelatedKind.PREPRINT_OF: ("he2015arxiv",)}
    assert he.related_as_source == ()
    assert he.conflicting_near_duplicates == ("he2015arxiv",)
    assert he.cited is True and he.citation_count == 1
    assert he.render_findings == ("bibtex.warning.empty_field",)
    assert he.author_families == ("He",) and he.author_count == 1 and not he.authors_truncated

    pre = entry_facts(
        s["pre"],
        candidates=s["candidates"][1:],
        related=(s["link"],),
        groups=(s["group"],),
        records_by_id=by_id,
    )
    assert pre.related_as_source == (RelatedKind.PREPRINT_OF,)
    assert pre.related_keys == {RelatedKind.PREPRINT_OF: ("He2016Deep", "he2016deep")}
    assert pre.authors_truncated and pre.author_count == 1
    assert pre.cited is None and pre.citation_count is None  # no manuscript given
    assert pre.published_version_doi is None  # no verification result: nothing is inferred
    # below the duplicates upper threshold the cannot-link pair is not a conflicting near-duplicate
    low = entry_facts(
        s["he"], near_duplicate_pairs=(s["near"],), near_duplicate_upper=20000, records_by_id=by_id
    )
    assert low.conflicting_near_duplicates == ()


def test_published_version_doi_comes_from_the_matched_candidate_relations() -> None:
    s = scenario()
    pre_cand = s["candidates"][1]
    v = VerificationResult(
        record_id=s["pre"].record_id,
        verdict=Verdict.VERIFIED,
        policy_version="1",
        best_match=match(pre_cand.candidate_id).model_copy(update={"record_id": s["pre"].record_id}),
        coverage=(cov("crossref", Outcome.FOUND),),
    )
    facts = entry_facts(s["pre"], verification=v, candidates=(pre_cand,))
    assert facts.published_version_doi == DOI.casefold()


def test_printed_group_members_are_named_by_label_and_position() -> None:
    # Minimised from K-dev-016 and K-validation-003 (PDF track): two printed copies of one
    # reference share one logical key, so CP-DUP-001 said "Entries pdf:X, pdf:X are the same
    # publication". Printed references are named by their label, identical names by position.
    def printed(ordinal: int, label: str | None) -> BibRecord:
        return make_bib_record(ordinal, "x").model_copy(
            update={
                "source_format": RecordSourceFormat.PDF_REFERENCE,
                "key": None,
                "label": label,
                "logical_key": "pdf:426d729c94a04ce3",
                "raw_text": "M. A. Sheridan and K. A. McLaughlin. Dimensions of early experience.",
            }
        )

    def group_of(*recs: BibRecord) -> DuplicateGroup:
        return DuplicateGroup(
            group_id=DuplicateGroup.compute_id([r.record_id for r in recs]),
            cls=DuplicateClass.CONFIRMED,
            members=tuple(
                GroupMember(record_id=r.record_id, key=r.key, logical_key=r.logical_key or "", raw_text="x")
                for r in recs
            ),
            cannot_link_checked_all_pairs=True,
            canonical_record_id=recs[0].record_id,
        )

    labelled = (printed(0, "[1]"), printed(10, "[11]"))
    g = group_facts(group_of(*labelled), None, {r.record_id: r for r in labelled})
    assert (g.keys, g.canonical_key) == (("[1]", "[11]"), "[1]")
    unlabelled = (printed(3, None), printed(7, None))
    g = group_facts(group_of(*unlabelled), None, {r.record_id: r for r in unlabelled})
    assert g.keys == ("He (reference 4)", "He (reference 8)")
    assert g.canonical_key == "He (reference 4)"
    # a key defined twice keeps its key as the canonical name; the list names the positions
    twice = (make_bib_record(2, "pappi2006"), make_bib_record(5, "pappi2006"))
    g = group_facts(group_of(*twice), None, {r.record_id: r for r in twice})
    assert (g.keys, g.canonical_key) == (("pappi2006 (entry 3)", "pappi2006 (entry 6)"), "pappi2006")
    # without the records the logical keys are kept
    assert group_facts(group_of(*labelled)).keys == ("pdf:426d729c94a04ce3", "pdf:426d729c94a04ce3")


def test_group_citation_and_document_facts() -> None:
    s = scenario()
    doc: Document = s["doc"]
    g = group_facts(s["group"], doc.citations)
    assert (g.size, g.keys, g.canonical_key, g.all_cited_known, g.cited_member_count) == (
        2,
        ("he2016deep", "He2016Deep"),
        "he2016deep",
        True,
        1,
    )
    assert group_facts(s["group"]).cited_member_count is None
    c1 = citation_facts(doc.citations[0], [r.key for r in doc.records if r.key])
    assert c1.unresolved_keys == ("missing2020",) and c1.resolved is False
    c2 = citation_facts(doc.citations[1], ["HE2015ARXIV"])
    assert c2.resolved is True and c2.unresolved_keys == ()
    sf = SubFinding(discriminator="b", message_args={"detail": "x"})
    d = document_facts(doc, style="plain", stage_findings={"bibtex.failed_block": [sf], "render.error": []})
    assert d.record_count == 3 and d.citation_count == 2
    assert d.cited_but_missing == ("missing2020",)
    assert d.uncited == ("He2016Deep",)
    assert set(d.stage_findings) == {"bibtex.failed_block"}


def test_citing_context_is_position_free() -> None:
    occ = scenario()["doc"].citations[0]
    moved = occ.model_copy(update={"location": make_location(path="paper.tex", line=999)})
    assert citing_context(occ) == citing_context(moved)
    assert citing_context(occ) != citing_context(occ.model_copy(update={"postnote": "p. 3"}))


def test_record_logical_key_fallbacks() -> None:
    r = make_bib_record(0, "Key1")
    assert record_logical_key(r) == "key:key1"
    assert record_logical_key(r.model_copy(update={"logical_key": None})) == "key:key1"


def test_full_run_over_built_context() -> None:
    """End to end: stage outputs -> EngineInput -> issues; an unavailable registry never fires."""
    s = scenario()
    inp = build_engine_input(
        s["doc"],
        ctx_facts(AS_OF, style="plain", input_formats=["bibtex", "latex"], backend="bibtex"),
        verifications=(s["verification"],),
        candidates=s["candidates"],
        groups=(s["group"],),
        related=(s["link"],),
        near_duplicate_pairs=(s["near"],),
        near_duplicate_upper=12000,
    )
    assert [e.facts.key for e in inp.entries] == ["he2016deep", "He2016Deep", "he2015arxiv"]
    assert len(inp.groups) == 1 and inp.groups[0].member_logical_keys == ("key:he2016deep", "key:he2016deep")
    assert inp.citations[0].logical_keys == ("key:he2016deep",)
    rules = [
        rule(  # needs openalex (unavailable) -> not evaluable, never a finding
            id="TEST-META-010",
            name="oa",
            conditions={"exists": "evidence.openalex.title"},
            required_evidence=[{"source": "openalex", "fields": ["title"]}],
        ),
        rule(  # reads the unavailable provider without required_evidence -> unknown
            id="TEST-META-011",
            name="oa-raw",
            conditions={"not": {"exists": "evidence.openalex.title"}},
        ),
        rule(
            id="TEST-META-012",
            name="title-differs",
            field="title",
            message="${key}: ${provider} says ${expected}",
            conditions={"not": {"equals": {"ref": "entry.fields.title", "other": "evidence.best.title"}}},
            required_evidence=[{"source": "crossref", "fields": ["title"]}],
            correction_policy={"mode": "suggest", "field": "title", "from_ref": "evidence.crossref.title"},
        ),
        rule(
            id="TEST-COV-001",
            name="unresolved",
            category="coverage",
            scope="citation",
            message="${keys}: ${cited_key}",
            conditions={"check": {"name": "coverage.unresolved_keys"}},
            applicable_formats=["latex"],
        ),
        rule(
            id="TEST-DUP-001",
            name="dups",
            category="duplicates",
            scope="group",
            message="${count}: ${keys}",
            conditions={"equals": {"ref": "group.cls", "value": "confirmed"}},
        ),
    ]
    res = run_rules(rules, full_registry(), inp, as_of_date=AS_OF)
    counts = {a.rule_id: a for a in res.applicability}

    def row(rid: str) -> tuple[int, int, int, int, int, int]:
        a = counts[rid]
        return (a.evaluated, a.not_applicable, a.not_evaluable, a.passed, a.findings, a.unknown)

    assert row("TEST-META-010") == (3, 0, 3, 0, 0, 0)  # openalex unavailable (he) or absent (others)
    assert row("TEST-META-011") == (3, 0, 0, 0, 0, 3)  # unresolvable -> unknown, never true
    # he: same title as the best match -> passed; he_dup: no evidence -> not evaluable;
    # he2015arxiv: a crossref candidate but no verification, so evidence.best is absent -> unknown
    assert row("TEST-META-012") == (3, 0, 1, 1, 0, 1)
    assert [i.message for i in res.issues if i.rule_id == "TEST-COV-001"] == [
        "he2016deep, missing2020: missing2020"
    ]
    assert [i.message for i in res.issues if i.rule_id == "TEST-DUP-001"] == ["2: he2016deep, He2016Deep"]
    for a in res.applicability:
        assert a.evaluated == a.not_applicable + a.not_evaluable + a.passed + a.findings + a.unknown
