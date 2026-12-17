"""Reading ``.aux`` files and writing the job ``.aux`` handed to bibtex."""

from __future__ import annotations

import pytest

from citeproof.formats.latex.auxfile import (
    BIBLATEX_CONTROL_KEY,
    NOCITE_ALL,
    build_job_aux,
    read_aux,
    read_aux_tree,
)
from citeproof.model.enums import CitationVia
from tests.unit.formats_latex.corpus import load


def test_natbib_records() -> None:
    aux = read_aux(
        b"\\relax\n\\citation{a,b}\n\\citation{c}\n"
        b"\\bibstyle{plainnat}\n\\bibdata{refs,more}\n"
        b"\\bibcite{a}{{1}{2020}{{Smith}}{{Smith and Doe}}}\n\\bibcite{b}{2}\n",
        path="main.aux",
    )
    assert aux.cited_keys() == ("a", "b", "c")
    assert aux.bibstyle == "plainnat"
    assert aux.bibdata == ("refs", "more")
    assert aux.labels() == {"a": "1", "b": "2"}
    assert aux.bibcites[0].fields == ("1", "2020", "Smith", "Smith and Doe")
    assert not aux.biblatex
    assert aux.diagnostics == ()
    occ = aux.occurrences()
    assert [o.keys for o in occ] == [("a", "b"), ("c",)]
    assert occ[0].via is CitationVia.AUX
    assert occ[1].location.line == 3


def test_commands_inside_groups_are_ignored() -> None:
    aux = read_aux(
        b"\\@writefile{lof}{\\contentsline{figure}{\\citation{no}}}\n\\citation{yes}\n\\bibdata{r}"
    )
    assert aux.cited_keys() == ("yes",)


def test_comment_lines_are_ignored() -> None:
    assert read_aux(b"% \\citation{no}\n\\citation{yes}\\bibdata{r}").cited_keys() == ("yes",)


def test_nocite_all() -> None:
    assert read_aux(b"\\citation{*}\\bibdata{r}").cited_keys() == (NOCITE_ALL,)


def test_biblatex_records_are_authoritative() -> None:
    aux = read_aux(
        b"\\abx@aux@refcontext{nty/global//global/global}\n"
        b"\\citation{biblatex-control}\n\\abx@aux@cite{0}{x}\n\\abx@aux@segm{0}{0}{x}\n"
        b"\\citation{x}\n\\abx@aux@cite{y}\n\\abx@aux@nociteall\n"
        b"\\bibdata{main-blx,refs}\n\\bibstyle{biblatex}\n"
    )
    assert aux.biblatex
    assert aux.cited_keys() == ("x", "y", "*")
    assert aux.citations[1].refsection == 0
    assert aux.citations[3].refsection is None
    assert BIBLATEX_CONTROL_KEY not in aux.cited_keys()


@pytest.mark.parametrize(
    "data",
    [b"\\citation{a", b"\\citation a", b"\\bibcite{a}", b"\\bibstyle", b"\\bibdata{", b"\\abx@aux@cite{}{}"],
)
def test_malformed_commands_give_diagnostics(data: bytes) -> None:
    aux = read_aux(data)
    assert "aux.malformed_command" in [d.code for d in aux.diagnostics]


def test_multiple_bibstyles() -> None:
    aux = read_aux(b"\\citation{a}\\bibstyle{plain}\\bibstyle{alpha}\\bibdata{r}")
    assert aux.bibstyle == "plain"
    [d] = aux.diagnostics
    assert d.code == "aux.multiple_bibstyle" and d.args == {"style": "plain"}


def test_no_bibdata() -> None:
    assert [d.code for d in read_aux(b"\\citation{a}\\bibstyle{plain}").diagnostics] == ["aux.no_bibdata"]
    # A hand-written thebibliography has \bibcite but no \bibstyle and needs no database.
    assert read_aux(b"\\citation{a}\\bibcite{a}{1}").diagnostics == ()


def test_garbage_never_raises() -> None:
    for data in [b"", b"\\", b"{", b"}}}", b"\\citation", "\\citation{é}".encode(), b"\xff\xfe\\citation{a}"]:
        read_aux(data)


def test_latin1_aux() -> None:
    aux = read_aux("\\citation{caf\xe9}\\bibdata{r}".encode("latin-1"))
    assert aux.cited_keys() == ("caf\xe9",)


def test_tree_follows_at_input_in_place() -> None:
    files = {
        "main.aux": b"\\citation{a}\n\\@input{ch/one.aux}\n\\citation{c}\n\\bibstyle{plain}\\bibdata{r}",
        "ch/one.aux": b"\\citation{b}\n",
    }
    tree = read_aux_tree("main.aux", files)
    assert tree.cited_keys() == ("a", "b", "c")
    assert tree.diagnostics == ()
    assert all(f.diagnostics == () for f in tree.files)
    assert tree.bibstyle == "plain"
    assert tree.bibdata == ("r",)
    assert tree.file("ch/one.aux") is not None


def test_tree_missing_include_and_escape() -> None:
    files = {"main.aux": b"\\@input{gone.aux}\\@input{../x.aux}\\citation{a}\\bibdata{r}"}
    tree = read_aux_tree("main.aux", files)
    assert tree.cited_keys() == ("a",)
    assert [d.code for d in tree.diagnostics] == ["aux.unreadable_include"] * 2


def test_tree_cycle_terminates() -> None:
    files = {"main.aux": b"\\@input{a.aux}\\bibdata{r}", "a.aux": b"\\citation{k}\\@input{main.aux}"}
    assert read_aux_tree("main.aux", files).cited_keys() == ("k",)


def test_tree_no_bibdata_is_judged_on_the_main_file() -> None:
    files = {"main.aux": b"\\@input{a.aux}\\bibstyle{plain}", "a.aux": b"\\citation{k}"}
    tree = read_aux_tree("main.aux", files)
    assert [d.code for d in tree.diagnostics] == ["aux.no_bibdata"]
    assert tree.file("a.aux") is not None and tree.file("a.aux").diagnostics == ()  # type: ignore[union-attr]


def test_tree_biblatex_skips_plain_citation_lines() -> None:
    files = load("corpus/biblatex_bibtex")
    tree = read_aux_tree("main.aux", files)
    assert tree.biblatex
    assert BIBLATEX_CONTROL_KEY not in tree.cited_keys()


def test_tree_unknown_main() -> None:
    with pytest.raises(KeyError):
        read_aux_tree("x.aux", {})


# -- writing ------------------------------------------------------------------------------------


def test_build_job_aux() -> None:
    data = build_job_aux(["b", "a", "*"])
    assert (
        data == b"\\relax\n\\citation{b}\n\\citation{a}\n\\citation{*}\n\\bibstyle{style}\n\\bibdata{refs}\n"
    )
    assert read_aux(data).cited_keys() == ("b", "a", "*")


@pytest.mark.parametrize("key", ["a,b", "a}b", "a b", "a\\b", "a%b", "", "a#1", "a~b"])
def test_build_job_aux_rejects_unsafe_keys(key: str) -> None:
    with pytest.raises(ValueError, match="cannot be written"):
        build_job_aux([key])


@pytest.mark.parametrize(
    ("style", "database"), [("../x", "refs"), ("plain", "/etc/x"), ("a..b", "r"), ("", "r")]
)
def test_build_job_aux_rejects_paths(style: str, database: str) -> None:
    with pytest.raises(ValueError, match="plain base names"):
        build_job_aux(["a"], style=style, database=database)


def test_hostile_text_in_diagnostics_is_withheld() -> None:
    aux = read_aux(b"\\citation{a}\\bibstyle{/etc/x/y}\\bibstyle{b}\\bibdata{r}")
    assert aux.diagnostics[0].args == {"style": "(withheld)"}
    tree = read_aux_tree("m.aux", {"m.aux": b"\\@input{/etc/x/y.aux}\\bibdata{r}"})
    assert tree.diagnostics[0].args == {"path": "(withheld)"}
