"""biber control files: citation order, data sources, options and hostile XML."""

from __future__ import annotations

from citeproof.formats.latex.bcf import read_bcf
from citeproof.model.enums import CitationVia
from tests.unit.formats_latex.corpus import load

_NS = 'xmlns:bcf="https://sourceforge.net/projects/biblatex"'


def _bcf(body: str, version: str = "3.11") -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<bcf:controlfile version="{version}" '
        f'bltxversion="3.22a" {_NS}>\n{body}\n</bcf:controlfile>\n'
    ).encode()


def test_corpus_bcf() -> None:
    bcf = read_bcf(load("corpus/biblatex_biber")["main.bcf"], path="main.bcf")
    assert bcf.version == "3.11"
    assert bcf.biblatex_version is not None
    assert bcf.diagnostics == ()
    assert [(d.name, d.type, d.datatype) for d in bcf.datasources] == [("refs.bib", "file", "bibtex")]
    assert bcf.sorting_template == "nyt"
    assert bcf.option("sortingtemplatename") == ("nyt",)
    assert bcf.option("nonexistent") is None
    assert "nyt" in bcf.sorting_templates
    assert bcf.datalists
    occ = bcf.occurrences()
    assert occ[0].via is CitationVia.BCF
    assert occ[0].location.path == "main.bcf"
    assert occ[-1].command == "nocite"


def test_order_and_intorder() -> None:
    body = (
        '<bcf:section number="0">\n'
        '<bcf:citekey order="2" intorder="1">c</bcf:citekey>\n'
        '<bcf:citekey order="1" intorder="2">b</bcf:citekey>\n'
        '<bcf:citekey order="1" intorder="1">a</bcf:citekey>\n'
        '<bcf:citekey order="3" intorder="1" nocite="1">*</bcf:citekey>\n'
        "</bcf:section>\n"
        '<bcf:section number="1"><bcf:citekey order="1" intorder="1">z</bcf:citekey></bcf:section>'
    )
    bcf = read_bcf(_bcf(body))
    assert bcf.cited_keys() == ("a", "b", "c", "*", "z")
    assert [o.keys for o in bcf.occurrences()] == [("a", "b"), ("c",), ("*",), ("z",)]
    assert bcf.citekeys[3].nocite


def test_doctype_and_entities_are_refused() -> None:
    xxe = (
        b'<?xml version="1.0"?>\n<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>\n'
        b'<bcf:controlfile version="3.11" ' + _NS.encode() + b">"
        b'<bcf:section number="0"><bcf:citekey order="1">&e;</bcf:citekey></bcf:section>'
        b"</bcf:controlfile>"
    )
    bcf = read_bcf(xxe)
    assert [d.code for d in bcf.diagnostics] == ["bcf.forbidden_construct"]
    assert bcf.citekeys == ()
    assert bcf.diagnostics[0].location is not None and bcf.diagnostics[0].location.line == 2


def test_billion_laughs_is_refused() -> None:
    data = b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><x>&b;</x>'
    assert [d.code for d in read_bcf(data).diagnostics] == ["bcf.forbidden_construct"]


def test_malformed_xml() -> None:
    for data in [b"", b"<bcf:controlfile", b"not xml at all", b"<a></b>", b"\xff\xfe<a/>"]:
        bcf = read_bcf(data)
        assert [d.code for d in bcf.diagnostics] == ["bcf.malformed_xml"]
        assert bcf.version is None


def test_wrong_root() -> None:
    assert [d.code for d in read_bcf(b"<root/>").diagnostics] == ["bcf.malformed_xml"]


def test_unsupported_version_is_read_but_reported() -> None:
    bcf = read_bcf(
        _bcf('<bcf:section number="0"><bcf:citekey order="1">k</bcf:citekey></bcf:section>', "2.9")
    )
    assert [d.code for d in bcf.diagnostics] == ["bcf.unsupported_version"]
    assert bcf.cited_keys() == ("k",)


def test_bad_attributes_default() -> None:
    body = '<bcf:section number="x"><bcf:citekey order="?">k</bcf:citekey><bcf:citekey> </bcf:citekey></bcf:section>'
    bcf = read_bcf(_bcf(body))
    assert [(c.section, c.order, c.intorder) for c in bcf.citekeys] == [(0, 0, 1)]


def test_hostile_version_is_withheld() -> None:
    bcf = read_bcf(_bcf("", "/etc/x/y"))
    assert bcf.diagnostics[0].args == {"version": "(withheld)"}


def test_group_location_spans_its_lines_whatever_the_intorder() -> None:
    body = (
        '<bcf:section number="0">\n'
        '<bcf:citekey order="1" intorder="2">b</bcf:citekey>\n'
        '<bcf:citekey order="1" intorder="1">a</bcf:citekey>\n'
        "</bcf:section>"
    )
    [occ] = read_bcf(_bcf(body)).occurrences()
    assert occ.keys == ("a", "b")
    assert occ.location.line is not None and occ.location.end_line is not None
    assert occ.location.line < occ.location.end_line
