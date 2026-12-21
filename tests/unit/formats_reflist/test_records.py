"""Records of a plain-text list."""

from __future__ import annotations

from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.records import record_id, text_records
from citeproof.model.enums import ReadTier, RecordSourceFormat
from tests.unit.formats_reflist.helpers import APA, IEEE, words

AID = "a" * 64


def test_one_keyless_text_record_per_reference() -> None:
    text = "References\n" + "\n".join(APA) + "\n"
    reading = read_reference_list(text, words=words())
    records = text_records(reading, AID, "refs.txt", utf8_text=text)
    assert [r.record_id for r in records] == [record_id(AID, i) for i in range(3)]
    for rec, ref in zip(records, APA, strict=True):
        assert rec.source_format is RecordSourceFormat.TEXT_REFERENCE
        assert rec.key is None and rec.read_tier is ReadTier.READABLE
        assert rec.raw_text == ref
        assert rec.location.byte_start is not None and rec.location.byte_end is not None
        assert text.encode()[rec.location.byte_start : rec.location.byte_end].decode() == ref
    assert [r.location.line for r in records] == [2, 3, 4]


def test_numbered_records_carry_labels_and_line_ranges() -> None:
    reading = read_reference_list(IEEE, words=words())
    records = text_records(reading, AID, "refs.txt")
    assert [r.label for r in records] == ["[1]", "[2]"]
    assert (records[1].location.line, records[1].location.end_line) == (2, 4)
    assert records[1].location.byte_start is None  # no canonical text given
    assert "label" not in records[0].fields
