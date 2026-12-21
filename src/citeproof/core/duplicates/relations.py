"""Registry-evidence relations between two bibliography records (docs/research/11 sections 3 and 3.6).

Every record may carry :class:`RecordEvidence`: the provider records its verification matched
(the best match and the MATCH alternatives of the same work cluster). Two records are related
by the registries when one record's matched metadata names the other record's identifiers:

* ``preprint_of`` (rule ``dup.registry_preprint@1``): Crossref ``is-preprint-of``, DataCite
  ``IsPreprintOf``, the arXiv links ``arxiv:doi`` / ``arxiv:journal_ref``, and DataCite / Crossref
  ``IsVersionOf`` / ``is-version-of`` when the subject record is a preprint, all pointing from the
  preprint to an identifier of the other record; or ``has-preprint`` / ``HasPreprint`` pointing
  from the published record to the preprint. The source side is the preprint.
* ``erratum`` / ``retraction_notice`` (rule ``dup.registry_update@1``): an update notice
  (Crossref ``updated-by``, Retraction Watch, PubMed, OpenAlex) on one record whose notice DOI is
  a DOI of the other record. The source side is the notice. Retractions, partial retractions,
  withdrawals, removals and expressions of concern are ``retraction_notice``; corrections and
  errata are ``erratum``; ``new_version`` notices are ``other_version``.
* ``identical`` (rule ``dup.registry_identical@1``): Crossref ``is-identical-to`` / DataCite
  ``IsIdenticalTo`` between the two records. This is confirmation evidence, not a relation.

Relation types are compared without case and punctuation (``is-preprint-of`` = ``IsPreprintOf``).
Targets are compared as identifier keys (:func:`citeproof.core.matching.comparators.identifier_key`),
so the DataCite arXiv DOI ``10.48550/arxiv.X`` and the arXiv id ``X`` are one identifier. A
relation whose target is the subject record's own identifier is ignored.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.matching.comparators import identifier_key
from citeproof.model.enums import IdentifierType, MatchDecision, RelatedKind, UpdateType, WorkKind
from citeproof.model.evidence import EvidenceRef
from citeproof.model.matching import Candidate
from citeproof.model.provider import ProviderRecord
from citeproof.model.verdict import VerificationResult

__all__ = [
    "REGISTRY_IDENTICAL_RULE",
    "REGISTRY_PREPRINT_RULE",
    "REGISTRY_UPDATE_RULE",
    "RecordEvidence",
    "RegistryRelation",
    "evidence_for",
    "evidence_from_verifications",
    "registry_relation",
    "relation_type_key",
]

REGISTRY_PREPRINT_RULE: Final = "dup.registry_preprint@1"
REGISTRY_UPDATE_RULE: Final = "dup.registry_update@1"
REGISTRY_IDENTICAL_RULE: Final = "dup.registry_identical@1"

#: Relation types (normalized) pointing from a preprint to its published version.
_PREPRINT_OF: Final = frozenset({"ispreprintof", "arxivdoi", "arxivjournalref"})
#: Relation types that point to the published version only when the subject is a preprint.
_VERSION_OF: Final = frozenset({"isversionof"})
#: Relation types pointing from the published version to its preprint.
_HAS_PREPRINT: Final = frozenset({"haspreprint"})
_IDENTICAL: Final = frozenset({"isidenticalto"})

_RETRACTION_UPDATES: Final = frozenset(
    {
        UpdateType.RETRACTION,
        UpdateType.PARTIAL_RETRACTION,
        UpdateType.WITHDRAWAL,
        UpdateType.REMOVAL,
        UpdateType.EXPRESSION_OF_CONCERN,
    }
)
_ERRATUM_UPDATES: Final = frozenset({UpdateType.CORRECTION, UpdateType.ERRATUM})
_VERSION_UPDATES: Final = frozenset({UpdateType.NEW_VERSION})


def relation_type_key(value: str) -> str:
    """A registry relation type without case and punctuation (``is-preprint-of`` ->
    ``ispreprintof``)."""
    return "".join(ch for ch in value.casefold() if ch.isalnum())


@dataclass(frozen=True, slots=True)
class RecordEvidence:
    """The registry metadata matched to one bibliography record.

    ``id_keys`` are the identifier keys of the record itself (from the entry) and of its
    matched provider records; ``records`` are the matched provider records, sorted by
    ``(provider, provider_record_id)``; ``work_kind`` is the resolved work kind.
    """

    record_id: str
    work_kind: WorkKind
    id_keys: tuple[str, ...] = ()
    records: tuple[ProviderRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class RegistryRelation:
    """A registry-asserted relation between two records.

    ``kind`` is a :class:`RelatedKind` or ``"identical"``; ``source`` is the record id of the
    preprint (``preprint_of``) or the notice (``erratum``, ``retraction_notice``,
    ``other_version``); for ``identical`` it is the subject record of the assertion.
    """

    kind: RelatedKind | Literal["identical"]
    source: str
    rule_id: str
    evidence: tuple[EvidenceRef, ...]


def _matched_records(
    verification: VerificationResult, candidates: Mapping[str, Candidate]
) -> tuple[ProviderRecord, ...]:
    best = verification.best_match
    if best is None:
        return ()
    allowed = {best.candidate_id}
    for alt in verification.alternatives:
        if alt.decision is MatchDecision.MATCH and alt.work_cluster_id == best.work_cluster_id:
            allowed.add(alt.candidate_id)
    out = [candidates[cid].provider_record for cid in sorted(allowed) if cid in candidates]
    return tuple(sorted(out, key=lambda r: (r.provider, r.provider_record_id)))


def _record_keys(record: ProviderRecord) -> set[str]:
    keys: set[str] = set()
    ids = record.identifiers
    if ids.doi:
        keys.add(identifier_key(IdentifierType.DOI, ids.doi))
    if ids.arxiv:
        keys.add(identifier_key(IdentifierType.ARXIV, ids.arxiv))
    return keys


def evidence_for(
    record_id: str,
    work_kind: WorkKind,
    entry_id_keys: Iterable[str],
    verification: VerificationResult | None,
    candidates: Mapping[str, Candidate],
) -> RecordEvidence:
    """The :class:`RecordEvidence` of one record. The verification's resolved work kind wins
    over ``work_kind`` (the entry's own) unless it is unknown or the verification matched no
    record: without a match the resolved kind may describe another work (an identifier that
    resolves elsewhere, such as an arXiv DOI on a journal article), so the entry's own kind
    is kept."""
    keys = set(entry_id_keys)
    records: tuple[ProviderRecord, ...] = ()
    kind = work_kind
    if verification is not None:
        records = _matched_records(verification, candidates)
        if verification.work_kind is not WorkKind.UNKNOWN and verification.best_match is not None:
            kind = verification.work_kind
        for r in records:
            keys |= _record_keys(r)
    return RecordEvidence(record_id=record_id, work_kind=kind, id_keys=tuple(sorted(keys)), records=records)


def evidence_from_verifications(
    verifications: Sequence[VerificationResult], candidates: Sequence[Candidate]
) -> dict[str, tuple[VerificationResult, dict[str, Candidate]]]:
    """Verification and candidates (by candidate id) per record id."""
    by_record: dict[str, dict[str, Candidate]] = {}
    for c in candidates:
        by_record.setdefault(c.record_id, {})[c.candidate_id] = c
    return {v.record_id: (v, by_record.get(v.record_id, {})) for v in verifications}


def _relation_hits(
    subject: RecordEvidence, other: RecordEvidence, types: frozenset[str], *, preprint_only: bool = False
) -> list[EvidenceRef]:
    if preprint_only and subject.work_kind is not WorkKind.PREPRINT:
        return []
    own = set(subject.id_keys)
    targets = set(other.id_keys)
    hits: list[EvidenceRef] = []
    for record in subject.records:
        for rel in record.relations:
            if relation_type_key(rel.type) not in types:
                continue
            key = identifier_key(rel.target.type, rel.target.value)
            if key in own or key not in targets:
                continue
            hits.append(rel.evidence)
    return hits


def _update_hits(article: RecordEvidence, notice: RecordEvidence) -> list[tuple[UpdateType, EvidenceRef]]:
    targets = {k for k in notice.id_keys if k.startswith("doi:")}
    own = set(article.id_keys)
    hits: list[tuple[UpdateType, EvidenceRef]] = []
    for record in article.records:
        for u in record.updates:
            if u.notice_doi is None:
                continue
            key = identifier_key(IdentifierType.DOI, u.notice_doi.casefold())
            if key in targets and key not in own:
                hits.append((u.type, u.evidence))
    return hits


def _refs(refs: Iterable[EvidenceRef]) -> tuple[EvidenceRef, ...]:
    unique = {(r.evidence_id, r.provider, r.json_paths): r for r in refs}
    return tuple(unique[k] for k in sorted(unique))


def _update_kind(types: Iterable[UpdateType]) -> RelatedKind | None:
    found = set(types)
    if found & _RETRACTION_UPDATES:
        return RelatedKind.RETRACTION_NOTICE
    if found & _ERRATUM_UPDATES:
        return RelatedKind.ERRATUM
    if found & _VERSION_UPDATES:
        return RelatedKind.OTHER_VERSION
    return None


def registry_relation(a: RecordEvidence | None, b: RecordEvidence | None) -> RegistryRelation | None:
    """The registry relation between ``a`` and ``b``, or ``None``. Checked in this order:
    identical, preprint (either direction), update notice (either direction)."""
    if a is None or b is None:
        return None
    identical = _relation_hits(a, b, _IDENTICAL) + _relation_hits(b, a, _IDENTICAL)
    if identical:
        return RegistryRelation("identical", a.record_id, REGISTRY_IDENTICAL_RULE, _refs(identical))
    for pre, pub in ((a, b), (b, a)):
        refs = (
            _relation_hits(pre, pub, _PREPRINT_OF)
            + _relation_hits(pre, pub, _VERSION_OF, preprint_only=True)
            + _relation_hits(pub, pre, _HAS_PREPRINT)
        )
        if refs and pub.work_kind is not WorkKind.PREPRINT:
            return RegistryRelation(
                RelatedKind.PREPRINT_OF, pre.record_id, REGISTRY_PREPRINT_RULE, _refs(refs)
            )
    for article, notice in ((a, b), (b, a)):
        hits = _update_hits(article, notice)
        kind = _update_kind(t for t, _ in hits)
        if kind is not None:
            return RegistryRelation(kind, notice.record_id, REGISTRY_UPDATE_RULE, _refs(r for _, r in hits))
    return None
