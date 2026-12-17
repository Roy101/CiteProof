"""Property: inserting comments and white space does not change the extracted key list."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.formats.latex.scanner import scan_tex
from tests.unit.formats_latex.corpus import load

pytestmark = pytest.mark.property

_KEY = st.from_regex(r"[A-Za-z][A-Za-z0-9:_\-]{0,8}", fullmatch=True)
_COMMENT = st.from_regex(r"%[ A-Za-z0-9{}\\]{0,15}\n", fullmatch=True)
# Separators that are white space to TeX wherever arguments may be separated (no blank lines).
_GAP = st.one_of(st.sampled_from(["", " ", "  ", "\t", "\n", " \n "]), _COMMENT)
_CMD = st.sampled_from(["cite", "citep", "citet", "parencite", "textcite", "autocite", "nocite", "footcite"])


@st.composite
def _documents(draw: st.DrawFn) -> tuple[list[str], list[str]]:
    """``(pieces, expected_keys)``: a document as pieces between which gaps may be inserted."""
    pieces: list[str] = []
    expected: list[str] = []
    for _ in range(draw(st.integers(1, 6))):
        name = draw(_CMD)
        ks = draw(st.lists(_KEY, min_size=1, max_size=4))
        pieces.extend(["Text ", f"\\{name}"])
        if draw(st.booleans()):
            pieces.append("[p.~1]")
        pieces.append("{")
        for n, k in enumerate(ks):
            if n:
                pieces.append(",")
            pieces.append(k)
        pieces.append("}")
        expected.extend(ks)
    return pieces, expected


@given(_documents(), st.data())
@settings(max_examples=300, deadline=None)
def test_random_comments_and_whitespace(doc: tuple[list[str], list[str]], data: st.DataObject) -> None:
    pieces, expected = doc
    assert scan_tex("".join(pieces)).cited_keys() == tuple(expected)
    out: list[str] = []
    for piece in pieces:
        out.append(data.draw(_GAP))
        out.append(piece)
    out.append(data.draw(_GAP))
    sc = scan_tex("".join(out))
    assert sc.cited_keys() == tuple(expected)
    assert not [d for d in sc.diagnostics if d.code != "tex.unknown_cite_command"]


def _line_gaps(text: str, gaps: list[str]) -> str:
    """Insert ``gaps[i]`` (comment lines or trailing comments) at line ends of ``text``."""
    lines = text.split("\n")
    return "\n".join(line + (gaps[i] if i < len(gaps) else "") for i, line in enumerate(lines))


_LINE_GAP = st.sampled_from(["", " ", "\t", " % note {}", "%", " % \\cite{ghost}"])


@pytest.mark.parametrize("directory", ["corpus/natbib_numbers", "corpus/biblatex_biber", "arxiv/2403.03680"])
@given(data=st.data())
@settings(max_examples=40, deadline=None)
def test_corpus_with_trailing_comments(directory: str, data: st.DataObject) -> None:
    files = load(directory)
    main = next(p for p in files if p.endswith(".tex") and "/" not in p)
    text = files[main].decode("utf-8")
    expected = scan_tex(text).cited_keys()
    lines = text.count("\n") + 1
    gaps = data.draw(st.lists(_LINE_GAP, min_size=lines, max_size=lines))
    # A '%' at the end of a line that ends a verbatim-like line would change TeX semantics only
    # inside verbatim, where the scanner reads nothing anyway.
    assert scan_tex(_line_gaps(text, gaps)).cited_keys() == expected


@given(st.text(alphabet=st.sampled_from(list("\\{}[]()%*,ab \n|$#citeverbgin")), max_size=80))
@settings(max_examples=500, deadline=None)
def test_arbitrary_text_never_raises(text: str) -> None:
    sc = scan_tex(text)
    for d in sc.diagnostics:
        assert d.location is not None
