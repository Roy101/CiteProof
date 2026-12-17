# Unicode dashes and look-alike letters are the subject matter of these tests.
# ruff: noqa: RUF001
"""The exact fast paths of ``scrub_surrogates``, ``fold_key`` and ``parse_medline`` give the
same values as the general Unicode pipeline. They exist only for speed (building the venue
abbreviation index took most of a ``check`` run): any difference would change venue keys,
title comparisons and therefore results."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.normalize import text as text_mod
from citeproof.core.normalize import titles, venues

VENUES_DIR = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "data" / "venues"


def _reference_scrub(text: str) -> str:
    """The character-by-character definition of ``scrub_surrogates``."""
    return "".join("�" if "\ud800" <= ch <= "\udfff" else ch for ch in text)


def _reference_fold(text: str) -> str:
    """``fold_key`` through the general pipeline only (no ASCII shortcut)."""
    return text_mod.fixpoint(titles._fold_once, _reference_scrub(text))


def _reference_parse_medline(text: str, source: str) -> tuple[venues.AbbreviationRow, ...]:
    """``parse_medline`` normalizing every field, as it did before the field filter."""
    rows: list[venues.AbbreviationRow] = []
    record: dict[str, str] = {}

    def flush() -> None:
        title = record.get("JournalTitle", "")
        abbrevs: list[str] = []
        for name in ("IsoAbbr", "MedAbbr"):
            value = record.get(name, "")
            if value and value not in abbrevs:
                abbrevs.append(value)
        issns = tuple(
            sorted({v for v in (record.get("ISSN (Print)", ""), record.get("ISSN (Online)", "")) if v})
        )
        if title and abbrevs:
            rows.append(
                venues.AbbreviationRow(full=title, abbreviations=tuple(abbrevs), source=source, issns=issns)
            )
        record.clear()

    for line in _reference_scrub(text).splitlines():
        if line.startswith("-----"):
            flush()
            continue
        name, sep, value = line.partition(":")
        if sep:
            record[name.strip()] = " ".join(unicodedata.normalize("NFC", _reference_scrub(value)).split())
    flush()
    return tuple(rows)


# Characters on which a shortcut could go wrong: inline math, LaTeX, soft hyphen, dotted
# capital I and j-caron (casefold adds combining marks), Greek, dashes, ASCII separators
# that str.split treats as whitespace, ligatures, NBSP, and a lone surrogate.
_TRICKY = st.sampled_from(
    [
        *list("abcXYZ019 _-/.,:;()[]{}'\"&\t\n"),
        "$",
        "$\\alpha$",
        "\\",
        "\\'e",
        "­",
        "İ",
        "ǰ",
        "α",
        "Ω",
        "–",
        "—",
        "\x1c",
        "\x1f",
        "\x0b",
        "ﬁ",
        " ",
        "é",
        "\ud800",
        "\udfff",
        "한",
    ]
)
tricky_text = st.lists(_TRICKY, max_size=30).map("".join)
ascii_text = st.text(st.characters(min_codepoint=0, max_codepoint=127), max_size=80)


@pytest.mark.property
@settings(max_examples=600, deadline=None)
@given(st.one_of(ascii_text, tricky_text, st.text(max_size=40)))
def test_scrub_surrogates_equals_reference(raw: str) -> None:
    assert text_mod.scrub_surrogates(raw) == _reference_scrub(raw)


@pytest.mark.property
@settings(max_examples=600, deadline=None)
@given(st.one_of(ascii_text, tricky_text, st.text(max_size=40)))
def test_fold_key_equals_reference(raw: str) -> None:
    assert titles.fold_key(raw) == _reference_fold(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "IEEE Trans. Pattern Anal. Mach. Intell.",
        "Proc. ACM SIGPLAN-SIGACT Symp.",
        "J. Phys. A: Math./Theor.",
        "Ann. Inst. Henri Poincar\\'e",
        "$\\alpha$-Helix Res.",
        "A\x1cB\x1fC\x0bD",
        "snake_case  name",
        "",
        "   ",
        "İstanbul Univ.",
        "lone \ud800 surrogate",
    ],
)
def test_fold_key_examples_equal_reference(raw: str) -> None:
    assert titles.fold_key(raw) == _reference_fold(raw)


def test_parse_medline_field_filter_keeps_rows() -> None:
    """Fields the parser does not read are no longer normalized; the rows are unchanged."""
    sample = (
        "--------------------------------------------------------\n"
        "JrId: 1\n"
        "JournalTitle: A  Journal of Things\n"
        "MedAbbr: A J Things\n"
        "ISSN (Print): 0000-0001\n"
        "ISSN (Online): \n"
        "IsoAbbr: A. J. Things\n"
        "NlmId: 0000001\n"
        "Weird: \ud800 value\n"
        "--------------------------------------------------------\n"
        "JournalTitle: No Abbreviation Here\n"
        "--------------------------------------------------------\n"
    )
    assert venues.parse_medline(sample, "s") == _reference_parse_medline(sample, "s")
    assert len(venues.parse_medline(sample, "s")) == 1


@pytest.mark.slow
def test_packaged_venue_index_equals_reference_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real index (about 63k rows) is identical with and without the fast paths."""
    manifest = venues.parse_sources_manifest((VENUES_DIR / "SOURCES.toml").read_text(encoding="utf-8"))
    files = {f.path: (VENUES_DIR / f.path).read_text(encoding="utf-8") for f in manifest}
    fast = venues.VenueIndex.from_files(manifest, files)

    monkeypatch.setattr(text_mod, "scrub_surrogates", _reference_scrub)
    monkeypatch.setattr(titles, "scrub_surrogates", _reference_scrub)
    monkeypatch.setattr(venues, "scrub_surrogates", _reference_scrub)
    monkeypatch.setattr(venues, "fold_key", _reference_fold)
    monkeypatch.setattr(venues, "_PARSERS", {**venues._PARSERS, "nlm-medline": _reference_parse_medline})
    reference = venues.VenueIndex.from_files(manifest, files)

    assert fast.rows == reference.rows
    assert dict(fast.by_key) == dict(reference.by_key)
    assert fast.sources == reference.sources
