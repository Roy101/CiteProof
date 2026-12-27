"""Closed vocabularies shared by all models. Values are stable wire strings: never rename them."""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "KEYLESS_SOURCE_FORMATS",
    "PRINTED_SOURCE_FORMATS",
    "ApprovalState",
    "BaselineState",
    "CitationVia",
    "Confidence",
    "CorrectionKind",
    "CorrectionMode",
    "DiffBasis",
    "DiffOp",
    "DuplicateClass",
    "EvidenceKind",
    "IdentifierType",
    "IndependenceGroup",
    "InputFormat",
    "InputRole",
    "LinkMethod",
    "MatchDecision",
    "MetricUnit",
    "Outcome",
    "ParentKind",
    "Population",
    "ProvenanceKind",
    "ProviderRole",
    "QueryField",
    "ReadTier",
    "RecordSourceFormat",
    "RelatedKind",
    "RenderStatus",
    "RetractionStatus",
    "RetrievalMode",
    "RuleCategory",
    "RunMode",
    "Severity",
    "SignalStrength",
    "SnapshotEntryKind",
    "StyleKind",
    "SuppressionKind",
    "SuppressionStatus",
    "TriState",
    "UnavailableReason",
    "UpdateType",
    "Verdict",
    "WorkKind",
]


class InputFormat(StrEnum):
    """Format of an input artifact as detected by ``citeproof.ingest``."""

    BIBTEX = "bibtex"
    BIBLATEX = "biblatex"
    LATEX = "latex"
    BBL = "bbl"
    AUX = "aux"
    BCF = "bcf"
    PDF = "pdf"
    BST = "bst"
    CSL = "csl"
    REFLIST = "reflist"  # a plain-text reference list (.txt, pasted text, .docx/.odt)


class InputRole(StrEnum):
    BIBLIOGRAPHY = "bibliography"  # .bib
    MANUSCRIPT = "manuscript"  # .tex / .pdf
    COMPILED_ARTIFACT = "compiled_artifact"  # .bbl / .aux / .bcf
    STYLE = "style"  # custom .bst / .csl


class RecordSourceFormat(StrEnum):
    """Where a :class:`~citeproof.model.record.BibRecord` came from."""

    BIBTEX_ENTRY = "bibtex_entry"
    BIBLATEX_ENTRY = "biblatex_entry"
    BBL_BIBITEM = "bbl_bibitem"  # thebibliography \\bibitem (bibtex-generated or hand-written)
    BIBLATEX_BBL_ENTRY = "biblatex_bbl_entry"  # biber-generated \\entry
    LATEX_THEBIBLIOGRAPHY = "latex_thebibliography"
    PDF_REFERENCE = "pdf_reference"
    TEXT_REFERENCE = "text_reference"  # one reference of a plain-text list (pasted, .txt, .docx)


#: Record sources without a citation key (identified by printed label and logical key).
KEYLESS_SOURCE_FORMATS: frozenset[RecordSourceFormat] = frozenset(
    {RecordSourceFormat.PDF_REFERENCE, RecordSourceFormat.TEXT_REFERENCE}
)
#: Record sources whose fields were read from printed reference text by the reference grammars.
PRINTED_SOURCE_FORMATS: frozenset[RecordSourceFormat] = frozenset(
    {RecordSourceFormat.PDF_REFERENCE, RecordSourceFormat.TEXT_REFERENCE}
)


class ReadTier(StrEnum):
    """How reliably one reference was read (``BibRecord.read_tier``; text references only).

    The tier bounds which verdicts the reference may receive (VERIFICATION_PROTOCOL.md
    section 7.3): an ``unreadable`` reference is never looked up and is always NOT_CHECKED;
    an ``identifier_only`` reference is looked up by its identifiers only and is never
    accused; only a ``readable`` reference whose identity fields are all HIGH may be.
    """

    STRUCTURED = "structured"  # fields read verbatim from a structured record
    READABLE = "readable"  # title, first author and year read at HIGH, boundary certain
    IDENTIFIER_ONLY = "identifier_only"  # a clean identifier, but the text was not read reliably
    UNREADABLE = "unreadable"  # not read reliably: reported, never looked up, never accused


class Severity(StrEnum):
    """User-facing severity; SARIF level mapping lives in :data:`citeproof.model.rules.SARIF_LEVEL`."""

    OFF = "off"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @property
    def rank(self) -> int:
        return {"off": 0, "info": 1, "warning": 2, "error": 3}[self.value]


class RuleCategory(StrEnum):
    """The rule categories required by the spec, plus extraction and engine diagnostics."""

    SYNTAX = "syntax"  # BibTeX syntax
    INTEGRITY = "integrity"  # reference integrity (existence, identifiers)
    METADATA = "metadata"  # bibliographic metadata accuracy
    DUPLICATES = "duplicates"  # duplicate publications
    CONSISTENCY = "consistency"  # citation consistency (abbreviations, author formatting, ...)
    STYLE = "style"  # citation style compliance
    STATUS = "status"  # publication status (retraction, preprint superseded, ...)
    COVERAGE = "coverage"  # manuscript citation coverage (missing / uncited)
    EXTRACTION = "extraction"  # explicit extraction uncertainty (PDF, BBL, pasted text)
    ENGINE = "engine"  # tool diagnostics (bad suppression, engine unavailable, ...)


class Confidence(StrEnum):
    """Ordinal uncertainty of an extracted or derived value. No probabilities are invented."""

    EXACT = "exact"  # read verbatim from structured input (.bib field, hyperref anchor)
    HIGH = "high"  # unique grammar parse, all checks passed
    MEDIUM = "medium"  # parse succeeded with a recoverable ambiguity (logged)
    LOW = "low"  # heuristic fallback; competing interpretations exist
    UNKNOWN = "unknown"  # value could not be determined; never guessed

    @property
    def rank(self) -> int:
        """Ordinal rank (exact=4 ... unknown=0) for threshold comparisons."""
        return {"exact": 4, "high": 3, "medium": 2, "low": 1, "unknown": 0}[self.value]


class ProvenanceKind(StrEnum):
    INPUT = "input"  # verbatim from an input artifact
    EXTRACTED = "extracted"  # produced by a deterministic extractor (PDF/BBL grammar)
    NORMALIZED = "normalized"  # deterministic transform of another value
    PROVIDER = "provider"  # from external evidence
    CONSOLIDATED = "consolidated"  # chosen during duplicate consolidation
    USER = "user"  # approved/entered by the user in the UI
    INHERITED = "inherited"  # effective value inherited from a crossref/xdata parent entry


class ParentKind(StrEnum):
    """How a BibTeX/biblatex entry refers to a parent entry it inherits from."""

    CROSSREF = "crossref"
    XDATA = "xdata"
    XREF = "xref"  # biblatex: reference only, no inheritance


class IdentifierType(StrEnum):
    DOI = "doi"
    ARXIV = "arxiv"
    ISBN = "isbn"
    ISSN = "issn"
    PMID = "pmid"
    PMCID = "pmcid"
    DBLP = "dblp"
    OPENALEX = "openalex"
    S2 = "s2"
    S2_CORPUS = "s2_corpus"


class QueryField(StrEnum):
    """The ONLY kinds of data allowed to leave the machine (privacy model, section 14)."""

    IDENTIFIER = "identifier"  # a persistent identifier present in the input
    TITLE = "title"
    AUTHOR_SURNAMES = "author_surnames"
    YEAR = "year"


class Outcome(StrEnum):
    """Tri-state provider outcome. 429/5xx/timeout/anti-bot are UNAVAILABLE, never NOT_FOUND."""

    FOUND = "found"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


class UnavailableReason(StrEnum):
    RATE_LIMITED = "rate_limited"  # HTTP 429 or provider budget header exhausted
    SERVER_ERROR = "server_error"  # 5xx
    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    ANTI_BOT = "anti_bot"  # e.g. DBLP 202 Anubis challenge page
    BLOCKED = "blocked"  # 403 / policy block
    AUTH_REQUIRED = "auth_required"  # 401 or keyless access refused
    BUDGET_EXHAUSTED = "budget_exhausted"  # e.g. OpenAlex x-ratelimit-remaining-usd
    UNEXPECTED_RESPONSE = "unexpected_response"  # unparseable / schema drift
    DISABLED = "disabled"  # provider disabled in config
    OFFLINE = "offline"  # offline mode, no cache entry
    NOT_IN_SNAPSHOT = "not_in_snapshot"  # replay mode, request not in snapshot
    UNSUPPORTED = "unsupported"  # provider cannot answer this identifier/query type
    RUN_BUDGET_EXHAUSTED = "run_budget_exhausted"  # per-run request COUNT budget reached (deterministic)
    PRIVACY_BLOCKED = "privacy_blocked"  # query not permitted by [privacy] config; nothing was sent
    INPUT_UNREADABLE = "input_unreadable"  # the reference could not be read reliably; nothing was sent

    @property
    def sends_request(self) -> bool:
        """False for reasons that are decided before anything is sent (no exchange on the wire)."""
        return self not in _NO_REQUEST_REASONS


#: Reasons that never involve a request on the wire (ProviderCoverage.requests may be 0).
_NO_REQUEST_REASONS: frozenset[UnavailableReason] = frozenset(
    {
        UnavailableReason.DISABLED,
        UnavailableReason.OFFLINE,
        UnavailableReason.NOT_IN_SNAPSHOT,
        UnavailableReason.UNSUPPORTED,
        UnavailableReason.RUN_BUDGET_EXHAUSTED,
        UnavailableReason.PRIVACY_BLOCKED,
        UnavailableReason.INPUT_UNREADABLE,
    }
)


class ProviderRole(StrEnum):
    """What kind of source a provider is. Only SEARCH_REGISTRY rows count as search coverage."""

    SEARCH_REGISTRY = "search_registry"  # bibliographic registry with metadata search (crossref, ...)
    ID_REGISTRY = "id_registry"  # identifier lookup only (arxiv, pubmed)
    REGISTRATION_AGENCY = "registration_agency"  # doi.org/ra
    DATASET = "dataset"  # local dataset (retraction_watch)


class IndependenceGroup(StrEnum):
    """Fixed independence groups of verdict signals (VERIFICATION_PROTOCOL.md section 2).

    Signals in the same group count once. The group of a signal code is fixed by
    :data:`citeproof.model.verdict.SIGNAL_CATALOGUE`; it is never chosen per provider.
    """

    DOI_RA = "doi_ra"
    ID_RESOLUTION = "id_resolution"
    SEARCH = "search"
    HYBRID = "hybrid"
    VENUE = "venue"
    INTERNAL = "internal"


class SnapshotEntryKind(StrEnum):
    """What a snapshot entry records (every result-affecting external input)."""

    HTTP = "http"  # one transport-level exchange (response or transport error)
    DATASET = "dataset"  # one local dataset lookup (Retraction Watch, LTWA)
    RENDER = "render"  # one style engine run (bibtex / pandoc / citeproc-py)


class LinkMethod(StrEnum):
    """How two records from different artifacts were aligned (RecordLink)."""

    KEY = "key"  # identical citation key (.bib <-> .bbl/.aux/.tex)
    HYPERREF_ANCHOR = "hyperref_anchor"  # PDF cite.<key> destination
    LABEL = "label"  # printed label ([12], Smith 2020) <-> .bbl label
    ORDER = "order"  # same position in two lists of equal length (weakest)
    METADATA = "metadata"  # fixed-weight Fellegi-Sunter match with abstention


class DiffBasis(StrEnum):
    """Where a proposed field value comes from (decides whether AUTOFIX is permitted)."""

    IDENTIFIER_LOOKUP = "identifier_lookup"  # lookup of an identifier ALREADY in the entry
    SEARCH_MATCH = "search_match"  # metadata search match: SUGGEST only for identity fields
    RULE = "rule"  # deterministic rule (syntax/format fix), no external value
    CONSOLIDATION = "consolidation"  # duplicate-group field consolidation
    USER = "user"  # entered by the user


class RetrievalMode(StrEnum):
    IDENTIFIER_LOOKUP = "identifier_lookup"
    SEARCH = "search"
    RELATION = "relation"  # followed from another record's relation/link


class EvidenceKind(StrEnum):
    HTTP = "http"  # provider HTTP exchange
    DATASET = "dataset"  # local dataset lookup (Retraction Watch CSV, venue lists)
    RENDER = "render"  # style engine run (bibtex/pandoc/citeproc-py)
    USER = "user"  # explicit user decision (approval, manual override)


class WorkKind(StrEnum):
    JOURNAL_ARTICLE = "journal_article"
    PROCEEDINGS_ARTICLE = "proceedings_article"
    PREPRINT = "preprint"
    BOOK = "book"
    BOOK_CHAPTER = "book_chapter"
    EDITED_BOOK = "edited_book"
    THESIS = "thesis"
    REPORT = "report"
    DATASET = "dataset"
    SOFTWARE = "software"
    STANDARD = "standard"
    WEBPAGE = "webpage"
    NOTICE = "notice"  # retraction / correction / erratum notice
    OTHER = "other"
    UNKNOWN = "unknown"


class UpdateType(StrEnum):
    """Crossref ``updated-by[].type`` vocabulary plus OpenAlex/PubMed equivalents."""

    RETRACTION = "retraction"
    PARTIAL_RETRACTION = "partial_retraction"
    WITHDRAWAL = "withdrawal"
    REMOVAL = "removal"
    EXPRESSION_OF_CONCERN = "expression_of_concern"
    CORRECTION = "correction"
    ERRATUM = "erratum"
    REINSTATEMENT = "reinstatement"
    NEW_VERSION = "new_version"
    OTHER = "other"


class RetractionStatus(StrEnum):
    """Never asserts "not retracted": the negative value is NONE_FOUND (with sources checked)."""

    RETRACTED = "retracted"
    PARTIALLY_RETRACTED = "partially_retracted"
    WITHDRAWN = "withdrawn"
    REMOVED = "removed"
    EXPRESSION_OF_CONCERN = "expression_of_concern"
    CORRECTED = "corrected"
    REINSTATED = "reinstated"
    NONE_FOUND = "none_found"
    AMBIGUOUS = "ambiguous"
    NOT_CHECKED = "not_checked"


class TriState(StrEnum):
    """Serialized Kleene value. In Python code the evaluator uses ``True``/``False``/``None``."""

    TRUE = "true"
    FALSE = "false"
    UNKNOWN = "unknown"

    @classmethod
    def of(cls, value: bool | None) -> TriState:
        return cls.UNKNOWN if value is None else (cls.TRUE if value else cls.FALSE)


class MatchDecision(StrEnum):
    MATCH = "match"  # weight >= upper and no hard constraint violated
    POSSIBLE = "possible"  # lower <= weight < upper
    NON_MATCH = "non_match"
    ABSTAIN = "abstain"  # constraint unknown or ambiguous: no decision


class Verdict(StrEnum):
    """Graded per-reference verdict (VERIFICATION_PROTOCOL; ARCHITECTURE.md section 5.7)."""

    VERIFIED = "VERIFIED"
    VERIFIED_WITH_CORRECTIONS = "VERIFIED_WITH_CORRECTIONS"
    METADATA_MISMATCH = "METADATA_MISMATCH"
    ID_POINTS_ELSEWHERE = "ID_POINTS_ELSEWHERE"
    IDENTIFIER_CONFLICT = "IDENTIFIER_CONFLICT"
    HYBRID_SUSPECTED = "HYBRID_SUSPECTED"
    AMBIGUOUS = "AMBIGUOUS"
    UNVERIFIED = "UNVERIFIED"
    UNRESOLVED = "UNRESOLVED"
    LIKELY_FABRICATED = "LIKELY_FABRICATED"
    NOT_CHECKED = "NOT_CHECKED"


class SignalStrength(StrEnum):
    STRONG = "strong"
    MODERATE = "moderate"
    WEAK = "weak"


class DuplicateClass(StrEnum):
    CONFIRMED = "confirmed"
    PROBABLE = "probable"
    RELATED = "related"
    UNRELATED = "unrelated"


class RelatedKind(StrEnum):
    PREPRINT_OF = "preprint_of"
    EXTENDED_VERSION = "extended_version"
    ERRATUM = "erratum"
    RETRACTION_NOTICE = "retraction_notice"
    OTHER_VERSION = "other_version"


class BaselineState(StrEnum):
    """SARIF 2.1.0 section 3.27.24."""

    NEW = "new"
    UNCHANGED = "unchanged"
    UPDATED = "updated"
    ABSENT = "absent"


class SuppressionKind(StrEnum):
    """SARIF 2.1.0 section 3.35.2."""

    IN_SOURCE = "inSource"
    EXTERNAL = "external"


class SuppressionStatus(StrEnum):
    ACCEPTED = "accepted"
    UNDER_REVIEW = "underReview"
    REJECTED = "rejected"


class CorrectionMode(StrEnum):
    NONE = "none"  # report only
    SUGGEST = "suggest"  # proposed fix, requires approval
    AUTOFIX = "autofix"  # may be applied without approval when agreement threshold is met


class CorrectionKind(StrEnum):
    """What a correction does to an entry (VERIFICATION_PROTOCOL.md section 14.7)."""

    FIX = "fix"  # changes, adds or removes values of the entry (every correction before 0.2.4)
    FILL = "fill"  # adds one field the entry lacks, from the registry record of the confirmed match


class ApprovalState(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"


class DiffOp(StrEnum):
    ADD = "add"
    CHANGE = "change"
    REMOVE = "remove"  # field-level only; entries are never removed


class CitationVia(StrEnum):
    LATEX_COMMAND = "latex_command"  # parsed \\cite-family command in .tex
    AUX = "aux"  # \\citation{} in .aux
    BCF = "bcf"  # biber control file
    HYPERREF_LINK = "hyperref_link"  # PDF link annotation to a cite.* destination
    PDF_TEXT = "pdf_text"  # numeric/superscript/author-year pattern in PDF text


class RunMode(StrEnum):
    ONLINE = "online"  # providers queried (with cache); a new snapshot is written
    OFFLINE = "offline"  # cache only, no network; misses are UNAVAILABLE(offline)
    REPLAY = "replay"  # strictly from a snapshot; misses are UNAVAILABLE(not_in_snapshot)


class StyleKind(StrEnum):
    BST = "bst"
    CSL = "csl"


class RenderStatus(StrEnum):
    OK = "ok"
    OK_WITH_WARNINGS = "ok_with_warnings"
    ERROR = "error"  # engine reported errors; output may be partial
    TIMEOUT = "timeout"
    RESOURCE_LIMIT = "resource_limit"
    UNAVAILABLE = "unavailable"  # engine or style missing; never substituted


class Population(StrEnum):
    ORIGINAL_ENTRIES = "original_entries"
    UNIQUE_PUBLICATIONS = "unique_publications"


class MetricUnit(StrEnum):
    ENTRY = "entry"
    PUBLICATION = "publication"
    FIELD = "field"
    CLUSTER = "cluster"
    CITATION = "citation"
    AUTHOR = "author"
    ISSUE = "issue"
