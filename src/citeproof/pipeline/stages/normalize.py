"""Stage 'normalize': Derive structured views (authors, identifiers, issued, type), apply
crossref/xdata inheritance, assign logical keys. The ONLY place views are built.

The record transforms live in :func:`citeproof.core.normalize.records.normalize_records`; this
stage hands it every record of the run at once (a ``crossref`` parent may live in another
``.bib`` artifact) together with the ``@string`` tables of the parsed files.

:func:`entry_work_kind` implements the work-kind table of VERIFICATION_PROTOCOL.md section 1.1
(first matching row wins). It is a pure function of a normalized record, so the retrieve,
resolve and verdict stages derive the same kind without storing it on the record.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from citeproof.core.normalize.identifiers import ARXIV_DOI_PREFIX
from citeproof.core.normalize.records import normalize_records
from citeproof.core.normalize.titles import TitleSource, notice_kind, title_key
from citeproof.core.normalize.venues import is_preprint_venue
from citeproof.model.document import Document
from citeproof.model.enums import Confidence, RecordSourceFormat, WorkKind
from citeproof.model.fields import FieldValue
from citeproof.model.record import BibRecord
from citeproof.pipeline.context import RunContext

__all__ = [
    "CONTAINER_FIELDS",
    "TYPE_KINDS",
    "NormalizeIn",
    "NormalizeOut",
    "entry_work_kind",
    "replace_document",
    "run",
]

#: Fields that name the container of an entry (section 1.1, row 2).
CONTAINER_FIELDS: Final[tuple[str, ...]] = (
    "journal",
    "journaltitle",
    "booktitle",
    "howpublished",
    "publisher",
)

#: Entry type -> work kind (section 1.1, rows 4-12). ``@article`` (row 3) needs a journal.
TYPE_KINDS: Final[dict[str, WorkKind]] = {
    "inproceedings": WorkKind.PROCEEDINGS_ARTICLE,
    "conference": WorkKind.PROCEEDINGS_ARTICLE,
    "incollection": WorkKind.BOOK_CHAPTER,
    "inbook": WorkKind.BOOK_CHAPTER,
    "proceedings": WorkKind.EDITED_BOOK,
    "collection": WorkKind.EDITED_BOOK,
    "book": WorkKind.BOOK,
    "mvbook": WorkKind.BOOK,
    "phdthesis": WorkKind.THESIS,
    "mastersthesis": WorkKind.THESIS,
    "thesis": WorkKind.THESIS,
    "techreport": WorkKind.REPORT,
    "report": WorkKind.REPORT,
    "dataset": WorkKind.DATASET,
    "software": WorkKind.SOFTWARE,
    "standard": WorkKind.STANDARD,
}
_WEB_TYPES: Final = frozenset({"online", "misc", "electronic", "www"})
_ARXIV_PREFIX_VALUES: Final = frozenset({"arxiv"})
#: Every DOI under the arXiv registrant prefix ``10.48550/`` names a preprint (row 2).
_ARXIV_DOI_REGISTRANT: Final = ARXIV_DOI_PREFIX.split("/", 1)[0] + "/"


@dataclass(frozen=True, slots=True)
class NormalizeIn:
    document: Document


@dataclass(frozen=True, slots=True)
class NormalizeOut:
    document: Document


def _text(fv: FieldValue | None) -> str | None:
    if fv is None:
        return None
    text = fv.value if fv.value is not None else fv.raw
    if text is None:
        return None
    text = text.strip()
    return text or None


def _is_notice(record: BibRecord) -> bool:
    fv = record.effective_fields().get("title")
    if fv is None:
        return False
    if fv.value is not None and fv.value.strip():
        key = title_key(fv.value, TitleSource.PLAIN)
    elif fv.raw is not None and fv.raw.strip():
        key = title_key(fv.raw, TitleSource.LATEX)
    else:
        return False
    return bool(key) and notice_kind(key) is not None


def _is_preprint(record: BibRecord) -> bool:
    fields = record.effective_fields()
    dois = [record.identifiers.doi] if record.identifiers.doi else []
    own = _text(fields.get("doi"))
    if own:
        dois.append(own.lower())
    if any(d.lower().startswith(_ARXIV_DOI_REGISTRANT) for d in dois):
        return True
    containers = [t for name in CONTAINER_FIELDS if (t := _text(fields.get(name))) is not None]
    if any(is_preprint_venue(c, TitleSource.PLAIN) for c in containers):
        return True
    prefix = _text(fields.get("archiveprefix")) or _text(fields.get("eprinttype"))
    eprint = _text(fields.get("eprint"))
    if eprint and prefix is not None and prefix.casefold() in _ARXIV_PREFIX_VALUES:
        # "no container other than a preprint venue": every container is a preprint venue
        # (checked above, so here: there is no container at all).
        return not containers
    return False


def entry_work_kind(record: BibRecord) -> WorkKind:
    """The work kind of an entry (VERIFICATION_PROTOCOL.md section 1.1, first row wins)."""
    if record.source_format is RecordSourceFormat.PDF_REFERENCE:
        u = record.view_uncertainty.get("entry_type")
        if u is not None and u.confidence.rank < Confidence.HIGH.rank:
            return WorkKind.UNKNOWN
    if _is_notice(record):
        return WorkKind.NOTICE
    if _is_preprint(record):
        return WorkKind.PREPRINT
    fields = record.effective_fields()
    etype = record.entry_type
    if etype == "article":
        if _text(fields.get("journal")) or _text(fields.get("journaltitle")):
            return WorkKind.JOURNAL_ARTICLE
        return WorkKind.OTHER
    kind = TYPE_KINDS.get(etype)
    if kind is not None:
        return kind
    if etype in _WEB_TYPES and _text(fields.get("url")):
        return WorkKind.WEBPAGE
    return WorkKind.OTHER


def run(ctx: RunContext, inp: NormalizeIn) -> NormalizeOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    doc = inp.document
    if not doc.records:
        return NormalizeOut(document=doc)
    # backend=None: each entry's dialect decides (a run may mix bibtex and biblatex files).
    records = normalize_records(doc.records, doc.bib_files, backend=None)
    return NormalizeOut(document=replace_document(doc, records=records))


def replace_document(doc: Document, **changes: object) -> Document:
    """A validated copy of ``doc`` with ``changes`` (``model_copy`` would skip the validators)."""
    values = {name: getattr(doc, name) for name in Document.model_fields}
    values.update(changes)
    return Document.model_validate(values)
