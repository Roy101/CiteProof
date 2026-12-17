"""Contract tests: model construction, invariants, canonical JSON determinism, rule schema."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from datetime import UTC, datetime, timedelta, timezone
from io import StringIO

import pytest
from pydantic import SecretStr, ValidationError
from ruamel.yaml import YAML

from citeproof import __version__
from citeproof.config.models import CiteProofConfig, NetworkConfig
from citeproof.core.hashing import state_hashes
from citeproof.model import (
    AnalysisResult,
    BBox,
    BibRecord,
    Candidate,
    CitationOccurrence,
    CitationVia,
    Confidence,
    ConstraintOutcome,
    Correction,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    Document,
    DuplicateClass,
    DuplicateGroup,
    Evidence,
    EvidenceKind,
    EvidenceRef,
    FieldComparison,
    FieldDiff,
    FieldValue,
    Fingerprints,
    GroupMember,
    Identifier,
    IdentifierSet,
    IdentifierType,
    InputArtifact,
    InputFormat,
    InputRole,
    Issue,
    KeyMigration,
    KeyMigrationMap,
    LookupResult,
    MatchDecision,
    MatchResult,
    OutboundQuery,
    Outcome,
    PairDecision,
    PdfRegion,
    Person,
    Provenance,
    ProvenanceKind,
    ProviderCoverage,
    ProviderRecord,
    ProviderRole,
    RecordSourceFormat,
    Report,
    RetrievalMode,
    Rule,
    RuleCategory,
    RuleFileAdapter,
    RunManifest,
    RunMode,
    Severity,
    SnapshotEntry,
    SnapshotEntryKind,
    SnapshotManifest,
    SoftwareVersions,
    SourceLocation,
    TraceStep,
    TriState,
    UnavailableReason,
    Uncertainty,
    Verdict,
    VerificationResult,
    WorkKind,
    sha256_hex,
)
from citeproof.model.base import CPModel
from citeproof.model.rules import AllOf, Check, NotOp, iter_condition_nodes
from citeproof.pipeline.stages import STAGE_ORDER
from citeproof.providers.base import ProviderCall, default_http_outcome
from citeproof.providers.registry import builtin_names
from citeproof.providers.transport import (
    Credential,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    TransportError,
    exchange_for_response,
)

ART = sha256_hex(b"@article{he2016deep, ...}")
T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
DOI = "10.1109/cvpr.2016.90"
Q_DOI = OutboundQuery(
    provider="crossref",
    mode=RetrievalMode.IDENTIFIER_LOOKUP,
    identifier=Identifier(type=IdentifierType.DOI, value=DOI),
)
Q_SEARCH = OutboundQuery(
    provider="crossref",
    mode=RetrievalMode.SEARCH,
    title="Deep residual learning",
    title_confidence=Confidence.EXACT,
    author_surnames=("He",),
    year=2016,
)
REQ = HttpRequest(provider="crossref", url=f"https://api.crossref.org/works/{DOI}", queries=(Q_DOI,))


# --------------------------------------------------------------------------- builders
def make_evidence(
    status: int = 200, outcome: Outcome = Outcome.FOUND, when: datetime = T0, **kw: object
) -> Evidence:
    resp = HttpResponse(
        request_fingerprint=REQ.fingerprint(),
        status=status,
        headers=(("content-type", "application/json"),),
        body=b'{"message":{}}',
        retrieved_at=when,
    )
    ex = exchange_for_response(REQ, resp)
    fields: dict[str, object] = dict(
        kind=EvidenceKind.HTTP,
        provider="crossref",
        adapter_version="1.0.0",
        request_fingerprint=REQ.fingerprint(),
        exchange_id=ex.exchange_id,
        method="GET",
        sanitized_url=REQ.sanitized_url(),
        http_status=status,
        outcome=outcome,
        response_sha256=sha256_hex(b'{"message":{}}'),
        response_media_type="application/json",
        response_size=14,
        json_paths_used=("$.message.title[0]", "$.message.author", "$.message.DOI"),
        retrieved_at=when,
    )
    fields.update(kw)
    return Evidence.build(**fields)


def make_record(ordinal: int = 0, key: str = "he2016deep") -> BibRecord:
    loc = SourceLocation(
        artifact_id=ART,
        path="refs.bib",
        line=3,
        column=1,
        end_line=9,
        end_column=2,
        byte_start=40,
        byte_end=260,
        logical=key,
    )
    prov = Provenance(kind=ProvenanceKind.INPUT, location=loc)
    fields = {
        "title": FieldValue(
            name="title",
            raw="Deep Residual Learning for Image {Recognition}",
            value="Deep Residual Learning for Image Recognition",
            provenance=prov,
        ),
        "doi": FieldValue(
            name="doi",
            raw="10.1109/CVPR.2016.90",
            value="10.1109/cvpr.2016.90",
            provenance=Provenance(
                kind=ProvenanceKind.NORMALIZED, location=loc, transforms=("normalize.doi@1",)
            ),
        ),
        "x-custom": FieldValue(name="x-custom", raw="kept", value="kept", provenance=prov),
    }
    return BibRecord(
        record_id=f"{ART[:16]}:{ordinal}",
        artifact_id=ART,
        ordinal=ordinal,
        source_format=RecordSourceFormat.BIBTEX_ENTRY,
        key=key,
        logical_key=f"key:{key.casefold()}",
        entry_type="inproceedings",
        original_entry_type="InProceedings",
        fields=fields,
        authors=(
            Person(raw="He, Kaiming", given="Kaiming", family="He"),
            Person(raw='M{\\"u}ller, J.', given="J.", family="Müller"),
            Person(raw="others", is_others=True),
        ),
        identifiers=IdentifierSet(
            doi="10.1109/cvpr.2016.90",
            arxiv="1512.03385",
            arxiv_version=1,
            isbn=("9781467388511",),
            issn=("1063-6919",),
        ),
        raw_text="@InProceedings{he2016deep, ...}",
        location=loc,
    )


def make_report() -> Report:
    ev = make_evidence()
    ref = EvidenceRef(evidence_id=ev.evidence_id, provider="crossref", json_paths=("$.message.title[0]",))
    rec = make_record()
    rec2 = make_record(1, "HeZRS16")
    q = Q_DOI
    prec = ProviderRecord(
        provider="crossref",
        provider_record_id="10.1109/cvpr.2016.90",
        identifiers=IdentifierSet(doi="10.1109/cvpr.2016.90"),
        title="Deep Residual Learning for Image Recognition",
        authors=(Person(raw="Kaiming He", given="Kaiming", family="He"),),
        work_kind=WorkKind.PROCEEDINGS_ARTICLE,
        provider_type="proceedings-article",
        evidence=ref,
    )
    LookupResult(
        provider="crossref", query=q, outcome=Outcome.FOUND, records=(prec,), evidence_ids=(ev.evidence_id,)
    )
    cand = Candidate(
        candidate_id="crossref:10.1109/cvpr.2016.90",
        record_id=rec.record_id,
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        query=q,
        provider_record=prec,
        rank=0,
        work_cluster_id=f"doi:{DOI}",
    )
    comp = FieldComparison(
        field="title",
        comparator="title.indel_ratio@1",
        left="a",
        right="a",
        score=1 / 3,
        level="exact",
        weight=10814,
    )
    assert comp.score == 0.333333
    match = MatchResult(
        record_id=rec.record_id,
        candidate_id=cand.candidate_id,
        work_cluster_id=f"doi:{DOI}",
        comparisons=(comp,),
        constraints=(ConstraintOutcome(constraint_id="doi.conflict", result=TriState.TRUE),),
        total_weight=14000,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=MatchDecision.MATCH,
        trace=(TraceStep(step="score", rule="fs@1", result="match"),),
    )
    diff = FieldDiff(
        record_id=rec.record_id,
        logical_key=rec.logical_key or "",
        key=rec.key,
        field="year",
        op=DiffOp.ADD,
        before=None,
        after="2016",
        basis=DiffBasis.IDENTIFIER_LOOKUP,
        evidence=(ref,),
        agreeing_lineages=("crossref",),
    )
    ver = VerificationResult(
        record_id=rec.record_id,
        verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
        policy_version="1.0.0",
        best_match=match,
        field_differences=(diff,),
        coverage=(
            ProviderCoverage(
                provider="crossref",
                role=ProviderRole.SEARCH_REGISTRY,
                relevant_to_work_kind=True,
                outcome=Outcome.FOUND,
                requests=1,
            ),
        ),
    )
    corr = Correction(
        correction_id=Correction.compute_id((diff,)),
        record_id=rec.record_id,
        key=rec.key,
        diffs=(diff,),
        mode=CorrectionMode.SUGGEST,
    )
    issue = Issue(
        rule_id="CP-META-001",
        rule_version="1.0.0",
        severity=Severity.WARNING,
        category=RuleCategory.METADATA,
        message="missing year",
        logical_key=rec.logical_key,
        record_id=rec.record_id,
        key=rec.key,
        field="year",
        location=rec.location,
        original=None,
        expected="2016",
        evidence=(ref,),
        correction_policy=CorrectionMode.SUGGEST,
        fix=corr,
        fingerprints=Fingerprints(**{"citeproofIdentity/v1": "a" * 32, "citeproofValue/v1": "b" * 32}),
        suppressions=(),
    )
    a, b = sorted([rec.record_id, rec2.record_id])
    gid = DuplicateGroup.compute_id([a, b])
    group = DuplicateGroup(
        group_id=gid,
        cls=DuplicateClass.CONFIRMED,
        members=(
            GroupMember(record_id=a, key="he2016deep", logical_key="key:he2016deep", raw_text="..."),
            GroupMember(record_id=b, key="HeZRS16", logical_key="key:hezrs16", raw_text="..."),
        ),
        pairs=(PairDecision(a=a, b=b, cls=DuplicateClass.CONFIRMED, rule_ids=("CP-DUP-001",)),),
        cannot_link_checked_all_pairs=True,
        canonical_record_id=a,
        canonical_reason=("most_cited_key",),
        key_migrations=(
            KeyMigration(
                from_key="HeZRS16",
                to_key="he2016deep",
                from_record_id=b,
                group_id=gid,
                cls=DuplicateClass.CONFIRMED,
            ),
        ),
    )
    cit = CitationOccurrence(
        occurrence_id=f"{ART[:16]}:c0",
        via=CitationVia.HYPERREF_LINK,
        labels=("1",),
        resolved_record_ids=(rec.record_id,),
        location=SourceLocation(
            pdf_page=2,
            page_label="2",
            regions=(PdfRegion(page=2, bbox=BBox(x0=7200, top=10000, x1=7600, bottom=10950)),),
        ),
        uncertainty=Uncertainty(),
    )
    art = InputArtifact(
        artifact_id=ART, path="refs.bib", format=InputFormat.BIBTEX, role=InputRole.BIBLIOGRAPHY, size=260
    )
    Document(artifacts=(art,), records=(rec, rec2), citations=(cit,))
    result = AnalysisResult(
        records=(rec, rec2),
        citations=(cit,),
        verifications=(ver,),
        issues=(issue,),
        corrections=(corr,),
        duplicate_groups=(group,),
    )
    manifest = RunManifest(
        command="check",
        stages_run=STAGE_ORDER,
        mode=RunMode.ONLINE,
        inputs=(art,),
        config_hash=CiteProofConfig().config_hash(),
        rules_hash="0" * 64,
        state=state_hashes((), None, ()),
        versions=SoftwareVersions(
            citeproof=__version__,
            python="3.12.15",
            unicodedata="15.1.0",
            packages={"rapidfuzz": "3.14.7", "bibtexparser": "2.1.0"},
        ),
        snapshot_id="1" * 64,
        as_of_date="2026-12-11",
        providers_enabled=("crossref",),
        result_hash=result.content_hash(),
        started_at=T0,
        finished_at=T0 + timedelta(seconds=3),
        host="lab-pc-07",
    )
    return Report(manifest=manifest, result=result)


def _assert_sorted_keys(data: bytes) -> None:
    def hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), keys
        return dict(pairs)

    json.loads(data, object_pairs_hook=hook)


# --------------------------------------------------------------------------- determinism


def test_report_roundtrip_is_byte_identical() -> None:
    r = make_report()
    b1, b2 = r.canonical_json(), make_report().canonical_json()
    assert b1 == b2
    assert b1.endswith(b"\n") and b"\n" not in b1[:-1]
    _assert_sorted_keys(b1)
    again = Report.model_validate_json(b1)
    assert again == r
    assert again.canonical_json() == b1
    assert again.content_hash() == r.content_hash()


@pytest.mark.parametrize("model", [make_record(), make_evidence(), make_report().result])
def test_individual_models_roundtrip(model: CPModel) -> None:
    data = model.canonical_json()
    _assert_sorted_keys(data)
    clone = type(model).model_validate_json(data)
    assert clone == model and clone.canonical_json() == data


def test_volatile_fields_excluded_from_hashes() -> None:
    e1 = make_evidence(when=T0)
    e2 = make_evidence(when=T0 + timedelta(days=3), attempts=3, from_cache=True)
    assert e1.canonical_json() != e2.canonical_json()
    assert e1.evidence_id == e2.evidence_id == e1.expected_id()
    r1 = make_report()
    r2 = r1.model_copy(
        update={"manifest": r1.manifest.model_copy(update={"started_at": T0 - timedelta(hours=5)})}
    )
    assert r1.content_hash() == r2.content_hash()


def test_datetimes_normalized_to_utc() -> None:
    e = make_evidence(when=datetime(2026, 12, 11, 10, 30, tzinfo=timezone(timedelta(hours=1))))
    assert e.retrieved_at == T0 and e.retrieved_at.tzinfo == UTC
    with pytest.raises(ValidationError):
        make_evidence(when=datetime(2026, 12, 11, 9, 30))  # noqa: DTZ001 (naive on purpose)


def test_hash_independent_of_pythonhashseed() -> None:
    code = "from tests.test_contracts import make_report; print(make_report().content_hash())"
    outs = set()
    for seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        outs.add(
            subprocess.run(
                [sys.executable, "-c", code],
                env=env,
                capture_output=True,
                text=True,
                check=True,
                cwd=os.path.dirname(os.path.dirname(__file__)),
            ).stdout.strip()
        )
    assert len(outs) == 1 and outs == {make_report().content_hash()}


# --------------------------------------------------------------------------- invariants
def test_models_are_frozen_and_strict() -> None:
    rec = make_record()
    with pytest.raises(ValidationError):
        rec.key = "other"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Person(raw="x", family="X", nickname="y")  # type: ignore[call-arg]


def test_identifier_canonical_forms() -> None:
    assert IdentifierSet(isbn=("9780131103627", "9780131103627")).isbn == ("9780131103627",)
    for bad in (
        {"doi": "https://doi.org/10.1/x"},
        {"doi": "10.1109/CVPR.2016.90"},
        {"arxiv": "1512.03385v2"},
        {"issn": "10636919"},
        {"arxiv_version": 2},
    ):
        with pytest.raises(ValidationError):
            IdentifierSet(**bad)
    ids = IdentifierSet(doi="10.48550/arxiv.1706.03762", arxiv="hep-th/9901001").items()
    assert [i.type for i in ids] == [IdentifierType.DOI, IdentifierType.ARXIV]


def test_record_invariants() -> None:
    with pytest.raises(ValidationError):  # record_id ordinal must match ordinal
        BibRecord.model_validate({**make_record().model_dump(), "record_id": f"{ART[:16]}:7"})
    with pytest.raises(ValidationError):
        SourceLocation(path="/home/user/refs.bib")  # privacy: no absolute paths
    with pytest.raises(ValidationError):
        BBox(x0=10, top=0, x1=5, bottom=1)


def test_uncertainty_requires_reasons() -> None:
    from citeproof.model import Confidence

    with pytest.raises(ValidationError):
        Uncertainty(confidence=Confidence.LOW)
    u = Uncertainty(confidence=Confidence.LOW, reasons=("z_reason", "dehyphenation_ambiguous", "z_reason"))
    assert u.reasons == ("dehyphenation_ambiguous", "z_reason")


def test_tri_state_invariants() -> None:
    q = Q_SEARCH
    with pytest.raises(ValidationError):
        LookupResult(provider="crossref", query=q, outcome=Outcome.FOUND)  # found without records
    with pytest.raises(ValidationError):
        LookupResult(provider="crossref", query=q, outcome=Outcome.UNAVAILABLE)  # reason missing
    with pytest.raises(ValidationError):
        LookupResult(provider="crossref", query=q, outcome=Outcome.NOT_FOUND)  # not backed by evidence
    with pytest.raises(ValidationError):  # a 429/timeout is recorded: it needs evidence
        LookupResult(
            provider="crossref",
            query=q,
            outcome=Outcome.UNAVAILABLE,
            unavailable_reason=UnavailableReason.TIMEOUT,
        )
    ok = LookupResult(
        provider="crossref",
        query=q,
        outcome=Outcome.UNAVAILABLE,
        unavailable_reason=UnavailableReason.DISABLED,
    )
    assert ProviderCall(result=ok).result.outcome is Outcome.UNAVAILABLE
    with pytest.raises(ValidationError):
        make_evidence(status=429, outcome=Outcome.NOT_FOUND)
    with pytest.raises(ValidationError):
        make_evidence(status=503, outcome=Outcome.NOT_FOUND)
    make_evidence(status=503, outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.SERVER_ERROR)


def test_outbound_query_privacy_shape() -> None:
    with pytest.raises(ValidationError):  # lookups carry nothing but the identifier
        OutboundQuery(
            provider="crossref",
            mode=RetrievalMode.IDENTIFIER_LOOKUP,
            identifier=Identifier(type=IdentifierType.DOI, value="10.1/x"),
            title="t",
        )
    with pytest.raises(ValidationError):  # no raw reference strings in place of surnames
        OutboundQuery(
            provider="crossref",
            mode=RetrievalMode.SEARCH,
            title="t",
            title_confidence=Confidence.EXACT,
            author_surnames=("He K, Zhang X",),
        )
    with pytest.raises(ValidationError):  # tabs/newlines are whitespace too
        OutboundQuery(
            provider="crossref",
            mode=RetrievalMode.SEARCH,
            title="t",
            title_confidence=Confidence.EXACT,
            author_surnames=("He\tZhang",),
        )
    with pytest.raises(ValidationError):  # no field exists for venues or manuscript text
        OutboundQuery(
            provider="crossref",
            mode=RetrievalMode.SEARCH,
            title="t",
            title_confidence=Confidence.EXACT,
            venue="CVPR",  # type: ignore[call-arg]
        )


def test_duplicates_never_merge_related_or_cannot_link() -> None:
    with pytest.raises(ValidationError):
        PairDecision(a="a", b="b", cls=DuplicateClass.PROBABLE, cannot_links=("doi.conflict",))
    with pytest.raises(ValidationError):
        KeyMigration(from_key="x", to_key="y", from_record_id="r", group_id="g", cls=DuplicateClass.RELATED)
    with pytest.raises(ValidationError):
        KeyMigrationMap(
            tool_version="0",
            config_hash="h",
            snapshot_id=None,
            migrations=(
                KeyMigration(
                    from_key="a", to_key="b", from_record_id="r1", group_id="g", cls=DuplicateClass.CONFIRMED
                ),
                KeyMigration(
                    from_key="b", to_key="c", from_record_id="r2", group_id="g", cls=DuplicateClass.CONFIRMED
                ),
            ),
        )


def test_field_diff_shapes() -> None:
    with pytest.raises(ValidationError):
        FieldDiff(
            record_id="r",
            logical_key="key:k",
            key="k",
            field="title",
            op=DiffOp.CHANGE,
            before="a",
            after="a",
            basis=DiffBasis.RULE,
            rule_id="x",
        )
    with pytest.raises(ValidationError):  # a proposed value without evidence or rule
        FieldDiff(
            record_id="r",
            logical_key="key:k",
            key="k",
            field="title",
            op=DiffOp.ADD,
            before=None,
            after="a",
            basis=DiffBasis.RULE,
        )


def test_snapshot_id_is_content_addressed() -> None:
    entries = tuple(
        sorted(
            (
                SnapshotEntry(kind=SnapshotEntryKind.HTTP, fingerprint=c * 64, record_id="e" * 64)
                for c in "ba"
            ),
            key=SnapshotEntry.sort_key,
        )
    )
    sid = SnapshotManifest.compute_id("2026-12-11", entries)
    snap = SnapshotManifest(
        snapshot_id=sid, as_of_date="2026-12-11", entries=entries, tool_version="x", created_at=T0
    )
    assert SnapshotManifest.model_validate_json(snap.canonical_json()) == snap
    with pytest.raises(ValidationError):
        SnapshotManifest(
            snapshot_id=sid, as_of_date="2026-12-12", entries=entries, tool_version="x", created_at=T0
        )


# --------------------------------------------------------------------------- transport / provider contract
def test_http_request_is_secret_free_and_fingerprint_stable() -> None:
    r1 = HttpRequest(
        provider="crossref",
        url="https://api.crossref.org/works",
        params=(("rows", "5"), ("query.bibliographic", "deep residual")),
        credentials=(Credential(slot="contact_email", placement="query", name="mailto"),),
        queries=(Q_SEARCH,),
    )
    r2 = HttpRequest(
        provider="crossref",
        url="https://api.crossref.org/works",
        params=(("query.bibliographic", "deep residual"), ("rows", "5")),
        queries=(Q_SEARCH,),
    )
    assert r1.fingerprint() == r2.fingerprint()
    assert r1.sanitized_url() == "https://api.crossref.org/works?query.bibliographic=deep+residual&rows=5"
    for bad in (
        dict(params=(("mailto", "me@example.org"),)),
        dict(headers=(("x-api-key", "k"),)),
        dict(headers=(("User-Agent", "x"),)),
        dict(url="http://api.crossref.org/works"),
        dict(url="https://api.crossref.org/works?mailto=x"),
    ):
        with pytest.raises(ValidationError):
            HttpRequest(
                provider="crossref",
                **{"url": "https://api.crossref.org/works", "queries": (Q_SEARCH,), **bad},
            )


def test_fixture_transport_and_status_mapping() -> None:
    dq = OutboundQuery(
        provider="dblp", mode=RetrievalMode.SEARCH, title="resnet", title_confidence=Confidence.EXACT
    )
    req = HttpRequest(
        provider="dblp",
        url="https://dblp.org/search/publ/api",
        params=(("q", "resnet"), ("app", "CiteProof_0.1")),
        queries=(dq,),
    )
    resp = HttpResponse(
        request_fingerprint=req.fingerprint(),
        status=202,
        headers=(("content-type", "text/html"),),
        body=b"<html>anubis</html>",
        retrieved_at=T0,
    )
    t = FixtureTransport({req.fingerprint(): resp})
    got = t.send(req)
    assert HttpResponse.model_validate_json(got.canonical_json()) == got  # bytes survive (base64)
    assert default_http_outcome(got) == (Outcome.UNAVAILABLE, UnavailableReason.ANTI_BOT)
    with pytest.raises(TransportError) as ei:
        t.send(req.model_copy(update={"params": (("q", "other"),)}))
    assert ei.value.reason is UnavailableReason.NOT_IN_SNAPSHOT
    for status, reason in (
        (429, UnavailableReason.RATE_LIMITED),
        (503, UnavailableReason.SERVER_ERROR),
        (403, UnavailableReason.BLOCKED),
    ):
        r = resp.model_copy(update={"status": status})
        assert default_http_outcome(r) == (Outcome.UNAVAILABLE, reason)
    assert default_http_outcome(resp.model_copy(update={"status": 404})) == (None, None)


# --------------------------------------------------------------------------- config
def test_config_hash_ignores_secrets_and_their_presence() -> None:
    base = CiteProofConfig()
    with_a = CiteProofConfig(network=NetworkConfig(contact_email=SecretStr("a@example.org")))
    with_b = CiteProofConfig(network=NetworkConfig(contact_email=SecretStr("b@example.org")))
    keyed = base.model_copy(
        update={
            "providers": {
                **base.providers,
                "openalex": base.providers["openalex"].model_copy(update={"api_key": SecretStr("k")}),
            }
        }
    )
    assert base.config_hash() == CiteProofConfig().config_hash()
    assert with_a.config_hash() == with_b.config_hash() == keyed.config_hash() == base.config_hash()
    assert with_a.stable_json() == base.stable_json() and with_a.content_hash() == with_a.config_hash()
    assert with_a.network.contact_email is not None  # the secret itself is kept for the transport
    assert b"example.org" not in with_a.stable_json() and b"example.org" not in with_a.canonical_json()
    assert set(base.providers) == set(builtin_names("1.0"))  # every 1.0 provider has a default section
    moved = CiteProofConfig.model_validate({"report": {"output_dir": "elsewhere"}})
    assert moved.config_hash() == base.config_hash()  # output location does not affect results


# --------------------------------------------------------------------------- rule schema
SAMPLE_RULES = textwrap.dedent(
    """\
    # Strings that look like numbers/booleans MUST be quoted.
    - id: CP-META-001
      name: missing-doi-journal-article
      description: A journal article has no DOI although a registry record with a DOI was found.
      category: metadata
      severity: warning
      field: doi
      message: "Entry '${key}' (@article) has no doi field; registry evidence suggests '${expected}'."
      preconditions:
        equals: {ref: entry.type, value: article, normalize: casefold}
      conditions:
        all:
          - not: {exists: entry.fields.doi}
          - exists: evidence.crossref.doi
      required_evidence:
        - {source: crossref, fields: [doi]}
      correction_policy: {mode: suggest, field: doi, from_ref: evidence.crossref.doi, requires_agreement: 1}
      applicable_formats: [bibtex, biblatex]
      version: "1.0.0"
      tags: [doi, completeness]

    - id: CP-SYN-003
      name: invalid-page-range
      description: The pages field is not a single page or an ascending numeric range.
      category: syntax
      severity: warning
      field: pages
      message: "pages '${value}' of '${key}' is not a valid range."
      preconditions: {exists: entry.fields.pages}
      conditions:
        not:
          check: {name: bibtex.page_range_valid, params: {ref: entry.fields.pages}}
      applicable_formats: [bibtex, biblatex]
      version: "1.0.0"

    - id: CP-STYLE-005
      name: doi-in-url-field
      description: A DOI resolver URL is placed in the url field instead of the doi field.
      category: style
      severity: info
      message: "'${key}' stores a DOI resolver URL in url; use the doi field."
      conditions:
        all:
          - matches: {ref: entry.fields.url, pattern: '^https?://(dx\\.)?doi\\.org/'}
          - not: {exists: entry.fields.doi}
      applicable_formats: [bibtex, biblatex]
      applicable_styles: [ieee, acm, "*"]
      version: "1.0.0"
      deprecated:
        message: Superseded by CP-META-001.
        deprecated_since: "0.4.0"
        replaced_by: [CP-META-001]
    """
)


def _load_yaml(text: str) -> object:
    return YAML(typ="rt").load(StringIO(text))


def test_rule_yaml_validates() -> None:
    rules = RuleFileAdapter.validate_python(_load_yaml(SAMPLE_RULES))
    assert [r.id for r in rules] == ["CP-META-001", "CP-SYN-003", "CP-STYLE-005"]
    r0 = rules[0]
    assert r0.category is RuleCategory.METADATA and r0.severity is Severity.WARNING
    assert isinstance(r0.conditions, AllOf) and isinstance(r0.conditions.all[0], NotOp)
    assert r0.correction_policy.mode is CorrectionMode.SUGGEST
    checks = [n for n in iter_condition_nodes(rules[1].conditions) if isinstance(n, Check)]
    assert [c.check.name for c in checks] == ["bibtex.page_range_valid"]
    assert rules[2].deprecated and rules[2].applicable_styles == ("ieee", "acm", "*")
    for r in rules:  # canonical JSON round-trip of rules (aliases like 'not' preserved)
        data = r.canonical_json()
        _assert_sorted_keys(data)
        assert Rule.model_validate_json(data) == r


@pytest.mark.parametrize(
    "patch, needle",
    [
        ("conditions: {eval: 'entry.x'}", "unknown_operator"),
        ("conditions: {exists: entry.title, not: {exists: entry.doi}}", "unknown_operator"),
        ("conditions: {matches: {ref: entry.fields.title, pattern: '(a)\\1'}}", "invalid RE2"),
        ("conditions: {exists: os.environ}", "pattern"),
        ("conditions: {similarity: {ref: entry.title, other: evidence.crossref.title}}", "exactly one"),
        ("version: 1.0", "string"),
        ("severity: fatal", "severity"),
    ],
)
def test_rule_yaml_rejects_invalid(patch: str, needle: str) -> None:
    base = {
        "id": "CP-META-010",
        "name": "x-rule",
        "description": "d",
        "category": "metadata",
        "severity": "error",
        "message": "m",
        "conditions": {"exists": "entry.fields.doi"},
        "applicable_formats": ["bibtex"],
        "version": "1.0.0",
    }
    override = _load_yaml(patch)
    assert isinstance(override, dict)
    with pytest.raises(ValidationError) as ei:
        RuleFileAdapter.validate_python([{**base, **override}])
    assert needle in str(ei.value)


def test_autofix_requires_external_evidence() -> None:
    with pytest.raises(ValidationError):
        RuleFileAdapter.validate_python(
            [
                {
                    "id": "CP-META-011",
                    "name": "x",
                    "description": "d",
                    "category": "metadata",
                    "severity": "error",
                    "message": "m",
                    "conditions": {"exists": "entry.fields.doi"},
                    "applicable_formats": ["bibtex"],
                    "version": "1.0.0",
                    "correction_policy": {
                        "mode": "autofix",
                        "field": "title",
                        "from_ref": "entry.fields.booktitle",
                    },
                }
            ]
        )


def test_json_schemas_export() -> None:
    """Editors/CI consume JSON Schemas generated from the same models (single source of truth)."""
    from citeproof.config.models import CiteProofConfig as Cfg

    for schema in (RuleFileAdapter.json_schema(), Report.model_json_schema(), Cfg.model_json_schema()):
        assert json.loads(json.dumps(schema, sort_keys=True))


def test_domain_separation_material_is_stable() -> None:
    import hashlib

    from citeproof.core import hashing

    digest = hashlib.sha256(hashing._ds_material()).hexdigest()
    assert digest == "278f9f574bb40ed03d28810f82031ecc0524dfb0fb4ae909aaa4cf0661e6c181"
