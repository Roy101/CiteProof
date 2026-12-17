"""config.loader.toml_key_lines: key path -> line for file:line error messages ."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from citeproof.config.loader import toml_key_lines

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "config"


def test_tables_dotted_and_quoted_keys() -> None:
    text = (
        "top = 1\n"  # 1
        "[a]\n"  # 2
        "x = 1\n"  # 3
        "b.c = 2\n"  # 4
        '"quoted.key" = 3\n'  # 5
        "'lit' = 4\n"  # 6
        '[ a . "d e" ]\n'  # 7
        "y = { p = 1, q = { r = 2 } }\n"  # 8
    )
    tomllib.loads(text)
    lines = toml_key_lines(text)
    assert lines[("top",)] == 1
    assert lines[("a",)] == 2
    assert lines[("a", "x")] == 3
    assert lines[("a", "b")] == 4
    assert lines[("a", "b", "c")] == 4
    assert lines[("a", "quoted.key")] == 5
    assert lines[("a", "lit")] == 6
    assert lines[("a", "d e")] == 7
    assert lines[("a", "d e", "y", "p")] == 8
    assert lines[("a", "d e", "y", "q", "r")] == 8


def test_multiline_strings_and_arrays_do_not_confuse_the_scanner() -> None:
    text = (
        'a = """\n'  # 1
        "fake = 1\n"  # 2
        '[not.a.table] \\""" still "" in\n'  # 3
        '"""\n'  # 4
        "b = '''\n"  # 5
        "[nope]\n"  # 6
        "'''\n"  # 7
        "arr = [\n"  # 8
        "  1, # comment = 2\n"  # 9
        '  "x = [y]",\n'  # 10
        "  { k = 1 },\n"  # 11
        "]\n"  # 12
        "# [commented]\n"  # 13
        "c = 'x#y' # trailing\n"  # 14
        "[[arr_t]]\n"  # 15
        "d = 1\n"  # 16
        'e = "esc\\"aped = 1"\n'  # 17
    )
    data = tomllib.loads(text)
    assert set(data) == {"a", "b", "arr", "c", "arr_t"}
    lines = toml_key_lines(text)
    assert lines[("a",)] == 1
    assert lines[("b",)] == 5
    assert lines[("arr",)] == 8
    assert lines[("c",)] == 14
    assert lines[("arr_t",)] == 15
    assert lines[("arr_t", "d")] == 16
    assert lines[("arr_t", "e")] == 17
    for bogus in (("fake",), ("not",), ("nope",), ("commented",), ("comment",)):
        assert bogus not in lines


def test_crlf_and_unicode_escapes() -> None:
    text = '[s]\r\n"\\u00e9t\\u00e9" = 1\r\nz = 2\r\n'
    tomllib.loads(text)
    lines = toml_key_lines(text)
    assert lines[("s", "été")] == 2
    assert lines[("s", "z")] == 3


@pytest.mark.parametrize(
    "name", sorted(p.name for p in FIXTURES.glob("*.toml") if p.name != "invalid_syntax.toml")
)
def test_every_fixture_key_is_located(name: str) -> None:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    data = tomllib.loads(text)
    lines = toml_key_lines(text)

    def paths(d: dict[str, object], prefix: tuple[str, ...]) -> list[tuple[str, ...]]:
        out = []
        for k, v in d.items():
            out.append((*prefix, k))
            if isinstance(v, dict):
                out.extend(paths(v, (*prefix, k)))
        return out

    for p in paths(data, ()):
        assert p in lines, p
        # the reported line mentions the last key segment
        assert p[-1] in text.splitlines()[lines[p] - 1] or any(
            seg in text.splitlines()[lines[p] - 1] for seg in p
        )
