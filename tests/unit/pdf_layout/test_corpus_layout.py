"""Layout pipeline on the PDF fixture corpus, with the fixtures' own sources as ground truth.

* Reading order: hyperref ``cite.*`` destinations, ordered by the layout, must follow the
  ``.bbl`` item order. Fixtures without hyperref are checked against the ``.bbl`` too: the
  first author of every item must start a reference line, in item order.
* The reference section is found in every fixture that has references.
* ``column_order_uncertain`` is raised on the full-width-float fixture, and only there.
"""

from __future__ import annotations

import functools
import hashlib
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

from citeproof.core.normalize.latex import LatexProfile, decode_latex
from citeproof.extract.pdf.layout import DocumentLayout, analyze_layout
from citeproof.extract.pdf.raw import RawPdf
from citeproof.extract.pdf.sections import ExclusionCause, ReferenceSection, locate_reference_section
from tests.integration.pdf_adapters.corpus_support import (
    FIXTURES,
    HYPERREF,
    NAMES,
    NO_HYPERREF,
    meta,
    read_fixture,
)

ROOT = Path(__file__).resolve().parents[3]
WITH_REFS = [n for n in NAMES if meta(n)["references"] > 0]
HYPERREF_WITH_REFS = [n for n in HYPERREF if meta(n)["references"] > 0]


@functools.cache
def _layout(name: str) -> DocumentLayout:
    return analyze_layout(read_fixture(name))


@functools.cache
def _section(name: str) -> ReferenceSection:
    res = locate_reference_section(_layout(name))
    assert res.section is not None, name
    assert res.diagnostics == ()
    return res.section


# -- .bbl ground truth -------------------------------------------------------------------------------


def _skip_optional(text: str, i: int) -> int:
    """Index after a balanced ``[...]`` starting at ``text[i]`` (nested braces allowed)."""
    depth_sq = 0
    depth_br = 0
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth_br += 1
        elif ch == "}":
            depth_br -= 1
        elif ch == "[" and depth_br == 0:
            depth_sq += 1
        elif ch == "]" and depth_br == 0:
            depth_sq -= 1
            if depth_sq == 0:
                return i + 1
        i += 1
    raise AssertionError("unbalanced optional argument")


def _skip_space_and_comments(text: str, i: int) -> int:
    while i < len(text):
        if text[i].isspace():
            i += 1
        elif text[i] == "%":
            while i < len(text) and text[i] != "\n":
                i += 1
        else:
            return i
    return i


def _braced(text: str, i: int) -> tuple[str, int]:
    assert text[i] == "{", text[i : i + 20]
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
    raise AssertionError("unbalanced braces")


def bbl_items(name: str) -> list[tuple[str, str]]:
    """``(key, item text)`` for every item of ``<name>.bbl``, in order."""
    text = (FIXTURES / f"{name}.bbl").read_text(encoding="utf-8")
    items: list[tuple[str, str]] = []
    if "\\entry{" in text:  # biblatex
        return [(m.group(1), "") for m in re.finditer(r"\\entry\{([^}]*)\}", text)]
    for m in re.finditer(r"\\(bibitem|harvarditem)", text):
        i = m.end()
        i = _skip_space_and_comments(text, i)
        if i < len(text) and text[i] == "[":
            i = _skip_optional(text, i)
        i = _skip_space_and_comments(text, i)
        arg, i = _braced(text, i)
        if m.group(1) == "harvarditem":  # {cite label}{year}{key}
            i = _skip_space_and_comments(text, i)
            _, i = _braced(text, i)
            i = _skip_space_and_comments(text, i)
            arg, i = _braced(text, i)
        end = len(text)
        nxt = re.compile(r"\\(?:bibitem|harvarditem)|\\end\{thebibliography\}").search(text, i)
        if nxt is not None:
            end = nxt.start()
        items.append((arg, text[i:end]))
    return items


def _fold(s: str) -> str:
    decomposed = unicodedata.normalize("NFKD", s)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _first_author_token(item: str) -> str:
    decoded = decode_latex(item, profile=LatexProfile.RENDERED).text
    m = re.search(r"[^\W\d_]{2,}", decoded)
    assert m is not None, item
    return _fold(m.group(0))


def _dest_key(name: str) -> str:
    key = name.removeprefix("cite.")
    return re.sub(r"^\d+@", "", key)  # biblatex refsection prefix


# -- reading order ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", HYPERREF_WITH_REFS)
def test_cite_destinations_follow_bbl_order(name: str) -> None:
    raw: RawPdf = read_fixture(name)
    layout = _layout(name)
    expected = [k for k, _ in bbl_items(name)]
    dests = raw.cite_destinations
    assert len(dests) == len(expected) == meta(name)["references"]
    positions = []
    for d in dests:
        assert d.page is not None and d.x is not None and d.top is not None, d
        pos = layout.locate(d.page, d.x, d.top)
        assert pos is not None, d
        positions.append((pos, _dest_key(d.name)))
    assert len({p for p, _ in positions}) == len(positions), "two destinations map to one line"
    assert [k for _, k in sorted(positions)] == expected


@pytest.mark.parametrize("name", HYPERREF_WITH_REFS)
def test_cite_destinations_sorted_by_page_column_and_height(name: str) -> None:
    raw = read_fixture(name)
    layout = _layout(name)
    keyed = []
    for d in raw.cite_destinations:
        assert d.page is not None and d.x is not None and d.top is not None
        page = layout.page(d.page)
        assert page is not None
        _, top = page.transform.point(d.x, d.top)
        keyed.append(((d.page, layout.column_at(d.page, d.x, d.top), top), _dest_key(d.name)))
    assert [k for _, k in sorted(keyed)] == [k for k, _ in bbl_items(name)]


@pytest.mark.parametrize("name", [n for n in NO_HYPERREF if n in WITH_REFS])
def test_entries_follow_bbl_order_without_hyperref(name: str) -> None:
    section = _section(name)
    starts = [_fold(" ".join(ln.text.split()[:6])) for ln in section.lines]
    at = 0
    for key, item in bbl_items(name):
        token = _first_author_token(item)
        hit = next((k for k in range(at, len(starts)) if token in starts[k]), None)
        assert hit is not None, f"{key}: '{token}' not found after line {at}"
        at = hit + 1


# -- sections --------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", WITH_REFS)
def test_reference_section_is_found(name: str) -> None:
    section = _section(name)
    assert re.fullmatch(r"(?i)references|bibliography", section.heading.text)
    assert section.lines
    assert section.body_size > 0
    # the section covers the last reference page
    assert section.lines[-1].page == max(ln.page for ln in _layout(name).lines)


def test_image_only_pdf_reports_no_section() -> None:
    res = locate_reference_section(_layout("image_only"))
    assert res.section is None
    assert [d.code for d in res.diagnostics] == ["pdf.no_reference_section"]


@pytest.mark.parametrize("name", [n for n in WITH_REFS if meta(n)["citation_mode"] != "author_year"])
def test_numbered_entries_start_lines_in_sequence(name: str) -> None:
    section = _section(name)
    marker = re.compile(r"^(?:\[(\d+)\]|(\d+)\.\s)")
    labels = [int(m.group(1) or m.group(2)) for ln in section.lines if (m := marker.match(ln.text))]
    assert labels == list(range(1, meta(name)["references"] + 1))


# -- uncertainty -----------------------------------------------------------------------------------


def test_full_width_float_raises_column_order_uncertain() -> None:
    layout = _layout("fullwidth_float")
    section = _section("fullwidth_float")
    assert "column_order_uncertain" in layout.reasons
    assert "column_order_uncertain" in section.reasons
    floats = [e.line for e in section.excluded if e.cause is ExclusionCause.FULL_WIDTH_BLOCK]
    assert [ln.text.split()[0] for ln in floats] == ["Method", "Baseline", "Baseline", "Proposed", "Table"]
    assert all("column_order_uncertain" in ln.reasons for ln in floats)
    kept_text = " ".join(ln.text for ln in section.lines)
    assert "Precision" not in kept_text and "full-width table" not in kept_text
    assert (3, "column_order_uncertain") in {(p.number, r) for p in layout.pages for r in p.reasons}


@pytest.mark.parametrize("name", [n for n in NAMES if n != "fullwidth_float"])
def test_no_spurious_column_order_uncertainty(name: str) -> None:
    layout = _layout(name)
    assert "column_order_uncertain" not in layout.reasons
    assert not any(ln.full_width_block for ln in layout.lines)


# -- text normalization on real glyphs ------------------------------------------------------------------


def _section_text(name: str) -> str:
    return " ".join(ln.text for ln in _section(name).lines)


@pytest.mark.parametrize(
    ("name", "needles"),
    [
        (
            "apalike",
            ["M\u00fcller", "Nguy\u1ec5n", "Garc\u00eda", "Dvo\u0159\u00e1k", "\u0141.", "\u00d8stergaard"],
        ),
        ("vancouver", ["M\u00fcller"]),
        (
            "unicode_names",
            ["J\u00fcrgen M\u00fcller", "Lo\u00efc Barrault", "\u015e\u00fckr\u00fc \u00d6zt\u00fcrk"],
        ),
        ("unicode_names", ["\u0393\u03b9\u03ce\u03c1\u03b3\u03bf\u03c2", "\u738b"]),
        ("biblatex_authoryear", ["M\u00fcller", "\u738b"]),
        ("fullwidth_float", ["\u0141ukasz Kaiser"]),
        ("page_geometry", ["\u0141ukasz Kaiser", "Deep residual"]),
    ],
)
def test_accented_and_non_latin_names_survive(name: str, needles: list[str]) -> None:
    text = _section_text(name)
    for needle in needles:
        assert needle in text, (name, needle)


@pytest.mark.parametrize("name", WITH_REFS)
def test_no_presentation_forms_or_cid_markers(name: str) -> None:
    for ln in _layout(name).lines:
        assert "(cid:" not in ln.text
        assert not any("\ufb00" <= c <= "\ufb4f" for c in ln.text), ln.text
        assert unicodedata.is_normalized("NFC", ln.text)


def test_superscript_citations_are_marked() -> None:
    text = " ".join(ln.text for ln in _layout("superscript_cite").lines)
    assert "work^{1\u20134}" in text
    assert "supported.^{5}" in text


def test_rotated_reference_page_reads_horizontally() -> None:
    layout = _layout("page_geometry")
    page2 = layout.page(2)
    assert page2 is not None and page2.transform.rotation == 90
    assert page2.non_upright_chars == 0
    assert [ln.text.split()[0] for ln in _section("page_geometry").lines if ln.text.startswith("[")] == [
        "[1]",
        "[2]",
    ]


def test_negative_coordinates_are_kept() -> None:
    page1 = _layout("page_geometry").page(1)
    assert page1 is not None
    first = page1.lines[0]
    assert first.x0 < 0
    assert "outside_page_box" in first.reasons


# -- determinism -----------------------------------------------------------------------------------------


def layout_digest(names: list[str]) -> str:
    """SHA-256 over every line of every fixture's layout and section (fresh reads)."""
    from citeproof.adapters.pdf.plumber import read_pdf

    h = hashlib.sha256()
    for name in names:
        layout = analyze_layout(read_pdf((FIXTURES / f"{name}.pdf").read_bytes()))
        for ln in layout.lines:
            row = (
                name,
                ln.order,
                ln.page,
                ln.column,
                ln.band,
                ln.x0,
                ln.top,
                ln.x1,
                ln.bottom,
                ln.text,
                ln.reasons,
            )
            h.update(repr(row).encode("utf-8"))
        res = locate_reference_section(layout)
        if res.section is not None:
            h.update(repr((res.section.start, res.section.end, res.section.end_rule.value)).encode("utf-8"))
    return h.hexdigest()


@pytest.mark.slow
def test_layout_is_identical_across_processes_and_hash_seeds() -> None:
    expected = layout_digest(NAMES)
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from tests.unit.pdf_layout.test_corpus_layout import layout_digest, NAMES;"
        "print(layout_digest(NAMES))"
    )
    for seed in ("0", "1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        out = subprocess.run(
            [sys.executable, "-c", code, str(ROOT)],
            check=True,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
        )
        assert out.stdout.strip() == expected, seed
