"""Registry-evidence relations: preprint links, update notices and identity assertions."""

from __future__ import annotations

from citeproof.core.duplicates.linkage import ID_DISJOINT, NOTICE_TITLE_RULE
from citeproof.core.duplicates.relations import (
    REGISTRY_IDENTICAL_RULE,
    REGISTRY_PREPRINT_RULE,
    REGISTRY_UPDATE_RULE,
    RecordEvidence,
    evidence_for,
    registry_relation,
    relation_type_key,
)
from citeproof.model.enums import (
    DuplicateClass,
    IdentifierType,
    MatchDecision,
    RelatedKind,
    UpdateType,
    Verdict,
    WorkKind,
)
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.matching import MatchResult
from citeproof.model.provider import ProviderRecord, Relation, UpdateNotice
from citeproof.model.verdict import VerificationResult
from tests.support.factories import make_candidate, make_evidence_ref, make_provider_record
from tests.unit.duplicates.helpers import ARTIFACT, records, run

REF = make_evidence_ref()


def _rid(n: int) -> str:
    return f"{ARTIFACT[:16]}:{n}"


def _record(doi: str | None = None, arxiv: str | None = None, **kw: object) -> ProviderRecord:
    fields: dict[str, object] = {
        "identifiers": IdentifierSet(doi=doi, arxiv=arxiv),
        "provider_record_id": doi or arxiv,
    }
    fields.update(kw)
    return make_provider_record(doi=doi or "10.1000/none", **fields)


def _ev(n: int, kind: WorkKind, keys: tuple[str, ...], *recs: ProviderRecord) -> RecordEvidence:
    return RecordEvidence(record_id=_rid(n), work_kind=kind, id_keys=tuple(sorted(keys)), records=tuple(recs))


def test_relation_type_keys_ignore_case_and_punctuation() -> None:
    assert relation_type_key("is-preprint-of") == relation_type_key("IsPreprintOf") == "ispreprintof"
    assert relation_type_key("arxiv:doi") == "arxivdoi"


def test_crossref_is_preprint_of() -> None:
    rel = Relation(
        type="is-preprint-of", target=Identifier(type=IdentifierType.DOI, value="10.1364/oe.1"), evidence=REF
    )
    pre = _ev(
        0, WorkKind.PREPRINT, ("doi:10.1364/opticaopen.1",), _record("10.1364/opticaopen.1", relations=(rel,))
    )
    pub = _ev(1, WorkKind.JOURNAL_ARTICLE, ("doi:10.1364/oe.1",))
    found = registry_relation(pre, pub)
    assert found is not None
    assert (found.kind, found.source, found.rule_id) == (
        RelatedKind.PREPRINT_OF,
        _rid(0),
        REGISTRY_PREPRINT_RULE,
    )
    assert found.evidence == (REF,)
    assert registry_relation(pub, pre) == found


def test_is_version_of_needs_a_preprint_subject() -> None:
    rel = Relation(
        type="IsVersionOf", target=Identifier(type=IdentifierType.DOI, value="10.5281/zenodo.1"), evidence=REF
    )
    version = _ev(
        0, WorkKind.DATASET, ("doi:10.5281/zenodo.2",), _record("10.5281/zenodo.2", relations=(rel,))
    )
    concept = _ev(1, WorkKind.DATASET, ("doi:10.5281/zenodo.1",))
    assert registry_relation(version, concept) is None
    arxiv_rel = Relation(
        type="IsVersionOf", target=Identifier(type=IdentifierType.DOI, value="10.1016/j.plb.1"), evidence=REF
    )
    arxiv = _ev(
        0, WorkKind.PREPRINT, ("arxiv:1207.7214",), _record(arxiv="1207.7214", relations=(arxiv_rel,))
    )
    journal = _ev(1, WorkKind.JOURNAL_ARTICLE, ("doi:10.1016/j.plb.1",))
    found = registry_relation(arxiv, journal)
    assert found is not None and found.kind is RelatedKind.PREPRINT_OF


def test_has_preprint_points_from_the_published_record() -> None:
    rel = Relation(
        type="has-preprint", target=Identifier(type=IdentifierType.ARXIV, value="2101.00001"), evidence=REF
    )
    pub = _ev(0, WorkKind.JOURNAL_ARTICLE, ("doi:10.1000/j",), _record("10.1000/j", relations=(rel,)))
    # the preprint is known only through its arXiv DataCite DOI
    pre = _ev(1, WorkKind.PREPRINT, ("arxiv:2101.00001",))
    found = registry_relation(pub, pre)
    assert found is not None and found.source == _rid(1)


def test_relation_to_the_subjects_own_identifier_is_ignored() -> None:
    rel = Relation(
        type="is-preprint-of", target=Identifier(type=IdentifierType.DOI, value="10.1000/same"), evidence=REF
    )
    a = _ev(0, WorkKind.PREPRINT, ("doi:10.1000/same",), _record("10.1000/same", relations=(rel,)))
    b = _ev(1, WorkKind.JOURNAL_ARTICLE, ("doi:10.1000/same",))
    assert registry_relation(a, b) is None


def test_update_notices() -> None:
    for update, kind in (
        (UpdateType.CORRECTION, RelatedKind.ERRATUM),
        (UpdateType.RETRACTION, RelatedKind.RETRACTION_NOTICE),
        (UpdateType.EXPRESSION_OF_CONCERN, RelatedKind.RETRACTION_NOTICE),
        (UpdateType.NEW_VERSION, RelatedKind.OTHER_VERSION),
    ):
        notice = UpdateNotice(type=update, notice_doi="10.1088/notice", source="publisher", evidence=REF)
        article = _ev(
            0,
            WorkKind.JOURNAL_ARTICLE,
            ("doi:10.1088/article",),
            _record("10.1088/article", updates=(notice,)),
        )
        erratum = _ev(1, WorkKind.NOTICE, ("doi:10.1088/notice",))
        found = registry_relation(article, erratum)
        assert found is not None
        assert (found.kind, found.source, found.rule_id) == (kind, _rid(1), REGISTRY_UPDATE_RULE)
    other = UpdateNotice(
        type=UpdateType.REINSTATEMENT, notice_doi="10.1088/notice", source="publisher", evidence=REF
    )
    article = _ev(
        0, WorkKind.JOURNAL_ARTICLE, ("doi:10.1088/article",), _record("10.1088/article", updates=(other,))
    )
    assert registry_relation(article, _ev(1, WorkKind.NOTICE, ("doi:10.1088/notice",))) is None


def test_is_identical_to() -> None:
    rel = Relation(
        type="is-identical-to", target=Identifier(type=IdentifierType.DOI, value="10.1000/b"), evidence=REF
    )
    a = _ev(0, WorkKind.JOURNAL_ARTICLE, ("doi:10.1000/a",), _record("10.1000/a", relations=(rel,)))
    b = _ev(1, WorkKind.JOURNAL_ARTICLE, ("doi:10.1000/b",))
    found = registry_relation(a, b)
    assert found is not None and found.kind == "identical" and found.rule_id == REGISTRY_IDENTICAL_RULE


def test_missing_evidence_gives_no_relation() -> None:
    assert registry_relation(None, _ev(1, WorkKind.UNKNOWN, ())) is None


def test_registry_evidence_drives_the_engine() -> None:
    """Different titles (no heuristic applies): only the registry links them, and the link
    carries the registry evidence; an update notice outranks the title heuristic."""
    text = """
@misc{pre, title = {A Preliminary Study of Soil Microbes}, author = {Doe, Jane}, year = {2020},
  doi = {10.1101/2020.01.01.1}}
@article{pub, title = {Soil Microbiome Dynamics Across Seasons}, author = {Doe, Jane}, year = {2021},
  journal = {Nature Microbiology}, doi = {10.1038/s41564-021-1}}
@article{fix, title = {Erratum: A Preliminary Study of Soil Microbes}, author = {Doe, Jane}, year = {2021},
  journal = {bioRxiv}, doi = {10.1101/notice.1}}
"""
    recs = records(text)
    rel = Relation(
        type="is-preprint-of",
        target=Identifier(type=IdentifierType.DOI, value="10.1038/s41564-021-1"),
        evidence=REF,
    )
    notice = UpdateNotice(
        type=UpdateType.CORRECTION, notice_doi="10.1101/notice.1", source="publisher", evidence=REF
    )
    pre_ev = _ev(
        0,
        WorkKind.PREPRINT,
        ("doi:10.1101/2020.01.01.1",),
        _record("10.1101/2020.01.01.1", relations=(rel,), updates=(notice,)),
    )
    pub_ev = _ev(1, WorkKind.JOURNAL_ARTICLE, ("doi:10.1038/s41564-021-1",))
    fix_ev = _ev(2, WorkKind.NOTICE, ("doi:10.1101/notice.1",))
    result, by_id = run(recs, evidence={"pre": pre_ev, "pub": pub_ev, "fix": fix_ev})
    kinds = {(by_id[li.a].key, by_id[li.b].key, li.kind, li.direction): li for li in result.related}
    assert set(kinds) == {
        ("pre", "pub", RelatedKind.PREPRINT_OF, "a_to_b"),
        ("pre", "fix", RelatedKind.ERRATUM, "b_to_a"),
    }
    assert kinds[("pre", "pub", RelatedKind.PREPRINT_OF, "a_to_b")].evidence == (REF,)
    assert kinds[("pre", "fix", RelatedKind.ERRATUM, "b_to_a")].rule_ids == (REGISTRY_UPDATE_RULE,)
    assert NOTICE_TITLE_RULE not in {r for li in result.related for r in li.rule_ids}
    assert result.groups == ()


def test_evidence_for_reads_the_matched_records() -> None:
    (rec,) = records(
        "@misc{pre, title = {Deep Residual Learning for Image Recognition}, author = {He, Kaiming}}"
    )
    rel = Relation(
        type="arxiv:doi",
        target=Identifier(type=IdentifierType.DOI, value="10.1109/cvpr.2016.90"),
        evidence=REF,
    )
    prec = _record(
        arxiv="1512.03385", relations=(rel,), provider_record_id="1512.03385", work_kind=WorkKind.PREPRINT
    )
    prec = prec.model_copy(update={"identifiers": IdentifierSet(arxiv="1512.03385")})
    cand = make_candidate(rec, prec)
    match = MatchResult(
        record_id=rec.record_id,
        candidate_id=cand.candidate_id,
        work_cluster_id="arxiv:1512.03385",
        comparisons=(),
        constraints=(),
        total_weight=20000,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(),
    )
    ver = VerificationResult(
        record_id=rec.record_id,
        verdict=Verdict.VERIFIED,
        policy_version="1.0.0",
        work_kind=WorkKind.PREPRINT,
        best_match=match,
    )
    ev = evidence_for(rec.record_id, WorkKind.OTHER, (), ver, {cand.candidate_id: cand})
    assert ev.work_kind is WorkKind.PREPRINT
    assert ev.id_keys == ("arxiv:1512.03385",)
    assert ev.records == (prec,)
    pub = RecordEvidence(
        record_id="z", work_kind=WorkKind.PROCEEDINGS_ARTICLE, id_keys=("doi:10.1109/cvpr.2016.90",)
    )
    found = registry_relation(ev, pub)
    assert found is not None and found.kind is RelatedKind.PREPRINT_OF
    no_match = evidence_for(rec.record_id, WorkKind.OTHER, ("doi:10.1/x",), None, {})
    assert no_match.records == () and no_match.id_keys == ("doi:10.1/x",)
    assert DuplicateClass.RELATED.value == "related"


def test_registry_identity_clears_the_disjoint_identifier_cannot_link() -> None:
    """Two entries whose identifiers are of different kinds and share none (an arXiv id and a
    repository DOI) are kept apart (``id.disjoint``) unless a registry states that the two
    identifiers name the same item (``is-identical-to``): then they are one CONFIRMED group."""
    text = """
@misc{arx, title = {Fast Topological Clustering with Wasserstein Distance}, author = {Songdechakraiwut, Tananun},
  year = {2021}, eprint = {2112.00101}, archiveprefix = {arXiv}}
@misc{zen, title = {Fast Topological Clustering with Wasserstein Distance}, author = {Songdechakraiwut, Tananun},
  year = {2021}, doi = {10.5281/zenodo.5729771}}
"""
    recs = records(text)
    rel = Relation(
        type="IsIdenticalTo",
        target=Identifier(type=IdentifierType.DOI, value="10.5281/zenodo.5729771"),
        evidence=REF,
    )
    arx_rec = _record(arxiv="2112.00101", relations=(rel,), provider_record_id="2112.00101")
    arx_ev = _ev(0, WorkKind.PREPRINT, ("arxiv:2112.00101",), arx_rec)
    zen_ev = _ev(1, WorkKind.PREPRINT, ("doi:10.5281/zenodo.5729771",))
    result, by_id = run(recs, evidence={"arx": arx_ev, "zen": zen_ev})
    assert [(g.cls, sorted(by_id[m.record_id].key or "" for m in g.members)) for g in result.groups] == [
        (DuplicateClass.CONFIRMED, ["arx", "zen"])
    ]
    assert result.near_duplicates == ()
    # control: without the registry relation the pair stays a cannot-link (CP-DUP-008)
    plain = _ev(0, WorkKind.PREPRINT, ("arxiv:2112.00101",), _record(arxiv="2112.00101"))
    result, _ = run(recs, evidence={"arx": plain, "zen": zen_ev})
    assert result.groups == ()
    assert len(result.near_duplicates) == 1
    assert ID_DISJOINT in result.near_duplicates[0].cannot_links
