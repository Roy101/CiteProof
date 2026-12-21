"""Reader tests over the messy fixture corpus (FR-004, FR-008, FR-009)."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from citeproof.core.diagnostics import TEMPLATES
from citeproof.errors import ParseError
from citeproof.formats.bibtex.reader import BibReadResult, expand_value, read_bib, split_value
from citeproof.model.base import sha256_hex
from citeproof.model.enums import ProvenanceKind, RecordSourceFormat
from tests.unit.formats_bibtex.corpus import BIB_FIXTURES, fixture_bytes

BLOCK_KINDS = {"entry", "string", "preamble", "comment", "implicit_comment", "failed"}


def _read(name: str, **kw: object) -> tuple[bytes, BibReadResult]:
    data = fixture_bytes(name)
    return data, read_bib(data, path=name, **kw)  # type: ignore[arg-type]


def _by_key(res: BibReadResult) -> dict[str, list[object]]:
    out: dict[str, list[object]] = {}
    for r in res.records:
        out.setdefault(str(r.key), []).append(r)
    return out


def _kinds(res: BibReadResult) -> list[str]:
    return [b.kind for b in res.bib_file.blocks if b.kind != "implicit_comment"]


# -- structural invariants on every fixture ---------------------------------------------------


@pytest.mark.parametrize("path", BIB_FIXTURES, ids=lambda p: p.name)
def test_blocks_tile_the_file_and_are_classified(path: Path) -> None:
    data = path.read_bytes()
    res = read_bib(data, path=path.name)
    bf = res.bib_file
    assert bf.size == len(data)
    assert bf.artifact_id == sha256_hex(data)
    assert b"".join(data[b.span.start : b.span.end] for b in bf.blocks) == data
    assert all(b.kind in BLOCK_KINDS for b in bf.blocks)
    assert all(b.span.end > b.span.start for b in bf.blocks)
    entry_ids = [b.record_id for b in bf.blocks if b.kind == "entry"]
    assert entry_ids == [r.record_id for r in res.records]
    # implicit comments never touch each other (they are merged)
    kinds = [b.kind for b in bf.blocks]
    assert all(not (a == b == "implicit_comment") for a, b in itertools.pairwise(kinds))


@pytest.mark.parametrize("path", BIB_FIXTURES, ids=lambda p: p.name)
def test_spans_point_at_the_original_bytes(path: Path) -> None:
    data = path.read_bytes()
    res = read_bib(data, path=path.name)
    enc = res.encoding
    blocks = {b.record_id: b for b in res.bib_file.blocks if b.record_id}
    for i, rec in enumerate(res.records):
        assert rec.ordinal == i
        assert rec.record_id == f"{res.bib_file.artifact_id[:16]}:{i}"
        loc = rec.location
        assert loc.byte_start is not None and loc.byte_end is not None
        assert (loc.byte_start, loc.byte_end) == (
            blocks[rec.record_id].span.start,
            blocks[rec.record_id].span.end,
        )
        assert data[loc.byte_start : loc.byte_end] == rec.raw_text.encode(enc, "surrogateescape")
        assert rec.entry_close_offset == loc.byte_end - 1
        assert data[rec.entry_close_offset : rec.entry_close_offset + 1] in (b"}", b")")
        assert data[loc.byte_start : loc.byte_start + 1] == b"@"
        for fv in [*rec.fields.values(), *rec.duplicate_fields]:
            assert fv.field_span is not None and fv.value_span is not None
            assert fv.raw is not None and fv.raw_name is not None
            assert fv.value is None  # ADR-021: the reader builds no decoded views
            assert fv.provenance.kind is ProvenanceKind.INPUT
            assert data[fv.value_span.start : fv.value_span.end] == fv.raw.encode(enc)
            field_bytes = data[fv.field_span.start : fv.field_span.end]
            assert field_bytes.startswith(fv.raw_name.encode(enc))
            assert field_bytes.endswith(fv.raw.encode(enc)) or fv.raw == ""
            assert loc.byte_start < fv.field_span.start and fv.field_span.end <= rec.entry_close_offset
            assert fv.provenance.location is not None
            assert fv.provenance.location.byte_start == fv.field_span.start
            assert fv.provenance.location.logical == f"{rec.key}.{fv.name}"
    for m in res.bib_file.macros:
        assert data[m.span.start : m.span.end].lower().startswith(b"@string")


@pytest.mark.parametrize("path", BIB_FIXTURES, ids=lambda p: p.name)
def test_reading_is_deterministic(path: Path) -> None:
    data = path.read_bytes()
    a, b = read_bib(data, path=path.name), read_bib(data, path=path.name)
    assert a.bib_file == b.bib_file and a.records == b.records and a.diagnostics == b.diagnostics


@pytest.mark.parametrize("path", BIB_FIXTURES, ids=lambda p: p.name)
def test_only_registered_diagnostics(path: Path) -> None:
    res = read_bib(path.read_bytes(), path=path.name)
    codes = [d.code for d in res.diagnostics] + [d.code for r in res.records for d in r.diagnostics]
    codes += [c for b in res.bib_file.blocks for c in b.diagnostic_codes]
    assert all(c in TEMPLATES for c in codes)


# -- the messy sample of docs/research/06 section 1.1.2 ----------------------------------------


def test_note06_messy_sample() -> None:
    data, res = _read("messy_note06.bib")
    assert _kinds(res) == ["string", "preamble", "comment", "entry", "entry", "failed", "entry", "entry"]
    assert res.bib_file.blocks[0].kind == "implicit_comment"
    assert [r.key for r in res.records] == ["Smith2020", "parent", "dup", "dup"]
    smith = res.records[0]
    assert list(smith.fields) == ["title", "author", "journal", "year", "customfield", "crossref"]
    assert smith.fields["title"].raw == "{The {DNA} of {Deep Learning}}"
    assert smith.fields["title"].delimiter == "brace"
    journal = smith.fields["journal"]
    assert (journal.raw, journal.delimiter, journal.macro_refs) == (
        'ieee # " on Things"',
        "concat",
        ("ieee",),
    )
    assert (smith.fields["year"].raw, smith.fields["year"].delimiter) == ("2020", "bare")
    assert smith.fields["customfield"].raw == "{keep me}"
    assert smith.parents == () and smith.inherited == {}  # inheritance is core.normalize's job
    assert smith.source_format is RecordSourceFormat.BIBTEX_ENTRY
    assert smith.entry_type == "article" and smith.original_entry_type == "article"
    [macro] = res.bib_file.macros
    assert (macro.name, macro.raw, macro.value) == ("ieee", '"IEEE Transactions"', "IEEE Transactions")
    failed = next(b for b in res.bib_file.blocks if b.kind == "failed")
    assert data[failed.span.start : failed.span.end] == b"@article{broken, title = {missing brace, year=2020"
    assert failed.diagnostic_codes == ("bib.block_failed", "bib.unbalanced_braces")
    diags = [(d.code, d.args) for d in res.diagnostics]
    assert ("bib.block_failed", {"reason": "a new block starts before this one is closed"}) in diags
    assert ("bib.duplicate_key", {"key": "dup", "count": "2"}) in diags
    dup_diag = next(d for d in res.diagnostics if d.code == "bib.duplicate_key")
    assert dup_diag.location is not None and dup_diag.location.line == 10


def test_macros_concatenation_and_case() -> None:
    data, res = _read("macros_concat.bib")
    macros = {m.name: m for m in res.bib_file.macros}
    assert list(macros) == ["acm", "ieee", "jacm", "tpami"]
    assert macros["jacm"].value == "ACM Journal"  # @string referencing an earlier @string
    assert macros["ieee"].value == "Institute of Electrical and Electronics Engineers"  # last wins
    assert macros["tpami"].raw == "{IEEE Trans. Pattern Anal. Mach. Intell.}"
    string_blocks = [b.name for b in res.bib_file.blocks if b.kind == "string"]
    assert string_blocks == ["acm", "jacm", "tpami", "ieee", "ieee"]
    knuth, he = res.records
    assert knuth.original_entry_type == "Article" and knuth.entry_type == "article"
    j = knuth.fields["journal"]
    assert j.raw_name == "Journal" and j.delimiter == "concat" and j.macro_refs == ("jacm",)
    assert knuth.fields["month"].macro_refs == ("dec",) and knuth.fields["month"].delimiter == "bare"
    assert knuth.fields["title"].delimiter == "quote"
    # duplicate field: first occurrence wins, the repeat is kept
    assert he.fields["title"].raw == "{Deep Residual Learning for Image Recognition}"
    assert [f.raw for f in he.duplicate_fields] == ["{Deep residual learning}"]
    assert [(d.code, d.args) for d in he.diagnostics] == [
        ("bib.duplicate_field", {"field": "title", "key": "He2016"})
    ]
    # DOIs and URLs stay verbatim (docs/research/06 1.1.6)
    assert he.fields["url"].raw == "{https://example.org/a_b%20c}"
    assert he.fields["doi"].raw == "{10.1000/a%b_c}"
    first = res.bib_file.blocks[0]
    assert first.kind == "implicit_comment"
    assert data[first.span.start : first.span.end].startswith(b"This free text")


def test_crossref_and_xdata_are_raw_fields_and_dialect_is_biblatex() -> None:
    _, res = _read("crossref_xdata.bib")
    assert res.bib_file.dialect == "biblatex"
    assert all(r.source_format is RecordSourceFormat.BIBLATEX_ENTRY for r in res.records)
    recs = _by_key(res)
    assert set(recs) == {"pubdata", "cvpr2016", "he2016deep", "orphan2020"}
    he = res.records[2]
    assert he.fields["crossref"].raw == "{cvpr2016}"
    assert res.records[3].fields["xdata"].raw == "{pubdata, otherdata}"
    assert res.records[0].entry_type == "xdata"


def test_dialect_override() -> None:
    _, res = _read("crossref_xdata.bib", dialect="bibtex")
    assert res.bib_file.dialect == "bibtex"
    assert res.records[0].source_format is RecordSourceFormat.BIBTEX_ENTRY


def test_failed_blocks_do_not_stop_the_reader() -> None:
    data, res = _read("failed_blocks.bib")
    assert [r.key for r in res.records] == ["ok1", "ok2"]
    failed = [b for b in res.bib_file.blocks if b.kind == "failed"]
    texts = [data[b.span.start : b.span.end] for b in failed]
    assert texts == [
        b"@article{nocomma title={x}}",
        b"@article{noequals, title {x}}",
        b"@article{badvalue, title={x} junk, year={2020}}",
        b"@my-type{weird, title={x}}",
        b"@misc{, title={no key}}",
        b"@misc{badfield, ti.tle={x}}",
        '@string{ünï = "x"}'.encode(),
        b"@article{eof, title={never closed\n",
    ]
    reasons = [d.args["reason"] for d in res.diagnostics if d.code == "bib.block_failed"]
    assert reasons == [
        "missing comma after the citation key",
        "missing '=' after a field name",
        "malformed field value",
        "invalid entry type",
        "missing citation key",
        "invalid field name",
        "invalid @string name",
        "unexpected end of file",
    ]
    for d in res.diagnostics:
        assert d.location is not None and d.location.path == "failed_blocks.bib"
    eof = failed[-1]
    assert eof.diagnostic_codes == ("bib.block_failed", "bib.unbalanced_braces")
    # bibtexparser's splitter leaves '@my-type{' in comment text, but BibTeX reads it as an
    # entry (identifiers may contain '-'): it is reported, never silently dropped
    implicit = [data[b.span.start : b.span.end] for b in res.bib_file.blocks if b.kind == "implicit_comment"]
    assert not any(b"@my-type{weird" in t for t in implicit)


def test_quotes_parens_and_special_values() -> None:
    data, res = _read("quotes_parens_specials.bib")
    recs = {r.key: r for r in res.records}
    paren = recs["paren2020"]
    assert paren.entry_close_offset is not None
    assert data[paren.entry_close_offset : paren.entry_close_offset + 1] == b")"
    assert paren.fields["title"].raw == '"Values (with parentheses) and {Braces}"'
    assert paren.fields["note"].raw == '"A literal {"} quote inside quotes"'
    assert paren.fields["howpublished"].raw == r"{\url{https://example.org/path_with%20escape}}"
    assert paren.fields["organization"].raw == "{LeQua @ {CLEF}}"
    assert paren.fields["abstract"].raw == '"Braces { inside } quotes and a comma, too"'
    assert paren.fields["empty"].raw == "{}" and paren.fields["empty"].delimiter == "brace"
    assert recs["keyonly"].fields == {} and recs["trailing"].fields == {}
    spaced = recs["spaced"]
    assert spaced.original_entry_type == "MISC" and spaced.entry_type == "misc"
    assert spaced.fields["title"].raw == "{ Spaced   Value }"
    assert spaced.fields["year"].raw_name == "YEAR"
    assert recs["escaped"].fields["title"].raw == r"{An escaped \{ brace and \} close}"
    # bibtex counts escaped braces too -> the value is still balanced here
    assert recs["escaped"].diagnostics == ()
    nonascii = recs["nonascii"]
    assert nonascii.fields["title"].raw == "{Ünïcödé 😀 title}"
    span = nonascii.fields["title"].value_span
    assert span is not None and data[span.start : span.end].decode() == "{Ünïcödé 😀 title}"
    # an unterminated brace inside a quoted value is malformed for bibtex
    assert "unbalanced_in_quotes" not in recs


def test_escaped_brace_unbalanced_for_bibtex_is_reported() -> None:
    res = read_bib(b"@misc{k, title = {a \\{ b}}\n")
    [rec] = res.records
    assert [(d.code, d.args) for d in rec.diagnostics] == [("bib.unbalanced_braces", {"line": "1"})]


def test_empty_and_comment_only_files() -> None:
    _, empty = _read("empty.bib")
    assert empty.bib_file.blocks == () and empty.records == () and empty.bib_file.size == 0
    data, comments = _read("comments_only.bib")
    assert [b.kind for b in comments.bib_file.blocks] == ["implicit_comment"]
    assert comments.bib_file.blocks[0].span.end == len(data)


def test_no_final_newline() -> None:
    data, res = _read("no_final_newline.bib")
    assert [b.kind for b in res.bib_file.blocks] == ["entry", "implicit_comment"]
    last = res.bib_file.blocks[-1]
    assert data[last.span.start : last.span.end] == b"\ntrailing text without newline"


# -- encodings and line endings -----------------------------------------------------------------


def test_latin1_bytes_fall_back_losslessly() -> None:
    data, res = _read("latin1.bib")
    assert res.encoding == "latin-1"
    assert [(d.code, d.args) for d in res.diagnostics] == [("bib.encoding_fallback", {"encoding": "latin-1"})]
    [rec] = res.records
    assert rec.fields["author"].raw == "{Müller, Jürgen and François, Émile}"
    span = rec.fields["title"].value_span
    assert span is not None and data[span.start : span.end] == "{Über die Vollständigkeit}".encode("latin-1")


def test_forced_encodings() -> None:
    data = fixture_bytes("latin1.bib")
    res = read_bib(data, encoding="ISO-8859-1")
    assert res.encoding == "latin-1" and res.diagnostics == ()
    cp = read_bib(data, encoding="windows_1252")
    assert cp.encoding == "cp1252" and cp.records[0].fields["title"].raw == "{Über die Vollständigkeit}"
    # utf-8 forced on non-UTF-8 bytes: undecodable bytes survive via surrogateescape
    forced = read_bib(data, encoding="utf-8")
    [rec] = forced.records
    span = rec.fields["title"].value_span
    assert span is not None and data[span.start : span.end] == "{Über die Vollständigkeit}".encode("latin-1")
    assert (
        rec.raw_text.encode("utf-8", "surrogateescape")
        == data[rec.location.byte_start : rec.location.byte_end]
    )
    with pytest.raises(ParseError, match="unsupported"):
        read_bib(data, encoding="utf-16")


def test_crlf_line_endings() -> None:
    data, res = _read("crlf.bib")
    assert [r.key for r in res.records] == ["crlf1", "crlf2"]
    c1 = res.records[0]
    assert c1.fields["title"].raw == "{Line endings}"
    assert c1.fields["journal"].macro_refs == ("j",)
    assert c1.location.line == 4 and c1.location.column == 1
    assert c1.fields["year"].provenance.location is not None
    assert c1.fields["year"].provenance.location.line == 7
    assert b"\r\n" in data[c1.location.byte_start : c1.location.byte_end]


def test_byte_order_mark_is_kept_in_the_first_block() -> None:
    data, res = _read("bom.bib")
    assert data.startswith(b"\xef\xbb\xbf")
    first = res.bib_file.blocks[0]
    assert first.kind == "implicit_comment" and (first.span.start, first.span.end) == (0, 3)
    [rec] = res.records
    assert rec.location.byte_start == 3
    assert rec.fields["author"].raw == "{Gödel, Kurt}"
    span = rec.fields["author"].value_span
    assert span is not None and data[span.start : span.end] == "{Gödel, Kurt}".encode()


def test_line_and_column_count_code_points() -> None:
    res = read_bib("@misc{k, title = {Ü}, note = {x}}\n".encode())
    loc = res.records[0].fields["note"].provenance.location
    assert loc is not None
    assert (loc.line, loc.column) == (1, 23)
    assert loc.byte_start == 23  # 'Ü' is two bytes
    assert (loc.end_line, loc.end_column) == (1, 33)


# -- directives -------------------------------------------------------------------------------


def test_suppression_directives() -> None:
    _, res = _read("directives.bib")
    ids = {r.key: r.record_id for r in res.records}
    got = [(d.rule_ids, d.justification, d.target_record_id) for d in res.bib_file.directives]
    assert got == [
        (("CP-META-003", "CP-STYLE-001"), "Title follows the published erratum.", ids["erratum2021"]),
        (("CP-SYN-015",), None, ids["nojust"]),
        (("CP-DUP-001",), "lower-case ids are accepted", ids["two_directives"]),
        (("CP-META-001",), "nothing follows this one", None),
    ]
    first = res.bib_file.directives[0].location
    assert (first.line, first.column, first.byte_start) == (1, 1, 0)
    assert first.path == "directives.bib"


def test_directive_before_failed_block_has_no_target() -> None:
    res = read_bib(b"% citeproof-disable-next-entry CP-SYN-001 -- x\n@article{k title={x}}\n@misc{m}\n")
    [d] = res.bib_file.directives
    assert d.target_record_id is None


# -- values -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("{a}", [("brace", "a")]),
        ('"a {b} c"', [("quote", "a {b} c")]),
        ("2020", [("number", "2020")]),
        ("jan", [("macro", "jan")]),
        ('j # " x" # {y} # 12', [("macro", "j"), ("quote", " x"), ("brace", "y"), ("number", "12")]),
        ("{}", [("brace", "")]),
    ],
)
def test_split_value(raw: str, expected: list[tuple[str, str]]) -> None:
    parts = split_value(raw)
    assert parts is not None
    assert [(p.kind, p.text) for p in parts] == expected
    assert raw[parts[0].start : parts[-1].end] == raw.strip()


@pytest.mark.parametrize("raw", ["", "{a", '"a', "a #", "# a", "{a} b", "{a}}", '"a {"', "a b"])
def test_split_value_rejects_malformed(raw: str) -> None:
    assert split_value(raw) is None


def test_expand_value() -> None:
    macros = {"j": "Journal", "acm": "ACM"}
    assert expand_value('ACM # " " # j', macros) == "ACM Journal"
    assert expand_value("{x} # 12", macros) == "x12"
    assert expand_value("undefined", macros) is None
    assert expand_value("{bad", macros) is None


def test_undefined_macro_in_string_gives_no_value() -> None:
    res = read_bib(b'@string{a = b # "x"}\n@string{c = a}\n')
    vals = {m.name: m.value for m in res.bib_file.macros}
    assert vals == {"a": None, "c": None}


def test_path_like_key_in_diagnostic_args_is_neutralized() -> None:
    res = read_bib(b"@misc{/tmp/x/, a={1}}\n@misc{/tmp/x/, a={2}}\n")
    [d] = [d for d in res.diagnostics if d.code == "bib.duplicate_key"]
    assert "/" not in d.args["key"]
    assert [r.key for r in res.records] == ["/tmp/x/", "/tmp/x/"]  # noqa: S108


def test_backslash_quote_ends_a_quoted_value_as_in_bibtex() -> None:
    # bibtex has no \" escape inside "..." values: the value ends early, so the entry is broken
    res = read_bib(b'@misc{a, author = "M\\"uller"}\n@misc{b, author = "M{\\"u}ller"}\n')
    assert [r.key for r in res.records] == ["b"]
    assert [d.args.get("reason") for d in res.diagnostics] == ["malformed field value"]


def test_bibtexparser_warnings_do_not_reach_the_application_log() -> None:
    # Aborted blocks are reported as diagnostics; bibtexparser's own log records stay local.
    import logging

    splitter_log = logging.getLogger("bibtexparser.splitter")
    assert splitter_log.propagate is False
    assert any(isinstance(h, logging.NullHandler) for h in splitter_log.handlers)


@pytest.mark.parametrize(
    ("src", "failed", "keys"),
    [
        # The aborted block's raw text ends with the '@type' mark of the next block.
        (b"@string{@string{x = {1}}\n", [b"@string{"], []),
        (b"@a{@a{@a{x, t={1}}", [b"@a{", b"@a{"], ["x"]),
        (b"@misc{k a\n@misc{j, a=1}\n", [b"@misc{k a\n"], ["j"]),
        (b'@string{x\n@string{y = "1"}\n', [b"@string{x\n"], []),
        (b'\t@string{#@comment{("', [b"@string{#", b'@comment{("'], []),
        # A paren block aborted mid-way: the splitter drops a character after the comment.
        (b"\n@misc(@,,,", [b"@misc(@,,"], []),
        (b"@misc( ,,,\n@misc(j, a=1)", [b"@misc( ,,"], ["j"]),
    ],
)
def test_overlapping_failed_blocks_tile_the_file(src: bytes, failed: list[bytes], keys: list[str]) -> None:
    res = read_bib(src)
    blocks = res.bib_file.blocks
    assert b"".join(src[b.span.start : b.span.end] for b in blocks) == src
    assert [src[b.span.start : b.span.end] for b in blocks if b.kind == "failed"] == failed
    assert [r.key for r in res.records] == keys
    assert all(a.span.end == b.span.start for a, b in itertools.pairwise(blocks))


@pytest.mark.parametrize(
    ("src", "kinds", "keys"),
    [
        (b"@ misc{a, title={T}}\n", ["entry"], ["a"]),
        (b"@\nmisc{a, title={T}}\n", ["entry"], ["a"]),
        (b"@ misc(a, title={T})\n", ["entry"], ["a"]),
        (b"%c\n  @ misc{a, title={T}} trailing\n@misc{b, title={U}}\n", ["entry", "entry"], ["a", "b"]),
        (b"@ misc{a, title={T}\n", ["failed"], []),
        (b"@ string{j={X}}\n@misc{b, journal=j}\n", ["failed", "entry"], ["b"]),
        (b"@ comment{not an entry}\n", [], []),
    ],
)
def test_white_space_after_at_is_never_dropped(src: bytes, kinds: list[str], keys: list[str]) -> None:
    """BibTeX skips white space after '@'; such a block is read as an entry (or reported as a
    failed block), never silently left in comment text."""
    res = read_bib(src)
    assert _kinds(res) == kinds
    assert [r.key for r in res.records] == keys
    failed = [d for d in res.diagnostics if d.code == "bib.block_failed"]
    assert len(failed) == kinds.count("failed")
    if failed:
        assert failed[0].args["reason"] == "white space between '@' and the entry type"
    blocks = res.bib_file.blocks
    assert blocks[0].span.start == 0 and blocks[-1].span.end == len(src)


@pytest.mark.parametrize(
    ("src", "keys", "notes"),
    [
        (
            b"@misc{l, email={a@b.c}, note = {x\n@misc{fake, }\n}}\n@misc{ok, title={T}}\n",
            ["l", "ok"],
            ["{x\n@misc{fake, }\n}", None],
        ),
        (
            b"@misc{l, note = {x\n@misc{fake, title={y}}\nmore}, year=1}\n",
            ["l"],
            ["{x\n@misc{fake, title={y}}\nmore}"],
        ),
        (
            b"@misc{l, note = {x\n@misc{fake, title={y}}\n more\n}}",
            ["l"],
            ["{x\n@misc{fake, title={y}}\n more\n}"],
        ),
    ],
)
def test_at_line_inside_a_braced_value_is_not_a_new_entry(
    src: bytes, keys: list[str], notes: list[str | None]
) -> None:
    res = read_bib(src)
    assert [r.key for r in res.records] == keys
    assert [r.fields["note"].raw if "note" in r.fields else None for r in res.records] == notes
    assert not [d for d in res.diagnostics if d.code == "bib.block_failed"]


def test_unclosed_entry_does_not_swallow_the_following_entries() -> None:
    res = read_bib(b"@misc{a, title={T}\n\n@misc{b, title={U}}\n")
    assert _kinds(res) == ["failed", "entry"]
    assert [r.key for r in res.records] == ["b"]


def test_scanner_disagreement_keeps_the_entry_as_a_failed_block() -> None:
    """Safety net: if CiteProof's own scan of an entry disagrees with bibtexparser's reading
    (key, field names or raw values), the entry is a failed block, never a guessed record."""
    from bibtexparser.model import Entry, Field

    from citeproof.formats.bibtex.reader import _Reader

    src = b"@misc{a, title={T}}\n"
    end = len(src) - 1
    reader = _Reader(src, sha256_hex(src), None, None, "bibtex")
    raw = src[:end].decode()
    agree = Entry("misc", "a", [Field("title", "{T}")], raw=raw)
    assert reader._entry(agree, 0, end, 0).key == "a"  # type: ignore[union-attr]
    for block in (
        Entry("misc", "b", [Field("title", "{T}")], raw=raw),  # other key
        Entry("misc", "a", [Field("title", "{U}")], raw=raw),  # other value
        Entry("misc", "a", [], raw=raw),  # other fields
    ):
        failed = reader._entry(block, 0, end, 0)
        assert getattr(failed, "kind", None) == "failed"
    assert reader._entry(agree, 0, end - 1, 0).kind == "failed"  # type: ignore[union-attr]  # wrong extent
    reasons = {d.args["reason"] for d in reader.diagnostics if d.code == "bib.block_failed"}
    assert reasons == {"the entry structure could not be determined unambiguously"}


@pytest.mark.parametrize(
    ("src", "reason"),
    [
        (b"@m1sc{a, title={T}}\n", "invalid entry type"),
        (b"@my-type{a, title={T}}\n", "invalid entry type"),
        (b"@misc{a, t={x} y={z}}\n", "malformed field value"),
        (b"@misc{a, t = {x}, , u=1}\n", "missing '=' after a field name"),
        (b"@ misc{a, title}\n", "white space between '@' and the entry type"),
        (b'@ misc{"a", t=1}\n', "white space between '@' and the entry type"),
    ],
)
def test_malformed_entries_are_failed_blocks_with_a_reason(src: bytes, reason: str) -> None:
    res = read_bib(src)
    assert _kinds(res) == ["failed"] and res.records == ()
    assert [d.args["reason"] for d in res.diagnostics if d.code == "bib.block_failed"] == [reason]
