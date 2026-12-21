"""Build the rule evaluation context (``model.rules_context``) from stage outputs.

The builders are pure functions of models produced by the fact-producing stages:

* :func:`ctx_facts` -- ``ctx.*`` from the run's ``as_of_date`` (never the wall clock) and the
  style facts;
* :func:`provider_facts` / :func:`evidence_view` -- ``evidence.<provider>`` and
  ``evidence.best`` from a record's ``VerificationResult`` and its candidates. A provider
  whose coverage row is UNAVAILABLE gets ``outcome = unavailable`` (its other attributes are
  unresolvable for rules); one that answered without a candidate is ``not_found``; one that
  was not consulted is absent. The view also records the ``EvidenceRef``s behind every
  provider's facts (for ``Issue.evidence``) and the provider of ``best``;
* :func:`entry_facts` -- ``entry.*`` from a ``BibRecord`` plus verification, duplicate,
  relation, citation and rendering facts;
* :func:`group_facts`, :func:`citation_facts`, :func:`document_facts` -- the other roots
  (the consistency stage may enrich citation and document facts with ``model_copy``);
* :func:`build_engine_input` -- everything above for a whole run, as the
  :class:`~citeproof.core.rules.engine.EngineInput` the engine evaluates.

Required-evidence counting uses source lineages (``model.correction.PROVIDER_LINEAGE``); see
:func:`citeproof.core.rules.engine.requirement_met`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final, Literal

from citeproof.core.consistency.coverage import display_key
from citeproof.core.duplicates.linkage import SHARED_ID_CONFLICT
from citeproof.core.normalize.names import corporate_only
from citeproof.core.rules.checks.style import content_token_ratio
from citeproof.core.rules.engine import CitationSubject, EngineInput, EntrySubject, GroupSubject
from citeproof.core.rules.fingerprints import label_logical_key
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import Document
from citeproof.model.duplicates import DuplicateGroup, GroupMember, PairDecision, RelatedLink
from citeproof.model.enums import (
    DuplicateClass,
    IdentifierType,
    MatchDecision,
    Outcome,
    RelatedKind,
    UnavailableReason,
    UpdateType,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.matching import Candidate, MatchResult
from citeproof.model.person import Person
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.render import EngineFinding, StyleComparison
from citeproof.model.rules_context import (
    CitationFacts,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    FieldFacts,
    GroupFacts,
    ProviderFacts,
    SubFinding,
)
from citeproof.model.verdict import VerificationResult

__all__ = [
    "COMPETING_VERDICTS",
    "EvidenceView",
    "build_engine_input",
    "citation_facts",
    "citing_context",
    "ctx_facts",
    "document_facts",
    "entry_facts",
    "evidence_view",
    "group_facts",
    "provider_facts",
    "record_logical_key",
]

Backend = Literal["bibtex", "biber", "unknown"]
StyleClass = Literal["numeric", "author-year", "alphabetic", "note", "unknown"]
ReferenceOrder = Literal["citation", "alphabetical", "unknown"]
TitleCase = Literal["sentence", "title", "as-is", "unknown"]

#: Registry relation types (verbatim vocabularies, compared without case and punctuation)
#: that point from a preprint to its published version: Crossref ``is-preprint-of``, DataCite
#: ``IsPreprintOf`` and the arXiv links to the journal version: ``<arxiv:doi>`` and, without it,
#: a DOI written in ``<arxiv:journal_ref>`` (relation types ``arxiv:doi``, ``arxiv:journal_ref``).
_PREPRINT_OF_RELATIONS = frozenset({"ispreprintof", "arxivdoi", "arxivjournalref"})
#: Relation types that point to a published version only when the subject record is a
#: preprint: DataCite ``IsVersionOf`` (arXiv records name the journal DOI with it; a Zenodo
#: version names its concept DOI with it, which is not a publication).
_PREPRINT_ONLY_RELATIONS = frozenset({"isversionof"})
#: DOI prefix of arXiv's DataCite DOIs: never a published version.
_ARXIV_DOI_PREFIX: Final = "10.48550/"
_RETRACTION_UPDATES = frozenset({UpdateType.RETRACTION, UpdateType.PARTIAL_RETRACTION})


# --------------------------------------------------------------------------- ctx
def ctx_facts(
    as_of_date: str,
    *,
    style: str | None = None,
    input_formats: Iterable[str] = (),
    backend: Backend = "unknown",
    style_class: StyleClass = "unknown",
    reference_order: ReferenceOrder = "unknown",
    title_case_transform: TitleCase = "unknown",
    style_fields: Iterable[str] = (),
) -> CtxFacts:
    """``ctx.*``; ``as_of_year`` comes from the run's ISO ``as_of_date``."""
    year_text = as_of_date[:4]
    if len(as_of_date) < 10 or not year_text.isdigit():
        raise ValueError(f"as_of_date must be an ISO date, got {as_of_date!r}")
    return CtxFacts(
        as_of_year=int(year_text),
        style=style,
        input_formats=tuple(sorted(set(input_formats))),
        backend=backend,
        style_class=style_class,
        reference_order=reference_order,
        title_case_transform=title_case_transform,
        style_fields=tuple(sorted(set(style_fields))),
    )


# --------------------------------------------------------------------------- evidence
def _family(p: Person) -> str | None:
    if p.is_others:
        return None
    name = p.family or p.literal
    if name is None:
        return None
    return f"{p.von} {name}" if p.von else name


def _full_title(record: ProviderRecord) -> str | None:
    """The record's title joined with its subtitle (``Title: Subtitle``), as the verdict policy
    compares it. Registries such as Crossref and DataCite deliver the subtitle separately; a
    title that already ends with the subtitle is kept as it is."""
    title, sub = record.title, record.subtitle
    if not title or not sub:
        return title
    if " ".join(title.casefold().split()).endswith(" ".join(sub.casefold().split())):
        return title
    return f"{title.rstrip()}: {sub.strip()}"


def provider_facts(record: ProviderRecord, decision: MatchDecision | None = None) -> ProviderFacts:
    """Facts of one provider record (a FOUND candidate). ``title`` is the full title: the
    record's title and subtitle joined (:func:`_full_title`)."""
    retracted = (
        True
        if "is_retracted" in record.flags or any(u.type in _RETRACTION_UPDATES for u in record.updates)
        else None
    )
    return ProviderFacts(
        outcome=Outcome.FOUND,
        decision=decision,
        doi=record.identifiers.doi,
        title=_full_title(record),
        year=record.issued.year if record.issued else None,
        years=tuple(sorted({*record.year_set, *((record.issued.year,) if record.issued else ())})),
        container_title=record.container_title,
        short_container_titles=tuple(record.short_container_titles),
        volume=record.volume,
        issue=record.issue,
        pages=record.pages if record.pages is not None else record.article_number,
        publisher=record.publisher,
        work_kind=record.work_kind,
        author_families=tuple(f for f in (_family(p) for p in record.authors) if f),
        authors_corporate_only=corporate_only(record.authors),
        is_retracted=retracted,
        flags=tuple(record.flags),
    )


class EvidenceView:
    """``evidence.*`` facts of one record, the refs behind them and the provider of ``best``."""

    __slots__ = ("best_provider", "facts", "refs", "verification_refs")

    def __init__(
        self,
        facts: dict[str, ProviderFacts],
        refs: dict[str, tuple[EvidenceRef, ...]],
        best_provider: str | None,
        verification_refs: tuple[EvidenceRef, ...],
    ) -> None:
        self.facts = facts
        self.refs = refs
        self.best_provider = best_provider
        self.verification_refs = verification_refs


def _ref_key(r: EvidenceRef) -> tuple[str, str, tuple[str, ...]]:
    return (r.evidence_id, r.provider, tuple(r.json_paths))


def sorted_refs(refs: Iterable[EvidenceRef]) -> tuple[EvidenceRef, ...]:
    unique = {_ref_key(r): r for r in refs}
    return tuple(unique[k] for k in sorted(unique))


def _matches_of(result: VerificationResult | None) -> dict[str, MatchResult]:
    if result is None:
        return {}
    out: dict[str, MatchResult] = {}
    for m in (*((result.best_match,) if result.best_match else ()), *result.alternatives):
        out.setdefault(m.candidate_id, m)
    return out


#: Verdicts under which the best match is one of several competing works; ``evidence.best``
#: is then withheld (RULE_SPECIFICATION.md section 6).
COMPETING_VERDICTS: Final = frozenset({Verdict.AMBIGUOUS, Verdict.IDENTIFIER_CONFLICT})


def evidence_view(
    verification: VerificationResult | None, candidates: Sequence[Candidate] = ()
) -> EvidenceView:
    """``evidence.<provider>`` and ``evidence.best`` for one record. ``evidence.best`` is absent
    when the verdict is one of :data:`COMPETING_VERDICTS`."""
    matches = _matches_of(verification)
    by_provider: dict[str, list[Candidate]] = {}
    for c in candidates:
        by_provider.setdefault(c.provider_record.provider, []).append(c)

    def best_of(cs: list[Candidate]) -> Candidate:
        def key(c: Candidate) -> tuple[int, int, str]:
            m = matches.get(c.candidate_id)
            return (-(m.total_weight if m else -(10**12)), c.rank, c.candidate_id)

        return sorted(cs, key=key)[0]

    facts: dict[str, ProviderFacts] = {}
    refs: dict[str, tuple[EvidenceRef, ...]] = {}
    coverage = {c.provider: c for c in verification.coverage} if verification else {}
    for provider in sorted(set(coverage) | set(by_provider)):
        row = coverage.get(provider)
        if row is not None and row.outcome is Outcome.UNAVAILABLE:
            facts[provider] = ProviderFacts(
                outcome=Outcome.UNAVAILABLE, unavailable_reason=row.unavailable_reason
            )
            continue
        cs = by_provider.get(provider)
        if cs:
            chosen = best_of(cs)
            m = matches.get(chosen.candidate_id)
            facts[provider] = provider_facts(chosen.provider_record, m.decision if m else None)
            refs[provider] = (chosen.provider_record.evidence,)
        else:
            facts[provider] = ProviderFacts(outcome=Outcome.NOT_FOUND)

    best_provider: str | None = None
    best = verification.best_match if verification else None
    if verification is not None and verification.verdict in COMPETING_VERDICTS:
        # The best match is one of several competing works: no rule may compare the entry
        # with it or take a correction from it (another publication is never substituted).
        pass
    elif best is not None:
        cand = next((c for c in candidates if c.candidate_id == best.candidate_id), None)
        if cand is not None:
            facts["best"] = provider_facts(cand.provider_record, best.decision)
            refs["best"] = (cand.provider_record.evidence,)
            best_provider = cand.provider_record.provider
    elif coverage:
        rows = [coverage[p] for p in sorted(coverage)]
        if all(r.outcome is Outcome.UNAVAILABLE for r in rows):
            reason = rows[0].unavailable_reason or UnavailableReason.NETWORK_ERROR
            facts["best"] = ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=reason)
        else:
            facts["best"] = ProviderFacts(outcome=Outcome.NOT_FOUND)

    vrefs: list[EvidenceRef] = []
    if verification is not None:
        for s in verification.signals:
            vrefs.extend(s.evidence)
        for n in verification.retraction.notices:
            vrefs.append(n.evidence)
        vrefs.extend(refs.get("best", ()))
    return EvidenceView(
        facts=facts, refs=refs, best_provider=best_provider, verification_refs=sorted_refs(vrefs)
    )


# --------------------------------------------------------------------------- entry
def record_logical_key(record: BibRecord) -> str:
    """The record's logical key; falls back to the key or the printed label if unset."""
    if record.logical_key:
        return record.logical_key
    if record.key:
        return f"key:{record.key.casefold()}"
    if record.label:
        return label_logical_key(record.label)
    raise ValueError(f"record {record.record_id} has no logical key, key or label")


def _display_key(record: BibRecord) -> str:
    return record.key or record.label or record_logical_key(record)


def _published_version_doi(
    verification: VerificationResult | None, candidates: Sequence[Candidate]
) -> str | None:
    if verification is None or verification.best_match is None:
        return None
    best = verification.best_match
    allowed = {best.candidate_id}
    for a in verification.alternatives:
        if a.decision is MatchDecision.MATCH and a.work_cluster_id == best.work_cluster_id:
            allowed.add(a.candidate_id)
    dois: list[str] = []
    for c in candidates:
        if c.candidate_id not in allowed:
            continue
        record = c.provider_record
        for rel in record.relations:
            kind = "".join(ch for ch in rel.type.casefold() if ch.isalnum())
            if rel.target.type is not IdentifierType.DOI:
                continue
            target = rel.target.value.casefold()
            if target.startswith(_ARXIV_DOI_PREFIX) or target == (record.identifiers.doi or "").casefold():
                continue
            preprint_subject = record.work_kind is WorkKind.PREPRINT
            if kind in _PREPRINT_OF_RELATIONS or (kind in _PREPRINT_ONLY_RELATIONS and preprint_subject):
                dois.append(target)
    return sorted(set(dois))[0] if dois else None


def entry_facts(
    record: BibRecord,
    *,
    verification: VerificationResult | None = None,
    candidates: Sequence[Candidate] = (),
    groups: Sequence[DuplicateGroup] = (),
    related: Sequence[RelatedLink] = (),
    near_duplicate_pairs: Sequence[PairDecision] = (),
    near_duplicate_upper: int | None = None,
    records_by_id: Mapping[str, BibRecord] | None = None,
    citations: Sequence[CitationOccurrence] | None = None,
    render_findings: Sequence[EngineFinding] = (),
    comparisons: Sequence[StyleComparison] = (),
) -> EntryFacts:
    """``entry.*`` for one record.

    ``citations`` is ``None`` when no manuscript or ``.aux`` was given (then ``cited`` and
    ``citation_count`` are null). ``near_duplicate_pairs`` are pair decisions separated only
    by a cannot-link; with ``near_duplicate_upper`` (the duplicates upper threshold) a pair
    counts when its Fellegi-Sunter weight reaches it. Pairs with the diagnostic
    ``shared-identifier-conflict`` (an identifier shared despite disagreeing metadata) become
    ``shared_identifier_conflicts`` whatever their weight.
    """
    others = records_by_id or {}
    effective = record.effective_fields()
    fields = {
        name: FieldFacts(
            value=fv.value,
            raw=fv.raw,
            confidence=fv.uncertainty.confidence,
            inherited=name in record.inherited and name not in record.fields,
            delimiter=fv.delimiter,
        )
        for name, fv in sorted(effective.items())
    }
    authors = [p for p in record.authors if not p.is_others]
    families = tuple(f for f in (_family(p) for p in authors) if f)

    group = next((g for g in groups if any(m.record_id == record.record_id for m in g.members)), None)
    my_sides = {record.record_id}
    if group is not None:
        my_sides.add(f"group:{group.group_id}")
    group_members = {g.group_id: tuple(m for m in g.members) for g in groups}

    def side_keys(side: str) -> list[str]:
        if side.startswith("group:"):
            return [m.key or m.logical_key for m in group_members.get(side[6:], ())]
        other = others.get(side)
        return [_display_key(other)] if other is not None else []

    related_keys: dict[RelatedKind, set[str]] = {}
    as_source: set[RelatedKind] = set()
    for link in related:
        if link.a in my_sides:
            theirs, i_am_source = link.b, link.direction == "a_to_b"
        elif link.b in my_sides:
            theirs, i_am_source = link.a, link.direction == "b_to_a"
        else:
            continue
        keys = [k for k in side_keys(theirs) if k != record.key]
        if keys:
            related_keys.setdefault(link.kind, set()).update(keys)
        if i_am_source:
            as_source.add(link.kind)

    near: set[str] = set()
    shared: set[str] = set()
    for p in near_duplicate_pairs:
        if record.record_id not in (p.a, p.b) or not p.cannot_links:
            continue
        if SHARED_ID_CONFLICT in p.diagnostics:
            other = others.get(p.b if p.a == record.record_id else p.a)
            if other is not None:
                shared.add(_display_key(other))
            continue
        if near_duplicate_upper is not None and (p.fs_weight is None or p.fs_weight < near_duplicate_upper):
            continue
        other = others.get(p.b if p.a == record.record_id else p.a)
        if other is not None:
            near.add(_display_key(other))

    cited: bool | None = None
    count: int | None = None
    if citations is not None:
        count = sum(1 for c in citations if record.record_id in c.resolved_record_ids)
        cited = count > 0

    ratios = [
        content_token_ratio(c)
        for c in comparisons
        if record.record_id in (c.expected_record_id, c.actual_record_id)
    ]
    render_codes = sorted({f.code for f in render_findings if record.key is not None and f.key == record.key})

    retraction = verification.retraction.status if verification is not None else None
    return EntryFacts(
        key=record.key,
        logical_key=record_logical_key(record),
        type=record.entry_type,
        original_type=record.original_entry_type,
        source_format=record.source_format,
        fields=fields,
        duplicate_field_names=tuple(sorted({fv.name for fv in record.duplicate_fields})),
        doi=record.identifiers.doi,
        arxiv=record.identifiers.arxiv,
        year=record.issued.year if record.issued else None,
        author_families=families,
        author_count=len(authors),
        authors_truncated=any(p.is_others for p in record.authors),
        authors_corporate_only=corporate_only(record.authors),
        extraction_confidence=record.uncertainty.confidence,
        extraction_reasons=tuple(sorted(record.uncertainty.reasons)),
        read_tier=record.read_tier,
        verdict=verification.verdict if verification is not None else None,
        work_kind=verification.work_kind if verification is not None else None,
        retraction_status=retraction,
        duplicate_group_id=group.group_id if group is not None else None,
        duplicate_class=group.cls if group is not None else None,
        is_canonical=(group.canonical_record_id == record.record_id) if group is not None else None,
        related_as_source=tuple(sorted(as_source, key=lambda k: k.value)),
        cited=cited,
        citation_count=count,
        style_token_ratio=min(ratios) if ratios else None,
        style_compared=bool(ratios),
        signals=tuple(sorted({s.code for s in verification.signals})) if verification is not None else (),
        unresolved_parents=tuple(sorted({p.key for p in record.parents if p.record_id is None})),
        published_version_doi=_published_version_doi(verification, candidates),
        related_keys={
            k: tuple(sorted(v)) for k, v in sorted(related_keys.items(), key=lambda kv: kv[0].value)
        },
        conflicting_near_duplicates=tuple(sorted(near)),
        shared_identifier_conflicts=tuple(sorted(shared)),
        render_findings=tuple(render_codes),
    )


# --------------------------------------------------------------------------- group / citation / document
def _member_name(member: GroupMember, records_by_id: Mapping[str, BibRecord] | None) -> str:
    """How a group member is named in messages: its key; for a printed reference its label (or
    first author and year) rather than its logical key, which two identical printed copies
    share."""
    if member.key:
        return member.key
    record = (records_by_id or {}).get(member.record_id)
    return display_key(record) if record is not None else member.logical_key


def group_facts(
    group: DuplicateGroup,
    citations: Sequence[CitationOccurrence] | None = None,
    records_by_id: Mapping[str, BibRecord] | None = None,
) -> GroupFacts:
    canonical = next(m for m in group.members if m.record_id == group.canonical_record_id)
    cited_members: int | None = None
    if citations is not None:
        cited_ids = {rid for c in citations for rid in c.resolved_record_ids}
        cited_members = sum(1 for m in group.members if m.record_id in cited_ids)
    plain = {m.record_id: _member_name(m, records_by_id) for m in group.members}
    names = dict(plain)
    for m in group.members:
        record = (records_by_id or {}).get(m.record_id)
        if record is not None and sum(1 for n in plain.values() if n == plain[m.record_id]) > 1:
            # two members with one name (a key defined twice, identical printed copies): name
            # each by its position in its file or list
            where = "reference" if record.key is None else "entry"
            names[m.record_id] = f"{plain[m.record_id]} ({where} {record.ordinal + 1})"
    canonical_record = (records_by_id or {}).get(canonical.record_id)
    return GroupFacts(
        group_id=group.group_id,
        cls=group.cls,
        size=len(group.members),
        keys=tuple(names[m.record_id] for m in group.members),
        canonical_key=canonical.key
        or (canonical_record.label if canonical_record is not None else None)
        or names[canonical.record_id],
        all_cited_known=citations is not None,
        cited_member_count=cited_members,
    )


def citing_context(occ: CitationOccurrence) -> str:
    """Normalized content of a citation used for its fingerprint discriminator.

    It contains the command, keys, labels, pre/post notes and context kind; never a line
    number, page or document position, so moving the citation keeps its identity.
    """
    parts = [
        occ.command or "",
        ",".join(occ.keys),
        ",".join(occ.labels),
        " ".join((occ.prenote or "").split()),
        " ".join((occ.postnote or "").split()),
        occ.context,
    ]
    return "\x1f".join(parts).casefold()


def citation_facts(occ: CitationOccurrence, known_keys: Iterable[str] = ()) -> CitationFacts:
    """Base citation facts (the consistency stage adds order and attribution facts)."""
    known = {k.casefold() for k in known_keys}
    unresolved = tuple(sorted({k for k in occ.keys if k.casefold() not in known}))
    return CitationFacts(
        via=occ.via,
        command=occ.command,
        keys=tuple(occ.keys),
        labels=tuple(occ.labels),
        resolved=bool(occ.resolved_record_ids) and not unresolved,
        unresolved_keys=unresolved,
        context=occ.context,
        page=occ.location.pdf_page,
    )


def document_facts(
    document: Document,
    *,
    style: str | None = None,
    stage_findings: Mapping[str, Sequence[SubFinding]] | None = None,
) -> DocumentFacts:
    """Base document facts; ``stage_findings`` are the stage-published findings (section 4.1)."""
    keys = {r.key.casefold() for r in document.records if r.key}
    cited_keys = {k for c in document.citations for k in c.keys}
    missing = sorted({k for k in cited_keys if k.casefold() not in keys})
    cited_ids = {rid for c in document.citations for rid in c.resolved_record_ids}
    uncited = (
        sorted({_display_key(r) for r in document.records if r.record_id not in cited_ids})
        if document.citations
        else []
    )
    findings = {
        code: tuple(sorted(items, key=lambda s: s.discriminator))
        for code, items in sorted((stage_findings or {}).items())
        if items
    }
    return DocumentFacts(
        record_count=len(document.records),
        citation_count=len(document.citations),
        cited_but_missing=tuple(missing),
        uncited=tuple(uncited),
        style=style,
        stage_findings=findings,
    )


# --------------------------------------------------------------------------- whole run
def build_engine_input(
    document: Document,
    ctx: CtxFacts,
    *,
    verifications: Sequence[VerificationResult] = (),
    candidates: Sequence[Candidate] = (),
    groups: Sequence[DuplicateGroup] = (),
    related: Sequence[RelatedLink] = (),
    near_duplicate_pairs: Sequence[PairDecision] = (),
    near_duplicate_upper: int | None = None,
    citations_known: bool | None = None,
    render_findings: Sequence[EngineFinding] = (),
    comparisons: Sequence[StyleComparison] = (),
    citation_facts_override: Mapping[str, CitationFacts] | None = None,
    document_facts_override: DocumentFacts | None = None,
    stage_findings: Mapping[str, Sequence[SubFinding]] | None = None,
) -> EngineInput:
    """Assemble every subject of a run in canonical order.

    ``citations_known`` says whether a manuscript or ``.aux`` was given (default: the
    document has citations). ``citation_facts_override`` (occurrence id -> facts) and
    ``document_facts_override`` replace the base facts with the consistency stage's.
    """
    known = citations_known if citations_known is not None else bool(document.citations)
    cits = document.citations if known else None
    by_id = {r.record_id: r for r in document.records}
    ver = {v.record_id: v for v in verifications}
    cands: dict[str, list[Candidate]] = {}
    for c in candidates:
        cands.setdefault(c.record_id, []).append(c)

    entries: list[EntrySubject] = []
    for r in document.records:
        v = ver.get(r.record_id)
        rc = sorted(cands.get(r.record_id, []), key=lambda c: c.candidate_id)
        view = evidence_view(v, rc)
        facts = entry_facts(
            r,
            verification=v,
            candidates=rc,
            groups=groups,
            related=related,
            near_duplicate_pairs=near_duplicate_pairs,
            near_duplicate_upper=near_duplicate_upper,
            records_by_id=by_id,
            citations=cits,
            render_findings=render_findings,
            comparisons=comparisons,
        )
        entries.append(
            EntrySubject(
                record_id=r.record_id,
                facts=facts,
                evidence=view.facts,
                label=r.label,
                location=r.location,
                evidence_refs=view.refs,
                best_provider=view.best_provider,
                verification_refs=view.verification_refs,
                display=None if r.key or r.label else display_key(r),
            )
        )

    record_keys = [r.key for r in document.records if r.key]
    lk_by_id = {e.record_id: e.facts.logical_key for e in entries}
    citations: list[CitationSubject] = []
    for occ in document.citations:
        base = (citation_facts_override or {}).get(occ.occurrence_id) or citation_facts(occ, record_keys)
        citations.append(
            CitationSubject(
                occurrence_id=occ.occurrence_id,
                facts=base,
                record_ids=tuple(occ.resolved_record_ids),
                logical_keys=tuple(lk_by_id[r] for r in occ.resolved_record_ids if r in lk_by_id),
                citing_context=citing_context(occ),
                location=occ.location,
            )
        )

    group_subjects = [
        GroupSubject(
            facts=group_facts(g, cits, by_id),
            member_logical_keys=tuple(sorted(m.logical_key for m in g.members)),
            record_ids=tuple(m.record_id for m in g.members),
            location=by_id[g.canonical_record_id].location if g.canonical_record_id in by_id else None,
        )
        for g in sorted(groups, key=lambda g: g.group_id)
        if g.cls in (DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE)
    ]
    doc = document_facts_override or document_facts(document, style=ctx.style, stage_findings=stage_findings)
    return EngineInput(
        ctx=ctx,
        entries=tuple(entries),
        citations=tuple(citations),
        groups=tuple(group_subjects),
        document=doc,
    )
