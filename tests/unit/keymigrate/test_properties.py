r"""Properties of key migration over generated LaTeX documents.

Each generated document is built from pieces that carry both the original text and the
text expected after migration: keys inside citation commands are mapped, while keys in
comments, ``\verb``, verbatim-like environments and look-alike macros are not. The tests
check that the migrated bytes equal the expected bytes, that every byte outside the edited
key spans is unchanged (checked independently of the module's own guard), and that an
identity map is a byte-for-byte no-op.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.formats.latex.keymigrate import KeyMap, build_key_map, migrate_tex, verify_preserved
from citeproof.model.duplicates import KeyComparison, normalize_key

pytestmark = pytest.mark.property

_POOL = ("HeZRS16", "hezrs16", "he2016deep", "a1", "b-2", "Key:x", "smith_2020", "Zz")
_MAPPING = {"HeZRS16": "he2016deep", "a1": "alpha2001", "Key:x": "k:y", "Zz": "zeta"}
_CMDS = ("cite", "citep", "citet*", "parencite", "textcite", "autocite", "nocite", "footcite", "Citeauthor")

_key = st.sampled_from(_POOL)
_space = st.sampled_from(["", " ", "  ", "\n ", "%c\n", " % note \\cite{HeZRS16}\n"])
_text = st.sampled_from(
    ["Text ", "Résumé — ", "“quoted” ", "100\\% sure ", "$x^2$ ", "\\emph{e} ", "\n", "\n\n", "{grp} "]
)


def _mapped(key: str, comparison: KeyComparison) -> str:
    for old, new in _MAPPING.items():
        if normalize_key(old, comparison) == normalize_key(key, comparison):
            return new
    return key


@st.composite
def _cite(draw: st.DrawFn, comparison: KeyComparison) -> tuple[str, str]:
    name = draw(st.sampled_from(_CMDS))
    head = "\\" + name + draw(st.sampled_from(["", "[p.~3]", "[see][]", "[{a]b}]", " [x]\n"]))
    keys = draw(st.lists(_key, min_size=1, max_size=4))
    o, e = [head + "{"], [head + "{"]
    for n, k in enumerate(keys):
        gap = draw(_space)
        sep = ("," if n else "") + gap
        o.append(sep + k)
        e.append(sep + _mapped(k, comparison))
    tail = draw(st.sampled_from(["}", " }", "\n}"]))
    o.append(tail)
    e.append(tail)
    return "".join(o), "".join(e)


@st.composite
def _multicite(draw: st.DrawFn, comparison: KeyComparison) -> tuple[str, str]:
    k1, k2 = draw(_key), draw(_key)
    o = f"\\textcites(pre)(post)[1]{{{k1}}}[2][3]{{{k2}}}"
    e = f"\\textcites(pre)(post)[1]{{{_mapped(k1, comparison)}}}[2][3]{{{_mapped(k2, comparison)}}}"
    return o, e


@st.composite
def _dead(draw: st.DrawFn) -> tuple[str, str]:
    """Material whose keys must never change."""
    k = draw(_key)
    s = draw(
        st.sampled_from(
            [
                "% \\cite{K}\n",
                "\\verb|\\cite{K}| ",
                "\\begin{verbatim}\n\\cite{K}\n\\end{verbatim}\n",
                "\\begin{lstlisting}\n\\citep{K}\n\\end{lstlisting}\n",
                "\\begin{minted}{latex}\n\\cite{K}\n\\end{minted}\n",
                "\\begin{comment}\n\\cite{K}\n\\end{comment}\n",
                "\\lstinline|\\cite{K}| ",
                "\\citexyz{K} ",
                "\\mycitation{K} ",
                "\\url{http://x.org/K} ",
                "K ",
                "\\label{K} \\ref{K} ",
            ]
        )
    )
    s = s.replace("K", k)
    return s, s


def _document(comparison: KeyComparison) -> st.SearchStrategy[list[tuple[str, str]]]:
    piece = st.one_of(
        _cite(comparison),
        _multicite(comparison),
        _dead(),
        _text.map(lambda t: (t, t)),
    )
    return st.lists(piece, min_size=1, max_size=25)


def _bytes_outside_edits_unchanged(
    original: bytes, migrated: bytes, spans: list[tuple[int, int, bytes]]
) -> bool:
    """Independent check: cut both byte strings at the edit spans and compare the pieces."""
    before: list[bytes] = []
    after: list[bytes] = []
    last = 0
    pos = 0
    for start, end, replacement in sorted(spans):
        before.append(original[last:start])
        new_start = pos + (start - last)
        after.append(migrated[pos:new_start])
        pos = new_start + len(replacement)
        last = end
    before.append(original[last:])
    after.append(migrated[pos:])
    return before == after


_COMPARISONS: tuple[KeyComparison, ...] = ("bibtex_casefold", "biber_exact")


@pytest.mark.parametrize("comparison", _COMPARISONS)
@given(data=st.data(), crlf=st.booleans())
@settings(max_examples=250, deadline=None)
def test_migration_rewrites_exactly_the_cited_keys(
    comparison: KeyComparison, data: st.DataObject, crlf: bool
) -> None:
    pieces = data.draw(_document(comparison))
    original = "".join(p[0] for p in pieces)
    expected = "".join(p[1] for p in pieces)
    if crlf:
        original, expected = original.replace("\n", "\r\n"), expected.replace("\n", "\r\n")
    km = build_key_map(_MAPPING, comparison)
    m = migrate_tex(original.encode("utf-8"), km)
    assert m.migrated.decode("utf-8") == expected
    spans = [(e.byte_start, e.byte_end, e.replacement) for e in m.edits]
    assert _bytes_outside_edits_unchanged(m.original, m.migrated, spans)
    assert verify_preserved(m.original, m.migrated, m.edits)
    for e in m.edits:
        assert m.original[e.byte_start : e.byte_end].decode("utf-8") == e.old_key
        assert normalize_key(e.old_key, comparison) in {normalize_key(k, comparison) for k in _MAPPING}
    assert (m.diff == "") == (m.migrated == m.original)


@given(data=st.data(), raw=st.binary(max_size=40))
@settings(max_examples=200, deadline=None)
def test_identity_map_is_a_byte_for_byte_no_op(data: st.DataObject, raw: bytes) -> None:
    pieces = data.draw(_document("biber_exact"))
    original = "".join(p[0] for p in pieces).encode("utf-8") + raw
    identity: KeyMap = build_key_map({k: k for k in _POOL}, "bibtex_casefold")
    m = migrate_tex(original, identity)
    assert m.migrated == original
    assert m.edits == () and m.diff == ""


@given(raw=st.binary(max_size=200))
@settings(max_examples=200, deadline=None)
def test_arbitrary_bytes_never_change_outside_edits(raw: bytes) -> None:
    data = raw + b" \\cite{a1,HeZRS16} " + raw
    m = migrate_tex(data, build_key_map(_MAPPING, "biber_exact"))
    spans = [(e.byte_start, e.byte_end, e.replacement) for e in m.edits]
    assert _bytes_outside_edits_unchanged(m.original, m.migrated, spans)
    assert verify_preserved(m.original, m.migrated, m.edits)
