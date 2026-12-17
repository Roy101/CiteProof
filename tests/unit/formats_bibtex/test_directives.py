"""Inline suppression directive grammar (RULE_SPECIFICATION.md section 11)."""

from __future__ import annotations

import pytest

from citeproof.formats.bibtex.directives import parse_directive_line, scan_directives


@pytest.mark.parametrize(
    ("line", "rules", "just"),
    [
        ("% citeproof-disable-next-entry CP-META-003 -- ok", ("CP-META-003",), "ok"),
        (
            "citeproof-disable-next-entry CP-META-003,CP-STYLE-001 -- a -- b",
            ("CP-META-003", "CP-STYLE-001"),
            "a -- b",
        ),
        ("  %%  citeproof-disable-next-entry  cp-syn-001 , CP-SYN-001  --  x  ", ("CP-SYN-001",), "x"),
        ("% citeproof-disable-next-entry CP-SYN-015", ("CP-SYN-015",), None),
        ("% citeproof-disable-next-entry CP-SYN-015 --", ("CP-SYN-015",), None),
        ("% citeproof-disable-next-entry CP-SYN-015 --   ", ("CP-SYN-015",), None),
    ],
)
def test_parse_valid_directives(line: str, rules: tuple[str, ...], just: str | None) -> None:
    d = parse_directive_line(line)
    assert d is not None
    assert (d.rule_ids, d.justification) == (rules, just)
    assert line[d.start : d.end].lstrip("%").lstrip().startswith("citeproof-disable-next-entry")
    assert d.end == len(line.rstrip())


@pytest.mark.parametrize(
    "line",
    [
        "% citeproof-disable-next-entry",
        "% citeproof-disable-next-entry -- no rules",
        "% citeproof-disable-next-entry CP-META-3 -- bad id",
        "% citeproof-disable-next-entry CP-META-003,,CP-SYN-001 -- empty item",
        "% citeproof-disable-next-entryCP-META-003 -- glued",
        "% please citeproof-disable-next-entry CP-META-003 -- not at line start",
        "@comment{citeproof-disable-next-entry CP-SYN-012 -- in a block}",
    ],
)
def test_parse_rejects_non_directives(line: str) -> None:
    assert parse_directive_line(line) is None


def test_require_percent_for_tex_and_bbl() -> None:
    assert parse_directive_line("citeproof-disable-next-entry CP-SYN-001 -- x", require_percent=True) is None
    assert parse_directive_line("% citeproof-disable-next-entry CP-SYN-001 -- x", require_percent=True)


def test_scan_offsets_and_crlf() -> None:
    text = "x\r\n  % citeproof-disable-next-entry CP-SYN-001 -- why\r\nnext\n% citeproof-disable-next-entry CP-SYN-002"
    found = scan_directives(text)
    assert [(d.rule_ids, d.justification) for d in found] == [
        (("CP-SYN-001",), "why"),
        (("CP-SYN-002",), None),
    ]
    assert text[found[0].start : found[0].end] == "% citeproof-disable-next-entry CP-SYN-001 -- why"
    assert text[found[1].start : found[1].end] == "% citeproof-disable-next-entry CP-SYN-002"
    assert scan_directives("no directives here") == ()
