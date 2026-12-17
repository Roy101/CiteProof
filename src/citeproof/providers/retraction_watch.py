"""Local Retraction Watch CSV index (downloaded at runtime by the user, never redistributed)
exposed as a DATASET provider keyed by DOI/PMID.

The Retraction Watch database (``retraction_watch.csv``, research notes 02 section 5.4 and 07
section A.2) is fetched only by ``citeproof data fetch retraction-watch`` and indexed by
``adapters.storage.dataset_index``. This module is pure: it receives a
:class:`~citeproof.providers.base.DatasetIndex` and maps the rows of one lookup to
:class:`~citeproof.model.provider.ProviderRecord` objects plus one DATASET
:class:`~citeproof.model.evidence.Evidence` that cites the recorded
:class:`~citeproof.model.snapshot.DatasetLookup` (``dataset_lookup_id``) and the dataset
version (the download's etag, or ``sha256:<hex>``). The index records the lookup into the
run's snapshot, so a replay answers from the same rows and rebuilds identical evidence.

Lookup keys are ``doi:<canonical doi>`` and ``pmid:<pmid>``. The index matches a key against
BOTH sides of a row (the original paper and the retraction notice), so each row is
classified here by reading its columns:

* the key is an ``OriginalPaperDOI`` / ``OriginalPaperPubMedID`` value: the cited work is the
  original paper. Its record (``provider_record_id`` = ``Record ID``) carries the bibliographic
  columns as reported (title, authors, journal, publisher, ``OriginalPaperDate``) and one
  :class:`~citeproof.model.provider.UpdateNotice` per notice DOI (source
  ``retraction-watch``, the ``Record ID``, ``RetractionDate``), typed from
  ``RetractionNature`` (VERIFICATION_PROTOCOL.md section 15.3: Retraction, Correction,
  Expression of concern, Reinstatement; anything else is ``other`` and flagged);
* the key is a ``RetractionDOI`` / ``RetractionPubMedID`` value: the cited work IS the notice.
  Its record (``<Record ID>#notice``) has ``work_kind = notice``, the flag
  ``notice_type:<type>`` and relations ``OriginalPaperDOI`` / ``OriginalPaperPubMedID`` to
  the paper it is about. It carries no ``updates``: a notice is not itself retracted.

Tri-state outcomes:

=====================================  =============================================
Situation                              Outcome
=====================================  =============================================
identifier type other than DOI/PMID    UNAVAILABLE(unsupported), no evidence
dataset not installed (index None)     UNAVAILABLE(disabled), no evidence
no row for the key                     NOT_FOUND (``retraction_watch.no_row@1``):
                                       "no Retraction Watch record", never "not
                                       retracted" and never a non-existence signal
rows whose columns cannot be read      UNAVAILABLE(unexpected_response), DATASET
(missing columns, key on neither       evidence (schema drift or a corrupted index)
side, rows not matching their hash)
otherwise                              FOUND
=====================================  =============================================

Local storage failures (``StorageError``) are not remote failures and propagate.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Mapping
from typing import ClassVar, Final

from citeproof.core.normalize.identifiers import clean_doi, normalize_pmid
from citeproof.core.normalize.names import person_from_display
from citeproof.core.normalize.text import clean
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.provider import (
    LookupResult,
    OutboundQuery,
    ProviderRecord,
    Relation,
    UpdateNotice,
    relation_sort_key,
    update_sort_key,
)
from citeproof.model.record import DateParts
from citeproof.providers.base import (
    DatasetAnswer,
    DatasetProvider,
    ProviderCall,
    ProviderCapabilities,
    RateLimitPolicy,
)

__all__ = [
    "ADAPTER_VERSION",
    "DATASET",
    "NATURE_TYPES",
    "NOTICE_SOURCE",
    "NOT_FOUND_RULE",
    "REQUIRED_COLUMNS",
    "RetractionWatchProvider",
    "column_path",
    "parse_rw_date",
]

ADAPTER_VERSION: Final = "1"
DATASET: Final = "retraction_watch"
#: Documented "no such record" rule: the indexed dataset has no row for the key.
NOT_FOUND_RULE: Final = "retraction_watch.no_row@1"
#: ``UpdateNotice.source`` for Retraction Watch notices (Crossref's ``updated-by[].source``
#: value for the same data, so the retraction synthesis de-duplicates the two).
NOTICE_SOURCE: Final = "retraction-watch"

#: ``RetractionNature`` (case-insensitive) -> update type (VERIFICATION_PROTOCOL.md 15.3).
NATURE_TYPES: Final[Mapping[str, UpdateType]] = {
    "retraction": UpdateType.RETRACTION,
    "correction": UpdateType.CORRECTION,
    "expression of concern": UpdateType.EXPRESSION_OF_CONCERN,
    "reinstatement": UpdateType.REINSTATEMENT,
}

_ORIGINAL_DOI = "OriginalPaperDOI"
_ORIGINAL_PMID = "OriginalPaperPubMedID"
_NOTICE_DOI = "RetractionDOI"
_NOTICE_PMID = "RetractionPubMedID"
_RECORD_ID = "Record ID"
_NATURE = "RetractionNature"
_NOTICE_DATE = "RetractionDate"
_ORIGINAL_DATE = "OriginalPaperDate"

#: Columns every row must have; their absence is schema drift.
REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    _RECORD_ID,
    _NOTICE_DATE,
    _NOTICE_DOI,
    _NOTICE_PMID,
    _ORIGINAL_DATE,
    _ORIGINAL_DOI,
    _ORIGINAL_PMID,
    _NATURE,
)

#: Columns read for an original-paper record (besides the required ones).
_ORIGINAL_COLUMNS: Final = ("ArticleType", "Author", "Journal", "Publisher", "Title")

_DOI_PREFIXES: Final = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi.org/",
    "doi:",
)
_DATE_RE: Final = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?")
_FLAG_UNRECOGNIZED_NATURE: Final = "unrecognized_retraction_nature"


def column_path(column: str) -> str:
    """The evidence path of a CSV column (rows are recorded as ``(column, value)`` pairs)."""
    return f'$["{column}"]'


def parse_rw_date(raw: str) -> DateParts | None:
    """A Retraction Watch date (``M/D/YYYY H:MM``, e.g. ``10/9/2025 0:00``) as ``DateParts``.

    Blank, malformed or impossible dates give ``None``."""
    m = _DATE_RE.fullmatch(raw.strip())
    if m is None:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= year <= 9999 and 1 <= month <= 12):
        return None
    if not 1 <= day <= calendar.monthrange(year, month)[1]:
        return None
    return DateParts(year=year, month=month, day=day)


def _parts(value: str) -> list[str]:
    """``;``-separated list values, stripped, blanks dropped."""
    return [p.strip() for p in value.split(";") if p.strip()]


def _simple_doi(raw: str) -> str:
    v = raw.strip().lower()
    for prefix in _DOI_PREFIXES:
        if v.startswith(prefix):
            return v[len(prefix) :].strip()
    return v


def _dois(value: str) -> tuple[list[str], set[str]]:
    """(valid canonical DOIs in column order, every matchable form) of a DOI column.

    ``unavailable`` and other non-DOIs are dropped. The matchable forms include the
    index's simpler normalization (lower-case, resolver prefix stripped) so that the side a
    key matched is always recognised."""
    valid: list[str] = []
    forms: set[str] = set()
    for part in _parts(value):
        doi = clean_doi(part)
        forms.add(_simple_doi(part))
        if doi is not None:
            forms.add(doi)
            if doi not in valid:
                valid.append(doi)
    return valid, forms


def _pmids(value: str) -> list[str]:
    """Valid PMIDs of a PMID column (``0`` and blanks dropped), in column order."""
    out: list[str] = []
    for part in _parts(value):
        pmid = normalize_pmid(part) if part.isascii() and part.isdigit() else None
        if pmid is not None and pmid not in out:
            out.append(pmid)
    return out


def _text(value: str) -> str | None:
    return clean(value) or None


def _authors(value: str) -> tuple[Person, ...]:
    out: list[Person] = []
    for part in _parts(value):
        person = person_from_display(part)
        if person is not None:
            out.append(person)
    return tuple(out)


def _record_order(record: ProviderRecord) -> tuple[int, str]:
    rid = record.provider_record_id
    head, _, _ = rid.partition("#")
    return (int(head) if head.isdigit() else -1, rid)


class _RowError(Exception):
    """A row whose columns cannot be interpreted (schema drift / corrupted index)."""


class RetractionWatchProvider(DatasetProvider):
    """DATASET provider over the user-fetched Retraction Watch CSV index."""

    name: ClassVar[str] = DATASET
    adapter_version: ClassVar[str] = ADAPTER_VERSION
    dataset: ClassVar[str] = DATASET

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.DATASET,
            lookup_id_types=(IdentifierType.DOI, IdentifierType.PMID),
            supports_search=False,
            max_batch=1,
            key_requirement="none",
            # a local SQLite lookup: no pacing, nothing to retry
            rate_limit=RateLimitPolicy(min_interval_ms=0, max_retries=0, backoff_base_ms=0),
            provides_relations=True,
            provides_retractions=True,
            data_license="unstated (user-fetched at runtime; never redistributed)",
            terms_url="https://gitlab.com/crossref/retraction-watch-data",
            attribution_required=True,
        )

    # -- lookup ------------------------------------------------------------------------------

    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        query = OutboundQuery(provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)
        if identifier.type not in (IdentifierType.DOI, IdentifierType.PMID):
            return self._no_evidence(
                query,
                UnavailableReason.UNSUPPORTED,
                f"retraction_watch is indexed by doi and pmid, not {identifier.type.value}",
            )
        key = f"{identifier.type.value}:{identifier.value}"
        answer = self.index.lookup(self.dataset, key)
        if answer is None:
            return self._no_evidence(
                query,
                UnavailableReason.DISABLED,
                "the Retraction Watch dataset is not installed (citeproof data fetch retraction-watch)",
            )
        blob = canonical_dumps([[list(p) for p in r] for r in answer.rows])
        lookup = answer.lookup
        if (
            lookup.dataset != self.dataset
            or lookup.key != key
            or sha256_hex(blob) != lookup.rows_sha256
            or any(len({c for c, _ in row}) != len(row) for row in answer.rows)
        ):
            return self._call(
                query, answer, blob, (), Outcome.UNAVAILABLE, "dataset answer does not match its lookup"
            )
        if not answer.rows:
            return self._call(query, answer, blob, (), Outcome.NOT_FOUND, "no Retraction Watch record")
        try:
            mapped = [self._map_row(dict(row), identifier) for row in answer.rows]
        except _RowError as err:
            return self._call(query, answer, blob, (), Outcome.UNAVAILABLE, err.args[0])
        paths = tuple(sorted({path for _, row_paths in mapped for path in row_paths}))
        records_spec = [spec for specs, _ in mapped for spec in specs]
        return self._call(query, answer, blob, paths, Outcome.FOUND, None, records_spec)

    def lookup_batch(self, identifiers: tuple[Identifier, ...]) -> tuple[ProviderCall, ...]:
        """One local lookup per identifier (``Provider.lookup_batch`` shape). Output order == input."""
        return tuple(self.lookup_by_id(i) for i in identifiers)

    # -- mapping -----------------------------------------------------------------------------

    def _map_row(
        self, row: dict[str, str], identifier: Identifier
    ) -> tuple[list[_RecordSpec], tuple[str, ...]]:
        missing = [c for c in REQUIRED_COLUMNS if c not in row]
        if missing:
            raise _RowError("Retraction Watch row lacks columns: " + ", ".join(sorted(missing)))
        record_id = row[_RECORD_ID].strip()
        if not record_id:
            raise _RowError("Retraction Watch row without a Record ID")
        orig_dois, orig_forms = _dois(row[_ORIGINAL_DOI])
        notice_dois, notice_forms = _dois(row[_NOTICE_DOI])
        orig_pmids = _pmids(row[_ORIGINAL_PMID])
        notice_pmids = _pmids(row[_NOTICE_PMID])
        if identifier.type is IdentifierType.DOI:
            is_original = identifier.value in orig_forms
            is_notice = identifier.value in notice_forms
        else:
            is_original = identifier.value in orig_pmids
            is_notice = identifier.value in notice_pmids
        if not (is_original or is_notice):
            raise _RowError(f"Retraction Watch record {record_id} does not list the looked-up identifier")
        nature_raw = clean(row[_NATURE])
        update_type = NATURE_TYPES.get(nature_raw.casefold(), UpdateType.OTHER)
        flags = () if nature_raw.casefold() in NATURE_TYPES else (_FLAG_UNRECOGNIZED_NATURE,)
        specs: list[_RecordSpec] = []
        paths: set[str] = {column_path(c) for c in REQUIRED_COLUMNS}
        if is_original:
            spec_paths = (*REQUIRED_COLUMNS, *(c for c in _ORIGINAL_COLUMNS if c in row))
            paths.update(column_path(c) for c in spec_paths)
            specs.append(
                _RecordSpec.original(
                    row,
                    record_id=record_id,
                    doi=identifier.value
                    if identifier.type is IdentifierType.DOI and identifier.value in orig_dois
                    else (orig_dois[0] if orig_dois else None),
                    pmid=identifier.value
                    if identifier.type is IdentifierType.PMID
                    else (orig_pmids[0] if orig_pmids else None),
                    notice_dois=notice_dois,
                    update_type=update_type,
                    flags=flags,
                    paths=tuple(column_path(c) for c in spec_paths),
                )
            )
        if is_notice:
            specs.append(
                _RecordSpec.notice(
                    row,
                    record_id=record_id,
                    doi=identifier.value
                    if identifier.type is IdentifierType.DOI and identifier.value in notice_dois
                    else (notice_dois[0] if notice_dois else None),
                    pmid=identifier.value
                    if identifier.type is IdentifierType.PMID
                    else (notice_pmids[0] if notice_pmids else None),
                    orig_dois=orig_dois,
                    orig_pmids=orig_pmids,
                    update_type=update_type,
                    flags=flags,
                    paths=tuple(column_path(c) for c in REQUIRED_COLUMNS),
                )
            )
        return specs, tuple(sorted(paths))

    # -- results -----------------------------------------------------------------------------

    def _no_evidence(self, query: OutboundQuery, reason: UnavailableReason, message: str) -> ProviderCall:
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=reason,
                message=message,
            )
        )

    def _call(
        self,
        query: OutboundQuery,
        answer: DatasetAnswer,
        blob: bytes,
        paths: tuple[str, ...],
        outcome: Outcome,
        message: str | None,
        specs: Iterable[_RecordSpec] = (),
    ) -> ProviderCall:
        lookup = answer.lookup
        reason = UnavailableReason.UNEXPECTED_RESPONSE if outcome is Outcome.UNAVAILABLE else None
        ev = Evidence.build(
            kind=EvidenceKind.DATASET,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=lookup.fingerprint,
            dataset_lookup_id=lookup.lookup_id,
            dataset_version=lookup.dataset_version,
            outcome=outcome,
            unavailable_reason=reason,
            not_found_rule=NOT_FOUND_RULE if outcome is Outcome.NOT_FOUND else None,
            response_sha256=lookup.rows_sha256,
            response_media_type="application/json",
            response_size=len(blob),
            json_paths_used=paths,
            retrieved_at=lookup.retrieved_at,
        )
        records = tuple(sorted((s.build(self.name, ev.evidence_id) for s in specs), key=_record_order))
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=outcome,
                unavailable_reason=reason,
                records=records,
                evidence_ids=(ev.evidence_id,),
                message=message,
            ),
            evidence=(ev,),
        )


class _RecordSpec:
    """A record to build once the evidence id is known."""

    def __init__(
        self,
        record_id: str,
        identifiers: IdentifierSet,
        paths: tuple[str, ...],
        *,
        work_kind: WorkKind,
        provider_type: str | None,
        flags: tuple[str, ...],
        title: str | None = None,
        authors: tuple[Person, ...] = (),
        container_title: str | None = None,
        publisher: str | None = None,
        issued: DateParts | None = None,
        relations: tuple[tuple[str, Identifier], ...] = (),
        updates: tuple[tuple[UpdateType, str | None, str, DateParts | None], ...] = (),
    ) -> None:
        self.record_id = record_id
        self.identifiers = identifiers
        self.paths = tuple(sorted(set(paths)))
        self.work_kind = work_kind
        self.provider_type = provider_type
        self.flags = flags
        self.title = title
        self.authors = authors
        self.container_title = container_title
        self.publisher = publisher
        self.issued = issued
        self.relations = relations
        self.updates = updates

    @classmethod
    def original(
        cls,
        row: Mapping[str, str],
        *,
        record_id: str,
        doi: str | None,
        pmid: str | None,
        notice_dois: list[str],
        update_type: UpdateType,
        flags: tuple[str, ...],
        paths: tuple[str, ...],
    ) -> _RecordSpec:
        date = parse_rw_date(row[_NOTICE_DATE])
        notices: tuple[str | None, ...] = tuple(notice_dois) if notice_dois else (None,)
        return cls(
            record_id,
            IdentifierSet(doi=doi, pmid=pmid),
            paths,
            work_kind=WorkKind.UNKNOWN,
            provider_type=_text(row.get("ArticleType", "")),
            flags=flags,
            title=_text(row.get("Title", "")),
            authors=_authors(row.get("Author", "")),
            container_title=_text(row.get("Journal", "")),
            publisher=_text(row.get("Publisher", "")),
            issued=parse_rw_date(row[_ORIGINAL_DATE]),
            updates=tuple((update_type, n, record_id, date) for n in notices),
        )

    @classmethod
    def notice(
        cls,
        row: Mapping[str, str],
        *,
        record_id: str,
        doi: str | None,
        pmid: str | None,
        orig_dois: list[str],
        orig_pmids: list[str],
        update_type: UpdateType,
        flags: tuple[str, ...],
        paths: tuple[str, ...],
    ) -> _RecordSpec:
        relations = tuple(
            [(_ORIGINAL_DOI, Identifier(type=IdentifierType.DOI, value=d)) for d in orig_dois]
            + [(_ORIGINAL_PMID, Identifier(type=IdentifierType.PMID, value=p)) for p in orig_pmids]
        )
        return cls(
            f"{record_id}#notice",
            IdentifierSet(doi=doi, pmid=pmid),
            paths,
            work_kind=WorkKind.NOTICE,
            provider_type=_text(row[_NATURE]),
            flags=tuple(sorted({*flags, f"notice_type:{update_type.value}"})),
            issued=parse_rw_date(row[_NOTICE_DATE]),
            relations=relations,
        )

    def build(self, provider: str, evidence_id: str) -> ProviderRecord:
        def ref(paths: Iterable[str]) -> EvidenceRef:
            return EvidenceRef(
                evidence_id=evidence_id, provider=provider, json_paths=tuple(sorted(set(paths)))
            )

        relations = sorted(
            {
                (t, i.type.value, i.value): Relation(type=t, target=i, evidence=ref([column_path(t)]))
                for t, i in self.relations
            }.values(),
            key=relation_sort_key,
        )
        notice_paths = [column_path(c) for c in (_NATURE, _NOTICE_DOI, _RECORD_ID, _NOTICE_DATE)]
        updates = sorted(
            {
                (u[0].value, u[1] or "", u[2]): UpdateNotice(
                    type=u[0],
                    notice_doi=u[1],
                    source=NOTICE_SOURCE,
                    record_id=u[2],
                    date=u[3],
                    evidence=ref(notice_paths),
                )
                for u in self.updates
            }.values(),
            key=update_sort_key,
        )
        return ProviderRecord(
            provider=provider,
            provider_record_id=self.record_id,
            identifiers=self.identifiers,
            title=self.title,
            authors=self.authors,
            issued=self.issued,
            container_title=self.container_title,
            publisher=self.publisher,
            work_kind=self.work_kind,
            provider_type=self.provider_type,
            relations=tuple(relations),
            updates=tuple(updates),
            flags=self.flags,
            evidence=ref(self.paths),
        )
