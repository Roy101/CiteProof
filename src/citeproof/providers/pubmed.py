"""PubMed E-utilities ESummary lookup by PMID: NLM ``pubtype`` and comment/correction links.

Role ``id_registry`` (``model.verdict.PROVIDER_ROLES``): PubMed answers identifier lookups
only and never counts towards search coverage. It owns PMIDs, so a documented "no such
PMID" answer is a NOT_FOUND fact about that identifier (VERIFICATION_PROTOCOL.md section 6).

Request (docs/research/07 section A.4, 00 section 2)::

    GET https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi
        ?db=pubmed&id=<pmid>&retmode=json[&tool=<app name>][&email=<slot>][&api_key=<slot>]

One PMID per request. The OutboundQuery carries the ``pmid`` identifier, so the privacy
guard refuses the request when the user removed ``pmid`` from
``privacy.allowed_identifier_types`` (ADR-019).

``email`` and ``tool`` are sent only when the user configured a contact email: ``email`` is a
:class:`~citeproof.providers.transport.Credential` slot filled by the network transport, and
``tool`` (the public ``ProviderContext.app_name``) accompanies it, because NCBI registers the
two together. ``tool`` is declared as a companion
:class:`~citeproof.providers.transport.Credential` with a fixed template, so it stays out of
the request fingerprint and the sanitized URL: the evidence of a lookup is the same whether or
not an email is configured. ``api_key`` is a credential slot sent only when the user configured
``[providers.pubmed].api_key``; it raises NCBI's limit from 3 to 10 requests per second.

DOI lookups are not offered here. PubMed can map a DOI to PMIDs only through ESearch
followed by a second ESummary request for the PMIDs it returned; that follow-up would send
identifiers that were not planned (and could be refused by the privacy guard, which is a
planning bug). DOIs go to Europe PMC (:mod:`citeproof.providers.europepmc`), which answers a
DOI query with the same NLM record (PMID, ``pubTypeList``, ``commentCorrectionList``) in one
request; the PMID it reports can then be planned as a normal PubMed lookup.

Tri-state mapping (VERIFICATION_PROTOCOL.md section 6):

* 200 JSON whose ``result.<pmid>`` is a document summary with ``uid == <pmid>``: FOUND.
* 200 JSON whose ``result.<pmid>`` is ``{"uid": <pmid>, "error": "cannot get document
  summary"}`` (observed live for an unassigned PMID): NOT_FOUND under
  ``pubmed.esummary_uid_error@1``. Any other ``error`` text is UNAVAILABLE(unexpected_response).
* 202, 3xx, 401, 403, 429 (NCBI's JSON ``{"error": "API rate limit exceeded", ...}`` with
  ``retry-after``), 5xx: :func:`~citeproof.providers.base.default_http_outcome`.
* HTML (a bot-challenge page gives ``anti_bot``), unparseable JSON or an unexpected shape:
  UNAVAILABLE(unexpected_response).

Mapping (``pubmed@1``): title (one trailing period removed; a bracketed English translation
``[...]`` unwrapped, the ``vernaculartitle`` kept as an alternate title), MEDLINE author names
(``"Wakefield AJ"`` -> family ``Wakefield``, given ``A J``; ``CollectiveName`` kept literal),
``pubdate``/``epubdate`` (MEDLINE date strings), ``fulljournalname`` (``source`` as the short
title), volume/issue/pages verbatim, ISSN/eISSN, ``articleids`` (pubmed, doi, pmc). The work
kind and status flags come from ``pubtype`` (:func:`nlm_work_kind`). ``references[]`` with a
forward ``reftype`` ("Retraction in", "Expression of concern in", "Erratum in", ...) become
:class:`~citeproof.model.provider.UpdateNotice` records of source ``pubmed`` with the notice
PMID as ``record_id`` and the notice DOI when ``refsource`` names exactly one; backward
reftypes of a notice ("Retraction of", "Erratum for", ...) become relations to the PMID of
the work they concern. "Comment in/on" links are neither.

The NLM helpers below are shared with :mod:`citeproof.providers.europepmc`, whose MED records
carry the same vocabulary.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Final

from citeproof.core.normalize.identifiers import clean_doi, extract_dois, normalize_issn, normalize_pmcid
from citeproof.core.normalize.text import clean, scrub_surrogates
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
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RateHeaderRule,
    RateLimitPolicy,
    default_http_outcome,
)
from citeproof.providers.transport import Credential, HttpRequest, HttpResponse, exchange_for_response

__all__ = [
    "ESUMMARY_URL",
    "NOTICE_PUBTYPES",
    "NOT_FOUND_RULE",
    "NOT_FOUND_UID_ERROR",
    "STATUS_PUBTYPE_FLAGS",
    "PubMedProvider",
    "is_json_media",
    "nlm_backward_relation",
    "nlm_title",
    "nlm_update_type",
    "nlm_work_kind",
    "notice_doi",
    "parse_nlm_date",
    "person_from_medline",
    "response_reason",
]

ESUMMARY_URL: Final = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
NOT_FOUND_RULE: Final = "pubmed.esummary_uid_error@1"
#: The ``error`` text ESummary gives for a PMID it has no summary for (observed live).
NOT_FOUND_UID_ERROR: Final = "cannot get document summary"

# --------------------------------------------------------------------------- NLM vocabulary
#: Forward comment/correction link types (PubMed ``references[].reftype``, Europe PMC
#: ``commentCorrection[].type``, lower-cased): a notice about THIS work exists elsewhere.
_FORWARD_UPDATE_TYPES: Final[dict[str, UpdateType]] = {
    "retraction in": UpdateType.RETRACTION,
    "retracted and republished in": UpdateType.RETRACTION,
    "partial retraction in": UpdateType.PARTIAL_RETRACTION,
    "expression of concern in": UpdateType.EXPRESSION_OF_CONCERN,
    "erratum in": UpdateType.ERRATUM,
    "corrected and republished in": UpdateType.CORRECTION,
    "republished in": UpdateType.NEW_VERSION,
    "update in": UpdateType.NEW_VERSION,
    "updated in": UpdateType.NEW_VERSION,
}
#: Backward link types carried by a notice (or new version): THIS record concerns another work.
_BACKWARD_RELATION_TYPES: Final[frozenset[str]] = frozenset(
    {
        "retraction of",
        "retracted and republished from",
        "partial retraction of",
        "expression of concern for",
        "erratum for",
        "corrected and republished from",
        "republished from",
        "update of",
    }
)
#: Publication types of a notice (retraction, erratum, expression of concern).
#: ``Retraction Notice`` is the current NLM type (observed live on PMID 15016483);
#: ``Retraction of Publication`` is the older name for the same thing.
NOTICE_PUBTYPES: Final[frozenset[str]] = frozenset(
    {"retraction notice", "retraction of publication", "published erratum", "expression of concern"}
)
#: Status-relevant publication types and the record flag each sets (reported verbatim, not
#: interpreted here; the retraction synthesis decides what they mean).
STATUS_PUBTYPE_FLAGS: Final[dict[str, str]] = {
    "retracted publication": "pubtype:retracted_publication",
    "retraction notice": "pubtype:retraction_notice",
    "retraction of publication": "pubtype:retraction_notice",
    "expression of concern": "pubtype:expression_of_concern",
    "published erratum": "pubtype:published_erratum",
    "corrected and republished article": "pubtype:corrected_and_republished_article",
}
_MONTHS: Final[dict[str, int]] = {
    m: i
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1
    )
}
_NLM_DATE_RE: Final = re.compile(
    r"^(?P<y>[0-9]{4})(?:[ -](?P<m>[A-Za-z]{3}|[0-9]{1,2})(?:[ -](?P<d>[0-9]{1,2}))?)?(?P<rest>.*)$"
)
_INITIALS_RE: Final = re.compile(r"^[A-ZÀ-Þ]{1,4}$")
_NAME_SUFFIXES: Final[frozenset[str]] = frozenset({"Jr", "Sr", "2nd", "3rd", "II", "III", "IV"})
_ANTI_BOT_MARKERS: Final[tuple[bytes, ...]] = (
    b"anubis",
    b"making sure you're not a bot",
    b"making sure you&#39;re not a bot",
    b"cf-chl",
    b"challenge-platform",
    b"just a moment...",
    b"checking your browser",
    b"captcha",
)


def nlm_update_type(link_type: str | None) -> UpdateType | None:
    """The :class:`UpdateType` of a forward NLM link type, or None (comments, backward links)."""
    if not link_type:
        return None
    return _FORWARD_UPDATE_TYPES.get(" ".join(link_type.split()).lower())


def nlm_backward_relation(link_type: str | None) -> bool:
    """True for the link types a notice carries towards the work it concerns."""
    return bool(link_type) and " ".join((link_type or "").split()).lower() in _BACKWARD_RELATION_TYPES


def notice_doi(reference: str | None) -> str | None:
    """The notice DOI named in an NLM reference string (``... doi: 10.1016/...``), or None
    when it names none or several."""
    if not reference:
        return None
    found = {d for d in (clean_doi(x) for x in extract_dois(reference)) if d is not None}
    return found.pop() if len(found) == 1 else None


def nlm_work_kind(pubtypes: Iterable[str], doctype: str | None = None) -> tuple[WorkKind, tuple[str, ...]]:
    """``normalize.provider_kind@1`` for NLM records: (work kind, sorted status flags).

    A notice publication type wins; then ``Preprint``; then the ESummary ``doctype``
    (``book``/``chapter``); a MEDLINE citation (``doctype = citation``, or no doctype with a
    ``Journal Article`` type) is a journal article. Anything else is ``unknown``.
    """
    types = [" ".join(t.split()).lower() for t in pubtypes if t and t.strip()]
    flags = tuple(sorted({STATUS_PUBTYPE_FLAGS[t] for t in types if t in STATUS_PUBTYPE_FLAGS}))
    doc = (doctype or "").strip().lower()
    if any(t in NOTICE_PUBTYPES for t in types):
        return WorkKind.NOTICE, flags
    if "preprint" in types:
        return WorkKind.PREPRINT, flags
    if doc == "book":
        return WorkKind.BOOK, flags
    if doc == "chapter":
        return WorkKind.BOOK_CHAPTER, flags
    if "dataset" in types:
        return WorkKind.DATASET, flags
    if doc == "citation" or (not doc and ("journal article" in types or "research-article" in types)):
        return WorkKind.JOURNAL_ARTICLE, flags
    return WorkKind.UNKNOWN, flags


def parse_nlm_date(value: str | None) -> DateParts | None:
    """A MEDLINE/Europe PMC date (``1998 Feb 28``, ``2020 Jun``, ``2019 Winter``,
    ``2020 Jan-Feb``, ``2020-05-22``). Month and day are kept only when unambiguous."""
    if not value:
        return None
    m = _NLM_DATE_RE.match(value.strip())
    if m is None:
        return None
    year = int(m.group("y"))
    if not 1 <= year <= 9999:
        return None
    month_raw, day_raw, rest = m.group("m"), m.group("d"), m.group("rest")
    if month_raw is None:
        return DateParts(year=year) if not rest.strip() or not rest[:1].isalnum() else None
    if rest and not rest.startswith((" ", ";", ",")):
        # "2020 Jan-Feb", "2019 Winter", "2020 Jun 1-15": the month/day is a span or a season
        return DateParts(year=year)
    month = _MONTHS.get(month_raw.lower()) if month_raw.isalpha() else int(month_raw)
    if month is None or not 1 <= month <= 12:
        return DateParts(year=year)
    if day_raw is None:
        return DateParts(year=year, month=month)
    day = int(day_raw)
    return DateParts(year=year, month=month, day=day) if 1 <= day <= 31 else DateParts(year=year, month=month)


def nlm_title(value: str | None) -> str | None:
    """An NLM article title: whitespace collapsed, one trailing period removed, and a bracketed
    English translation (``[Title in English].``) unwrapped."""
    if not value:
        return None
    text = clean(scrub_surrogates(value))
    if text.endswith(".") and not text.endswith(".."):
        text = text[:-1].rstrip()
    if text.startswith("[") and text.endswith("]") and text.count("[") == 1 and text.count("]") == 1:
        text = text[1:-1].strip()
        if text.endswith(".") and not text.endswith(".."):
            text = text[:-1].rstrip()
    return text or None


def person_from_medline(name: str | None, *, collective: bool = False) -> Person | None:
    """A MEDLINE display name (``Wakefield AJ``, ``Smith JA Jr``). Initials become the
    space-separated given name; a collective name or a name without initials stays literal
    unless it is one token (then it is a family name)."""
    text = clean(scrub_surrogates(name or ""))
    if not text:
        return None
    if collective:
        return Person(raw=text, literal=text)
    tokens = text.split(" ")
    suffix: str | None = None
    if len(tokens) >= 3 and tokens[-1] in _NAME_SUFFIXES:
        suffix = tokens.pop()
    if len(tokens) >= 2 and _INITIALS_RE.match(tokens[-1]):
        given = " ".join(tokens[-1])
        return Person(raw=text, given=given, family=" ".join(tokens[:-1]), suffix=suffix)
    if len(tokens) == 1:
        return Person(raw=text, family=text)
    return Person(raw=text, literal=text)


def is_json_media(response: HttpResponse) -> bool:
    media = (response.header("content-type") or "").split(";")[0].strip().lower()
    return media == "" or media.endswith("json") or media.endswith("+json") or media == "text/plain"


def response_reason(response: HttpResponse) -> UnavailableReason:
    """``anti_bot`` for an HTML bot-challenge page, else ``unexpected_response``."""
    media = (response.header("content-type") or "").lower()
    head = response.body[:65536].lower()
    is_html = "html" in media or head.lstrip().startswith((b"<!doctype html", b"<html"))
    if is_html and any(m in head for m in _ANTI_BOT_MARKERS):
        return UnavailableReason.ANTI_BOT
    return UnavailableReason.UNEXPECTED_RESPONSE


# --------------------------------------------------------------------------- strict JSON reading
class Drift(ValueError):
    """The body is not the documented JSON shape (schema drift)."""


@dataclass
class JsonReader:
    """Typed access to a decoded JSON body that records every path it reads."""

    paths: set[str]

    def obj(self, value: Any, path: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise Drift(f"{path} is not an object")
        return value

    def opt_obj(self, parent: dict[str, Any], key: str, path: str) -> dict[str, Any] | None:
        value = parent.get(key)
        if value is None:
            return None
        return self.obj(value, f"{path}.{key}")

    def opt_str(self, parent: dict[str, Any], key: str, path: str) -> str | None:
        value = parent.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise Drift(f"{path}.{key} is not a string")
        text = clean(scrub_surrogates(str(value)))
        if not text:
            return None
        self.paths.add(f"{path}.{key}")
        return text

    def opt_list(self, parent: dict[str, Any], key: str, path: str) -> list[Any]:
        value = parent.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            raise Drift(f"{path}.{key} is not a list")
        return value

    def str_list(self, parent: dict[str, Any], key: str, path: str) -> list[str]:
        out: list[str] = []
        for i, item in enumerate(self.opt_list(parent, key, path)):
            if not isinstance(item, str):
                raise Drift(f"{path}.{key}[{i}] is not a string")
            text = clean(scrub_surrogates(item))
            if text:
                out.append(text)
        if out:
            self.paths.add(f"{path}.{key}[*]")
        return out


def decode_json(response: HttpResponse) -> Any:
    if not is_json_media(response):
        raise Drift("not JSON")
    try:
        return json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise Drift("unparseable JSON") from None


def years_of(*dates: DateParts | None) -> tuple[int, ...]:
    return tuple(sorted({d.year for d in dates if d is not None}))


@dataclass(frozen=True)
class NlmLink:
    """One comment/correction link of an NLM record."""

    link_type: str
    pmid: str | None
    reference: str | None
    path: str


def nlm_links_to_record_parts(
    links: Sequence[NlmLink], provider: str, ref: EvidenceRef
) -> tuple[tuple[Relation, ...], tuple[UpdateNotice, ...]]:
    """Relations (backward links with a PMID) and update notices (forward links), sorted and
    de-duplicated, each citing ``ref`` narrowed to the link's JSON path."""
    relations: dict[tuple[str, str], Relation] = {}
    updates: dict[tuple[str, str, str], UpdateNotice] = {}
    for link in links:
        narrowed = ref.model_copy(update={"json_paths": (link.path,)})
        update_type = nlm_update_type(link.link_type)
        if update_type is not None:
            ndoi = notice_doi(link.reference)
            key = (update_type.value, ndoi or link.pmid or link.reference or "", provider)
            if key not in updates:
                updates[key] = UpdateNotice(
                    type=update_type, notice_doi=ndoi, source=provider, record_id=link.pmid, evidence=narrowed
                )
            continue
        if nlm_backward_relation(link.link_type) and link.pmid is not None:
            rkey = (link.link_type, link.pmid)
            if rkey not in relations:
                relations[rkey] = Relation(
                    type=link.link_type,
                    target=Identifier(type=IdentifierType.PMID, value=link.pmid),
                    evidence=narrowed,
                )
    return (
        tuple(sorted(relations.values(), key=relation_sort_key)),
        tuple(sorted(updates.values(), key=update_sort_key)),
    )


def canonical_pmid(value: str | int | None) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text.isascii() or not text.isdigit():
        return None
    stripped = text.lstrip("0")
    return stripped if stripped and len(stripped) <= 10 else None


#: Builds a record once its evidence (and so the evidence id) exists.
RecordBuilder = Callable[[EvidenceRef], ProviderRecord]


# --------------------------------------------------------------------------- provider
class PubMedProvider(Provider):
    """PubMed E-utilities ESummary lookup by PMID."""

    name: ClassVar[str] = "pubmed"
    adapter_version: ClassVar[str] = "pubmed@1"

    def capabilities(self) -> ProviderCapabilities:
        keyed = self.context.has_api_key
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.ID_REGISTRY,
            lookup_id_types=(IdentifierType.PMID,),
            supports_search=False,
            max_batch=1,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="optional",
            rate_limit=RateLimitPolicy(
                # NCBI: 3 requests/s without a key, 10/s with one (docs/research/07 section A.4);
                # the 429 carries Retry-After and x-ratelimit-remaining (observed live).
                min_interval_ms=120 if keyed else 400,
                max_concurrency=1,
                max_retries=3,
                backoff_base_ms=1000,
                backoff_cap_ms=30000,
                header_rules=(
                    RateHeaderRule(
                        header="x-ratelimit-remaining",
                        meaning="remaining",
                        action="pause_provider",
                        threshold=0,
                    ),
                ),
            ),
            provides_relations=True,
            provides_retractions=True,
            data_license="NLM: PubMed metadata free to use (US government work; see terms)",
            terms_url="https://www.ncbi.nlm.nih.gov/home/about/policies/",
            attribution_required=True,
        )

    # -- request building ---------------------------------------------------------------
    def _credentials(self) -> tuple[Credential, ...]:
        out: list[Credential] = []
        if self.context.has_api_key:
            out.append(Credential(slot="api_key", placement="query", name="api_key"))
        if self.context.has_contact_email:
            out.append(Credential(slot="contact_email", placement="query", name="email"))
            # ``tool`` is public but travels only with the email, so it is a companion value
            # outside the fingerprint: the evidence does not depend on a configured email.
            out.append(
                Credential(
                    slot="contact_email", placement="query", name="tool", template=self.context.app_name
                )
            )
        return tuple(out)

    def lookup_request(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> HttpRequest | None:
        if identifier.type is not IdentifierType.PMID:
            return None
        params: list[tuple[str, str]] = [("db", "pubmed"), ("id", identifier.value), ("retmode", "json")]
        return HttpRequest(
            provider=self.name,
            url=ESUMMARY_URL,
            params=tuple(params),
            headers=(("accept", "application/json"),),
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(OutboundQuery(provider=self.name, mode=mode, identifier=identifier),),
        )

    def lookup_by_id(
        self, identifier: Identifier, *, mode: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP
    ) -> ProviderCall:
        request = self.lookup_request(identifier, mode=mode)
        if request is None:
            query = OutboundQuery(provider=self.name, mode=mode, identifier=identifier)
            return ProviderCall(
                result=LookupResult(
                    provider=self.name,
                    query=query,
                    outcome=Outcome.UNAVAILABLE,
                    unavailable_reason=UnavailableReason.UNSUPPORTED,
                    message=f"pubmed cannot look up {identifier.type.value} identifiers",
                )
            )
        query = request.queries[0]
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map(query, request, sent, identifier.value)

    # -- mapping --------------------------------------------------------------------------
    def _evidence(
        self,
        request: HttpRequest,
        response: HttpResponse,
        outcome: Outcome,
        *,
        reason: UnavailableReason | None = None,
        rule: str | None = None,
        paths: Sequence[str] = (),
    ) -> Evidence:
        exchange = exchange_for_response(request, response)
        media = response.header("content-type")
        return Evidence.build(
            kind=EvidenceKind.HTTP,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=exchange.request_fingerprint,
            exchange_id=exchange.exchange_id,
            method=request.method,
            sanitized_url=exchange.sanitized_url,
            http_status=response.status,
            outcome=outcome,
            unavailable_reason=reason,
            not_found_rule=rule,
            response_sha256=response.body_sha256(),
            response_media_type=media.split(";")[0].strip().lower() if media else None,
            response_size=len(response.body),
            json_paths_used=tuple(sorted(set(paths))),
            retrieved_at=response.retrieved_at,
            attempts=response.attempts,
            elapsed_ms=response.elapsed_ms,
            from_cache=response.from_cache,
        )

    def _call(
        self,
        query: OutboundQuery,
        evidence: Evidence,
        *,
        records: tuple[ProviderRecord, ...] = (),
        message: str | None = None,
    ) -> ProviderCall:
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=evidence.outcome,
                unavailable_reason=evidence.unavailable_reason,
                records=records,
                evidence_ids=(evidence.evidence_id,),
                message=message,
            ),
            evidence=(evidence,),
        )

    def _unavailable(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, reason: UnavailableReason
    ) -> ProviderCall:
        ev = self._evidence(request, response, Outcome.UNAVAILABLE, reason=reason)
        return self._call(query, ev, message=f"HTTP {response.status}: {reason.value}")

    def _map(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, pmid: str
    ) -> ProviderCall:
        outcome, reason = default_http_outcome(response)
        if outcome is not None:
            assert reason is not None
            return self._unavailable(query, request, response, reason)
        if response.status != 200:
            return self._unavailable(query, request, response, response_reason(response))
        try:
            rd = JsonReader(paths=set())
            body = rd.obj(decode_json(response), "$")
            result = rd.obj(body.get("result"), "$.result")
            uids = result.get("uids")
            if not isinstance(uids, list) or not all(isinstance(u, str) for u in uids):
                raise Drift("$.result.uids is not a list of strings")
            path = f"$.result.{pmid}"
            summary = rd.obj(result.get(pmid), path)
            if canonical_pmid(summary.get("uid")) != pmid:
                raise Drift(f"{path}.uid does not echo the requested PMID")
            error = summary.get("error")
            if error is not None:
                if error == NOT_FOUND_UID_ERROR and "title" not in summary:
                    ev = self._evidence(
                        request,
                        response,
                        Outcome.NOT_FOUND,
                        rule=NOT_FOUND_RULE,
                        paths=(f"{path}.error", f"{path}.uid"),
                    )
                    return self._call(query, ev, message=NOT_FOUND_RULE)
                raise Drift(f"{path}.error: unknown error")
            build = _map_summary(rd, summary, path)
        except Drift:
            return self._unavailable(query, request, response, response_reason(response))
        ev = self._evidence(request, response, Outcome.FOUND, paths=tuple(rd.paths))
        ref = EvidenceRef(evidence_id=ev.evidence_id, provider=self.name, json_paths=tuple(sorted(rd.paths)))
        return self._call(query, ev, records=(build(ref),))


def _map_summary(rd: JsonReader, summary: dict[str, Any], path: str) -> RecordBuilder:
    pmid = canonical_pmid(summary.get("uid"))
    if pmid is None:
        raise Drift(f"{path}.uid is not a PMID")
    rd.paths.add(f"{path}.uid")
    title = nlm_title(rd.opt_str(summary, "title", path))
    if title is None:
        raise Drift(f"{path}.title missing")
    vernacular = nlm_title(rd.opt_str(summary, "vernaculartitle", path))
    authors: list[Person] = []
    for i, item in enumerate(rd.opt_list(summary, "authors", path)):
        apath = f"{path}.authors[{i}]"
        author = rd.obj(item, apath)
        name = rd.opt_str(author, "name", apath)
        authtype = (rd.opt_str(author, "authtype", apath) or "").lower()
        if authtype and authtype not in ("author", "collectivename"):
            continue  # editors and other contributor roles are not authors
        person = person_from_medline(name, collective=authtype == "collectivename")
        if person is not None:
            authors.append(person)
    if authors:
        rd.paths.add(f"{path}.authors[*].name")
    issued = parse_nlm_date(rd.opt_str(summary, "pubdate", path))
    epub = parse_nlm_date(rd.opt_str(summary, "epubdate", path))
    full_journal = rd.opt_str(summary, "fulljournalname", path)
    short_journal = rd.opt_str(summary, "source", path)
    book_title = rd.opt_str(summary, "booktitle", path)
    container = full_journal or short_journal or book_title
    shorts = tuple(sorted({s for s in (short_journal,) if s is not None and s != container}))
    issns: set[str] = set()
    for key in ("issn", "essn"):
        raw = rd.opt_str(summary, key, path)
        canonical = normalize_issn(raw).issn if raw else None
        if canonical is not None:
            issns.add(canonical)
    doi: str | None = None
    pmcid: str | None = None
    for i, item in enumerate(rd.opt_list(summary, "articleids", path)):
        ipath = f"{path}.articleids[{i}]"
        aid = rd.obj(item, ipath)
        idtype = aid.get("idtype")
        value = aid.get("value")
        if not isinstance(idtype, str) or not isinstance(value, str):
            raise Drift(f"{ipath} is not an idtype/value pair")
        if idtype == "doi" and doi is None:
            doi = clean_doi(value)
            if doi is not None:
                rd.paths.add(f"{path}.articleids[*].value")
        elif idtype == "pmc" and pmcid is None:
            pmcid = normalize_pmcid(value)
            if pmcid is not None:
                rd.paths.add(f"{path}.articleids[*].value")
    pubtypes = rd.str_list(summary, "pubtype", path)
    doctype = rd.opt_str(summary, "doctype", path)
    kind, flags = nlm_work_kind(pubtypes, doctype)
    links: list[NlmLink] = []
    for i, item in enumerate(rd.opt_list(summary, "references", path)):
        lpath = f"{path}.references[{i}]"
        link = rd.obj(item, lpath)
        link_type = link.get("reftype")
        if not isinstance(link_type, str):
            raise Drift(f"{lpath}.reftype is not a string")
        if nlm_update_type(link_type) is None and not nlm_backward_relation(link_type):
            continue
        rd.paths.add(f"{lpath}.reftype")
        ref_pmid = canonical_pmid(link.get("pmid"))
        if ref_pmid is not None:
            rd.paths.add(f"{lpath}.pmid")
        reference = link.get("refsource") if isinstance(link.get("refsource"), str) else None
        if reference:
            rd.paths.add(f"{lpath}.refsource")
        links.append(
            NlmLink(link_type=" ".join(link_type.split()), pmid=ref_pmid, reference=reference, path=lpath)
        )
    fields = {
        "volume": rd.opt_str(summary, "volume", path),
        "issue": rd.opt_str(summary, "issue", path),
        "pages": rd.opt_str(summary, "pages", path),
        "publisher": rd.opt_str(summary, "publishername", path),
    }
    identifiers = IdentifierSet(doi=doi, pmid=pmid, pmcid=pmcid, issn=tuple(sorted(issns)))

    def build(ref: EvidenceRef) -> ProviderRecord:
        relations, updates = nlm_links_to_record_parts(links, PubMedProvider.name, ref)
        return ProviderRecord(
            provider=PubMedProvider.name,
            provider_record_id=pmid,
            identifiers=identifiers,
            title=title,
            authors=tuple(authors),
            issued=issued,
            year_set=years_of(issued, epub),
            alternate_titles=(vernacular,) if vernacular and vernacular != title else (),
            container_title=container,
            short_container_titles=shorts,
            volume=fields["volume"],
            issue=fields["issue"],
            pages=fields["pages"],
            publisher=fields["publisher"],
            work_kind=kind,
            provider_type="; ".join(pubtypes) or doctype,
            relations=relations,
            updates=updates,
            flags=flags,
            evidence=ref,
        )

    return build
