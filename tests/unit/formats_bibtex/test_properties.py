"""Hypothesis properties of the .bib codec: tiling, round-trip identity and edit locality."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.formats.bibtex.reader import read_bib
from citeproof.formats.bibtex.writer import SpanEdit, add_field, apply_edits, change_field, remove_field

pytestmark = pytest.mark.property

# Characters that may appear inside a value (no braces, quotes or backslashes: those are
# generated structurally), including non-ASCII, '@', '#', ',', '=' and '%'.
_PLAIN = st.text(
    alphabet=st.sampled_from([*"abcXYZ019 ,.;:=#@%&-_~()", "ü", "é", "ß", "王", "😀", "\t"]),
    max_size=12,
)
_NAME = st.from_regex(r"[A-Za-z][A-Za-z0-9_\-]{0,8}", fullmatch=True)
_KEY = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_:.\-]{0,10}", fullmatch=True)
_MACRO = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True)
_WS = st.sampled_from(["", " ", "  ", "\t", "\n", "\r\n", "\n    ", " \n\t"])
_GAP = st.sampled_from(["\n", "\n\n", "\r\n", " \n", "\n\n% a comment line\n", "\nfree text\n", "\n\t\n"])


def _braced(depth: int = 2) -> st.SearchStrategy[str]:
    inner: st.SearchStrategy[str] = _PLAIN
    for _ in range(depth):
        inner = st.lists(st.one_of(_PLAIN, inner.map(lambda s: "{" + s + "}")), max_size=4).map("".join)
    return inner


_BRACE_CONTENT = _braced()
# Inside quotes, a '"' must be hidden in braces (bibtex semantics).
_QUOTE_CONTENT = st.lists(
    st.one_of(_PLAIN, _BRACE_CONTENT.map(lambda s: "{" + s + "}"), st.just('{"}')), max_size=4
).map("".join)

_SIMPLE_VALUE = st.one_of(
    _BRACE_CONTENT.map(lambda s: "{" + s + "}"),
    _QUOTE_CONTENT.map(lambda s: '"' + s + '"'),
    st.integers(min_value=0, max_value=99999).map(str),
    _MACRO,
)
_VALUE = st.one_of(
    _SIMPLE_VALUE,
    st.lists(_SIMPLE_VALUE, min_size=2, max_size=3).map(lambda parts: " # ".join(parts)),
)


@dataclass(frozen=True)
class GenEntry:
    text: str
    key: str
    fields: tuple[tuple[str, str], ...]  # (raw name, raw value)


@st.composite
def _entries(draw: st.DrawFn) -> GenEntry:
    etype = draw(st.from_regex(r"[A-Za-z]{1,10}", fullmatch=True))
    if etype.lower() in ("comment", "preamble", "string") or etype.lower().startswith("comment"):
        etype = "misc"
    key = draw(_KEY)
    names = draw(st.lists(_NAME, max_size=5, unique_by=str.lower))
    fields = tuple((n, draw(_VALUE)) for n in names)
    paren = draw(st.booleans())
    open_, close = ("(", ")") if paren else ("{", "}")
    parts = [f"@{etype}{draw(st.sampled_from(['', ' ']))}{open_}{key}"]
    for name, value in fields:
        parts.append(f",{draw(_WS)}{name}{draw(_WS)}={draw(_WS)}{value}{draw(_WS)}")
    if draw(st.booleans()):
        parts.append(",")
    parts.append(f"{draw(_WS)}{close}")
    return GenEntry("".join(parts), key, fields)


_OTHER_BLOCK = st.one_of(
    st.builds(lambda n, v: f"@string{{{n} = {v}}}", _MACRO, _SIMPLE_VALUE),
    _BRACE_CONTENT.map(lambda s: "@comment{" + s + "}"),
    _QUOTE_CONTENT.map(lambda s: '@preamble{"' + s + '"}'),
    st.just("% citeproof-disable-next-entry CP-SYN-015 -- generated"),
)


@st.composite
def _bib_files(draw: st.DrawFn) -> tuple[bytes, list[GenEntry], str]:
    entries: list[GenEntry] = []
    chunks: list[str] = [draw(st.sampled_from(["", "% header\n", "﻿", "preamble text\n\n"]))]
    for _ in range(draw(st.integers(min_value=0, max_value=6))):
        if draw(st.integers(min_value=0, max_value=3)) == 0:
            chunks.append(draw(_OTHER_BLOCK))
        else:
            e = draw(_entries())
            entries.append(e)
            chunks.append(e.text)
        chunks.append(draw(_GAP))
    text = "".join(chunks)
    encoding = "utf-8"
    if draw(st.booleans()):
        try:
            data = text.encode("latin-1")
            encoding = "latin-1"
        except UnicodeEncodeError:
            data = text.encode("utf-8")
    else:
        data = text.encode("utf-8")
    return data, entries, encoding


_SETTINGS = settings(suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])


@_SETTINGS
@given(_bib_files())
def test_generated_files_round_trip_and_spans_are_exact(sample: tuple[bytes, list[GenEntry], str]) -> None:
    data, entries, _ = sample
    res = read_bib(data)
    bf = res.bib_file
    assert b"".join(data[b.span.start : b.span.end] for b in bf.blocks) == data
    assert apply_edits(data, []) == data
    assert not [b for b in bf.blocks if b.kind == "failed"]
    assert [r.key for r in res.records] == [e.key for e in entries]
    for rec, gen in zip(res.records, entries, strict=True):
        got = [(f.raw_name, f.raw) for f in rec.fields.values()]
        assert got == [(n, v) for n, v in gen.fields]
        for fv in rec.fields.values():
            assert fv.value_span is not None and fv.raw is not None
            assert data[fv.value_span.start : fv.value_span.end] == fv.raw.encode(res.encoding)
        assert rec.entry_close_offset is not None
        assert data[rec.entry_close_offset : rec.entry_close_offset + 1] in (b"}", b")")


def _assert_locality(data: bytes, out: bytes, edits: list[SpanEdit]) -> None:
    """Every byte outside the edited spans is unchanged and in order."""
    pos_in = 0
    pos_out = 0
    for e in sorted(edits, key=lambda e: (e.start, e.end)):
        segment = data[pos_in : e.start]
        assert out[pos_out : pos_out + len(segment)] == segment
        pos_out += len(segment) + len(e.replacement)
        assert out[pos_out - len(e.replacement) : pos_out] == e.replacement
        pos_in = e.end
    assert out[pos_out:] == data[pos_in:]


@_SETTINGS
@given(_bib_files(), st.data())
def test_edits_are_local_and_keep_the_file_parseable(
    sample: tuple[bytes, list[GenEntry], str], choose: st.DataObject
) -> None:
    data, _, _ = sample
    res = read_bib(data)
    enc = res.encoding
    edits: list[SpanEdit] = []
    changed: dict[str, dict[str, str | None]] = {}
    for rec in res.records:
        action = choose.draw(st.sampled_from(["none", "change", "remove", "add"]))
        names = list(rec.fields)
        plan: dict[str, str | None] = {}
        if action == "change" and names:
            name = choose.draw(st.sampled_from(names))
            new_raw = "{" + choose.draw(_BRACE_CONTENT.filter(lambda s: s.isascii())) + "}"
            edits.extend(change_field(data, rec.fields[name], new_raw, enc))
            plan[name] = new_raw
        elif action == "remove" and names and not rec.duplicate_fields:
            name = choose.draw(st.sampled_from(names))
            edits.extend(remove_field(data, rec.fields[name], enc))
            plan[name] = None
        elif action == "add" and "zzadded" not in rec.fields:
            edits.extend(add_field(data, rec, "zzadded", "{added}", enc))
            plan["zzadded"] = "{added}"
        changed[rec.record_id] = plan
    out = apply_edits(data, edits)
    _assert_locality(data, out, edits)
    again = read_bib(out, encoding=enc)
    assert not [b for b in again.bib_file.blocks if b.kind == "failed"]
    assert [r.key for r in again.records] == [r.key for r in res.records]
    for old, new in zip(res.records, again.records, strict=True):
        plan = changed[old.record_id]
        expected = {n: f.raw for n, f in old.fields.items()}
        for name, value in plan.items():
            if value is None:
                expected.pop(name)
            else:
                expected[name] = value
        assert {n: f.raw for n, f in new.fields.items()} == expected
        if not plan:
            assert new.raw_text == old.raw_text
    assert again.bib_file.macros == tuple(
        m.model_copy(update={"span": m2.span})
        for m, m2 in zip(res.bib_file.macros, again.bib_file.macros, strict=True)
    )


# Arbitrary, mostly malformed .bib-like text: block starts, delimiters, separators, escapes.
_JUNK_TOKEN = st.sampled_from(
    [
        *'@{}()",=#%\\ \n\r\tab1é',
        "@article{",
        "@string{",
        "@comment{",
        "@misc(",
        "\n@misc(",
        "title = ",
        '{\\"o}',
    ]
)


@_SETTINGS
@given(st.lists(_JUNK_TOKEN, max_size=60).map("".join), st.booleans())
def test_arbitrary_text_never_raises_and_tiles_the_file(text: str, latin1: bool) -> None:
    data = text.encode("latin-1") if latin1 else text.encode("utf-8")
    res = read_bib(data)
    blocks = res.bib_file.blocks
    assert b"".join(data[b.span.start : b.span.end] for b in blocks) == data
    assert all(b.span.start < b.span.end for b in blocks)
    assert apply_edits(data, []) == data
    for rec in res.records:
        for fv in (*rec.fields.values(), *rec.duplicate_fields):
            assert fv.value_span is not None and fv.raw is not None
            assert data[fv.value_span.start : fv.value_span.end] == fv.raw.encode(res.encoding)
