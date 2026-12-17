"""Builders shared by the record-normalization tests: ``.bib`` text through the real reader, and keyless
(PDF-like) records built directly from the model."""

from __future__ import annotations

from typing import Literal

from citeproof.core.normalize.inheritance import Backend
from citeproof.core.normalize.records import normalize_records
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.base import sha256_hex
from citeproof.model.enums import Confidence, ProvenanceKind, RecordSourceFormat
from citeproof.model.fields import FieldValue, Provenance, Uncertainty
from citeproof.model.location import SourceLocation
from citeproof.model.record import BibRecord

PDF_ARTIFACT = sha256_hex(b"a pdf artifact")


def read(text: str, dialect: Literal["bibtex", "biblatex"] = "biblatex") -> tuple[BibRecord, ...]:
    """Raw records of one ``.bib`` text (reader output, nothing normalized)."""
    return read_bib(text.encode("utf-8"), dialect=dialect).records


def normalized(
    text: str,
    dialect: Literal["bibtex", "biblatex"] = "biblatex",
    backend: Backend | None = None,
) -> dict[str, BibRecord]:
    """Normalized records of one ``.bib`` text keyed by logical key."""
    result = read_bib(text.encode("utf-8"), dialect=dialect)
    records = normalize_records(result.records, [result.bib_file], backend=backend)
    return {str(r.logical_key): r for r in records}


def extracted_field(
    name: str,
    value: str | None,
    confidence: Confidence = Confidence.HIGH,
    reasons: tuple[str, ...] = (),
) -> FieldValue:
    return FieldValue(
        name=name,
        raw=value,
        value=value,
        provenance=Provenance(kind=ProvenanceKind.EXTRACTED),
        uncertainty=Uncertainty(confidence=confidence, reasons=reasons),
    )


def pdf_record(
    ordinal: int,
    fields: dict[str, str | None],
    *,
    label: str | None = None,
    raw_text: str | None = None,
    artifact_id: str = PDF_ARTIFACT,
) -> BibRecord:
    fvs = {name: extracted_field(name, value) for name, value in fields.items()}
    return BibRecord(
        record_id=f"{artifact_id[:16]}:{ordinal}",
        artifact_id=artifact_id,
        ordinal=ordinal,
        source_format=RecordSourceFormat.PDF_REFERENCE,
        label=label,
        entry_type="misc",
        original_entry_type="misc",
        fields=fvs,
        raw_text=raw_text if raw_text is not None else " ".join(v or "" for v in fields.values()),
        location=SourceLocation(artifact_id=artifact_id),
    )
