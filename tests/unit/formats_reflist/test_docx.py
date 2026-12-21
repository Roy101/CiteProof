"""Word and OpenDocument files: paragraphs, italics, numbering, and hostile containers refused.

Every fixture is written by code (no word processor needed) with fixed zip time stamps.
"""

from __future__ import annotations

import io
import struct
import time
import unicodedata
import zipfile
from dataclasses import replace

import pytest

from citeproof.adapters.fs.office import (
    OfficeLimits,
    OfficeReadError,
    read_office_part,
    read_office_parts,
)
from citeproof.core.refparse.detect import parse_reference
from citeproof.errors import UnsupportedFormatError
from citeproof.formats.detect import LEGACY_DOCUMENT_HINT, detect_format
from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.docx import (
    MAX_XML_TAGS,
    OfficeLimitError,
    OfficeParagraph,
    OfficeTextError,
    office_text,
)
from citeproof.formats.reflist.gate import emphasis_overlap
from citeproof.model.enums import InputFormat, ReadTier
from tests.unit.formats_reflist.helpers import (
    APA,
    FIXED_TIME,
    W,
    docx,
    docx_package,
    docx_xml,
    numbering_xml,
    odt,
    odt_content,
    odt_package,
    para,
    run,
    word_document,
    words,
    zip_bytes,
)


def _word(body: str, numbering: bytes | None = None) -> tuple[OfficeParagraph, ...]:
    parts = read_office_parts(docx_package(word_document(body), numbering), "docx", "refs.docx")
    return office_text(parts.main, "docx", parts.numbering).paragraphs


def _texts(paragraphs: tuple[OfficeParagraph, ...]) -> list[str]:
    return [p.text for p in paragraphs]


# -- Word: paragraphs and runs --------------------------------------------------------------------


def test_docx_paragraphs_become_lines() -> None:
    part = read_office_part(docx("First reference.", "Second reference."), "docx", "refs.docx")
    assert office_text(part, "docx").text == "First reference.\nSecond reference."


def test_tabs_breaks_and_hyphens() -> None:
    body = (
        "<w:p><w:r><w:t>A</w:t><w:tab/><w:t>B</w:t><w:br/><w:t>C</w:t><w:cr/><w:t>D</w:t>"
        "<w:noBreakHyphen/><w:t>E</w:t><w:softHyphen/><w:t>F</w:t></w:r></w:p>"
    )
    assert _texts(_word(body)) == ["A\tB C D-EF"]


def test_soft_line_break_does_not_end_the_reference() -> None:
    body = para(run("Smith, J. (2020). A long title"), "<w:r><w:br/></w:r>", run("continues here. Journal."))
    assert _texts(_word(body)) == ["Smith, J. (2020). A long title continues here. Journal."]


def test_control_characters_and_byte_order_mark_never_split_a_paragraph() -> None:
    body = para(run("\ufeffOne\u2028two\u0085three"))
    paragraphs = _word(body)
    assert _texts(paragraphs) == ["One two three"]


def test_inserted_hyperlink_and_content_control_text_is_read() -> None:
    body = (
        "<w:p><w:ins w:id='1' w:author='x'>" + run("Inserted ") + "</w:ins>"
        "<w:hyperlink r:id='rId1' xmlns:r='urn:r'>" + run("https://doi.org/10.1/x") + "</w:hyperlink>"
        "<w:sdt><w:sdtPr><w:alias w:val='hidden alias'/></w:sdtPr><w:sdtContent>"
        + run(" controlled")
        + "</w:sdtContent></w:sdt></w:p>"
    )
    assert _texts(_word(body)) == ["Inserted https://doi.org/10.1/x controlled"]


def test_tracked_deletions_and_field_codes_are_dropped_and_counted() -> None:
    extra = (
        "<w:p><w:r><w:t>Kept</w:t></w:r><w:del><w:r><w:delText>gone</w:delText></w:r></w:del>"
        "<w:r><w:instrText> ADDIN ZOTERO_ITEM </w:instrText></w:r></w:p>"
    )
    xml = docx_xml(extra=extra)
    text = office_text(xml, "docx")
    assert text.text == "Kept"
    assert (text.deleted_runs, text.field_codes) == (1, 1)


def test_moved_from_text_is_not_read_moved_to_is() -> None:
    body = (
        "<w:p><w:moveFrom w:id='1' w:author='x'>" + run("old place ") + "</w:moveFrom>"
        "<w:moveTo w:id='2' w:author='x'>" + run("new place") + "</w:moveTo></w:p>"
    )
    xml = word_document(body)
    text = office_text(xml, "docx")
    assert (text.text, text.deleted_runs) == ("new place", 1)


def test_deleted_paragraph_mark_runs_on_into_the_next_paragraph() -> None:
    body = (
        "<w:p><w:pPr><w:rPr><w:del w:id='1' w:author='x'/></w:rPr></w:pPr>"
        + run("Smith, J. (2020). Half ")
        + "</w:p>"
        + para(run("and the rest."))
        + para(run("Next reference."))
    )
    text = office_text(word_document(body), "docx")
    assert text.text == "Smith, J. (2020). Half and the rest.\nNext reference."
    assert text.deleted_runs == 1


def test_complex_field_keeps_the_result_and_counts_the_instruction_once() -> None:
    body = para(
        "<w:r><w:fldChar w:fldCharType='begin'/></w:r>",
        "<w:r><w:instrText> ADDIN ZOTERO_ITEM CSL_CITATION </w:instrText></w:r>",
        '<w:r><w:instrText>{"citationID":"x"}</w:instrText></w:r>',
        "<w:r><w:t>hidden instruction text</w:t></w:r>",
        "<w:r><w:fldChar w:fldCharType='separate'/></w:r>",
        run("Visible result."),
        "<w:r><w:fldChar w:fldCharType='end'/></w:r>",
        run(" After."),
    )
    text = office_text(word_document(body), "docx")
    assert (text.text, text.field_codes) == ("Visible result. After.", 1)


def test_bibliography_field_spanning_paragraphs_keeps_every_reference() -> None:
    body = (
        para(
            "<w:r><w:fldChar w:fldCharType='begin'/></w:r>",
            "<w:r><w:instrText> ADDIN ZOTERO_BIBL {} CSL_BIBLIOGRAPHY </w:instrText></w:r>",
            "<w:r><w:fldChar w:fldCharType='separate'/></w:r>",
            run(APA[0]),
        )
        + para(run(APA[1]))
        + para(run(APA[2]), "<w:r><w:fldChar w:fldCharType='end'/></w:r>")
    )
    text = office_text(word_document(body), "docx")
    assert text.text.split("\n") == APA
    assert text.field_codes == 1


def test_simple_field_keeps_its_result() -> None:
    body = "<w:p><w:fldSimple w:instr=' HYPERLINK x '>" + run("shown") + "</w:fldSimple></w:p>"
    text = office_text(word_document(body), "docx")
    assert (text.text, text.field_codes) == ("shown", 1)


def test_compatibility_fallback_is_not_read_twice() -> None:
    box = "<w:txbxContent>" + para(run("In a box.")) + "</w:txbxContent>"
    body = para(
        run("Before."),
        "<w:r><mc:AlternateContent><mc:Choice Requires='wps'>" + box + "</mc:Choice>"
        "<mc:Fallback>" + box + "</mc:Fallback></mc:AlternateContent></w:r>",
    )
    assert _texts(_word(body)) == ["Before.", "In a box."]


def test_footnote_reference_adds_no_text() -> None:
    body = para(run("Text"), "<w:r><w:footnoteReference w:id='2'/></w:r>", run(" more."))
    assert _texts(_word(body)) == ["Text more."]


# -- Word: italics --------------------------------------------------------------------------------


def test_italic_runs_give_spans_and_adjacent_runs_merge() -> None:
    body = para(
        run("LeCun, Y. (2015). Deep learning. "),
        run("Nature", italic=True),
        run(", ", italic=True),
        run("521", italic=True),
        run("(7553), 436-444."),
        "<w:r><w:rPr><w:i w:val='false'/></w:rPr><w:t> roman</w:t></w:r>",
        "<w:r><w:rPr><w:i w:val='0'/></w:rPr><w:t> roman</w:t></w:r>",
    )
    (p,) = _word(body)
    assert [p.text[a:b] for a, b in p.emphasis] == ["Nature, 521"]


def test_document_emphasis_offsets_follow_the_paragraphs() -> None:
    body = para(run("One "), run("two", italic=True)) + para(run("three "), run("four", italic=True))
    text = office_text(word_document(body), "docx")
    assert [text.text[a:b] for a, b in text.emphasis] == ["two", "four"]


# -- Word: numbering ------------------------------------------------------------------------------


def _decimal(text: str = "%1.") -> dict[int, list[tuple[str, str, int]]]:
    return {0: [("decimal", text, 1), ("decimal", "%1.%2.", 1)], 1: [("bullet", "\u2022", 1)]}


def test_numbered_paragraphs_get_their_printed_labels() -> None:
    body = "".join(para(run(f"Reference {i}."), num=(1, 0)) for i in range(3))
    paragraphs = _word(body, numbering_xml(_decimal(), {1: 0}))
    assert _texts(paragraphs) == ["1.\tReference 0.", "2.\tReference 1.", "3.\tReference 2."]
    assert [p.label for p in paragraphs] == ["1.", "2.", "3."]


def test_bracket_labels_and_separator() -> None:
    numbering = numbering_xml(_decimal("[%1]"), {1: 0}).replace(
        b"<w:lvlText w:val='[%1]'/>", b"<w:lvlText w:val='[%1]'/><w:suff w:val='space'/>"
    )
    paragraphs = _word(para(run("A."), num=(1, 0)) + para(run("B."), num=(1, 0)), numbering)
    assert _texts(paragraphs) == ["[1] A.", "[2] B."]


def test_numbering_continues_across_instances_and_restarts_on_override() -> None:
    extra = (
        "<w:num w:numId='3'><w:abstractNumId w:val='0'/>"
        "<w:lvlOverride w:ilvl='0'><w:startOverride w:val='1'/></w:lvlOverride></w:num>"
    )
    numbering = numbering_xml(_decimal(), {1: 0, 2: 0}, extra)
    body = (
        para(run("a"), num=(1, 0))
        + para(run("b"), num=(2, 0))
        + para(run("c"), num=(3, 0))
        + para(run("d"), num=(3, 0))
    )
    assert [p.label for p in _word(body, numbering)] == ["1.", "2.", "1.", "2."]


def test_bullets_letters_multilevel_and_no_numbering_give_no_label() -> None:
    levels = {**_decimal(), 2: [("lowerLetter", "%1)", 1)]}
    numbering = numbering_xml(levels, {1: 0, 2: 1, 4: 2})
    body = (
        para(run("top"), num=(1, 0))
        + para(run("nested"), num=(1, 1))
        + para(run("bullet"), num=(2, 0))
        + para(run("letter"), num=(4, 0))
        + para(run("removed"), num=(0, 0))
        + para(run("unknown"), num=(9, 0))
    )
    paragraphs = _word(body, numbering)
    assert [p.label for p in paragraphs] == ["1.", None, None, None, None, None]
    assert _texts(paragraphs)[1:] == ["nested", "bullet", "letter", "removed", "unknown"]


def test_empty_numbered_paragraph_has_no_label_but_counts() -> None:
    body = para(run("a"), num=(1, 0)) + para(num=(1, 0)) + para(run("c"), num=(1, 0))
    assert [p.label for p in _word(body, numbering_xml(_decimal(), {1: 0}))] == ["1.", None, "3."]


def test_without_numbering_part_numbers_are_not_invented() -> None:
    body = para(run("a"), num=(1, 0)) + para(run("b"), num=(1, 0))
    assert [p.label for p in _word(body)] == [None, None]


def test_italic_spans_shift_with_the_label() -> None:
    body = para(run("Deep learning. "), run("Nature", italic=True), num=(1, 0))
    (p,) = _word(body, numbering_xml(_decimal(), {1: 0}))
    assert [p.text[a:b] for a, b in p.emphasis] == ["Nature"]


# -- OpenDocument ---------------------------------------------------------------------------------


def test_odt_paragraphs_become_lines() -> None:
    part = read_office_part(odt("One.", "Two."), "odt", "refs.odt")
    assert office_text(part, "odt").text == "One.\nTwo."


def _odt(body: str, styles: str = "") -> tuple[OfficeParagraph, ...]:
    part = read_office_part(odt_package(odt_content(body, styles)), "odt", "refs.odt")
    return office_text(part, "odt").paragraphs


def test_odt_spaces_tabs_breaks_notes_and_comments() -> None:
    body = (
        "<text:p>A<text:s text:c='3'/>B<text:tab/>C<text:line-break/>D"
        "<text:note><text:note-citation>1</text:note-citation><text:note-body><text:p>foot</text:p>"
        "</text:note-body></text:note>"
        "<office:annotation><text:p>comment</text:p></office:annotation>"
        "<text:span>E<text:a>F</text:a></text:span><text:s text:c='99999999'/>G</text:p>"
    )
    (p,) = _odt(body)
    assert p.text == "A   B\tC DEF" + " " * 100 + "G"


def test_odt_tracked_deletions_are_not_read() -> None:
    body = (
        "<text:tracked-changes><text:changed-region text:id='c1'><text:deletion>"
        "<office:change-info/><text:p>deleted text</text:p></text:deletion></text:changed-region>"
        "</text:tracked-changes><text:p>Kept<text:change text:change-id='c1'/>.</text:p>"
    )
    part = read_office_part(odt_package(odt_content(body)), "odt", "refs.odt")
    text = office_text(part, "odt")
    assert (text.text, text.deleted_runs) == ("Kept.", 1)


def test_odt_italic_from_automatic_styles() -> None:
    styles = (
        "<style:style style:name='T1' style:family='text'><style:text-properties fo:font-style='italic'/>"
        "</style:style><style:style style:name='T2' style:family='text' style:parent-style-name='T1'/>"
        "<style:style style:name='T3' style:family='text'><style:text-properties fo:font-style='normal'/>"
        "</style:style>"
    )
    body = (
        "<text:p>Deep learning. <text:span text:style-name='T1'>Nature</text:span>, "
        "<text:span text:style-name='T2'>521</text:span> <text:span text:style-name='T3'>x</text:span> "
        "<text:span text:style-name='Emphasis'>em</text:span></text:p>"
    )
    (p,) = _odt(body, styles)
    assert [p.text[a:b] for a, b in p.emphasis] == ["Nature", "521", "em"]


_LIST_STYLE = (
    "<text:list-style style:name='L1'>"
    "<text:list-level-style-number text:level='1' style:num-format='1' style:num-suffix='.'/>"
    "<text:list-level-style-number text:level='2' style:num-format='a' style:num-suffix=')'/>"
    "</text:list-style>"
    "<text:list-style style:name='L2'>"
    "<text:list-level-style-number text:level='1' style:num-format='1' style:num-prefix='[' "
    "style:num-suffix=']'><style:list-level-properties><style:list-level-label-alignment "
    "text:label-followed-by='space'/></style:list-level-properties></text:list-level-style-number>"
    "</text:list-style>"
    "<text:list-style style:name='B1'><text:list-level-style-bullet text:level='1' text:bullet-char='-'/>"
    "</text:list-style>"
)


def _items(*texts: str) -> str:
    return "".join(f"<text:list-item><text:p>{t}</text:p></text:list-item>" for t in texts)


def test_odt_numbered_list_gets_labels() -> None:
    body = f"<text:list text:style-name='L1'>{_items('A.', 'B.')}</text:list>"
    paragraphs = _odt(body, _LIST_STYLE)
    assert _texts(paragraphs) == ["1.\tA.", "2.\tB."]


def test_odt_prefix_separator_start_value_and_continuation() -> None:
    body = (
        "<text:list text:style-name='L2'>"
        "<text:list-item text:start-value='5'><text:p>A.</text:p></text:list-item>"
        f"{_items('B.')}</text:list><text:p>between</text:p>"
        f"<text:list text:style-name='L2' text:continue-numbering='true'>{_items('C.')}</text:list>"
        f"<text:list text:style-name='L2'>{_items('D.')}</text:list>"
    )
    assert _texts(_odt(body, _LIST_STYLE)) == ["[5] A.", "[6] B.", "between", "[7] C.", "[1] D."]


def test_odt_continue_list_by_id() -> None:
    body = (
        f"<text:list xml:id='list1' text:style-name='L1'>{_items('A.')}</text:list>"
        f"<text:list text:style-name='L1'>{_items('x')}</text:list>"
        f"<text:list text:continue-list='list1' text:style-name='L1'>{_items('B.')}</text:list>"
    )
    assert [p.label for p in _odt(body, _LIST_STYLE)] == ["1.", "1.", "2."]


def test_odt_bullets_nested_letters_and_stored_numbers() -> None:
    body = (
        f"<text:list text:style-name='B1'>{_items('bullet')}</text:list>"
        "<text:list text:style-name='L1'><text:list-item><text:p>top</text:p>"
        f"<text:list>{_items('nested')}</text:list></text:list-item></text:list>"
        "<text:list text:style-name='L9'><text:list-item><text:number>[12]</text:number>"
        "<text:p>stored</text:p></text:list-item></text:list>"
    )
    paragraphs = _odt(body, _LIST_STYLE)
    assert [p.label for p in paragraphs] == [None, "1.", None, "[12]"]
    assert _texts(paragraphs) == ["bullet", "1.\ttop", "nested", "[12]\tstored"]


def test_odt_text_box_paragraphs_are_read_after_their_paragraph() -> None:
    body = (
        "<text:p>Outer <draw:frame><svg:desc xmlns:svg='urn:svg'>alt text</svg:desc><draw:text-box>"
        "<text:p>In a box.</text:p></draw:text-box></draw:frame>end.</text:p>"
    )
    assert _texts(_odt(body)) == ["Outer end.", "In a box."]


# -- hostile XML ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "xml",
    [
        b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><x>&e;</x>",
        b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'aaaa'><!ENTITY b '&a;&a;'>]><x>&b;</x>",
        b"<?xml version='1.0'?><!DOCTYPE x SYSTEM 'http://example.invalid/x.dtd'><x/>",
        b"<?xml version='1.0'?><!doctype x [<!entity e 'y'>]><x/>",
        b"<not-closed>",
        b"<x>" * 300 + b"</x>" * 300,
    ],
    ids=["xxe", "entity-expansion", "external-dtd", "lower-case-doctype", "malformed", "deep-tree"],
)
@pytest.mark.parametrize("kind", ["docx", "odt"])
def test_hostile_xml_is_refused(xml: bytes, kind: str) -> None:
    with pytest.raises(OfficeTextError):
        office_text(xml, "docx" if kind == "docx" else "odt")


def test_xxe_in_numbering_part_is_refused() -> None:
    numbering = b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><x>&e;</x>"
    with pytest.raises(OfficeTextError):
        office_text(docx_xml("x"), "docx", numbering)


def test_undefined_entity_is_not_expanded() -> None:
    xml = f"<w:document xmlns:w='{W}'><w:body><w:p><w:r><w:t>a&amp;b</w:t></w:r></w:p></w:body></w:document>"
    assert office_text(xml.encode(), "docx").text == "a&b"


# -- hostile containers ---------------------------------------------------------------------------


def test_not_a_zip_is_refused() -> None:
    with pytest.raises(OfficeReadError, match="not a readable"):
        read_office_part(b"PK\x03\x04garbage", "docx", "x.docx")


def test_missing_text_part_is_refused() -> None:
    with pytest.raises(OfficeReadError, match="no text part"):
        read_office_part(zip_bytes({"a.xml": b"<a/>"}), "docx", "x.docx")


def test_too_many_members_are_refused() -> None:
    data = zip_bytes({f"m{i}.xml": b"" for i in range(5)} | {"word/document.xml": docx_xml("x")})
    with pytest.raises(OfficeReadError, match="parts"):
        read_office_part(data, "docx", "x.docx", OfficeLimits(max_members=3))


@pytest.mark.parametrize(
    "name", ["../evil.xml", "word/../../evil.xml", "/etc/evil.xml", "C:/evil.xml", "..\\evil.xml"]
)
def test_traversal_and_absolute_names_are_refused(name: str) -> None:
    data = zip_bytes({name: b"x", "word/document.xml": docx_xml("x")})
    with pytest.raises(OfficeReadError, match="outside"):
        read_office_part(data, "docx", "x.docx")


def test_duplicate_member_names_are_refused() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z, pytest.warns(UserWarning):
        for text in ("first", "second"):
            z.writestr(zipfile.ZipInfo("word/document.xml", date_time=FIXED_TIME), docx_xml(text))
    with pytest.raises(OfficeReadError, match="twice"):
        read_office_part(buf.getvalue(), "docx", "x.docx")


def test_zip_bomb_ratio_is_refused() -> None:
    bomb = f"<w:document xmlns:w='{W}'>".encode() + b" " * 2_000_000 + b"</w:document>"
    data = zip_bytes({"word/document.xml": bomb})
    with pytest.raises(OfficeReadError, match="expands"):
        read_office_part(data, "docx", "x.docx")


def test_zip_bomb_in_numbering_part_is_refused() -> None:
    data = docx_package(docx_xml("x"), b"<w:numbering>" + b" " * 2_000_000 + b"</w:numbering>")
    with pytest.raises(OfficeReadError, match="expands"):
        read_office_parts(data, "docx", "x.docx")


def test_bomb_with_a_lying_declared_size_is_refused_while_reading() -> None:
    # the read stops at the ratio cap; zipfile then reports the size mismatch
    bomb = b"<a>" + b" " * 2_000_000 + b"</a>"
    raw = bytearray(zip_bytes({"word/document.xml": bomb}))
    # declare a small uncompressed size in the local and the central header
    for sig, size_at in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        i = raw.find(sig)
        raw[i + size_at : i + size_at + 4] = (100).to_bytes(4, "little")
    with pytest.raises(OfficeReadError, match="cannot be read"):
        read_office_part(bytes(raw), "docx", "x.docx")


def test_oversized_part_is_refused() -> None:
    data = zip_bytes({"word/document.xml": docx_xml("x" * 5000)}, compress=zipfile.ZIP_STORED)
    with pytest.raises(OfficeReadError, match="larger"):
        read_office_part(data, "docx", "x.docx", OfficeLimits(max_part_bytes=1000))


def _encrypted(members: dict[str, bytes], target: str) -> bytes:
    raw = bytearray(zip_bytes(members, compress=zipfile.ZIP_STORED))
    name = target.encode()
    # set the encryption flag in the local and the central header of ``target``
    for sig, flag_at, name_at in ((b"PK\x03\x04", 6, 30), (b"PK\x01\x02", 8, 46)):
        i = raw.find(sig)
        while i >= 0:
            if raw[i + name_at : i + name_at + len(name)] == name:
                raw[i + flag_at] |= 0x1
            i = raw.find(sig, i + 1)
    return bytes(raw)


def test_encrypted_member_is_refused() -> None:
    data = _encrypted({"word/document.xml": docx_xml("x")}, "word/document.xml")
    with pytest.raises(OfficeReadError, match="password"):
        read_office_part(data, "docx", "x.docx")


def test_encrypted_numbering_part_is_refused() -> None:
    data = _encrypted(
        {"word/document.xml": docx_xml("x"), "word/numbering.xml": numbering_xml(_decimal(), {1: 0})},
        "word/numbering.xml",
    )
    with pytest.raises(OfficeReadError, match="password"):
        read_office_parts(data, "docx", "x.docx")


def test_refusal_says_what_to_do() -> None:
    with pytest.raises(OfficeReadError) as info:
        read_office_part(b"PK\x03\x04garbage", "odt", "x.odt")
    assert info.value.hint is not None and "paste" in info.value.hint


def test_fixtures_do_not_depend_on_the_clock() -> None:
    assert docx(*APA) == docx(*APA)
    assert {i.date_time for i in zipfile.ZipFile(io.BytesIO(odt("x"))).infolist()} == {FIXED_TIME}


# -- formats that are not read --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "name"),
    [
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64, "refs.doc"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64, "refs.bin"),
        (b"{\\rtf1\\ansi Smith, J. (2020). Title.}", "refs.rtf"),
        (b"{\\rtf1\\ansi Smith, J. (2020). Title.}", "refs.txt"),
        (zip_bytes({"Index/Document.iwa": b"x"}), "refs.pages"),
        (b"Smith, J. (2020). Title. Journal, 1, 1-2.", "refs.doc"),
    ],
    ids=["doc", "doc-renamed", "rtf", "rtf-named-txt", "pages", "text-named-doc"],
)
def test_word_processor_formats_that_are_not_read_are_refused_with_a_hint(data: bytes, name: str) -> None:
    with pytest.raises(UnsupportedFormatError, match="cannot be read") as info:
        detect_format(data, name)
    assert info.value.hint == LEGACY_DOCUMENT_HINT
    assert "save the file as .docx" in LEGACY_DOCUMENT_HINT.casefold()
    assert "paste" in LEGACY_DOCUMENT_HINT


def test_docx_saved_with_a_doc_name_is_read_as_docx() -> None:
    detection = detect_format(docx(*APA), "refs.doc")
    assert (detection.format, detection.variant) == (InputFormat.REFLIST, "docx")


# -- the reader with document input ---------------------------------------------------------------


def test_numbered_document_reads_like_a_numbered_text_list() -> None:
    body = "".join(para(run(ref), num=(1, 0)) for ref in APA)
    parts = read_office_parts(
        docx_package(word_document(body), numbering_xml(_decimal(), {1: 0})), "docx", "d"
    )
    office = office_text(parts.main, "docx", parts.numbering)
    doc = read_reference_list(office.text, words=words(), paragraphs=True, emphasis=office.emphasis)
    txt = read_reference_list("\n".join(f"{i}.\t{ref}" for i, ref in enumerate(APA, 1)), words=words())
    assert doc.strategy == txt.strategy == "entry_split_by_number"
    assert [(e.label, e.text, e.tier) for e in doc.entries] == [
        (e.label, e.text, e.tier) for e in txt.entries
    ]


_OVERRUN = "Doe, J. (2019). Growth of E. coli in the U.S. Journal of Microbes, 3, 1-9."


def test_emphasis_overlap_detects_a_title_that_ran_into_the_journal() -> None:
    parsed = parse_reference(_OVERRUN, "apa")
    assert emphasis_overlap(parsed, _OVERRUN, ["Journal of Microbes"])
    assert not emphasis_overlap(parsed, _OVERRUN, ["E. coli"])  # an italic name inside the title
    assert not emphasis_overlap(parsed, _OVERRUN, ["not in the text"])


def test_emphasis_overlap_detects_a_book_title_that_ran_into_the_publisher() -> None:
    text = "Kahneman, D. (2011). Thinking, fast and slow. Farrar, Straus and Giroux."
    parsed = parse_reference(text, "apa")
    assert parsed.value("title") == "Thinking, fast and slow"
    assert not emphasis_overlap(parsed, text, ["Thinking, fast and slow"])
    # the same reference with the title read on into the publisher
    start = text.index("Thinking")
    overrun = tuple(
        replace(f, span=(start, len(text)), value=text[start:]) if f.name == "title" else f
        for f in parsed.fields
    )
    assert emphasis_overlap(replace(parsed, fields=overrun), text, ["Thinking, fast and slow"])


def test_italic_journal_inside_the_title_keeps_the_reference_from_being_readable() -> None:
    plain = read_reference_list(_OVERRUN + "\n" + "\n".join(APA), words=words(), style="apa")
    # the confidence caps already doubt this title from the text (numbers read into it); the
    # italic run is a second, independent sign
    assert "title_overlaps_emphasis" not in plain.entries[0].reasons
    body = para(
        run(_OVERRUN[: _OVERRUN.index("Journal")]), run("Journal of Microbes, 3", italic=True), run(", 1-9.")
    )
    body += "".join(para(run(ref)) for ref in APA)
    office = office_text(word_document(body), "docx")
    doc = read_reference_list(
        office.text, words=words(), style="apa", paragraphs=True, emphasis=office.emphasis
    )
    first = doc.entries[0]
    assert first.tier is not ReadTier.READABLE
    assert "title_overlaps_emphasis" in first.reasons
    title = first.parsed.field("title")
    assert title is not None and title.value == plain.entries[0].parsed.value("title")  # value kept
    assert (
        title.uncertainty.confidence.rank
        <= plain.entries[0].parsed.field("title").uncertainty.confidence.rank
    )  # type: ignore[union-attr]
    assert [e.tier for e in doc.entries[1:]] == [e.tier for e in plain.entries[1:]]


def test_emphasis_is_ignored_when_line_ends_moved_the_text() -> None:
    text = _OVERRUN + "\r\n" + "\r\n".join(APA)
    a = text.index("Journal")
    reading = read_reference_list(text, words=words(), style="apa", paragraphs=True, emphasis=[(a, a + 19)])
    plain = read_reference_list(text, words=words(), style="apa", paragraphs=True)
    assert [e.tier for e in reading.entries] == [e.tier for e in plain.entries]


def test_italic_run_in_a_decomposed_document_is_found_as_in_a_composed_one() -> None:
    """The same document in NFC and in NFD (macOS, text copied from a PDF) reads the same: the
    italic pieces are normalized like the lines before they are looked for."""
    head = "Müller, J. (2019). Growth of E. coli in the U.S. "  # the title runs into the journal
    readings = []
    for form in ("NFC", "NFD"):
        n = lambda s, f=form: unicodedata.normalize(f, s)  # noqa: E731
        body = para(run(n(head)), run(n("Zeitschrift für Psychologie, 3"), italic=True), run(", 1-9."))
        body += "".join(para(run(ref)) for ref in APA)
        office = office_text(word_document(body), "docx")
        doc = read_reference_list(
            office.text, words=words(), style="apa", paragraphs=True, emphasis=office.emphasis
        )
        readings.append([(e.tier, e.reasons) for e in doc.entries])
    assert readings[0] == readings[1]
    assert "title_overlaps_emphasis" in readings[1][0][1]


def test_fine_grained_italic_runs_are_matched_per_reference() -> None:
    # one italic span per character: the pieces of each reference are found by binary search
    office = office_text(
        word_document(
            "".join(para(*(run(ch, italic=i % 2 == 0) for i, ch in enumerate(ref))) for ref in APA * 40)
        ),
        "docx",
    )
    start = time.perf_counter()
    reading = read_reference_list(office.text, words=words(), paragraphs=True, emphasis=office.emphasis)
    assert time.perf_counter() - start < 20
    assert len(reading.entries) == len(APA) * 40


# -- limits while reading the XML, and encodings ----------------------------------------------------


def test_reading_stops_at_the_character_limit() -> None:
    with pytest.raises(OfficeLimitError, match="characters"):
        office_text(docx_xml(*(["A reference of some length."] * 100)), "docx", max_chars=1000)
    assert len(office_text(docx_xml(*(["A reference."] * 10)), "docx", max_chars=1000).paragraphs) == 10


def test_reading_stops_at_the_paragraph_limit() -> None:
    xml = word_document("<w:p/>" * 50)
    with pytest.raises(OfficeLimitError, match="paragraphs"):
        office_text(xml, "docx", max_paragraphs=20)
    with pytest.raises(OfficeLimitError, match="paragraphs"):
        office_text(odt_content("<text:p/>" * 50), "odt", max_paragraphs=20)


def test_a_part_with_too_many_tags_is_refused_before_parsing() -> None:
    xml = word_document("<w:p/>" * (MAX_XML_TAGS + 1))
    start = time.perf_counter()
    with pytest.raises(OfficeTextError, match="too large"):
        office_text(xml, "docx")
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_a_document_type_in_another_encoding_is_refused(encoding: str) -> None:
    for decl in (
        "<!DOCTYPE d [<!ENTITY x SYSTEM 'file:///etc/passwd'>]>",
        "<!DOCTYPE d [<!ENTITY x ' INJECTED'>]>",
    ):
        xml = (
            f"<?xml version='1.0' encoding='{encoding.upper()}'?>{decl}"
            f"<w:document xmlns:w='{W}'><w:body><w:p><w:r><w:t>A &x; B</w:t></w:r></w:p></w:body></w:document>"
        ).encode(encoding)
        assert b"<!DOCTYPE" not in xml  # the byte pattern cannot see it
        with pytest.raises(OfficeTextError):
            office_text(xml, "docx")


def test_a_part_not_in_utf8_is_refused() -> None:
    xml = (
        f"<?xml version='1.0' encoding='UTF-16'?><w:document xmlns:w='{W}'><w:body><w:p><w:r>"
        "<w:t>A reference</w:t></w:r></w:p></w:body></w:document>"
    ).encode("utf-16")
    with pytest.raises(OfficeTextError, match="UTF-8"):
        office_text(xml, "docx")


def _directory_only_zip(entries: int) -> bytes:
    """A zip whose central directory lists ``entries`` members that all point at one local
    header (a directory bomb)."""
    local = zip_bytes({"word/document.xml": docx_xml("x")}, compress=zipfile.ZIP_STORED)
    cd_at = local.find(b"PK\x01\x02")
    eocd_at = local.find(b"PK\x05\x06")
    record = local[cd_at:eocd_at]
    directory = record * entries
    eocd = b"PK\x05\x06" + struct.pack(
        "<HHHHIIH", 0, 0, min(entries, 0xFFFF), min(entries, 0xFFFF), len(directory), cd_at, 0
    )
    return local[:cd_at] + directory + eocd


def test_a_central_directory_bomb_is_refused_before_it_is_parsed() -> None:
    data = _directory_only_zip(20_000)
    start = time.perf_counter()
    with pytest.raises(OfficeReadError, match=r"parts|list of parts"):
        read_office_parts(data, "docx", "x.docx")
    assert time.perf_counter() - start < 0.5


def test_a_central_directory_larger_than_the_limit_is_refused() -> None:
    data = _directory_only_zip(10)
    with pytest.raises(OfficeReadError, match="list of parts"):
        read_office_parts(data, "docx", "x.docx", OfficeLimits(max_directory_bytes=100))


def test_an_encrypted_odt_is_refused_as_password_protected() -> None:
    manifest = (
        b"<manifest:manifest xmlns:manifest='urn:oasis:names:tc:opendocument:xmlns:manifest:1.0'>"
        b"<manifest:file-entry manifest:full-path='content.xml'><manifest:encryption-data/>"
        b"</manifest:file-entry></manifest:manifest>"
    )
    data = zip_bytes(
        {
            "mimetype": b"application/vnd.oasis.opendocument.text",
            "META-INF/manifest.xml": manifest,
            "content.xml": b"\x8a\x01encrypted bytes",
        }
    )
    with pytest.raises(OfficeReadError, match="password"):
        read_office_parts(data, "odt", "x.odt")


def test_a_password_protected_docx_is_not_called_a_doc_file() -> None:
    data = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512
    with pytest.raises(UnsupportedFormatError, match="password") as info:
        detect_format(data, "refs.docx")
    assert ".doc)" not in str(info.value)
    with pytest.raises(UnsupportedFormatError, match=r"Word 97-2003 \(\.doc\)"):
        detect_format(data, "refs.doc")
