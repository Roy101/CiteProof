"""Record alignment across artifacts -> RecordLink (model.links): identical keys, then hyperref
cite.<key> anchors, then printed labels, then a fixed-weight metadata match with abstention,
then list order (equal-length lists whose labels agree) as the weakest method. Ambiguity is
recorded as uncertainty, never resolved by guessing.

Records fall into three groups (by :class:`~citeproof.model.enums.RecordSourceFormat`):

* **sources**: ``.bib`` entries (``bibtex_entry``, ``biblatex_entry``);
* **keyed renderings**: ``.bbl`` items and hand-written ``\\bibitem``\\ s (``bbl_bibitem``,
  ``biblatex_bbl_entry``, ``latex_thebibliography``); they carry the citation key and,
  for ``thebibliography`` lists, the printed label;
* **PDF references** (``pdf_reference``): no key; the hyperref destination ``cite.<key>``
  of an entry, when the PDF has one, is its logical location (``location.logical``).

A :class:`~citeproof.model.links.RecordLink` has the structured side on the left (a source,
or a keyed rendering when the right side is a PDF reference) and the rendering on the
right. Links are made per pair of artifacts, at most one per right record and left artifact,
one to one, by these methods in order (the first that applies wins):

1. ``key`` (``align.key@1``): a keyed rendering and a source with the same key (exactly, else
   case-insensitively when that is unique). Confidence ``exact``.
2. ``hyperref_anchor`` (``align.hyperref_anchor@1``): a PDF reference whose ``cite.<key>``
   destination names the key of a source or keyed rendering. Confidence ``exact``.
3. ``label`` (``align.label@1``): the printed label of a PDF reference equals the printed
   label of exactly one item of a keyed rendering (``[3]`` = ``3``, ``[Knu84]``,
   ``Bahdanau et al., 2015``; brackets, ties and case are ignored). The PDF reference is also
   linked to the source whose key that item carries. Confidence ``high`` with the reason
   ``link_by_label_only``.
4. ``metadata`` (``align.metadata@1``): the fixed-weight Fellegi-Sunter comparison of
   :mod:`citeproof.core.matching.comparators` with the configured integer weights
   (``matching.weights``). A pair is linked only when its weight sum reaches
   ``matching.upper``, no hard constraint fails (a different DOI on both sides, a title
   score below ``matching.title_floor``, a year gap above ``matching.year_tolerance``), at
   least two comparisons are positive and one of them is the title or the authors, and the
   best and second-best candidates of BOTH records are more than ``matching.ambiguity_margin``
   apart. Otherwise the method abstains. Confidence ``high``, or ``medium`` with
   ``link_metadata_near_threshold`` when the sum is within the margin of the threshold.
5. ``order`` (``align.order@1``): a PDF reference list and a keyed rendering list of equal
   length, whose links made so far all join equal positions and whose printed labels do not
   contradict each other: the records still unlinked at the same position are linked.
   Confidence ``medium`` with ``link_by_order_only``. The PDF reference is also linked to
   the source of the item's key.

Hyperref anchors disagreeing with the printed labels or the list order, and the
``pdf.anchor_mismatch`` diagnostics of the PDF extractor, are published as the stage finding
``extract.anchor_mismatch`` (rule CP-EXT-003).

:func:`resolve_citations` extends every citation's resolved records by the records connected
to them through links, so a ``\\cite`` resolved to a ``.bib`` entry also resolves to its printed reference and
the reverse. :func:`extracted_bib_entries` assembles the data of the extracted-BibTeX export
(records extracted from PDFs and ``.bbl`` files, with per-field uncertainty annotations).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from anyascii import anyascii

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import WorkView, compare_all, entry_view, title_similarity, year_gap
from citeproof.core.normalize.names import family_key
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.model.base import CPModel
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import Document
from citeproof.model.enums import PRINTED_SOURCE_FORMATS, Confidence, LinkMethod, RecordSourceFormat, WorkKind
from citeproof.model.fields import Diagnostic, FieldValue, Uncertainty
from citeproof.model.links import RecordLink
from citeproof.model.matching import FieldComparison, TraceStep
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.rules_context import SubFinding

__all__ = [
    "ANCHOR_MISMATCH",
    "ANCHOR_RULE",
    "KEYED_RENDERINGS",
    "KEY_RULE",
    "LABEL_RULE",
    "METADATA_RULE",
    "ORDER_RULE",
    "SOURCES",
    "AlignmentResult",
    "ExtractedBibEntry",
    "FieldAnnotation",
    "MetadataScore",
    "align_document",
    "align_records",
    "anchor_key_of",
    "extracted_bib_entries",
    "label_key",
    "link_sort_key",
    "metadata_score",
    "resolve_citations",
]

KEY_RULE: Final = "align.key@1"
ANCHOR_RULE: Final = "align.hyperref_anchor@1"
LABEL_RULE: Final = "align.label@1"
METADATA_RULE: Final = "align.metadata@1"
ORDER_RULE: Final = "align.order@1"

#: Stage-finding code of hyperref anchors that disagree with labels or order (CP-EXT-003).
ANCHOR_MISMATCH: Final = "extract.anchor_mismatch"

SOURCES: Final[frozenset[RecordSourceFormat]] = frozenset(
    {RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY}
)
KEYED_RENDERINGS: Final[frozenset[RecordSourceFormat]] = frozenset(
    {
        RecordSourceFormat.BBL_BIBITEM,
        RecordSourceFormat.BIBLATEX_BBL_ENTRY,
        RecordSourceFormat.LATEX_THEBIBLIOGRAPHY,
    }
)
_ANCHOR_PREFIX: Final = "cite."
_EXACT: Final = Uncertainty(confidence=Confidence.EXACT)
_POSITIVE_FIELDS: Final = ("title", "authors")


# -- small helpers --------------------------------------------------------------------------------


def label_key(label: str | None) -> str | None:
    """Comparison form of a printed label: ties and non-breaking spaces become spaces, one pair
    of enclosing brackets and a trailing full stop are dropped, white space is collapsed and
    case is folded (``[3]`` = ``3.`` = ``3``; ``Bahdanau et~al., 2015`` = ``[Bahdanau et al.,
    2015]``). ``None`` for an empty label."""
    if label is None:
        return None
    s = label.replace("~", " ").replace("\u00a0", " ").strip()
    if len(s) >= 2 and s[0] == "[" and s[-1] == "]":
        s = s[1:-1]
    s = " ".join(s.split()).rstrip(".").strip()
    return s.casefold() or None


def anchor_key_of(record: BibRecord) -> str | None:
    """The citation key named by the hyperref ``cite.<key>`` destination of a PDF reference."""
    if record.source_format is not RecordSourceFormat.PDF_REFERENCE:
        return None
    logical = record.location.logical
    if logical is None or not logical.startswith(_ANCHOR_PREFIX) or len(logical) == len(_ANCHOR_PREFIX):
        return None
    return logical[len(_ANCHOR_PREFIX) :]


def link_sort_key(link: RecordLink) -> tuple[tuple[str, int], tuple[str, int]]:
    """Total order of links: left record, then right record (numeric ordinals)."""
    return (record_sort_key(link.left_record_id), record_sort_key(link.right_record_id))


def _uncertainty(confidence: Confidence, *reasons: str) -> Uncertainty:
    return Uncertainty(confidence=confidence, reasons=checked_reasons(reasons))


def _safe_text(text: str, limit: int = 120) -> str:
    """One line of at most ``limit`` characters for trace details and finding messages."""
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 3] + "..."


class _KeyIndex:
    """First record per key (exactly, and case-folded when the folded key is unique)."""

    def __init__(self, records: Sequence[BibRecord]) -> None:
        self.exact: dict[str, BibRecord] = {}
        folded: dict[str, list[BibRecord]] = {}
        for r in sorted(records, key=lambda r: r.ordinal):
            if r.key is None:
                continue
            self.exact.setdefault(r.key, r)
            bucket = folded.setdefault(r.key.casefold(), [])
            if all(x.key != r.key for x in bucket):
                bucket.append(r)
        self.folded = {k: v[0] for k, v in folded.items() if len(v) == 1}

    def get(self, key: str) -> BibRecord | None:
        hit = self.exact.get(key)
        return hit if hit is not None else self.folded.get(key.casefold())


# -- metadata comparison ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MetadataScore:
    """The fixed-weight comparison of two records: the six comparisons, their weight sum, the
    failed hard constraints and whether the evidence corroborates identity."""

    comparisons: tuple[FieldComparison, ...]
    total: int
    failed: tuple[str, ...]
    corroborated: bool

    def acceptable(self, cfg: MatchingConfig) -> bool:
        return not self.failed and self.corroborated and self.total >= cfg.upper

    def detail(self) -> str:
        levels = " ".join(f"{c.field}={c.level}" for c in self.comparisons)
        failed = f" failed={','.join(self.failed)}" if self.failed else ""
        return f"{levels} total={self.total}{failed}"


def metadata_score(a: WorkView, b: WorkView, cfg: MatchingConfig) -> MetadataScore:
    """Compare two work views with the configured weights and the alignment constraints."""
    comparisons = compare_all(a, b, cfg)
    total = sum(int(c.weight) for c in comparisons)
    failed: list[str] = []
    if a.dois and b.dois and not set(a.dois) & set(b.dois):
        failed.append("identifier.conflict")
    best = title_similarity(a, b)
    if best is not None and best[0] < cfg.title_floor:
        failed.append("title.floor")
    gap = year_gap(a, b)
    if gap is not None and gap > cfg.year_tolerance:
        failed.append("year.tolerance")
    positive = [c.field for c in comparisons if int(c.weight) > 0]
    corroborated = len(positive) >= 2 and any(f in _POSITIVE_FIELDS for f in positive)
    return MetadataScore(comparisons, total, tuple(failed), corroborated)


def _view(record: BibRecord) -> WorkView:
    return entry_view(record, WorkKind.OTHER)


# -- alignment ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlignmentResult:
    """Links (sorted by :func:`link_sort_key`) and the ``extract.anchor_mismatch`` findings."""

    links: tuple[RecordLink, ...]
    findings: Mapping[str, tuple[SubFinding, ...]] = field(default_factory=dict)


class _Linker:
    """Collects links, one per (right record, left artifact) and one to one per artifact pair."""

    def __init__(self) -> None:
        self.links: dict[tuple[str, str], RecordLink] = {}
        self.right_taken: set[tuple[str, str]] = set()  # (right id, left artifact)
        self.left_taken: set[tuple[str, str]] = set()  # (left id, right artifact)

    def linked(self, right: BibRecord, left_artifact: str) -> bool:
        return (right.record_id, left_artifact) in self.right_taken

    def taken(self, left: BibRecord, right_artifact: str) -> bool:
        return (left.record_id, right_artifact) in self.left_taken

    def add(
        self,
        left: BibRecord,
        right: BibRecord,
        method: LinkMethod,
        uncertainty: Uncertainty,
        trace: Sequence[TraceStep],
    ) -> bool:
        if self.linked(right, left.artifact_id) or self.taken(left, right.artifact_id):
            return False
        self.links[(left.record_id, right.record_id)] = RecordLink(
            left_record_id=left.record_id,
            right_record_id=right.record_id,
            method=method,
            uncertainty=uncertainty,
            trace=tuple(trace),
        )
        self.right_taken.add((right.record_id, left.artifact_id))
        self.left_taken.add((left.record_id, right.artifact_id))
        return True


def _by_artifact(records: Iterable[BibRecord]) -> list[list[BibRecord]]:
    groups: dict[str, list[BibRecord]] = {}
    for r in records:
        groups.setdefault(r.artifact_id, []).append(r)
    return [sorted(groups[a], key=lambda r: r.ordinal) for a in sorted(groups)]


def _link_keyed(linker: _Linker, sources: list[list[BibRecord]], keyed: list[list[BibRecord]]) -> None:
    for src in sources:
        index = _KeyIndex(src)
        for rendering in keyed:
            for item in rendering:
                if item.key is None:
                    continue
                hit = index.get(item.key)
                if hit is None:
                    continue
                exact = hit.key == item.key
                linker.add(
                    hit,
                    item,
                    LinkMethod.KEY,
                    _EXACT,
                    (
                        TraceStep(
                            step="key",
                            rule=KEY_RULE,
                            result="linked",
                            detail=f"key {_safe_text(item.key)}" + ("" if exact else " (case differs)"),
                        ),
                    ),
                )


def _link_anchors(linker: _Linker, lefts: list[list[BibRecord]], pdfs: list[list[BibRecord]]) -> None:
    for pdf in pdfs:
        for left in lefts:
            index = _KeyIndex(left)
            for ref in pdf:
                anchor = anchor_key_of(ref)
                if anchor is None:
                    continue
                hit = index.get(anchor)
                if hit is None:
                    continue
                linker.add(
                    hit,
                    ref,
                    LinkMethod.HYPERREF_ANCHOR,
                    _EXACT,
                    (
                        TraceStep(
                            step="hyperref_anchor",
                            rule=ANCHOR_RULE,
                            result="linked",
                            detail=f"destination cite.{_safe_text(anchor)}",
                        ),
                    ),
                )


def _unique_labels(records: Sequence[BibRecord]) -> dict[str, BibRecord]:
    seen: dict[str, list[BibRecord]] = {}
    for r in records:
        k = label_key(r.label)
        if k is not None:
            seen.setdefault(k, []).append(r)
    return {k: v[0] for k, v in seen.items() if len(v) == 1}


def _source_of(item: BibRecord, sources: list[list[BibRecord]]) -> list[BibRecord]:
    """The source entry (per ``.bib`` artifact) whose key the keyed rendering carries."""
    out: list[BibRecord] = []
    if item.key is None:
        return out
    for src in sources:
        hit = _KeyIndex(src).get(item.key)
        if hit is not None:
            out.append(hit)
    return out


def _link_via_item(
    linker: _Linker,
    ref: BibRecord,
    item: BibRecord,
    sources: list[list[BibRecord]],
    method: LinkMethod,
    uncertainty: Uncertainty,
    step: TraceStep,
) -> None:
    """Link the PDF reference to the keyed item, and to the source entry of the item's key."""
    linker.add(item, ref, method, uncertainty, (step,))
    for src in _source_of(item, sources):
        via = TraceStep(
            step="key",
            rule=KEY_RULE,
            result="linked",
            detail=f"through key {_safe_text(item.key or '')} of the rendered item",
        )
        linker.add(src, ref, method, uncertainty, (step, via))


def _link_labels(
    linker: _Linker,
    sources: list[list[BibRecord]],
    keyed: list[list[BibRecord]],
    pdfs: list[list[BibRecord]],
) -> None:
    unc = _uncertainty(Confidence.HIGH, "link_by_label_only")
    for pdf in pdfs:
        refs = _unique_labels(pdf)
        for rendering in keyed:
            items = _unique_labels(rendering)
            for k in sorted(refs.keys() & items.keys()):
                ref, item = refs[k], items[k]
                if linker.linked(ref, item.artifact_id):
                    continue
                step = TraceStep(
                    step="label",
                    rule=LABEL_RULE,
                    result="linked",
                    detail=f"printed label {_safe_text(ref.label or '')}",
                )
                _link_via_item(linker, ref, item, sources, LinkMethod.LABEL, unc, step)


def _link_metadata(
    linker: _Linker,
    lefts: list[list[BibRecord]],
    rights: list[list[BibRecord]],
    cfg: MatchingConfig,
    views: dict[str, WorkView],
) -> None:
    """One-to-one metadata links with abstention, per (right artifact, left artifact)."""

    def view(r: BibRecord) -> WorkView:
        v = views.get(r.record_id)
        if v is None:
            v = views[r.record_id] = _view(r)
        return v

    for right_list in rights:
        for left_list in lefts:
            if not left_list or not right_list or left_list[0].artifact_id == right_list[0].artifact_id:
                continue
            left_artifact = left_list[0].artifact_id
            right_artifact = right_list[0].artifact_id
            open_rights = [r for r in right_list if not linker.linked(r, left_artifact)]
            open_lefts = [lf for lf in left_list if not linker.taken(lf, right_artifact)]
            if not open_rights or not open_lefts:
                continue
            scores: dict[tuple[str, str], MetadataScore] = {}
            for r in open_rights:
                for lf in open_lefts:
                    scores[(lf.record_id, r.record_id)] = metadata_score(view(lf), view(r), cfg)
            _assign(linker, open_lefts, open_rights, scores, cfg)


def _assign(
    linker: _Linker,
    lefts: Sequence[BibRecord],
    rights: Sequence[BibRecord],
    scores: Mapping[tuple[str, str], MetadataScore],
    cfg: MatchingConfig,
) -> None:
    by_id = {r.record_id: r for r in (*lefts, *rights)}
    accepted = {pair: s for pair, s in scores.items() if s.acceptable(cfg)}
    # Runner-up totals per record over every candidate (acceptable or not, constraints
    # satisfied): a close second of any kind makes the pairing ambiguous.
    plausible = {pair: s.total for pair, s in scores.items() if not s.failed}
    for (lid, rid), s in sorted(
        accepted.items(),
        key=lambda kv: (-kv[1].total, record_sort_key(kv[0][1]), record_sort_key(kv[0][0])),
    ):
        left, right = by_id[lid], by_id[rid]
        if linker.linked(right, left.artifact_id) or linker.taken(left, right.artifact_id):
            continue
        rivals_r = [t for (lx, rx), t in plausible.items() if rx == rid and lx != lid]
        rivals_l = [t for (lx, rx), t in plausible.items() if lx == lid and rx != rid]
        second = max([*rivals_r, *rivals_l], default=None)
        if second is not None and s.total - second <= cfg.ambiguity_margin:
            continue  # abstain: a second candidate is too close
        near = s.total - cfg.upper < cfg.ambiguity_margin
        unc = (
            _uncertainty(Confidence.MEDIUM, "link_metadata_near_threshold")
            if near
            else Uncertainty(confidence=Confidence.HIGH)
        )
        runner = "none" if second is None else str(second)
        linker.add(
            left,
            right,
            LinkMethod.METADATA,
            unc,
            (
                TraceStep(
                    step="metadata",
                    rule=METADATA_RULE,
                    result="linked",
                    detail=f"{s.detail()} upper={cfg.upper} runner_up={runner}",
                ),
            ),
        )


def _positions_agree(linker: _Linker, pdf: Sequence[BibRecord], items: Sequence[BibRecord]) -> bool:
    pos_pdf = {r.record_id: i for i, r in enumerate(pdf)}
    pos_item = {r.record_id: i for i, r in enumerate(items)}
    for lid, rid in linker.links:
        if lid in pos_item and rid in pos_pdf and pos_item[lid] != pos_pdf[rid]:
            return False
    for ref, item in zip(pdf, items, strict=True):
        a, b = label_key(ref.label), label_key(item.label)
        if a is not None and b is not None and a != b:
            return False
    return True


def _link_order(
    linker: _Linker,
    sources: list[list[BibRecord]],
    keyed: list[list[BibRecord]],
    pdfs: list[list[BibRecord]],
) -> None:
    unc = _uncertainty(Confidence.MEDIUM, "link_by_order_only")
    for pdf in pdfs:
        for items in keyed:
            if len(pdf) != len(items) or not _positions_agree(linker, pdf, items):
                continue
            for i, (ref, item) in enumerate(zip(pdf, items, strict=True), 1):
                if linker.linked(ref, item.artifact_id) or linker.taken(item, ref.artifact_id):
                    continue
                step = TraceStep(
                    step="order",
                    rule=ORDER_RULE,
                    result="linked",
                    detail=f"position {i} of {len(pdf)} in lists of equal length",
                )
                _link_via_item(linker, ref, item, sources, LinkMethod.ORDER, unc, step)


def _anchor_findings(
    keyed: list[list[BibRecord]], pdfs: list[list[BibRecord]], diagnostics: Sequence[Diagnostic]
) -> tuple[SubFinding, ...]:
    """Anchors that disagree with the printed labels (or, without labels, the list order) of a
    keyed rendering, plus the extractor's own ``pdf.anchor_mismatch`` diagnostics."""
    found: dict[str, SubFinding] = {}
    for pdf in pdfs:
        for items in keyed:
            labels = _unique_labels(items)
            same_length = len(pdf) == len(items)
            for i, ref in enumerate(pdf):
                anchor = anchor_key_of(ref)
                if anchor is None:
                    continue
                k = label_key(ref.label)
                other: BibRecord | None = None
                basis = ""
                if k is not None and k in labels:
                    other, basis = labels[k], f"printed label {ref.label}"
                elif k is None and same_length:
                    other, basis = items[i], f"list position {i + 1}"
                if other is None or other.key is None or other.key.casefold() == anchor.casefold():
                    continue
                detail = _safe_text(f"cite.{anchor} is on the reference whose {basis} belongs to {other.key}")
                disc = f"{anchor}\x1f{other.key}"
                found.setdefault(
                    disc,
                    SubFinding(discriminator=disc, message_args={"detail": detail}, location=ref.location),
                )
    for d in diagnostics:
        if d.code != "pdf.anchor_mismatch":
            continue
        detail = d.args.get("detail", "")
        disc = f"pdf\x1f{detail}"
        found.setdefault(
            disc, SubFinding(discriminator=disc, message_args={"detail": detail}, location=d.location)
        )
    return tuple(found[k] for k in sorted(found))


def align_records(
    records: Sequence[BibRecord],
    matching: MatchingConfig,
    *,
    diagnostics: Sequence[Diagnostic] = (),
) -> AlignmentResult:
    """Align every record of one run (module docstring). Pure and deterministic: the input
    order does not matter, every collection is sorted by content ids."""
    ordered = sorted(records, key=lambda r: (r.artifact_id, r.ordinal))
    sources = _by_artifact(r for r in ordered if r.source_format in SOURCES)
    keyed = _by_artifact(r for r in ordered if r.source_format in KEYED_RENDERINGS)
    pdfs = _by_artifact(r for r in ordered if r.source_format in PRINTED_SOURCE_FORMATS)
    linker = _Linker()
    views: dict[str, WorkView] = {}

    _link_keyed(linker, sources, keyed)  # 1. keys
    _link_anchors(linker, [*sources, *keyed], pdfs)  # 2. hyperref anchors
    _link_labels(linker, sources, keyed, pdfs)  # 3. printed labels
    _link_metadata(linker, [*sources, *keyed], pdfs, matching, views)  # 4. metadata (PDF side)
    _link_metadata(linker, sources, keyed, matching, views)  # 4. metadata (renderings without a key match)
    _link_order(linker, sources, keyed, pdfs)  # 5. order

    links = tuple(sorted(linker.links.values(), key=link_sort_key))
    mismatches = _anchor_findings(keyed, pdfs, diagnostics)
    findings = {ANCHOR_MISMATCH: mismatches} if mismatches else {}
    return AlignmentResult(links=links, findings=findings)


def align_document(document: Document, matching: MatchingConfig) -> AlignmentResult:
    """:func:`align_records` over a parsed and normalized document."""
    return align_records(document.records, matching, diagnostics=document.diagnostics)


# -- citation resolution ------------------------------------------------------------------------


def resolve_citations(
    citations: Sequence[CitationOccurrence], links: Sequence[RecordLink]
) -> tuple[CitationOccurrence, ...]:
    """Every citation resolved also to the records connected to its resolved records through
    links (in either direction, transitively: a ``.bib`` entry, its ``.bbl`` item and its
    printed reference are one group). The records already resolved keep their order; the added
    ones follow in record order. Idempotent."""
    neighbours: dict[str, set[str]] = {}
    for link in links:
        neighbours.setdefault(link.left_record_id, set()).add(link.right_record_id)
        neighbours.setdefault(link.right_record_id, set()).add(link.left_record_id)
    out: list[CitationOccurrence] = []
    for occ in citations:
        base = list(occ.resolved_record_ids)
        seen = set(base)
        stack = list(base)
        while stack:
            for n in neighbours.get(stack.pop(), ()):
                if n not in seen:
                    seen.add(n)
                    stack.append(n)
        added = sorted(seen - set(base), key=record_sort_key)
        if added:
            occ = occ.model_copy(update={"resolved_record_ids": (*base, *added)})
        out.append(occ)
    return tuple(out)


# -- extracted BibTeX export data ---------------------------------------------------------------

#: Records whose fields were extracted (from a PDF, a ``.bbl``/``thebibliography`` text or a
#: plain-text reference list).
EXTRACTED_FORMATS: Final[frozenset[RecordSourceFormat]] = frozenset(
    {
        RecordSourceFormat.PDF_REFERENCE,
        RecordSourceFormat.TEXT_REFERENCE,
        RecordSourceFormat.BBL_BIBITEM,
        RecordSourceFormat.BIBLATEX_BBL_ENTRY,
        RecordSourceFormat.LATEX_THEBIBLIOGRAPHY,
    }
)
_KEY_CHARS: Final = re.compile(r"[^a-z0-9]+")
_STOPWORDS: Final = frozenset({"a", "an", "the", "on", "of", "in", "for", "and", "to", "with", "at", "by"})


class FieldAnnotation(CPModel):
    """The uncertainty of one extracted field, written next to it in the export."""

    field: str
    confidence: Confidence
    reasons: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()


class ExtractedBibEntry(CPModel):
    """One extracted record as a BibTeX entry with uncertainty annotations.

    ``key`` is the record's own citation key (``.bbl``), else the key of the ``.bib`` entry it
    is linked to, else a key generated from the first author's family name, the year and the
    first significant title word (``key_source`` says which). ``fields`` are ``(name, value)``
    pairs in name order; ``annotations`` list every field below ``high`` confidence.
    """

    record_id: str
    key: str
    key_source: Literal["citation_key", "linked_entry", "generated"]
    linked_record_id: str | None = None
    entry_type: str
    fields: tuple[tuple[str, str], ...] = ()
    confidence: Confidence
    reasons: tuple[str, ...] = ()
    annotations: tuple[FieldAnnotation, ...] = ()

    def review_required(self, min_confidence: Confidence = Confidence.HIGH) -> bool:
        """True when the record or any of its fields is below ``min_confidence``."""
        if self.confidence.rank < min_confidence.rank:
            return True
        return any(a.confidence.rank < min_confidence.rank for a in self.annotations)


def _generated_key(record: BibRecord) -> str:
    family = ""
    for p in record.authors:
        if not p.is_others:
            family = family_key(p) or ""
            break
    year = str(record.issued.year) if record.issued is not None else ""
    word = ""
    title = record.field_value("title") or ""
    for token in _KEY_CHARS.split(anyascii(title).lower()):
        if token and token not in _STOPWORDS:
            word = token
            break
    base = _KEY_CHARS.sub("", anyascii(family).lower()) + year + word
    return base or f"ref{record.ordinal + 1}"


def _annotation(fv: FieldValue) -> FieldAnnotation | None:
    u = fv.uncertainty
    if u.confidence.rank >= Confidence.HIGH.rank and not u.alternatives:
        return None
    alts = tuple(a.reading for a in u.alternatives if a.reading is not None)
    return FieldAnnotation(
        field=fv.name, confidence=u.confidence, reasons=tuple(u.reasons), alternatives=alts
    )


def extracted_bib_entries(
    document: Document, links: Sequence[RecordLink] = ()
) -> tuple[ExtractedBibEntry, ...]:
    """The extracted-BibTeX export data: one entry per extracted record, in record order."""
    by_id = {r.record_id: r for r in document.records}
    linked_source: dict[str, BibRecord] = {}
    for link in sorted(links, key=link_sort_key):
        left = by_id.get(link.left_record_id)
        if left is not None and left.source_format in SOURCES and left.key is not None:
            linked_source.setdefault(link.right_record_id, left)
    extracted = [r for r in document.records if r.source_format in EXTRACTED_FORMATS]
    used: set[str] = {r.key.casefold() for r in document.records if r.key is not None}
    out: list[ExtractedBibEntry] = []
    for record in extracted:
        linked = linked_source.get(record.record_id)
        source: Literal["citation_key", "linked_entry", "generated"]
        if record.key is not None:
            key, source = record.key, "citation_key"
        elif linked is not None and linked.key is not None:
            key, source = linked.key, "linked_entry"
        else:
            base = _generated_key(record)
            key, n = base, 0
            while key.casefold() in used:
                n += 1
                key = f"{base}{_suffix(n)}"
            used.add(key.casefold())
            source = "generated"
        fields = record.effective_fields()
        values = tuple((name, fv.value) for name, fv in sorted(fields.items()) if fv.value is not None)
        annotations = tuple(a for name in sorted(fields) if (a := _annotation(fields[name])) is not None)
        out.append(
            ExtractedBibEntry(
                record_id=record.record_id,
                key=key,
                key_source=source,
                linked_record_id=linked.record_id if linked is not None else None,
                entry_type=record.entry_type,
                fields=values,
                confidence=record.uncertainty.confidence,
                reasons=tuple(record.uncertainty.reasons),
                annotations=annotations,
            )
        )
    return tuple(out)


def _suffix(n: int) -> str:
    """``a`` .. ``z``, ``aa`` .. (bibliographic year-suffix style)."""
    letters = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(ord("a") + rem) + letters
    return letters
