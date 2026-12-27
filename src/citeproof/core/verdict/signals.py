"""Signal extraction and coverage rows for the verdict policy (VERIFICATION_PROTOCOL.md sections
2, 4, 5 and 9.6).

The catalogue (code -> independence group, maximum strength, required evidence) is DATA in
:data:`citeproof.model.verdict.SIGNAL_CATALOGUE`, re-exported here, so the
``VerificationResult`` validator and this module cannot disagree.

Everything here is pure: it reads the entry, the resolution of section 12
(:class:`~citeproof.core.matching.resolver.Resolution`), the candidates, every provider call made
(or refused) for the entry (:class:`~citeproof.model.provider.LookupResult`) and the evidence they
cite. Nothing is fetched.

**Coverage rows** (section 9.6, :func:`build_coverage`): one row per provider, aggregating its
calls for the entry in plan order. ``requests`` counts the calls that put an exchange on the wire
(a cache or memo hit counts; ``disabled``, ``offline``, ``not_in_snapshot``, ``unsupported``,
``run_budget_exhausted`` and ``privacy_blocked`` do not). The outcome is ``unavailable`` with the
reason of the first unavailable call if any call was unavailable, else ``found`` if any call
returned records, else ``not_found``. ``relevant_to_work_kind`` comes from the
:class:`~citeproof.model.verdict.ProviderRelevanceTable` and is only ever true for search
registries. When a provider sent requests and its first unavailable call is one that sends
nothing (for example a search refused by the run budget after an answered lookup), the first
unavailable call that did send a request supplies the reason; if there is none, the row records
``requests = 0`` with the refusing reason (the ``ProviderCoverage`` contract ties a non-sending
reason to zero requests). Either way the provider is unavailable, so it is never reachable.

**Identifier checks** (sections 2.1, 7.1 row 9, :func:`check_identifiers`). The entry's
identifiers are its DOIs (each with its readings), its arXiv id (unless the entry also carries it
as a ``10.48550/arxiv.<id>`` DOI), its DBLP key, PMID, PMCID, OpenAlex work id, Semantic Scholar
paper id and CorpusId. ISBNs and ISSNs are comparison fields only and are never "checked". An
identifier is *checked* when every lookup it needs got an answer:

* DOI: doi.org/ra answered (``found``/``not_found``) for every reading, and for every registered
  reading the owning registry (Crossref or DataCite, routed by agency) did not fail and the owning
  registry or the OpenAlex singleton returned the record. A DOI of an agency without a 1.0
  registry (mEDRA, JaLC, KISTI, ...) that OpenAlex does not index, or one the routed registry
  reports as absent although doi.org/ra lists it, stays unchecked;
* arXiv: DataCite answered for ``10.48550/arxiv.<id>``; after a DataCite NOT_FOUND, arXiv answered
  too;
* DBLP key: DBLP answered; PMID: PubMed answered (or, when PubMed did not answer, Europe PMC
  returned a record with the PMID); PMCID: Europe PMC answered; OpenAlex id: OpenAlex answered;
  S2 paper id and CorpusId: Semantic Scholar answered (:data:`ID_OWNERS`).

A missing lookup (never planned, refused by privacy, unsupported) or an ``unavailable`` one makes
the identifier unchecked, which is decision-table row 9.

**Signals** (section 2.2), each emitted only when every condition holds:

* ``doi.not_registered``: every reading's doi.org/ra answer is NOT_FOUND under
  ``doi_ra.does_not_exist@1``; the basis is the DOI field's confidence, raised to HIGH when the
  only uncertainty is the set of readings (dehyphenation, line break, alternatives) and all of
  them were checked, and lowered to MEDIUM when more than ``MAX_IDENTIFIER_READINGS`` readings
  existed. Below HIGH the signal is not emitted.
* ``id.not_registered``: the owning registry documented absence for every reading (arXiv:
  DataCite ``datacite.404_json@1`` **and** arXiv ``arxiv.total_results_zero@1``; DBLP:
  ``dblp.404_key@1``; PMID: ``pubmed.esummary_uid_error@1``; OpenAlex id:
  ``openalex.404_singleton@1``; S2 ids: ``semanticscholar.404_paper@1``). A PMCID has no owner
  among the providers (Europe PMC mirrors PubMed Central), so its absence is never a signal.
* ``id.resolves_to_other_work``: an id candidate for which
  :func:`~citeproof.core.matching.constraints.resolves_to_other_work` holds (the resolver records
  it as ``CandidateAssessment.resolves_elsewhere``).
* ``search.no_candidate``: title at confidence >= HIGH, a work kind with at least two relevant
  registries, at least ``min_reachable`` distinct reachable providers that answered a search, and
  no candidate of any provider or retrieval mode with ``total_weight >= lower``. It cites the
  search evidence of every reachable provider. It is STRONG only when the searched title is free
  of math or markup residue (:func:`title_markup_residue`, ``signal.title_markup@1``): registries
  do not index such residue (``$$sqrts=8$$``, ``\\mathrm{TeV}``), so a search for it can miss a
  real work. With residue it is emitted MODERATE (``detail`` names the residue) and never counts
  as a strong group.
* ``hybrid.fields_from_two_works`` (H1) and ``hybrid.authors_disjoint_on_exact_title`` (H2), only
  when no candidate is a MATCH (section 4).
* ``internal.year_after_as_of_date``, ``internal.page_range_implausible`` (descending for any kind;
  longer than ``PAGE_RANGE_MAX`` only for journal and proceedings articles) and
  ``internal.doi_prefix_venue_mismatch`` (records with the cited venue, within the year tolerance,
  carry DOIs, none with the entry's DOI prefix), all WEAK.

``venue.not_publishing_in_year`` and ``venue.issn_unregistered`` are reserved in 1.0: no provider
plans the venue query, so they are never emitted.

H1 is evaluated on the maximal group sets: ``Sx`` = every usable group that agrees with ``X`` and
disagrees with ``Y``, ``Sy`` symmetrically. Agreeing comparison weights are positive, so if any
pair of disjoint sets satisfies conditions 2-4, the maximal pair does too. Groups whose entry
fields are below confidence HIGH are not usable (condition 6). The identifier group ``I`` agrees
when the two sides share an identifier and disagrees when both carry a DOI (or both an arXiv id)
and none is shared. At most one signal per hybrid code is emitted (the first pair in candidate
order), so signals stay unique by ``(code, detail)``.

The packaged stopword list of section 4 (H2) is the fixed policy constant
:data:`HYBRID_STOPWORDS`; changing it is a policy change.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import (
    WorkView,
    compare_venue,
    families_may_agree,
    family_overlap,
    identifier_key,
    names_comparable_views,
    record_view,
    swapped_name_view,
    title_similarity,
    titles_comparable,
    year_gap,
)
from citeproof.core.matching.queries import AGENCY_REGISTRY, OPENALEX
from citeproof.core.matching.resolver import Resolution
from citeproof.core.normalize.identifiers import (
    arxiv_doi,
    extract_identifiers,
    normalize_arxiv,
)
from citeproof.core.normalize.pages import PAGE_RANGE_MAX, is_implausible, parse_pages
from citeproof.core.normalize.venues import VenueIndex
from citeproof.core.verdict.crosscheck import (
    authors_near_in_order,
    name_near,
    names_disjoint,
    record_names_irregular,
    short_name,
)
from citeproof.model.enums import (
    Confidence,
    IdentifierType,
    IndependenceGroup,
    MatchDecision,
    Outcome,
    ProviderRole,
    RecordSourceFormat,
    RetrievalMode,
    SignalStrength,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.fields import Alternative, FieldValue
from citeproof.model.matching import Candidate, MatchResult
from citeproof.model.provider import LookupResult
from citeproof.model.record import BibRecord
from citeproof.model.verdict import (
    FIXED_PROVIDER_ROLES,
    SIGNAL_CATALOGUE,
    ProviderCoverage,
    ProviderRelevanceTable,
    Signal,
    SignalSpec,
    reachable_search_providers,
)

__all__ = [
    "AGREE_LEVELS",
    "DISAGREE_LEVELS",
    "DOI_RA",
    "DOI_RA_NOT_FOUND_RULE",
    "HYBRID_MIN_AUTHORS",
    "HYBRID_MIN_TITLE_TOKENS",
    "HYBRID_STOPWORDS",
    "ID_OWNERS",
    "READING_REASONS",
    "SIGNAL_CATALOGUE",
    "TEXT_ELSEWHERE_RULE",
    "TITLE_MARKUP_RULE",
    "EntryIdentifier",
    "IdentifierCheck",
    "RaReading",
    "SignalInputs",
    "SignalSpec",
    "build_coverage",
    "call_requests",
    "check_identifiers",
    "entry_identifiers",
    "extract_signals",
    "hybrid_signals",
    "identifier_signals",
    "internal_signals",
    "non_stopword_tokens",
    "reachable_search_providers",
    "required_reachable",
    "resolves_elsewhere_signals",
    "search_no_candidate_signal",
    "search_reachable_providers",
    "strong_groups",
    "text_elsewhere_unconfirmed",
    "title_markup_residue",
]

DOI_RA: Final = "doi_ra"
#: The documented "DOI does not exist" rule of doi.org/ra (section 6).
DOI_RA_NOT_FOUND_RULE: Final = "doi_ra.does_not_exist@1"

#: Fixed policy constant (section 17.2): non-stopword title tokens needed for H2.
HYBRID_MIN_TITLE_TOKENS: Final = 5
#: Fixed policy constant (section 17.2): persons the entry must list for H2. With a single
#: author, a different name on the exact-title record is as likely a wrong or misspelled
#: author as a second work, so H2 abstains.
HYBRID_MIN_AUTHORS: Final = 2

#: The packaged English stopword list used only for the H2 token count (sections 4 and 8.1).
#: Function words only, compared against tokens of the folded title key. Policy constant.
HYBRID_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "a", "about", "above", "after", "again", "against", "all", "also", "am", "an", "and",
        "any", "are", "as", "at", "be", "because", "been", "before", "being", "below",
        "between", "both", "but", "by", "can", "could", "did", "do", "does", "doing", "down",
        "during", "each", "either", "few", "for", "from", "further", "had", "has", "have",
        "having", "he", "her", "here", "hers", "him", "his", "how", "i", "if", "in", "into",
        "is", "it", "its", "itself", "just", "may", "me", "might", "more", "most", "must",
        "my", "neither", "no", "nor", "not", "of", "off", "on", "once", "only", "or", "other",
        "our", "ours", "out", "over", "own", "same", "shall", "she", "should", "so", "some",
        "such", "than", "that", "the", "their", "theirs", "them", "then", "there", "these",
        "they", "this", "those", "through", "to", "too", "under", "until", "up", "upon",
        "us", "very", "via", "was", "we", "were", "what", "when", "where", "whether", "which",
        "while", "who", "whom", "why", "will", "with", "within", "without", "would", "you",
        "your", "yours",
    }
)  # fmt: skip

#: Uncertainty reasons that only describe alternative readings of an identifier. When every
#: reading was looked up, they no longer lower the basis of an identifier signal (section 2.1).
READING_REASONS: Final[frozenset[str]] = frozenset(
    {"dehyphenation_ambiguous", "line_break_in_identifier", "doi_reading_alternatives"}
)

#: Comparator levels that make a field group agree / disagree (section 4).
AGREE_LEVELS: Final[frozenset[str]] = frozenset({"exact", "near", "all_family", "same", "pm1"})
DISAGREE_LEVELS: Final[frozenset[str]] = frozenset({"diff", "none"})

#: Non-DOI, non-arXiv identifier -> (registry that checks it, documented absence rule that
#: makes it ``id.not_registered``, or None when that registry does not own the identifier).
ID_OWNERS: Final[Mapping[IdentifierType, tuple[str, str | None]]] = {
    IdentifierType.DBLP: ("dblp", "dblp.404_key@1"),
    IdentifierType.PMID: ("pubmed", "pubmed.esummary_uid_error@1"),
    IdentifierType.PMCID: ("europepmc", None),
    IdentifierType.OPENALEX: ("openalex", "openalex.404_singleton@1"),
    IdentifierType.S2: ("semanticscholar", "semanticscholar.404_paper@1"),
    IdentifierType.S2_CORPUS: ("semanticscholar", "semanticscholar.404_paper@1"),
}
#: Identifier -> a registry whose record carrying the identifier also checks it when the owner
#: did not answer (never an absence fact).
_ID_FALLBACK: Final[Mapping[IdentifierType, str]] = {IdentifierType.PMID: "europepmc"}
_ARTICLE_KINDS: Final = frozenset({WorkKind.JOURNAL_ARTICLE, WorkKind.PROCEEDINGS_ARTICLE})
#: Kinds of the exact-title record of H2 (the work whose title the entry carries).
_HYBRID_CANDIDATE_KINDS: Final = _ARTICLE_KINDS | {WorkKind.PREPRINT}
#: Field groups that identify a work (H1 sides, ``hybrid.sides@1``).
_IDENTITY_GROUPS: Final = frozenset({"T", "A", "I"})
_VENUE_FIELDS: Final = ("journaltitle", "journal", "booktitle")
_STRONG = SignalStrength.STRONG
_MODERATE = SignalStrength.MODERATE
_WEAK = SignalStrength.WEAK

#: ``signal.title_markup@1``: math or markup residue in a title (a ``$``, a backslash command,
#: a TeX super- or subscript group, MathML tags, or a math macro name fused to its argument after
#: the backslash was lost, such as ``sqrts`` or ``mathrmTeV``). Matched case-sensitively, at
#: the start of a word for the macro names, so ordinary words (``fraction``, ``bar``) never match.
TITLE_MARKUP_RULE: Final = "signal.title_markup@1"
_TITLE_MARKUP_RE: Final = re.compile(
    r"\$"
    r"|\\[A-Za-z]+"
    r"|[\^_]\{"
    r"|</?\s*mml:"
    r"|(?<![A-Za-z])(?:mathrm|mathbf|mathit|mathcal|mathsf|mathbb|mathtt|mathfrak|mathscr"
    r"|sqrt|varvec|boldsymbol|operatorname|textrm|textbf|textit)"
)


# -- coverage --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RaReading:
    """doi.org/ra's answer for one DOI reading of the entry (the fields of
    ``providers.base.RaResult``): ``found`` with an agency, ``not_found`` ("DOI does not exist")
    or ``unavailable`` with a reason. ``evidence_id`` is the batch evidence that answered."""

    doi: str
    outcome: Outcome
    agency: str | None = None
    unavailable_reason: UnavailableReason | None = None
    evidence_id: str | None = None

    def __post_init__(self) -> None:
        if (self.outcome is Outcome.UNAVAILABLE) != (self.unavailable_reason is not None):
            raise ValueError("unavailable_reason is required iff outcome is 'unavailable'")
        if self.outcome is not Outcome.UNAVAILABLE and self.evidence_id is None:
            raise ValueError("found/not_found doi.org/ra answers cite evidence")

    @property
    def requests(self) -> int:
        reason = self.unavailable_reason
        return 0 if reason is not None and not reason.sends_request else 1


def _ra_row(ra: Sequence[RaReading]) -> ProviderCoverage:
    """Section 9.6: ``found`` when a reading has an agency, ``not_found`` when every reading does
    not exist, ``unavailable`` otherwise."""
    requests = sum(a.requests for a in ra)
    reason: UnavailableReason | None = None
    if any(a.outcome is Outcome.FOUND for a in ra):
        outcome = Outcome.FOUND
    elif all(a.outcome is Outcome.NOT_FOUND for a in ra):
        outcome = Outcome.NOT_FOUND
    else:
        outcome = Outcome.UNAVAILABLE
        bad = [a for a in ra if a.outcome is Outcome.UNAVAILABLE]
        reason = bad[0].unavailable_reason
        if reason is not None and not reason.sends_request and requests > 0:
            sending = [a for a in bad if a.requests > 0]
            if sending:
                reason = sending[0].unavailable_reason
            else:
                requests = 0
    return ProviderCoverage(
        provider=DOI_RA,
        role=ProviderRole.REGISTRATION_AGENCY,
        relevant_to_work_kind=False,
        outcome=outcome,
        unavailable_reason=reason,
        requests=requests,
    )


def call_requests(lookup: LookupResult) -> int:
    """Requests one call put on the wire: 0 for reasons decided before sending, else 1."""
    reason = lookup.unavailable_reason
    if reason is not None and not reason.sends_request:
        return 0
    return 1


def _role(provider: str, roles: Mapping[str, ProviderRole]) -> ProviderRole:
    fixed = FIXED_PROVIDER_ROLES.get(provider)
    if fixed is not None:
        return fixed
    role = roles.get(provider)
    if role is None:
        raise ValueError(f"provider {provider!r} has no role: pass it in 'roles' (from its capabilities)")
    return role


def build_coverage(
    lookups: Sequence[LookupResult],
    work_kind: WorkKind,
    relevance: ProviderRelevanceTable,
    roles: Mapping[str, ProviderRole] | None = None,
    ra: Sequence[RaReading] = (),
) -> tuple[ProviderCoverage, ...]:
    """One :class:`ProviderCoverage` row per provider consulted (section 9.6), sorted.

    ``lookups`` are the entry's calls in plan order (refused calls included); ``ra`` are
    doi.org/ra's answers for the entry's DOI readings (the ``doi_ra`` row); ``roles`` gives the
    role of plugin providers (built-ins have fixed roles)."""
    by_provider: dict[str, list[LookupResult]] = {}
    for lk in lookups:
        if lk.provider == DOI_RA and ra:
            continue
        by_provider.setdefault(lk.provider, []).append(lk)
    rows: list[ProviderCoverage] = [_ra_row(ra)] if ra else []
    for provider in sorted(by_provider):
        calls = by_provider[provider]
        role = _role(provider, roles or {})
        requests = sum(call_requests(c) for c in calls)
        unavailable = [c for c in calls if c.outcome is Outcome.UNAVAILABLE]
        reason: UnavailableReason | None = None
        if unavailable:
            outcome = Outcome.UNAVAILABLE
            reason = unavailable[0].unavailable_reason
            if reason is not None and not reason.sends_request and requests > 0:
                sending = [c for c in unavailable if call_requests(c) > 0]
                if sending:
                    reason = sending[0].unavailable_reason
                else:
                    requests = 0
        elif any(c.outcome is Outcome.FOUND for c in calls):
            outcome = Outcome.FOUND
        else:
            outcome = Outcome.NOT_FOUND
        relevant = role is ProviderRole.SEARCH_REGISTRY and relevance.is_relevant(work_kind, provider)
        rows.append(
            ProviderCoverage(
                provider=provider,
                role=role,
                relevant_to_work_kind=relevant,
                outcome=outcome,
                unavailable_reason=reason,
                requests=requests,
            )
        )
    return tuple(sorted(rows, key=lambda r: r.provider))


def required_reachable(work_kind: WorkKind, relevance: ProviderRelevanceTable, min_reachable: int) -> int:
    """Reachable providers needed for sufficient coverage (row 9): ``min_reachable``, but never
    more than the work kind has relevant registries. A kind with fewer relevant registries can
    still be ``UNVERIFIED`` (rule A7); it can never reach row 10, which needs ``min_reachable``."""
    return min(min_reachable, len(relevance.relevant[work_kind]))


def search_reachable_providers(
    coverage: Sequence[ProviderCoverage], lookups: Sequence[LookupResult]
) -> tuple[str, ...]:
    """Reachable providers (section 1) that also answered a search for the entry, sorted."""
    reachable = set(reachable_search_providers(tuple(coverage)))
    searched = {
        lk.provider
        for lk in lookups
        if lk.query.mode is RetrievalMode.SEARCH and lk.outcome in (Outcome.FOUND, Outcome.NOT_FOUND)
    }
    return tuple(sorted(reachable & searched))


# -- entry identifiers -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EntryIdentifier:
    """One identifier of the entry and every reading that must be checked for it.

    ``key`` is its clustering key (``doi:<base reading>``, ``arxiv:<id>``, ``dblp:<key>``,
    ``pmid:<id>``); ``confidence`` the basis confidence an identifier signal may use (section
    2.1); ``field`` the entry field it came from."""

    key: str
    type: IdentifierType
    readings: tuple[str, ...]
    confidence: Confidence
    field: str


def _min_conf(values: Iterable[Confidence]) -> Confidence:
    return min(values, key=lambda c: c.rank, default=Confidence.EXACT)


def _plain(fv: FieldValue) -> str | None:
    text = fv.value if fv.value is not None else fv.raw
    return text if text is not None and text.strip() else None


def _reading_confidence(fv: FieldValue | None, truncated: bool) -> Confidence:
    if fv is None:
        conf = Confidence.EXACT
    else:
        unc = fv.uncertainty
        conf = unc.confidence
        if conf.rank < Confidence.HIGH.rank and unc.reasons and set(unc.reasons) <= READING_REASONS:
            conf = Confidence.HIGH
    if truncated:
        conf = _min_conf((conf, Confidence.MEDIUM))
    return conf


def entry_identifiers(record: BibRecord, entry: WorkView) -> tuple[EntryIdentifier, ...]:
    """The entry's DOIs (with readings), arXiv id, DBLP key and PMID (section 2.1), in that
    order. The DOI groups are those of :func:`~citeproof.core.matching.comparators.entry_view`."""
    fields = record.effective_fields()
    plain = {n: v for n, fv in fields.items() if (v := _plain(fv)) is not None}
    reasons = {n: tuple(fv.uncertainty.reasons) for n, fv in fields.items()}
    alternatives: dict[str, tuple[Alternative, ...]] = {
        n: fv.uncertainty.alternatives for n, fv in fields.items() if fv.uncertainty.alternatives
    }
    extraction = extract_identifiers(plain, field_reasons=reasons, field_alternatives=alternatives)
    by_group: dict[tuple[str, ...], tuple[str, Confidence]] = {}
    for occ in extraction.dois:
        readings = occ.result.readings or ((occ.result.doi,) if occ.result.doi else ())
        group = tuple(r for r in readings if r in entry.dois)
        if not group or group in by_group:
            continue
        by_group[group] = (
            occ.field,
            _reading_confidence(fields.get(occ.field), occ.result.readings_truncated),
        )
    view_unc = record.view_uncertainty.get("identifiers")
    view_conf = view_unc.confidence if view_unc is not None else Confidence.EXACT
    out: list[EntryIdentifier] = []
    for group in entry.doi_readings:
        src, conf = by_group.get(group, ("doi", view_conf))
        out.append(
            EntryIdentifier(
                identifier_key(IdentifierType.DOI, group[0]), IdentifierType.DOI, group, conf, src
            )
        )
    doi_keys = {identifier_key(IdentifierType.DOI, d) for d in entry.dois}

    def single(id_type: IdentifierType, value: str | None, names: tuple[str, ...]) -> None:
        if value is None:
            return
        key = identifier_key(id_type, value)
        if key in doi_keys:
            return  # an arXiv id also carried as a 10.48550 DOI is checked through the DOI
        present = [n for n in names if n in fields]
        conf = _min_conf(fields[n].uncertainty.confidence for n in present[:1]) if present else view_conf
        out.append(EntryIdentifier(key, id_type, (value,), conf, present[0] if present else id_type.value))

    single(IdentifierType.ARXIV, entry.arxiv, ("eprint", "arxiv", "volume", "journal", "url", "note"))
    single(IdentifierType.DBLP, entry.dblp, ("dblp", "biburl", "url"))
    single(IdentifierType.PMID, entry.pmid, ("pmid", "eprint", "url", "note"))
    single(IdentifierType.PMCID, entry.pmcid, ("pmcid",))
    single(IdentifierType.OPENALEX, entry.openalex, ("openalex",))
    single(IdentifierType.S2, entry.s2, ("s2",))
    single(IdentifierType.S2_CORPUS, entry.s2_corpus, ("s2_corpus",))
    return tuple(out)


# -- identifier checks -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IdentifierCheck:
    """What the lookups established for one entry identifier.

    ``checked``: every lookup it needs answered. ``absent``: its owner documented absence for
    every reading (the condition of ``doi.not_registered`` / ``id.not_registered``, before the
    confidence test). ``evidence``: the answers (absence evidence when ``absent``).
    ``unchecked_reason``: why it is unchecked (trace detail)."""

    identifier: EntryIdentifier
    checked: bool
    absent: bool
    evidence: tuple[EvidenceRef, ...] = ()
    unchecked_reason: str = ""


def _refs(lookups: Iterable[LookupResult], evidence: Mapping[str, Evidence]) -> tuple[EvidenceRef, ...]:
    seen: dict[str, EvidenceRef] = {}
    for lk in lookups:
        for eid in lk.evidence_ids:
            ev = evidence.get(eid)
            seen.setdefault(eid, EvidenceRef(evidence_id=eid, provider=ev.provider if ev else lk.provider))
    return tuple(seen[k] for k in sorted(seen))


def _documented_absent(lk: LookupResult, evidence: Mapping[str, Evidence], rule: str | None) -> bool:
    """NOT_FOUND backed by evidence whose ``not_found_rule`` is ``rule`` (or any rule of the
    provider when ``rule`` is None)."""
    if lk.outcome is not Outcome.NOT_FOUND or not lk.evidence_ids:
        return False
    for eid in lk.evidence_ids:
        ev = evidence.get(eid)
        if ev is None or ev.not_found_rule is None:
            continue
        if rule is not None and ev.not_found_rule == rule:
            return True
        if rule is None and ev.not_found_rule.startswith(f"{lk.provider}."):
            return True
    return False


def _calls(
    lookups: Sequence[LookupResult], provider: str | Iterable[str], id_type: IdentifierType, value: str
) -> list[LookupResult]:
    names = {provider} if isinstance(provider, str) else set(provider)
    out = []
    for lk in lookups:
        ident = lk.query.identifier
        if lk.provider not in names or ident is None or ident.type is not id_type:
            continue
        if lk.query.mode is RetrievalMode.SEARCH:
            continue
        if id_type is IdentifierType.ARXIV:
            parsed = normalize_arxiv(ident.value)
            if parsed is None or parsed.base != value:
                continue
        elif ident.value != value:
            continue
        out.append(lk)
    return out


def _answered(calls: Sequence[LookupResult]) -> bool:
    return bool(calls) and all(c.outcome is not Outcome.UNAVAILABLE for c in calls)


def _why(calls: Sequence[LookupResult], what: str) -> str:
    if not calls:
        return f"{what}: no lookup"
    bad = next(c for c in calls if c.outcome is Outcome.UNAVAILABLE)
    reason = bad.unavailable_reason.value if bad.unavailable_reason else "unavailable"
    return f"{what}: {reason}"


def _check_doi(
    ident: EntryIdentifier,
    ra: Sequence[RaReading],
    lookups: Sequence[LookupResult],
    evidence: Mapping[str, Evidence],
) -> IdentifierCheck:
    absent_all = True
    absence: list[EvidenceRef] = []
    answers: list[LookupResult] = []
    ra_refs: list[EvidenceRef] = []
    for reading in ident.readings:
        got = [a for a in ra if a.doi == reading]
        bad = next((a for a in got if a.outcome is Outcome.UNAVAILABLE), None)
        if not got or bad is not None:
            why = (
                "no lookup" if bad is None or bad.unavailable_reason is None else bad.unavailable_reason.value
            )
            return IdentifierCheck(ident, False, False, unchecked_reason=f"doi_ra {reading}: {why}")
        refs = [EvidenceRef(evidence_id=a.evidence_id, provider=DOI_RA) for a in got if a.evidence_id]
        ra_refs.extend(refs)
        if all(a.outcome is Outcome.NOT_FOUND for a in got):
            documented = all(
                a.evidence_id is not None
                and (ev := evidence.get(a.evidence_id)) is not None
                and ev.not_found_rule == DOI_RA_NOT_FOUND_RULE
                for a in got
            )
            if documented:
                absence.extend(refs)
            else:
                absent_all = False
            continue
        absent_all = False
        agency = next((a.agency for a in got if a.agency), None)
        registry = AGENCY_REGISTRY.get(agency.strip().casefold()) if agency else None
        owner = _calls(lookups, registry, IdentifierType.DOI, reading) if registry else []
        if owner and not _answered(owner):
            return IdentifierCheck(ident, False, False, unchecked_reason=_why(owner, f"registry {reading}"))
        # A registered DOI is checked only when a registry returned its record: the agency's
        # registry, or the OpenAlex singleton (the only route for mEDRA, JaLC, KISTI, ...). A
        # registry NOT_FOUND for a DOI that doi.org/ra lists is an inconsistency, not an answer.
        singleton = _calls(lookups, OPENALEX, IdentifierType.DOI, reading)
        if not any(c.outcome is Outcome.FOUND for c in (*owner, *singleton)):
            what = f"registry {reading} ({agency or 'unknown agency'})"
            if not _answered(singleton) and singleton:
                return IdentifierCheck(ident, False, False, unchecked_reason=_why(singleton, what))
            return IdentifierCheck(ident, False, False, unchecked_reason=f"{what}: no record")
        answers.extend((*owner, *singleton))
    if absent_all:
        return IdentifierCheck(ident, True, True, _sorted_refs(absence))
    return IdentifierCheck(ident, True, False, _sorted_refs((*ra_refs, *_refs(answers, evidence))))


def _check_arxiv(
    ident: EntryIdentifier, lookups: Sequence[LookupResult], evidence: Mapping[str, Evidence]
) -> IdentifierCheck:
    absence: list[LookupResult] = []
    answers: list[LookupResult] = []
    absent_all = True
    for reading in ident.readings:
        derived = arxiv_doi(reading)
        dc = _calls(lookups, "datacite", IdentifierType.DOI, derived) if derived else []
        if not _answered(dc):
            return IdentifierCheck(
                ident, False, False, unchecked_reason=_why(dc, f"datacite arXiv {reading}")
            )
        answers.extend(dc)
        if any(c.outcome is Outcome.FOUND for c in dc):
            absent_all = False
            continue
        ax = _calls(lookups, "arxiv", IdentifierType.ARXIV, reading)
        if not _answered(ax):
            return IdentifierCheck(ident, False, False, unchecked_reason=_why(ax, f"arxiv {reading}"))
        answers.extend(ax)
        documented = all(_documented_absent(c, evidence, "datacite.404_json@1") for c in dc) and all(
            _documented_absent(c, evidence, "arxiv.total_results_zero@1") for c in ax
        )
        if documented:
            absence.extend((*dc, *ax))
        else:
            absent_all = False
    if absent_all:
        return IdentifierCheck(ident, True, True, _refs(absence, evidence))
    return IdentifierCheck(ident, True, False, _refs(answers, evidence))


def _carries(lk: LookupResult, id_type: IdentifierType, value: str) -> bool:
    return lk.outcome is Outcome.FOUND and any(
        any(i.type is id_type and i.value == value for i in r.identifiers.items()) for r in lk.records
    )


def _check_single(
    ident: EntryIdentifier, lookups: Sequence[LookupResult], evidence: Mapping[str, Evidence]
) -> IdentifierCheck:
    owner, rule = ID_OWNERS[ident.type]
    calls = [c for r in ident.readings for c in _calls(lookups, owner, ident.type, r)]
    if not _answered(calls):
        fallback = _ID_FALLBACK.get(ident.type)
        if fallback is not None:
            found = [
                c
                for r in ident.readings
                for c in _calls(lookups, fallback, ident.type, r)
                if _carries(c, ident.type, r)
            ]
            if found:
                return IdentifierCheck(ident, True, False, _refs(found, evidence))
        return IdentifierCheck(ident, False, False, unchecked_reason=_why(calls, f"{owner} {ident.key}"))
    if rule is not None and all(_documented_absent(c, evidence, rule) for c in calls):
        return IdentifierCheck(ident, True, True, _refs(calls, evidence))
    return IdentifierCheck(ident, True, False, _refs(calls, evidence))


def check_identifiers(
    identifiers: Sequence[EntryIdentifier],
    lookups: Sequence[LookupResult],
    evidence: Mapping[str, Evidence],
    ra: Sequence[RaReading] = (),
) -> tuple[IdentifierCheck, ...]:
    """Check every entry identifier against doi.org/ra's answers ``ra`` and the recorded
    lookups (see the module docstring)."""
    out = []
    for ident in identifiers:
        if ident.type is IdentifierType.DOI:
            out.append(_check_doi(ident, ra, lookups, evidence))
        elif ident.type is IdentifierType.ARXIV:
            out.append(_check_arxiv(ident, lookups, evidence))
        else:
            out.append(_check_single(ident, lookups, evidence))
    return tuple(out)


# -- signal inputs ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SignalInputs:
    """Everything signal extraction reads for one entry."""

    record: BibRecord
    entry: WorkView
    resolution: Resolution
    candidates: Mapping[str, Candidate]
    lookups: tuple[LookupResult, ...]
    evidence: Mapping[str, Evidence]
    coverage: tuple[ProviderCoverage, ...]
    checks: tuple[IdentifierCheck, ...]
    relevance: ProviderRelevanceTable
    matching: MatchingConfig
    min_reachable: int
    as_of_year: int | None = None
    record_views: Mapping[str, WorkView] = field(default_factory=dict)
    venue_index: VenueIndex | None = None

    def view_of(self, candidate_id: str) -> WorkView:
        cached = self.record_views.get(candidate_id)
        if cached is not None:
            return cached
        return record_view(self.candidates[candidate_id].provider_record)

    def candidate_ref(self, candidate_id: str) -> EvidenceRef:
        return self.candidates[candidate_id].provider_record.evidence


def _high(conf: Confidence) -> bool:
    return conf.rank >= Confidence.HIGH.rank


def _sorted_refs(refs: Iterable[EvidenceRef]) -> tuple[EvidenceRef, ...]:
    unique = {(r.evidence_id, r.provider, r.json_paths): r for r in refs}
    return tuple(unique[k] for k in sorted(unique))


def _field_conf(record: BibRecord, names: Iterable[str]) -> Confidence | None:
    fields = record.effective_fields()
    present = [fields[n].uncertainty.confidence for n in names if n in fields]
    return _min_conf(present) if present else None


# -- identifier signals ----------------------------------------------------------------------


def identifier_signals(inp: SignalInputs) -> tuple[Signal, ...]:
    """``doi.not_registered`` / ``id.not_registered`` for every identifier documented absent in
    every reading at a basis of confidence >= HIGH."""
    out: list[Signal] = []
    for chk in inp.checks:
        ident = chk.identifier
        if not chk.absent or not _high(ident.confidence) or not chk.evidence:
            continue
        code = "doi.not_registered" if ident.type is IdentifierType.DOI else "id.not_registered"
        out.append(
            Signal(
                code=code,
                strength=_STRONG,
                independence_group=SIGNAL_CATALOGUE[code].group,
                basis_confidence=ident.confidence,
                basis_fields=(ident.field,),
                readings_checked=tuple(sorted(ident.readings)),
                detail=ident.key,
                evidence=chk.evidence,
            )
        )
    return tuple(out)


def _queried_value(candidate: Candidate | None) -> str | None:
    """The identifier value an id candidate was looked up with (lower case), or ``None``."""
    ident = None if candidate is None else candidate.query.identifier
    return None if ident is None else ident.value.lower()


def _confirmed_readings(inp: SignalInputs) -> frozenset[str]:
    """``signal.reading_confirmed@1``: the readings of every entry identifier of which some
    reading was looked up and confirmed (its id candidate is a MATCH). Another reading of such an
    identifier is an extraction alternative (a DOI cut at a line break: ``10.4018/ijcee`` for
    ``10.4018/ijcee.2011040104``), not a second identifier of the entry, so a different work it
    resolves to is no evidence against the reference."""
    matched = {
        _queried_value(inp.candidates.get(a.result.candidate_id))
        for a in inp.resolution.assessments
        if a.id_candidate and a.result.decision is MatchDecision.MATCH
    } - {None}
    out: set[str] = set()
    for chk in inp.checks:
        readings = {r.lower() for r in chk.identifier.readings}
        if len(readings) > 1 and readings & matched:
            out.update(readings - matched)
    return frozenset(out)


def resolves_elsewhere_signals(inp: SignalInputs) -> tuple[Signal, ...]:
    """``id.resolves_to_other_work`` for every id candidate the resolver found to be another
    work (section 2.2; the predicate already requires a HIGH basis)."""
    out: list[Signal] = []
    entry = inp.entry
    cfg = inp.matching
    confirmed = _confirmed_readings(inp)
    for a in inp.resolution.assessments:
        if not (a.id_candidate and a.resolves_elsewhere):
            continue
        cid = a.result.candidate_id
        if _queried_value(inp.candidates.get(cid)) in confirmed:
            continue
        if text_elsewhere_unconfirmed(inp, a.result) is not None:
            continue
        cand = inp.view_of(cid)
        best = title_similarity(entry, cand)
        fields = ["title"]
        confs = [entry.title_confidence]
        if (
            entry.author_families
            and cand.author_families
            and _high(entry.authors_confidence)
            and family_overlap(entry.author_families, cand.author_families, families_may_agree) == 0
        ):
            fields.append("author")
            confs.append(entry.authors_confidence)
        else:
            fields.append("year")
            confs.append(entry.year_confidence)
        score = "none" if best is None else f"{best[0]:.6f}"
        out.append(
            Signal(
                code="id.resolves_to_other_work",
                strength=_STRONG,
                independence_group=IndependenceGroup.ID_RESOLUTION,
                basis_confidence=_min_conf(confs),
                basis_fields=tuple(sorted(fields)),
                detail=f"{cid} title_score={score} title_similar={cfg.title_similar}",
                evidence=(inp.candidate_ref(cid),),
            )
        )
    return tuple(out)


TEXT_ELSEWHERE_RULE: Final = "verdict.text_elsewhere_form@1"


def text_elsewhere_unconfirmed(inp: SignalInputs, m: MatchResult) -> str | None:
    """``verdict.text_elsewhere_form@1``: why the record of a plain-text reference's own
    identifier, whose title differs from the printed one, is not shown to be another work, or
    ``None`` when it is.

    The title alone does not show it: a reference may print an English translation of a title
    the registry holds in the original language, or the original of a translated one. Row 3
    needs the authors to be other people too, and for plain text that is the test the hybrid
    and mismatch checks apply (:func:`~citeproof.core.verdict.crosscheck.name_near`), not an
    exact family match: when, with the year not far from the printed one, at least half of the
    printed author names (of the shorter list) are forms of record names, short family names
    (``Lee``) not counted (a one-letter slip, a
    part of a compound name, another romanisation), the identifier is not charged with naming
    another work, and nothing is written either."""
    if not _text_reference(inp):
        return None
    entry = inp.entry
    cand = inp.view_of(m.candidate_id)
    gap = year_gap(entry, cand)
    if gap is not None and gap > inp.matching.year_tolerance and _high(entry.year_confidence):
        return None
    mine = [p for p in entry.authors if not p.is_others]
    people = [p for p in cand.authors if not p.is_others]
    if not mine or not people:
        return None
    # a short family name (``Lee``, ``Li``) is a form of too many others to count
    near = sum(1 for x in mine if not short_name(x) and any(name_near(x, y) for y in people))
    # one near name among many is chance (a long list shares a name part with another
    # paper's list); the cited work under another title keeps most of its names
    if near * 2 >= min(len(mine), len(people)) and near >= 1:
        return "most printed author names are forms of record names"
    return None


def title_markup_residue(title: str) -> str | None:
    """The first math or markup residue in ``title`` (``signal.title_markup@1``), or ``None``.

    Unbalanced braces count as residue too (``"{"`` or ``"}"`` is returned)."""
    m = _TITLE_MARKUP_RE.search(title)
    if m is not None:
        return m.group(0)
    depth = 0
    for ch in title:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return "}"
    return "{" if depth > 0 else None


def _entry_title_residue(inp: SignalInputs) -> str | None:
    """Residue in the searched title or in the entry's title field as written."""
    texts: list[str] = []
    if inp.entry.title_search:
        texts.append(inp.entry.title_search)
    title_fv = inp.record.effective_fields().get("title")
    if title_fv is not None:
        texts.extend(t for t in (title_fv.value, title_fv.raw) if t)
    for text in texts:
        found = title_markup_residue(text)
        if found is not None:
            return found
    return None


#: A note that the cited work is in another language: ``(in Chinese)``, ``[in Russian]``,
#: ``(In Japanese with English abstract)``.
_TRANSLATION_NOTE_RE: Final = re.compile(
    r"[(\[]\s*[Ii]n\s+(?!(?:Press|Print|Preparation|Review|Revision|Progress|Submission)\b)"
    r"[A-Z][a-z]{3,}(?:\s+with\s+(?:an\s+)?[A-Z][a-z]+\s+(?:abstract|summary))?\s*[)\]]"
)


def _translated(inp: SignalInputs) -> bool:
    if _TRANSLATION_NOTE_RE.search(inp.record.raw_text or "") is not None:
        return True
    return any(
        not titles_comparable(inp.entry, inp.view_of(a.result.candidate_id))
        for a in inp.resolution.assessments
    )


def search_no_candidate_signal(inp: SignalInputs) -> Signal | None:
    """``search.no_candidate`` (section 2.2), or ``None`` when a condition fails. MODERATE when
    the title carries math or markup residue (``signal.title_markup@1``)."""
    entry = inp.entry
    if not entry.title_keys or not _high(entry.title_confidence):
        return None
    if len(inp.relevance.relevant[entry.work_kind]) < 2:
        return None
    searched = [lk for lk in inp.lookups if lk.query.mode is RetrievalMode.SEARCH]
    if not searched:
        return None
    reachable = search_reachable_providers(inp.coverage, inp.lookups)
    if len(reachable) < inp.min_reachable:
        return None
    lower = inp.matching.lower
    if any(a.result.total_weight >= lower for a in inp.resolution.assessments):
        return None
    if _translated(inp):
        # ``search.translated_title@1``: a title translated by the citing author (``(in
        # Chinese)``), or a candidate whose title is in another script: a search on the
        # translated words cannot find the original record, so finding nothing proves nothing
        return None
    refs = _refs(
        (
            lk
            for lk in searched
            if lk.provider in reachable and lk.outcome in (Outcome.FOUND, Outcome.NOT_FOUND)
        ),
        inp.evidence,
    )
    if not refs:
        return None
    detail = f"reachable={','.join(reachable)} lower={lower}"
    residue = _entry_title_residue(inp)
    if residue is not None:
        # a search for a title with math residue can miss the real work: never a strong signal
        return Signal(
            code="search.no_candidate",
            strength=_MODERATE,
            independence_group=IndependenceGroup.SEARCH,
            basis_confidence=entry.title_confidence,
            basis_fields=("title",),
            detail=f"{detail} {TITLE_MARKUP_RULE} residue={residue}",
            evidence=refs,
        )
    return Signal(
        code="search.no_candidate",
        strength=_STRONG,
        independence_group=IndependenceGroup.SEARCH,
        basis_confidence=entry.title_confidence,
        basis_fields=("title",),
        detail=detail,
        evidence=refs,
    )


# -- hybrid (section 4) ----------------------------------------------------------------------

_GROUP_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "T": ("title",),
    "A": ("authors",),
    "V": ("year", "venue", "pages"),
    "I": ("identifier",),
}
_GROUP_ORDER: Final = ("T", "A", "V", "I")
_BASIS_FIELDS: Final[Mapping[str, tuple[str, ...]]] = {
    "T": ("title",),
    "A": ("author",),
    "V": ("year",),
    "I": ("doi",),
}


def non_stopword_tokens(title_key: str) -> tuple[str, ...]:
    """Tokens of a folded title key that are not in :data:`HYBRID_STOPWORDS`."""
    return tuple(t for t in title_key.split() if t not in HYBRID_STOPWORDS)


def _group_confidences(inp: SignalInputs) -> dict[str, Confidence | None]:
    entry = inp.entry
    venue_conf = _field_conf(inp.record, _VENUE_FIELDS)
    pages_conf = _field_conf(inp.record, ("pages",))
    v = [c for c in (entry.year_confidence if entry.years else None, venue_conf, pages_conf) if c is not None]
    ids = [i.confidence for i in (c.identifier for c in inp.checks)]
    return {
        "T": entry.title_confidence if entry.title_keys else None,
        "A": entry.authors_confidence if entry.author_families else None,
        "V": _min_conf(v) if v else None,
        "I": _min_conf(ids) if ids else None,
    }


def _identifier_state(entry: WorkView, cand: WorkView) -> str | None:
    """``agree`` / ``disagree`` / ``None`` for the identifier group."""
    shared = set(entry.id_keys) & set(cand.id_keys)
    if shared:
        return "agree"
    for prefix in ("doi:", "arxiv:"):
        e = [k for k in entry.id_keys if k.startswith(prefix)]
        c = [k for k in cand.id_keys if k.startswith(prefix)]
        if e and c:
            return "disagree"
    return None


def _group_state(m: MatchResult, group: str, entry: WorkView, cand: WorkView) -> str | None:
    if group == "I":
        return _identifier_state(entry, cand)
    if (group == "T" and not titles_comparable(entry, cand)) or (
        group == "A" and not names_comparable_views(entry, cand)
    ):
        return None  # ``match.script@1``: written in different scripts, not compared
    levels = [c.level for c in m.comparisons if c.field in _GROUP_FIELDS[group]]
    present = [lv for lv in levels if lv != "missing"]
    if not present:
        return None
    if any(lv in DISAGREE_LEVELS for lv in present):
        return "disagree"
    if all(lv in AGREE_LEVELS for lv in present):
        return "agree"
    return None


def _partial_weight(m: MatchResult, groups: Iterable[str]) -> int:
    wanted = {f for g in groups for f in _GROUP_FIELDS[g]}
    return sum(c.weight for c in m.comparisons if c.field in wanted)


def _hybrid_entry(inp: SignalInputs) -> bool:
    """``hybrid.scope@1``: hybrid predicates apply to journal and proceedings articles only.

    Books, chapters, theses, reports and notices share titles with reviews, reprints, other
    editions and series volumes by other people, so an exact title by other authors is no
    evidence of a merged reference there.
    """
    return inp.entry.work_kind in _ARTICLE_KINDS


def _authors_side(entry: WorkView, cand: WorkView) -> bool:
    """``hybrid.author_side@1``: an authors agreement may make one side of a hybrid only when it
    rests on more than one name. ``all_family`` over a list cut to its first name (``Asadi et
    al.`` against a single-author record, or a single author against ``Lander ES, Linton LM, et
    al.``) is a first-family match: another paper by an author of that name, not evidence that
    the reference took its authors from it. Two lists of one name each, neither truncated, are
    compared in full and still count."""
    fa, fb = entry.author_families, cand.author_families
    if min(len(fa), len(fb)) >= 2:
        return True
    return not entry.authors_truncated and not cand.authors_truncated and len(fa) == len(fb)


def _text_reference(inp: SignalInputs) -> bool:
    return inp.record.source_format is RecordSourceFormat.TEXT_REFERENCE


def _text_names_differ(inp: SignalInputs, view: WorkView) -> bool:
    """``hybrid.text_names@1``: for a reference read from plain text, a record's authors are
    another work's authors only when no printed name is a form of one of theirs (a part of a
    compound name, a given name in the family slot, a one-letter slip) and the record's names
    are names (no affiliation, digits or wrongly decoded characters)."""
    return record_names_irregular(view.authors) is None and names_disjoint(inp.entry.authors, view.authors)


def _one_work_explains(inp: SignalInputs, states: Mapping[str, Mapping[str, str | None]]) -> bool:
    """``hybrid.one_work@2``: one record explains a plain-text reference, so no second work is
    needed to explain it:

    * the record agrees with the reference on its title and its authors and nothing of year,
      venue and pages disagrees: the reference describes that work, whatever its identifier
      names (a wrong DOI, ``id.resolves_to_other_work``);
    * the record agrees on the title and on the identifier and nothing of year, venue and pages
      disagrees: that is one work whose author list was printed or deposited differently, at
      most an author difference, never two works.

    * the record agrees with the reference on the identifier, on every printed author (in
      order) and on the year, the volume and the first page, whatever its title
      (``hybrid.one_work_retitled@1``): the cited work under another title (the original-language
      title of a translated article, a retitled reprint), so a work sharing only the printed
      title is no second source of the reference.

    Author lists that differ only in form (another romanisation, short family names) are not
    counted as different in the first place (``hybrid.text_names@1``)."""
    if not _text_reference(inp):
        return False
    for cid, st in states.items():
        if st["I"] == "agree" and _same_work_retitled(inp.entry, inp.view_of(cid)):
            return True
        if st["T"] != "agree" or st["V"] == "disagree":
            continue
        if st["A"] == "agree" or st["I"] == "agree":
            return True
    return False


_LEADING_ZEROS_RE: Final = re.compile(r"(?<![0-9])0+(?=[0-9])")


def _number_key(text: str | None) -> str:
    return _LEADING_ZEROS_RE.sub("", re.sub(r"[^0-9a-z]", "", (text or "").casefold()))


def _same_work_retitled(entry: WorkView, cand: WorkView) -> bool:
    """``hybrid.one_work_retitled@1``: every printed author is near a record author in the
    record's order, and the year, the volume and the first page are printed and equal the
    record's."""
    if not entry.authors or not cand.authors or not authors_near_in_order(entry.authors, cand.authors):
        return False
    if not set(entry.years) & set(cand.years):
        return False
    if not entry.volume or not cand.volume or _number_key(entry.volume) != _number_key(cand.volume):
        return False
    mine = entry.pages.segments[0].first if entry.pages is not None and entry.pages.segments else None
    theirs = cand.pages.segments[0].first if cand.pages is not None and cand.pages.segments else None
    return bool(mine) and bool(theirs) and _number_key(mine) == _number_key(theirs)


def _h1(inp: SignalInputs) -> Signal | None:
    usable = {g for g, conf in _group_confidences(inp).items() if conf is not None and _high(conf)}
    lower = inp.matching.lower
    assessments = inp.resolution.assessments
    states: dict[str, dict[str, str | None]] = {}
    for a in assessments:
        cid = a.result.candidate_id
        view = inp.view_of(cid)
        states[cid] = {g: _group_state(a.result, g, inp.entry, view) for g in _GROUP_ORDER}
        if states[cid]["A"] == "agree" and not _authors_side(inp.entry, view):
            states[cid]["A"] = None
        if states[cid]["A"] == "disagree" and _text_reference(inp) and not _text_names_differ(inp, view):
            states[cid]["A"] = None
    if _one_work_explains(inp, states):
        return None
    for i, ax in enumerate(assessments):
        for ay in assessments[i + 1 :]:
            x, y = ax.result, ay.result
            if x.work_cluster_id == y.work_cluster_id:
                continue
            if inp.resolution.version_related(x.work_cluster_id, y.work_cluster_id):
                continue
            sx = [g for g in _GROUP_ORDER if g in usable and states[x.candidate_id][g] == "agree"
                  and states[y.candidate_id][g] == "disagree"]  # fmt: skip
            sy = [g for g in _GROUP_ORDER if g in usable and states[y.candidate_id][g] == "agree"
                  and states[x.candidate_id][g] == "disagree"]  # fmt: skip
            if not sx or not sy:
                continue
            union = set(sx) | set(sy)
            if "T" not in union or not ({"A", "I"} & union):
                continue
            # ``hybrid.sides@1``: each work must supply an identity-bearing group (title, authors
            # or identifier) and the authors must be part of the split. A year or venue that
            # agrees with another record (another edition, a series volume) is a coincidence,
            # not a second work.
            if not (set(sx) & _IDENTITY_GROUPS) or not (set(sy) & _IDENTITY_GROUPS) or "A" not in union:
                continue
            # ``hybrid.identifier_side@1``: a side that rests on the identifier alone is a wrong
            # identifier (a typo of the DOI that lands on another work of the same issue), which
            # ``id.resolves_to_other_work`` states; it is no second work the reference took
            # details from.
            if set(sx) == {"I"} or set(sy) == {"I"}:
                continue
            wx, wy = _partial_weight(x, sx), _partial_weight(y, sy)
            if wx < lower or wy < lower:
                continue
            confs = [c for g in union if (c := _group_confidences(inp)[g]) is not None]
            return Signal(
                code="hybrid.fields_from_two_works",
                strength=_STRONG,
                independence_group=IndependenceGroup.HYBRID,
                basis_confidence=_min_conf(confs),
                basis_fields=tuple(sorted({f for g in union for f in _BASIS_FIELDS[g]})),
                detail=(
                    f"X={x.candidate_id} Sx={','.join(sx)} w={wx}; "
                    f"Y={y.candidate_id} Sy={','.join(sy)} w={wy}"
                ),
                evidence=_sorted_refs((inp.candidate_ref(x.candidate_id), inp.candidate_ref(y.candidate_id))),
            )
    return None


def _locators_disagree(entry: WorkView, cand: WorkView, cfg: MatchingConfig) -> bool:
    """The year (beyond the tolerance), the volume or the first page is printed, held by the
    record and different."""
    gap = year_gap(entry, cand)
    if gap is not None and gap > cfg.year_tolerance:
        return True
    if entry.volume and cand.volume and _number_key(entry.volume) != _number_key(cand.volume):
        return True
    mine = entry.pages.segments[0].first if entry.pages is not None and entry.pages.segments else None
    theirs = cand.pages.segments[0].first if cand.pages is not None and cand.pages.segments else None
    return bool(mine) and bool(theirs) and _number_key(mine) != _number_key(theirs)


def _text_second_side(inp: SignalInputs, m: MatchResult, entry: WorkView, cand: WorkView) -> bool:
    """``hybrid.text_second_side@2``: the identifier agrees with ``cand``; or none of the year,
    the volume and the first page disagrees and either the pages agree or the venue and the
    year both do."""
    if _identifier_state(entry, cand) == "agree":
        return True
    if _locators_disagree(entry, cand, inp.matching):
        return False
    if any(c.field == "pages" and c.level in AGREE_LEVELS for c in m.comparisons):
        return True
    gap = year_gap(entry, cand)
    venue = any(c.field == "venue" and c.level in AGREE_LEVELS for c in m.comparisons)
    return venue and gap is not None and gap <= inp.matching.year_tolerance


def _h2(inp: SignalInputs) -> Signal | None:
    entry = inp.entry
    if not entry.title_keys or not _high(entry.title_confidence):
        return None
    if _text_reference(inp):
        states = {
            a.result.candidate_id: {
                g: _group_state(a.result, g, entry, inp.view_of(a.result.candidate_id)) for g in _GROUP_ORDER
            }
            for a in inp.resolution.assessments
        }
        if _one_work_explains(inp, states):
            return None
    if len(non_stopword_tokens(entry.title_keys[0])) < HYBRID_MIN_TITLE_TOKENS:
        return None
    if (
        len(entry.author_families) < HYBRID_MIN_AUTHORS
        or entry.authors_truncated
        or not _high(entry.authors_confidence)
        or entry.has_corporate_author
    ):
        return None
    for a in inp.resolution.assessments:
        title = next((c for c in a.result.comparisons if c.field == "title"), None)
        if title is None or title.level != "exact":
            continue
        cand = inp.view_of(a.result.candidate_id)
        if cand.work_kind not in _HYBRID_CANDIDATE_KINDS:
            continue
        if not cand.author_families or cand.authors_truncated or cand.has_corporate_author:
            continue
        if not _high(cand.authors_confidence):
            continue
        if any(families_may_agree(fa, fb) for fa in entry.author_families for fb in cand.author_families):
            continue
        swapped = swapped_name_view(entry, inp.candidates[a.result.candidate_id].provider_record)
        if any(families_may_agree(fa, fb) for fa in entry.author_families for fb in swapped.author_families):
            # ``authors.swapped_name@1``: the registry stores the same names with given and
            # family exchanged or run together
            continue
        if not names_comparable_views(entry, cand):
            # ``hybrid.script@1``: the names are written in different scripts (Latin against
            # Chinese, Japanese, Korean or Cyrillic): not comparable, so not disjoint
            continue
        if _text_reference(inp) and not _text_names_differ(inp, cand):
            # ``hybrid.text_names@1``: a printed name is a form of a record name, or the record's
            # names are not names: the lists are not shown to be disjoint
            continue
        if _text_reference(inp) and not _text_second_side(inp, a.result, entry, cand):
            # ``hybrid.text_second_side@2``: a reference read from plain text that shares only
            # its title with a record by other authors is most often a work no registry holds
            # (a small journal, a report) or another item of the same serial under a recurring
            # title (an introduction, a reply, an annual report): more than the venue must agree
            # with the record, and none of its year, volume and pages may disagree
            continue
        return Signal(
            code="hybrid.authors_disjoint_on_exact_title",
            strength=_STRONG,
            independence_group=IndependenceGroup.HYBRID,
            basis_confidence=_min_conf((entry.title_confidence, entry.authors_confidence)),
            basis_fields=("author", "title"),
            detail=f"X={a.result.candidate_id}",
            evidence=(inp.candidate_ref(a.result.candidate_id),),
        )
    return None


def hybrid_signals(inp: SignalInputs) -> tuple[Signal, ...]:
    """H1 and H2 (section 4), evaluated only when no candidate is a MATCH."""
    if any(a.result.decision is MatchDecision.MATCH for a in inp.resolution.assessments):
        return ()
    if not _hybrid_entry(inp):
        return ()
    return tuple(s for s in (_h1(inp), _h2(inp)) if s is not None)


# -- internal (weak) -------------------------------------------------------------------------


def _doi_prefix(doi: str) -> str:
    return doi.split("/", 1)[0]


def internal_signals(inp: SignalInputs) -> tuple[Signal, ...]:
    """The WEAK ``internal.*`` signals (section 2.2)."""
    out: list[Signal] = []
    entry = inp.entry
    record = inp.record
    year_conf = entry.year_confidence
    if inp.as_of_year is not None and entry.years and entry.years[0] > inp.as_of_year:
        out.append(
            Signal(
                code="internal.year_after_as_of_date",
                strength=_WEAK,
                independence_group=IndependenceGroup.INTERNAL,
                basis_confidence=year_conf,
                basis_fields=("year",),
                detail=f"year={entry.years[0]} as_of_year={inp.as_of_year}",
            )
        )
    fields = record.effective_fields()
    pages_fv = fields.get("pages")
    raw_pages = _plain(pages_fv) if pages_fv is not None else None
    if raw_pages is not None and pages_fv is not None:
        pages = parse_pages(raw_pages)
        descending = pages.ascending is False
        too_long = entry.work_kind in _ARTICLE_KINDS and is_implausible(pages, max_pages=PAGE_RANGE_MAX)
        if descending or too_long:
            out.append(
                Signal(
                    code="internal.page_range_implausible",
                    strength=_WEAK,
                    independence_group=IndependenceGroup.INTERNAL,
                    basis_confidence=pages_fv.uncertainty.confidence,
                    basis_fields=("pages",),
                    detail=f"pages={raw_pages}" + (" descending" if descending else f" > {PAGE_RANGE_MAX}"),
                )
            )
    mismatch = _doi_prefix_venue_mismatch(inp)
    if mismatch is not None:
        out.append(mismatch)
    return tuple(out)


def _doi_prefix_venue_mismatch(inp: SignalInputs) -> Signal | None:
    entry = inp.entry
    if entry.venue is None or not entry.doi_readings:
        return None
    prefix = _doi_prefix(entry.doi_readings[0][0])
    same_venue: list[tuple[str, str]] = []
    for cid in sorted(inp.candidates):
        rv = inp.view_of(cid)
        if not rv.dois or compare_venue(entry, rv, inp.venue_index)[0] != "same":
            continue
        gap = year_gap(entry, rv)
        if gap is not None and gap > inp.matching.year_tolerance:
            continue
        same_venue.extend((cid, d) for d in rv.dois)
    if not same_venue or any(_doi_prefix(d) == prefix for _, d in same_venue):
        return None
    cids = sorted({cid for cid, _ in same_venue})
    venue_field = next((n for n in _VENUE_FIELDS if n in inp.record.effective_fields()), "journal")
    conf = _min_conf(c for c in (_field_conf(inp.record, (venue_field,)),) if c is not None)
    others = sorted({_doi_prefix(d) for _, d in same_venue})
    return Signal(
        code="internal.doi_prefix_venue_mismatch",
        strength=_WEAK,
        independence_group=IndependenceGroup.INTERNAL,
        basis_confidence=conf,
        basis_fields=tuple(sorted(("doi", venue_field))),
        detail=f"prefix={prefix} venue_prefixes={','.join(others)}",
        evidence=_sorted_refs(inp.candidate_ref(c) for c in cids),
    )


# -- all signals -----------------------------------------------------------------------------


def extract_signals(inp: SignalInputs) -> tuple[Signal, ...]:
    """Every signal for the entry, unique and sorted by ``(code, detail)``."""
    signals: list[Signal] = [
        *identifier_signals(inp),
        *resolves_elsewhere_signals(inp),
        *hybrid_signals(inp),
        *internal_signals(inp),
    ]
    search = search_no_candidate_signal(inp)
    if search is not None:
        signals.append(search)
    unique = {(s.code, s.detail): s for s in signals}
    return tuple(unique[k] for k in sorted(unique))


def strong_groups(signals: Iterable[Signal]) -> tuple[IndependenceGroup, ...]:
    """The distinct independence groups with a STRONG signal, sorted by value."""
    return tuple(
        sorted({s.independence_group for s in signals if s.strength is _STRONG}, key=lambda g: g.value)
    )
