"""Plain-text reference lists through the parse stage, and rules CP-EXT-004..007.

The same list as a ``.txt`` file, a Word document and an OpenDocument text gives the same
references (raw text, fields, read tiers), also when the list is numbered (printed numbers in
the text, automatic list numbers in the documents) and when the Word document carries
reference-manager field codes, tracked changes and italics. A word-processor format that is
not read (``.doc``, ``.rtf``, ``.pages``) is refused with the hint to save it as ``.docx`` or
paste the list; a hostile document is reported, not read. Rules:

* CP-EXT-004 (unreadable reference) fires for every ``unreadable`` reference, never for a
  readable one;
* CP-EXT-005 (identifier-only check) fires for ``identifier_only`` references;
* CP-EXT-006 (segmentation uncertain) fires once for a list whose references cannot be told
  apart, and not for a cleanly split list;
* CP-EXT-007 (content ignored) fires for a heading, text before the list and tracked deletions,
  and not for a bare list.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from pydantic import ValidationError

from citeproof.config.models import CiteProofConfig, InputConfig
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.context import build_engine_input, ctx_facts
from citeproof.core.rules.engine import run_rules
from citeproof.core.rules.loader import RuleSource, load_rules
from citeproof.errors import InputError, UnsupportedFormatError
from citeproof.formats.detect import LEGACY_DOCUMENT_HINT
from citeproof.model.enums import InputFormat, ReadTier, RecordSourceFormat
from citeproof.model.issue import Issue
from citeproof.pipeline.stages.parse import reflist_findings
from tests.integration.extraction.helpers import AS_OF, ROOT, Front, run_front
from tests.support.full_reading import full_reading
from tests.unit.formats_reflist.helpers import (
    APA,
    docx,
    docx_package,
    numbering_xml,
    odt,
    odt_content,
    odt_package,
    para,
    run,
    word_document,
    zip_bytes,
)

pytestmark = pytest.mark.integration

PACK = ROOT / "src" / "citeproof" / "data" / "rules" / "extraction-uncertainty.yaml"

#: A list with one reference that reads only by its DOI (no author and year, so the grammar
#: cannot place the title) and one that does not read at all (title and publisher cannot be
#: told apart).
MIXED = [
    APA[0],
    "Anonymous notes on deep nets. Unpublished manuscript. https://doi.org/10.1234/abcd.5678",
    "Kahneman, D. (2011). Thinking, fast and slow. Farrar, Straus and Giroux.",
]


@pytest.fixture(autouse=True)
def _full_reading() -> Iterator[None]:
    """The read tiers here are the engine's for a style read in full (see
    :mod:`tests.support.full_reading`); the shipped DOI-only cap has its own tests."""
    with full_reading():
        yield


def _front(tmp_path: Path, name: str, data: bytes, config: CiteProofConfig | None = None) -> Front:
    (tmp_path / name).write_bytes(data)
    return run_front(tmp_path, [name], config)


def run_pack(front: Front) -> list[Issue]:
    registry = builtin_registry()
    rules = load_rules(
        [RuleSource(name="builtin:rules/extraction-uncertainty.yaml", text=PACK.read_text(), builtin=True)],
        registry,
    )
    doc = front.document
    findings = {**front.aligned.findings, **reflist_findings(doc)}
    engine_input = build_engine_input(
        doc,
        ctx_facts(AS_OF, input_formats=[a.format.value for a in doc.artifacts]),
        stage_findings=findings,
    )
    return list(run_rules(rules.rules, registry, engine_input, as_of_date=AS_OF).issues)


def by_rule(issues: list[Issue], rule_id: str) -> list[Issue]:
    return [i for i in issues if i.rule_id == rule_id]


def _projection(front: Front) -> list[tuple[str | None, ReadTier | None, list[tuple[str, str | None]]]]:
    return [
        (r.raw_text, r.read_tier, sorted((n, f.value) for n, f in r.fields.items()))
        for r in front.records(RecordSourceFormat.TEXT_REFERENCE)
    ]


def test_txt_docx_and_odt_give_the_same_references(tmp_path: Path) -> None:
    txt = _front(tmp_path, "refs.txt", ("\n".join(APA) + "\n").encode())
    word = _front(tmp_path, "refs.docx", docx(*APA))
    open_doc = _front(tmp_path, "refs.odt", odt(*APA))
    assert txt.document.artifacts[0].format is InputFormat.REFLIST
    assert len(_projection(txt)) == 3
    assert _projection(word) == _projection(txt) == _projection(open_doc)
    assert {r.read_tier for r in txt.records(RecordSourceFormat.TEXT_REFERENCE)} == {ReadTier.READABLE}
    assert txt.document.artifacts[0].encoding == "utf-8"
    assert word.document.artifacts[0].encoding is None


_NUMBERING = numbering_xml({0: [("decimal", "%1.", 1)]}, {1: 0})
_ODT_LIST_STYLE = (
    "<text:list-style style:name='L1'>"
    "<text:list-level-style-number text:level='1' style:num-format='1' style:num-suffix='.'/>"
    "</text:list-style>"
)


def test_numbered_txt_docx_and_odt_give_the_same_references(tmp_path: Path) -> None:
    txt = _front(tmp_path, "refs.txt", "".join(f"{i}.\t{ref}\n" for i, ref in enumerate(APA, 1)).encode())
    body = "".join(para(run(ref), num=(1, 0)) for ref in APA)
    word = _front(tmp_path, "refs.docx", docx_package(word_document(body), _NUMBERING))
    items = "".join(f"<text:list-item><text:p>{escape(ref)}</text:p></text:list-item>" for ref in APA)
    content = odt_content(f"<text:list text:style-name='L1'>{items}</text:list>", _ODT_LIST_STYLE)
    open_doc = _front(tmp_path, "refs.odt", odt_package(content))
    assert len(_projection(txt)) == 3
    assert _projection(word) == _projection(txt) == _projection(open_doc)
    labels = [r.label for r in txt.records(RecordSourceFormat.TEXT_REFERENCE)]
    assert labels == [r.label for r in word.records(RecordSourceFormat.TEXT_REFERENCE)] == ["1.", "2.", "3."]


def _zotero_docx() -> bytes:
    """The APA list as a reference manager writes it: one bibliography field around the
    paragraphs, journal names in italics, plus a tracked deletion and a deleted paragraph."""
    first, journal, rest = APA[0].partition("Advances in Neural Information Processing Systems")
    body = (
        para(
            "<w:r><w:fldChar w:fldCharType='begin'/></w:r>",
            '<w:r><w:instrText> ADDIN ZOTERO_BIBL {"uncited":[]} CSL_BIBLIOGRAPHY </w:instrText></w:r>',
            "<w:r><w:fldChar w:fldCharType='separate'/></w:r>",
            run(first),
            run(journal, italic=True),
            run(rest),
        )
        + para(run(APA[1]), "<w:del w:id='1' w:author='x'>" + run(" (old note)") + "</w:del>")
        + "<w:p><w:del w:id='2' w:author='x'>"
        + run("A deleted reference.")
        + "</w:del></w:p>"
        + para(run(APA[2]), "<w:r><w:fldChar w:fldCharType='end'/></w:r>")
    )
    return docx_package(word_document(body))


def test_reference_manager_document_reads_like_the_text(tmp_path: Path) -> None:
    txt = _front(tmp_path, "refs.txt", ("\n".join(APA) + "\n").encode())
    word = _front(tmp_path, "refs.docx", _zotero_docx())
    assert _projection(word) == _projection(txt)
    issues = by_rule(run_pack(word), "CP-EXT-007")
    assert sorted(i.message for i in issues) == [
        "Text not read as references: 1 field code of the document.",
        "Text not read as references: 2 tracked deletions of the document.",
    ]


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("refs.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512),
        ("refs.rtf", b"{\\rtf1\\ansi " + APA[0].encode() + b"}"),
        ("refs.pages", zip_bytes({"Index/Document.iwa": b"x"})),
    ],
)
def test_word_processor_formats_that_are_not_read_are_refused(tmp_path: Path, name: str, data: bytes) -> None:
    with pytest.raises(UnsupportedFormatError, match="cannot be read") as info:
        _front(tmp_path, name, data)
    assert info.value.hint == LEGACY_DOCUMENT_HINT


@pytest.mark.parametrize(
    "document",
    [
        b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><x>&e;</x>",
        b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'aaaa'><!ENTITY b '&a;&a;&a;'>]><x>&b;</x>",
    ],
    ids=["xxe", "entity-expansion"],
)
def test_hostile_document_is_reported_not_read(tmp_path: Path, document: bytes) -> None:
    front = _front(tmp_path, "refs.docx", docx_package(document))
    assert not front.document.records
    assert [d.code for d in front.document.diagnostics] == ["reflist.document_unreadable"]
    assert "passwd" not in repr(front.document.diagnostics)


def test_zip_bomb_document_is_reported_not_read(tmp_path: Path) -> None:
    bomb = b"<w:document xmlns:w='x'>" + b" " * 2_000_000 + b"</w:document>"
    front = _front(tmp_path, "refs.docx", zip_bytes({"word/document.xml": bomb}))
    assert not front.document.records
    (diag,) = front.document.diagnostics
    assert diag.code == "reflist.document_unreadable" and "expands" in diag.args["reason"]


def test_utf16_text_is_read(tmp_path: Path) -> None:
    front = _front(tmp_path, "refs.txt", b"\xff\xfe" + ("\n".join(APA) + "\n").encode("utf-16-le"))
    assert front.document.artifacts[0].encoding == "utf-16-le"
    assert [r.raw_text for r in front.records(RecordSourceFormat.TEXT_REFERENCE)] == APA


def test_unreadable_document_is_reported_not_raised(tmp_path: Path) -> None:
    broken = zip_bytes({"[Content_Types].xml": b"<Types/>", "word/document.xml": b"<not-closed>"})
    front = _front(tmp_path, "refs.docx", broken)
    assert not front.document.records
    assert [d.code for d in front.document.diagnostics] == ["reflist.document_unreadable"]


def test_list_limit_is_an_input_error(tmp_path: Path) -> None:
    config = CiteProofConfig(input=InputConfig(max_reflist_references=2))
    with pytest.raises(InputError, match="at most 2"):
        _front(tmp_path, "refs.txt", ("\n".join(APA) + "\n").encode(), config)


def test_a_document_over_the_character_limit_is_an_input_error_before_it_is_read_whole(
    tmp_path: Path,
) -> None:
    config = CiteProofConfig(input=InputConfig(max_reflist_chars=1000))
    with pytest.raises(InputError, match="at most 1000"):
        _front(tmp_path, "refs.docx", docx(*(APA * 10)), config)


def test_list_limits_have_a_ceiling() -> None:
    with pytest.raises(ValidationError):
        InputConfig(max_reflist_chars=1_000_001)
    with pytest.raises(ValidationError):
        InputConfig(max_reflist_references=5001)
    assert (
        InputConfig(max_reflist_chars=1_000_000, max_reflist_references=5000).max_reflist_references == 5000
    )


# -- CP-EXT-004 / CP-EXT-005 ------------------------------------------------------------------------


def test_unreadable_and_identifier_only_references_are_reported(tmp_path: Path) -> None:
    front = _front(tmp_path, "refs.txt", ("\n".join(MIXED) + "\n").encode())
    tiers = {r.record_id: r.read_tier for r in front.records(RecordSourceFormat.TEXT_REFERENCE)}
    issues = run_pack(front)
    unreadable = sorted(rid for rid, t in tiers.items() if t is ReadTier.UNREADABLE)
    id_only = sorted(rid for rid, t in tiers.items() if t is ReadTier.IDENTIFIER_ONLY)
    assert sorted(i.record_id or "" for i in by_rule(issues, "CP-EXT-004")) == unreadable
    assert sorted(i.record_id or "" for i in by_rule(issues, "CP-EXT-005")) == id_only
    assert len(unreadable) == 1 and len(id_only) == 1
    for issue in by_rule(issues, "CP-EXT-004"):
        assert issue.severity.value == "warning"


def test_readable_references_are_not_reported(tmp_path: Path) -> None:
    issues = run_pack(_front(tmp_path, "refs.txt", ("\n".join(APA) + "\n").encode()))
    for rid in ("CP-EXT-004", "CP-EXT-005", "CP-EXT-006", "CP-EXT-007"):
        assert by_rule(issues, rid) == [], rid


# -- CP-EXT-006 ---------------------------------------------------------------------------------------


def test_list_that_cannot_be_split_is_reported(tmp_path: Path) -> None:
    # wrapped references after a line of notes: no strategy accepts the whole text
    parts = [part.strip() for ref in APA for part in (ref[:70], ref[70:])]
    text = "\n".join(["Notes kept while reading, to be sorted later.", *parts]) + "\n"
    front = _front(tmp_path, "refs.txt", text.encode())
    issues = by_rule(run_pack(front), "CP-EXT-006")
    assert len(issues) == 1
    assert "were not checked" in issues[0].message
    assert all(r.read_tier is ReadTier.UNREADABLE for r in front.document.records)
    assert len(by_rule(run_pack(front), "CP-EXT-004")) == len(front.document.records)


def test_wrapped_list_split_by_openings_is_reported(tmp_path: Path) -> None:
    lines: list[str] = []
    for ref in APA:
        while len(ref) > 60:
            cut = ref.rfind(" ", 0, 60)
            lines.append(ref[:cut])
            ref = ref[cut + 1 :]
        lines.append(ref)
    front = _front(tmp_path, "refs.txt", ("\n".join(lines) + "\n").encode())
    issues = by_rule(run_pack(front), "CP-EXT-006")
    assert len(issues) == 1
    assert "uncertain boundaries" in issues[0].message
    assert len(front.document.records) == len(APA)


# -- CP-EXT-007 ---------------------------------------------------------------------------------------


def test_heading_and_leading_text_are_reported(tmp_path: Path) -> None:
    text = "Notes from the meeting.\nReferences\n" + "\n".join(APA) + "\n"
    issues = by_rule(run_pack(_front(tmp_path, "refs.txt", text.encode())), "CP-EXT-007")
    assert sorted(i.message for i in issues) == [
        'Text not read as references: a heading at line 2 "References".',
        'Text not read as references: text before the list at line 1 "Notes from the meeting.".',
    ]
    assert all(i.severity.value == "info" for i in issues)
