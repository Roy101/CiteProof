"""Provider-side models: outbound queries, normalized external records, tri-state results."""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, Sha256Hex, SortedStrs
from citeproof.model.enums import (
    Confidence,
    IdentifierType,
    Outcome,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.record import DateParts

__all__ = [
    "NO_EVIDENCE_REASONS",
    "LookupResult",
    "OutboundQuery",
    "PrivacyPolicy",
    "ProviderRecord",
    "Relation",
    "UpdateNotice",
    "relation_sort_key",
    "update_sort_key",
]

_PROVIDER = r"^[a-z][a-z0-9_]*$"

#: Unavailable reasons decided before anything is attempted: no Exchange, hence no evidence.
#: Every other UNAVAILABLE (including timeouts, offline misses, run budget) is recorded.
NO_EVIDENCE_REASONS: frozenset[UnavailableReason] = frozenset(
    {
        UnavailableReason.DISABLED,
        UnavailableReason.UNSUPPORTED,
        UnavailableReason.PRIVACY_BLOCKED,
        UnavailableReason.INPUT_UNREADABLE,
    }
)


class OutboundQuery(CPModel):
    """Exactly what may leave the machine for one request (privacy model, section 14).

    Only a persistent identifier from the input, a title, author surnames and a year are
    representable. There is deliberately no field for raw reference strings, venues,
    abstracts or manuscript text. ``fields_sent`` is recorded in the evidence trail.

    ``title_confidence`` / ``title_reasons`` describe how reliable the title is (they are
    NOT sent); :class:`PrivacyPolicy` uses them to refuse titles extracted from a PDF at
    low confidence, which could contain merged manuscript body text.
    """

    provider: str = Field(pattern=_PROVIDER)
    mode: RetrievalMode
    identifier: Identifier | None = None
    title: str | None = Field(default=None, min_length=1, max_length=512)
    title_confidence: Confidence | None = None
    title_reasons: SortedStrs = ()
    author_surnames: tuple[str, ...] = Field(default=(), max_length=10)
    year: int | None = Field(default=None, ge=1, le=9999)

    @model_validator(mode="after")
    def _shape(self) -> OutboundQuery:
        is_lookup = self.mode in (RetrievalMode.IDENTIFIER_LOOKUP, RetrievalMode.RELATION)
        has_metadata = bool(self.title or self.author_surnames or self.year)
        if is_lookup and (self.identifier is None or has_metadata):
            raise ValueError("identifier/relation lookups carry exactly one identifier and nothing else")
        if not is_lookup and (self.identifier is not None or not self.title):
            raise ValueError("searches carry a title (plus optional surnames/year) and no identifier")
        for s in self.author_surnames:
            if not s or len(s) > 64 or any(c.isspace() for c in s):
                raise ValueError("author_surnames must be single surname tokens without whitespace (<= 64)")
        if (self.title is None) != (self.title_confidence is None):
            raise ValueError("title_confidence is required iff a title is sent")
        if self.title is not None and any(c in self.title for c in "\n\r\t"):
            raise ValueError("titles are sent as one normalized line (no control whitespace)")
        return self

    @property
    def fields_sent(self) -> tuple[QueryField, ...]:
        out = []
        if self.identifier is not None:
            out.append(QueryField.IDENTIFIER)
        if self.title:
            out.append(QueryField.TITLE)
        if self.author_surnames:
            out.append(QueryField.AUTHOR_SURNAMES)
        if self.year is not None:
            out.append(QueryField.YEAR)
        return tuple(out)


class PrivacyPolicy(CPModel):
    """What may leave the machine (design decision: DOI, title, author surnames, year).

    ``allowed_identifier_types`` defaults to every public persistent identifier type
    (ADR-019, 2026-12-11). Users may restrict the list in
    ``[privacy]``; offline mode sends nothing. Enforced twice: by
    :mod:`citeproof.core.matching.queries` (planning) and by the outermost transport
    (``providers.transport.PrivacyGuardTransport``) on every request's ``queries``.
    """

    allowed_identifier_types: tuple[IdentifierType, ...] = tuple(IdentifierType)
    allow_search: bool = True
    min_title_confidence: Confidence = Confidence.HIGH
    blocked_title_reasons: SortedStrs = ("field_boundary_ambiguous", "column_order_uncertain")

    def violations(self, q: OutboundQuery) -> tuple[str, ...]:
        """Reasons why ``q`` may not be sent (empty tuple = permitted)."""
        out: list[str] = []
        if q.identifier is not None and q.identifier.type not in self.allowed_identifier_types:
            out.append(f"identifier type {q.identifier.type.value!r} not in privacy.allowed_identifier_types")
        if q.title is not None:
            if not self.allow_search:
                out.append("searches are disabled (privacy.allow_search = false)")
            conf = q.title_confidence or Confidence.UNKNOWN
            if conf.rank < self.min_title_confidence.rank:
                out.append(f"title confidence {conf.value!r} below {self.min_title_confidence.value!r}")
            blocked = sorted(set(q.title_reasons) & set(self.blocked_title_reasons))
            if blocked:
                out.append("title has blocking uncertainty reasons: " + ",".join(blocked))
        return tuple(out)


def relation_sort_key(r: Relation) -> tuple[str, str, str]:
    return (r.type, r.target.type.value, r.target.value)


def update_sort_key(u: UpdateNotice) -> tuple[str, str, str, str]:
    return (u.type.value, u.notice_doi or "", u.source, u.record_id or "")


class Relation(CPModel):
    """A typed link asserted by a registry, e.g. Crossref ``is-preprint-of``, DataCite ``IsVersionOf``."""

    type: str = Field(description="Registry vocabulary, verbatim, e.g. 'is-preprint-of', 'IsVersionOf'.")
    target: Identifier
    evidence: EvidenceRef


class UpdateNotice(CPModel):
    """A retraction/correction/EoC notice linked to a work (Crossref updated-by, RW CSV, OpenAlex, PubMed)."""

    type: UpdateType
    notice_doi: str | None = None
    source: str = Field(description="'publisher', 'retraction-watch', 'openalex', 'pubmed', ...")
    record_id: str | None = Field(
        default=None, description="Source record id, e.g. Retraction Watch record-id."
    )
    date: DateParts | None = None
    evidence: EvidenceRef


class ProviderRecord(CPModel):
    """External metadata normalized into CiteProof's vocabulary. Every value is traceable via ``evidence``."""

    provider: str = Field(pattern=_PROVIDER)
    provider_record_id: str = Field(
        description="Provider-native id: DOI, DBLP key, OpenAlex W-id, arXiv id, ..."
    )
    identifiers: IdentifierSet = IdentifierSet()
    title: str | None = None
    subtitle: str | None = None
    authors: tuple[Person, ...] = ()
    authors_truncated: bool = Field(default=False, description="Provider returned a truncated author list.")
    issued: DateParts | None = None
    year_set: tuple[int, ...] = Field(
        default=(),
        description=(
            "Every year the registry reports for the work (VERIFICATION_PROTOCOL.md section 8.6: "
            "Crossref issued/published-print/published-online/posted, DataCite publicationYear and "
            "dates[], OpenAlex publication_year, arXiv published/updated), sorted and unique. The "
            "effective year set is this plus issued.year."
        ),
    )
    alternate_titles: tuple[str, ...] = Field(
        default=(),
        description=(
            "Further title variants for comparison (section 8.1: OpenAlex alternate_titles, DataCite "
            "titles[] with a titleType), in provider order, as reported."
        ),
    )
    container_title: str | None = None
    short_container_titles: SortedStrs = ()
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    article_number: str | None = None
    publisher: str | None = None
    work_kind: WorkKind = WorkKind.UNKNOWN
    provider_type: str | None = Field(default=None, description="Provider's own type string, verbatim.")
    relations: tuple[Relation, ...] = ()
    updates: tuple[UpdateNotice, ...] = ()
    flags: SortedStrs = Field(
        default=(), description="e.g. 'is_retracted', 'is_pulled' (OpenAlex) as reported."
    )
    evidence: EvidenceRef

    @model_validator(mode="after")
    def _sorted_collections(self) -> ProviderRecord:
        # JSON objects (Crossref 'relation', DataCite relatedIdentifiers) have server key order;
        # mappings must sort so equivalent responses give identical records.
        if list(self.relations) != sorted(self.relations, key=relation_sort_key):
            raise ValueError("relations must be sorted by (type, target.type, target.value)")
        if list(self.updates) != sorted(self.updates, key=update_sort_key):
            raise ValueError("updates must be sorted by (type, notice_doi, source, record_id)")
        if list(self.year_set) != sorted(set(self.year_set)) or any(
            not 1 <= y <= 9999 for y in self.year_set
        ):
            raise ValueError("year_set must be sorted, unique years in 1..9999")
        return self


class LookupResult(CPModel):
    """Tri-state result of one provider call (one ``lookup_by_id`` or ``search``)."""

    provider: str = Field(pattern=_PROVIDER)
    query: OutboundQuery
    outcome: Outcome
    unavailable_reason: UnavailableReason | None = None
    records: tuple[ProviderRecord, ...] = ()
    evidence_ids: tuple[Sha256Hex, ...] = Field(
        default=(), description="All evidence produced, in request order."
    )
    message: str | None = None

    @model_validator(mode="after")
    def _tri_state(self) -> LookupResult:
        if self.outcome is Outcome.FOUND and not self.records:
            raise ValueError("'found' requires at least one record")
        if self.outcome is not Outcome.FOUND and self.records:
            raise ValueError("only 'found' may carry records")
        if (self.outcome is Outcome.UNAVAILABLE) != (self.unavailable_reason is not None):
            raise ValueError("unavailable_reason is required iff outcome is 'unavailable'")
        if self.outcome is not Outcome.UNAVAILABLE and not self.evidence_ids:
            raise ValueError("'found'/'not_found' must be backed by evidence")
        if (
            self.outcome is Outcome.UNAVAILABLE
            and self.unavailable_reason not in NO_EVIDENCE_REASONS
            and not self.evidence_ids
        ):
            raise ValueError(
                "an unavailable result must be backed by evidence (transport errors are recorded), "
                "except disabled/unsupported/privacy_blocked/input_unreadable"
            )
        return self
