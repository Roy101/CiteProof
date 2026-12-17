"""Multi-file LaTeX projects and the agreement check between the two scanner front ends."""

from __future__ import annotations

import pytest

from citeproof.formats.latex import scanner
from citeproof.formats.latex.scanner import scan_project, scan_tex
from tests.unit.formats_latex.corpus import load


def test_includes_are_spliced_in_document_order() -> None:
    files = {
        "main.tex": b"\\cite{a}\n\\input{sec/one}\n\\cite{b}\n\\include{two}\n\\input three\n\\cite{c}",
        "sec/one.tex": b"\\cite{one}",
        "two.tex": b"\\cite{two}",
        "three.tex": b"\\cite{three}",
    }
    project = scan_project("main.tex", files)
    assert project.cited_keys() == ("a", "one", "b", "two", "three", "c")
    assert project.diagnostics == ()
    assert [s.path for s in project.scans] == ["main.tex", "sec/one.tex", "three.tex", "two.tex"]


def test_input_without_extension_falls_back_to_the_bare_name() -> None:
    files = {"main.tex": b"\\input{body.inc}", "body.inc": b"\\cite{x}"}
    assert scan_project("main.tex", files).cited_keys() == ("x",)


def test_import_and_subimport_change_the_base_directory() -> None:
    files = {
        "main.tex": b"\\import{parts/}{p1}",
        "parts/p1.tex": b"\\cite{p1}\\subimport{sub/}{p2}\\input{rel}",
        "parts/sub/p2.tex": b"\\cite{p2}",
        "parts/rel.tex": b"\\cite{rel}",
    }
    assert scan_project("main.tex", files).cited_keys() == ("p1", "p2", "rel")


def test_subfile_is_relative_to_the_including_file() -> None:
    files = {"main.tex": b"\\input{ch/c}", "ch/c.tex": b"\\subfile{s}", "ch/s.tex": b"\\cite{s}"}
    assert scan_project("main.tex", files).cited_keys() == ("s",)


def test_file_included_twice_contributes_twice() -> None:
    files = {"main.tex": b"\\input{x}\\input{x}", "x.tex": b"\\cite{k}"}
    assert scan_project("main.tex", files).cited_keys() == ("k", "k")


def test_missing_include_and_escape_attempts() -> None:
    files = {"main.tex": b"\\input{missing}\\input{../../etc/passwd}\\input{/etc/passwd}\\cite{a}"}
    project = scan_project("main.tex", files)
    assert project.cited_keys() == ("a",)
    assert [d.code for d in project.diagnostics] == ["tex.unreadable_include"] * 3


def test_include_cycle() -> None:
    files = {"main.tex": b"\\input{a}", "a.tex": b"\\cite{a}\\input{main}"}
    project = scan_project("main.tex", files)
    assert project.cited_keys() == ("a",)
    assert [d.code for d in project.diagnostics] == ["tex.include_cycle"]


def test_include_in_comment_or_iffalse_is_not_followed() -> None:
    files = {"main.tex": b"% \\input{x}\n\\iffalse\\input{x}\\fi", "x.tex": b"\\cite{k}"}
    assert scan_project("main.tex", files).cited_keys() == ()


def test_unknown_main_raises_key_error() -> None:
    with pytest.raises(KeyError):
        scan_project("nope.tex", {})


def test_corpus_includes_project() -> None:
    files = load("corpus/includes")
    project = scan_project("main.tex", files)
    assert len(project.scans) == 4
    assert project.cited_keys()


def test_parser_failure_falls_back_with_a_diagnostic(monkeypatch: pytest.MonkeyPatch) -> None:
    src = load("corpus/natbib_numbers")["main.tex"]
    expected = scan_tex(src).cited_keys()
    monkeypatch.setattr(scanner, "_parser_positions", lambda *_a, **_k: None)
    sc = scan_tex(src)
    assert sc.cited_keys() == expected
    assert "tex.scanner_disagreement" in [d.code for d in sc.diagnostics]


def test_command_seen_by_one_front_end_only_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    src = "\\cite{a} \\cite{b}"
    monkeypatch.setattr(scanner, "_parser_positions", lambda *_a, **_k: [0])
    sc = scan_tex(src)
    assert sc.cited_keys() == ("a", "b")
    [d] = sc.diagnostics
    assert d.code == "tex.scanner_disagreement"
    assert "fallback scanner" in d.args["detail"]


def test_front_ends_agree_on_the_corpus() -> None:
    for directory in ("corpus/natbib_numbers", "corpus/biblatex_biber", "arxiv/2403.03680"):
        files = load(directory)
        for path, data in files.items():
            if path.endswith(".tex"):
                sc = scan_tex(data)
                assert "tex.scanner_disagreement" not in [d.code for d in sc.diagnostics], path
