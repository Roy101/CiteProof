"""Records of a plain-text reference list: one keyless ``text_reference`` record per reference.

* ``record_id`` = ``"<artifact_id[:16]>:<ordinal>"`` (0-based list order), ``key`` None,
  ``label`` the printed label of a numbered list;
* the location names the lines of the reference (``line``/``end_line``) and, when the stored
  text is the canonical text itself (UTF-8 without a byte-order mark, LF line ends), its byte
  offsets in the file;
* the fields are the grammar's fields (the printed label is not a field), with their
  code-point spans in ``entry_text``, the joined text of the reference without its label; the
  entry type is the grammar's, else ``misc`` with UNKNOWN type confidence;
* ``uncertainty`` is the entry's (gate reasons included) and ``read_tier`` its tier.
"""

from __future__ import annotations

from citeproof.core.refparse.reasons import checked_reasons
from citeproof.formats.reflist import ReflistEntry, ReflistReading
from citeproof.model.enums import Confidence, RecordSourceFormat
from citeproof.model.fields import FieldValue, Uncertainty
from citeproof.model.location import SourceLocation
from citeproof.model.record import BibRecord

__all__ = ["record_id", "text_records"]


def record_id(artifact_id: str, ordinal: int) -> str:
    """The record id of the ``ordinal``-th (0-based) reference of an artifact."""
    return f"{artifact_id[:16]}:{ordinal}"


def _byte_offsets(text: str | None, entry: ReflistEntry) -> tuple[int | None, int | None]:
    if text is None:
        return None, None
    start = len(text[: entry.start].encode("utf-8", errors="surrogateescape"))
    end = start + len(text[entry.start : entry.end].encode("utf-8", errors="surrogateescape"))
    return start, end


def _location(artifact_id: str, path: str | None, entry: ReflistEntry, text: str | None) -> SourceLocation:
    byte_start, byte_end = _byte_offsets(text, entry)
    return SourceLocation(
        artifact_id=artifact_id,
        path=path,
        line=entry.line,
        end_line=entry.end_line,
        byte_start=byte_start,
        byte_end=byte_end,
    )


def _type_uncertainty(entry: ReflistEntry) -> Uncertainty:
    u = entry.parsed.uncertainty
    if entry.parsed.entry_type is None:
        return Uncertainty(
            confidence=Confidence.UNKNOWN, reasons=checked_reasons(("field_from_fallback_rule",))
        )
    conf = u.confidence if u.confidence.rank < Confidence.HIGH.rank else Confidence.HIGH
    return Uncertainty(confidence=conf, reasons=u.reasons if conf.rank < Confidence.HIGH.rank else ())


def text_records(
    reading: ReflistReading,
    artifact_id: str,
    path: str | None,
    *,
    utf8_text: str | None = None,
) -> tuple[BibRecord, ...]:
    """One record per reference of ``reading`` (module docstring). ``utf8_text``: the
    canonical text when the file holds exactly its UTF-8 bytes (byte offsets are then given)."""
    out: list[BibRecord] = []
    for entry in reading.entries:
        location = _location(artifact_id, path, entry, utf8_text)
        fields: dict[str, FieldValue] = {}
        shift = entry.body_start
        for fv in entry.parsed.to_field_values():
            if fv.name == "label" or fv.name in fields:
                continue
            span = fv.text_span
            if span is not None:
                span = (span[0] - shift, span[1] - shift) if span[0] >= shift else None
            fields[fv.name] = fv.model_copy(
                update={
                    "provenance": fv.provenance.model_copy(update={"location": location}),
                    "text_span": span,
                }
            )
        entry_type = entry.parsed.entry_type or "misc"
        out.append(
            BibRecord(
                record_id=record_id(artifact_id, entry.ordinal),
                artifact_id=artifact_id,
                ordinal=entry.ordinal,
                source_format=RecordSourceFormat.TEXT_REFERENCE,
                key=None,
                label=entry.label,
                entry_type=entry_type,
                original_entry_type=entry_type,
                fields={name: fields[name] for name in sorted(fields)},
                view_uncertainty={"entry_type": _type_uncertainty(entry)},
                raw_text=entry.raw_text,
                location=location,
                uncertainty=entry.parsed.uncertainty,
                read_tier=entry.tier,
                entry_text=entry.text[shift:],
            )
        )
    return tuple(out)
