"""The LaTeX citation scanner: command families, arguments, exclusions, locations, authors."""

from __future__ import annotations

import pytest

from citeproof.formats.latex.scanner import (
    BIBLATEX_COMMANDS,
    CITE_SIGNATURES,
    MULTICITE_COMMANDS,
    NATBIB_COMMANDS,
    VOLCITE_COMMANDS,
    WITHHELD_ARG,
    ScanError,
    TexScan,
    match_delimited,
    safe_arg,
    scan_project,
    scan_tex,
    skip_space,
    split_keys,
)
from citeproof.model.enums import CitationVia, ProvenanceKind
from tests.unit.formats_latex.corpus import load


def keys(src: str | bytes) -> tuple[str, ...]:
    return scan_tex(src).cited_keys()


def codes(sc: TexScan) -> list[str]:
    return [d.code for d in sc.diagnostics]


# -- command families ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted({*NATBIB_COMMANDS, *BIBLATEX_COMMANDS}))
def test_every_standard_command_is_recognised(name: str) -> None:
    sc = scan_tex(f"x \\{name}[pre][post]{{k1, k2}} y")
    assert sc.cited_keys() == ("k1", "k2")
    [cmd] = sc.commands
    assert cmd.name == name
    assert (cmd.prenote, cmd.postnote) == ("pre", "post")
    assert not sc.diagnostics


@pytest.mark.parametrize("name", MULTICITE_COMMANDS)
def test_every_multicite_command_reads_all_key_lists(name: str) -> None:
    sc = scan_tex(f"\\{name}(gpre)(gpost)[a][b]{{k1}}[c]{{k2,k3}}{{k4}} after {{not a key}}")
    assert sc.cited_keys() == ("k1", "k2", "k3", "k4")
    [cmd] = sc.commands
    assert [tuple(k.key for k in g) for g in cmd.key_groups] == [("k1",), ("k2", "k3"), ("k4",)]
    assert (cmd.prenote, cmd.postnote) == ("gpre", "gpost")


@pytest.mark.parametrize("name", VOLCITE_COMMANDS)
def test_every_volcite_command(name: str) -> None:
    sc = scan_tex(f"\\{name}[see]{{3}}[45--47]{{vkey}}")
    [cmd] = sc.commands
    assert cmd.key_names == ("vkey",)
    assert (cmd.prenote, cmd.postnote) == ("see", "45--47")


def test_field_and_alias_commands() -> None:
    sc = scan_tex("\\citefield[p][q]{fk}[fmt]{title} \\defcitealias{ak}{Paper~I} \\citetalias{ak}")
    assert sc.cited_keys() == ("fk", "ak")
    alias = next(c for c in sc.commands if c.name == "defcitealias")
    assert not alias.writes_citation
    assert alias.key_names == ("ak",)


def test_signature_table_covers_the_families() -> None:
    assert CITE_SIGNATURES["cite"].kind == "std"
    assert CITE_SIGNATURES["textcites"].kind == "multi"
    assert CITE_SIGNATURES["volcite"].kind == "vol"
    assert CITE_SIGNATURES["defcitealias"].writes_citation is False


def test_star_forms() -> None:
    sc = scan_tex("\\citet*{a} \\citep *{b} \\cite{c}")
    assert [c.star for c in sc.commands] == [True, True, False]
    assert sc.cited_keys() == ("a", "b", "c")


def test_nocite_all() -> None:
    sc = scan_tex("\\nocite{*}")
    assert sc.cited_keys() == ("*",)
    [occ] = sc.occurrences()
    assert occ.keys == ("*",)


def test_extra_cite_macros() -> None:
    assert keys("\\mycustomcite{a}") == ()
    sc = scan_tex("\\mycustomcite[p]{a,b}", extra_cite_macros={"mycustomcite": "std"})
    assert sc.cited_keys() == ("a", "b")


# -- multi-key lists and notes -------------------------------------------------------------------


def test_multi_key_list_with_spacing_comments_and_line_breaks() -> None:
    src = "\\cite{alpha,%\n      beta ,\n\tgamma , }"
    sc = scan_tex(src)
    assert sc.cited_keys() == ("alpha", "beta", "gamma")
    for k in sc.commands[0].keys:
        assert src[k.start : k.end] == k.key


def test_one_optional_argument_is_the_postnote() -> None:
    [cmd] = scan_tex("\\citep[p.~3]{a}").commands
    assert (cmd.prenote, cmd.postnote) == (None, "p.~3")


def test_two_optional_arguments_are_pre_and_post() -> None:
    [cmd] = scan_tex("\\parencite[see][]{a}").commands
    assert (cmd.prenote, cmd.postnote) == ("see", "")
    [occ] = scan_tex("\\parencite[see][]{a}").occurrences()
    assert occ.prenote == "see"
    assert occ.postnote is None


def test_bracket_inside_braces_does_not_close_the_note() -> None:
    [cmd] = scan_tex("\\cite[{see [3]}]{a}").commands
    assert cmd.postnote == "{see [3]}"
    assert cmd.key_names == ("a",)


def test_citation_nested_in_a_note_is_its_own_command() -> None:
    sc = scan_tex("\\citep[see also \\citealp{inner}]{outer}")
    assert [c.name for c in sc.citations] == ["citep", "citealp"]
    assert sc.cited_keys() == ("outer", "inner")


def test_keys_with_punctuation() -> None:
    assert keys("\\cite{Smith:2020a, doe-2019_x, ab.cd/ef}") == ("Smith:2020a", "doe-2019_x", "ab.cd/ef")


# -- exclusions ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "src",
    [
        "% \\cite{x}",
        "text % trailing \\cite{x}",
        "\\verb|\\cite{x}|",
        "\\verb*+\\cite{x}+",
        "\\lstinline{\\cite{x}}",
        "\\url{http://e.org/\\cite{x}}",
        "\\begin{verbatim}\n\\cite{x}\n\\end{verbatim}",
        "\\begin{verbatim*}\n\\cite{x}\n\\end{verbatim*}",
        "\\begin{lstlisting}\n\\cite{x}\n\\end{lstlisting}",
        "\\begin{minted}{python}\n\\cite{x}\n\\end{minted}",
        "\\begin{comment}\n\\cite{x}\n\\end{comment}",
        "\\begin{filecontents}{a.bib}\n\\cite{x}\n\\end{filecontents}",
        "\\iffalse\n\\cite{x}\n\\fi",
        "\\iffalse \\ifx a b \\cite{x} \\fi \\cite{x} \\fi",
        "\\newcommand{\\foo}{\\cite{#1}}",
    ],
)
def test_excluded_regions(src: str) -> None:
    sc = scan_tex(src + "\n\\cite{real}")
    assert sc.cited_keys() == ("real",)


def test_escaped_percent_does_not_start_a_comment() -> None:
    assert keys("50\\% done \\cite{a}") == ("a",)


def test_newif_conditionals_nest_inside_iffalse() -> None:
    src = "\\newif\\ifdraft\n\\iffalse \\ifdraft \\cite{x} \\fi \\cite{y} \\fi \\cite{z}"
    assert keys(src) == ("z",)


def test_disabled_and_definition_commands_are_reported_but_not_cited() -> None:
    sc = scan_tex("\\iffalse \\cite{off} \\fi \\def\\x{\\cite{inside}}")
    statuses = {c.key_names: c.status for c in sc.commands}
    assert statuses[("off",)] == "disabled"
    assert statuses[("inside",)] == "definition"
    assert sc.citations == ()


def test_href_url_is_verbatim_but_text_is_scanned() -> None:
    assert keys("\\href{http://x/\\cite{no}}{see \\cite{yes}}") == ("yes",)


def test_user_declared_verbatim_environment() -> None:
    src = "\\lstnewenvironment{code}{}{}\n\\begin{code}\n\\cite{x}\n\\end{code}\n\\cite{y}"
    assert keys(src) == ("y",)


# -- wrappers -----------------------------------------------------------------------------------


def test_newcommand_wrapper_with_key_argument() -> None:
    sc = scan_tex("\\newcommand{\\mycite}[2][]{\\citep[#1]{#2}}\n\\mycite[p.~2]{k1,k2} \\mycite{k3}")
    assert sc.cited_keys() == ("k1", "k2", "k3")
    [w] = sc.wrappers
    assert (w.name, w.target, w.argspec, w.key_arg) == ("mycite", "citep", ("o", "m"), 2)
    assert "tex.macro_cite_command" in codes(sc)


def test_wrapper_with_fixed_keys() -> None:
    sc = scan_tex("\\newcommand\\seminal{\\cite{iota}}\nSee \\seminal{} and \\seminal.")
    assert sc.cited_keys() == ("iota", "iota")


def test_def_wrapper() -> None:
    assert keys("\\def\\pc#1{\\parencite{#1}}\n\\pc{a}") == ("a",)


def test_footcite_wrapper_is_in_footnote_context() -> None:
    sc = scan_tex("\\newcommand{\\fc}[1]{\\footcite{#1}}\n\\fc{a}")
    assert sc.citations[0].context == "footnote"


def test_unknown_cite_like_command_is_diagnosed_once() -> None:
    sc = scan_tex("\\weirdcite{a} \\weirdcite{b} \\citestyle{x}")
    assert sc.cited_keys() == ()
    assert codes(sc) == ["tex.unknown_cite_command"]


# -- contexts -----------------------------------------------------------------------------------


def test_contexts() -> None:
    src = (
        "\\section{Intro \\cite{h}}\n"
        "Body \\cite{b}\\footnote{note \\cite{f}}\n"
        "\\begin{figure}\\caption{cap \\cite{c}}\\end{figure}\n"
        "\\begin{table}\\begin{tabular}{l}\\cite{t}\\end{tabular}\\end{table}\n"
        "\\footcite{fc}\n"
    )
    ctx = {c.key_names[0]: c.context for c in scan_tex(src).citations}
    assert ctx == {
        "h": "heading",
        "b": "body",
        "f": "footnote",
        "c": "caption",
        "t": "table",
        "fc": "footnote",
    }


# -- locations ----------------------------------------------------------------------------------


def test_locations_are_code_points_and_bytes() -> None:
    src = "é€ \\cite{k}\nZ \\citep{😀k}"
    sc = scan_tex(src.encode("utf-8"), path="a.tex")
    first, second = sc.occurrences()
    assert (first.location.line, first.location.column) == (1, 4)
    assert first.location.byte_start == len("é€ ".encode())
    assert (first.location.end_line, first.location.end_column) == (1, 4 + len("\\cite{k}"))
    assert (second.location.line, second.location.column) == (2, 3)
    assert second.keys == ("😀k",)
    start, end = second.location.byte_start, second.location.byte_end
    assert start is not None and end is not None
    assert end - start == len("\\citep{😀k}".encode())
    assert first.location.path == "a.tex"
    assert first.via is CitationVia.LATEX_COMMAND


def test_crlf_lines() -> None:
    sc = scan_tex(b"a\r\nb \\cite{x}\r\n")
    [occ] = sc.occurrences()
    assert (occ.location.line, occ.location.column) == (2, 3)


def test_occurrence_ids_are_stable_and_consecutive() -> None:
    data = b"\\cite{a} \\cite{b}"
    one = scan_tex(data).occurrences(first_ordinal=5)
    two = scan_tex(data).occurrences(first_ordinal=5)
    assert one == two
    assert [o.occurrence_id.split(":")[1] for o in one] == ["c5", "c6"]


def test_artifact_id_defaults_to_sha256() -> None:
    import hashlib

    data = b"\\cite{a}"
    assert scan_tex(data).artifact_id == hashlib.sha256(data).hexdigest()


def test_latin1_fallback() -> None:
    sc = scan_tex("caf\xe9 \\cite{k}".encode("latin-1"))
    assert sc.cited_keys() == ("k",)
    assert sc.encoding == "latin-1"
    assert codes(sc) == ["tex.encoding_fallback"]
    assert sc.occurrences()[0].location.byte_start == 5


# -- malformed input gives diagnostics, not exceptions ------------------------------------------


@pytest.mark.parametrize(
    ("src", "code"),
    [
        ("\\cite{a", "tex.malformed_cite_command"),
        ("\\cite[a]", "tex.malformed_cite_command"),
        ("\\cite{}", "tex.malformed_cite_command"),
        ("\\cite[unclosed{a}", "tex.malformed_cite_command"),
        ("}} \\cite{a}", "tex.unbalanced_braces"),
        ("{{ \\cite{a}", "tex.unbalanced_braces"),
        ("\\begin{verbatim} \\cite{a}", "tex.unterminated_environment"),
        ("\\cites", "tex.malformed_cite_command"),
    ],
)
def test_malformed_inputs(src: str, code: str) -> None:
    sc = scan_tex(src)
    assert code in codes(sc)
    for d in sc.diagnostics:
        assert d.location is not None and d.location.line is not None


def test_unbalanced_brace_keeps_later_citations() -> None:
    sc = scan_tex("\\textbf{open \\cite{a}\n\n\\cite{b}")
    assert sc.cited_keys() == ("a", "b")
    assert "tex.unbalanced_braces" in codes(sc)


def test_garbage_never_raises() -> None:
    for src in ["\\", "{", "}", "\\cite", "\\verb", "\\verb|", "\\begin{", "\\iffalse", "\\newcommand{", "%"]:
        scan_tex(src)
        scan_tex(src.encode())


# -- \author ------------------------------------------------------------------------------------


def test_author_with_thanks_and_affiliation() -> None:
    sc = scan_tex("\\author{Ada Writer\\thanks{Uni} \\and Ben Author\\\\ Second Institute}")
    assert [(p.given, p.family) for p in sc.authors] == [("Ada", "Writer"), ("Ben", "Author")]
    prov = sc.author_provenance()
    assert prov is not None and prov.kind is ProvenanceKind.INPUT
    assert prov.location is not None and prov.location.line == 1


def test_author_comma_list_and_latex_accents() -> None:
    sc = scan_tex("\\author{Jos\\'e Garc\\'{\\i}a, M\\\"uller, Hans and Zo\\\"e Li}")
    families = [p.family for p in sc.authors]
    assert "García" in families
    assert "Li" in families


def test_ieee_author_blocks() -> None:
    src = (
        "\\author{\\IEEEauthorblockN{Alice Smith}\\IEEEauthorblockA{Dept, Uni}"
        "\\and\\IEEEauthorblockN{Bob Jones}\\IEEEauthorblockA{Lab}}"
    )
    assert [p.family for p in scan_tex(src).authors] == ["Smith", "Jones"]


def test_author_in_comment_is_ignored_and_none_means_no_provenance() -> None:
    sc = scan_tex("% \\author{Nobody Here}\n\\cite{a}")
    assert sc.authors == ()
    assert sc.author_provenance() is None


def test_corpus_authors() -> None:
    sc = scan_tex(load("corpus/biblatex_biber")["main.tex"])
    assert [(p.given, p.family) for p in sc.authors] == [("Carla", "Doe"), ("Dan", "Roe")]


# -- thebibliography and suppression directives -------------------------------------------------


def test_bibitems_and_directive_target() -> None:
    sc = scan_tex(load("corpus/thebibliography_manual")["main.tex"], path="main.tex")
    assert [(b.key, b.label) for b in sc.bibitems] == [("knuth84", "Knuth(1984)"), ("lamport94", None)]
    assert sc.bibitems[1].raw.startswith("L.~Lamport")
    [d] = sc.directives
    assert d.target_key == "knuth84"
    assert d.directive.rule_ids == ("CP-META-003",)
    assert d.directive.justification == "Title follows the printed edition."
    assert d.directive.location is not None and d.directive.location.line == 5


def test_directive_requires_a_comment() -> None:
    src = (
        "\\begin{thebibliography}{1}\n"
        "citeproof-disable-next-entry CP-META-003 -- not a comment\n"
        "\\bibitem{a} A.\n"
        "\\end{thebibliography}"
    )
    assert scan_tex(src).directives == ()


def test_directive_inside_verbatim_is_ignored() -> None:
    src = "\\begin{verbatim}\n% citeproof-disable-next-entry CP-META-003 -- x\n\\end{verbatim}\n"
    assert scan_tex(src).directives == ()


def test_directive_without_following_item() -> None:
    [d] = scan_tex("% citeproof-disable-next-entry CP-META-003\n").directives
    assert d.target_key is None
    assert d.directive.justification is None


# -- packages, resources, styles ----------------------------------------------------------------


def test_packages_resources_and_styles() -> None:
    src = (
        "\\usepackage[backend=bibtex, % comment\n style=numeric]{biblatex}\n"
        "\\usepackage{a,b}\n\\addbibresource[location=local]{refs.bib}\n"
        "\\bibliographystyle{plain}\\bibliographystyle{abbrvnat}\\bibliography{x, y}"
    )
    sc = scan_tex(src)
    pkg = sc.package("biblatex")
    assert pkg is not None and pkg.option("backend") == "bibtex" and pkg.option("style") == "numeric"
    assert sc.package("a") is not None and sc.package("b") is not None
    assert [(r.command, r.name) for r in sc.bib_resources] == [
        ("addbibresource", "refs.bib"),
        ("bibliography", "x"),
        ("bibliography", "y"),
    ]
    assert sc.bibliography_style == "abbrvnat"


# -- low-level helpers --------------------------------------------------------------------------


def test_skip_space_stops_at_paragraph_break() -> None:
    assert skip_space("  % c\n x", 0) == 7
    assert skip_space(" \n\n x", 0) == 2


def test_match_delimited() -> None:
    assert match_delimited("{a{b}c}d", 0, "{", "}") == 7
    assert match_delimited("[a{]}b]c", 0, "[", "]") == 7
    with pytest.raises(ScanError):
        match_delimited("{a", 0, "{", "}")
    with pytest.raises(ScanError):
        match_delimited("[a}]", 0, "[", "]")


def test_split_keys_rejects_braces() -> None:
    s = "{a,{b}}"
    with pytest.raises(ScanError):
        split_keys(s, 0, len(s))


# -- file text in diagnostics ---------------------------------------------------------------------


@pytest.mark.parametrize("text", ["/etc/passwd/x", "0x12345678ab", "a" * 500])
def test_safe_arg(text: str) -> None:
    out = safe_arg(text)
    assert out == WITHHELD_ARG or (len(out) <= 120 and out.endswith("..."))


def test_safe_arg_keeps_ordinary_text() -> None:
    assert safe_arg("chapters/one") == "chapters/one"


def test_hostile_include_target_gives_a_diagnostic_not_an_exception() -> None:
    project = scan_project("m.tex", {"m.tex": "\\input{/etc/passwd/x}\\input{0x12345678ab}"})
    assert [d.args["path"] for d in project.diagnostics] == [WITHHELD_ARG, WITHHELD_ARG]


# -- where LaTeX stops reading ------------------------------------------------------------------


def test_citations_after_end_document_are_not_cited() -> None:
    sc = scan_tex("\\begin{document}\\cite{a}\\end{document}\n\\cite{notes}\n")
    assert sc.cited_keys() == ("a",)
    assert [c.status for c in sc.commands] == ["active", "after_end"]
    assert sc.ends_document and sc.read_end is not None


def test_endinput_finishes_the_current_line() -> None:
    sc = scan_tex("\\cite{pre}\\endinput \\cite{same}\n\\cite{post}\n")
    assert sc.cited_keys() == ("pre", "same")
    assert not sc.ends_document


def test_end_document_inside_iffalse_or_comment_does_not_end_reading() -> None:
    src = "\\iffalse\\end{document}\\fi % \\end{document}\n\\cite{a}\n\\begin{verbatim}\\end{document}\\end{verbatim}\\cite{b}"
    assert keys(src) == ("a", "b")


def test_project_stops_at_end_document_and_endinput() -> None:
    files = {
        "ed.tex": "\\begin{document}\\cite{a}\\input{part}\\end{document}\n\\cite{notes}\n",
        "part.tex": "\\cite{p1}\n\\endinput\n\\cite{p2}\n",
    }
    assert scan_project("ed.tex", files).cited_keys() == ("a", "p1")


def test_end_document_in_an_included_file_ends_the_whole_document() -> None:
    files = {
        "main.tex": "\\cite{a}\\input{body}\\cite{never}\\input{more}",
        "body.tex": "\\cite{b}\\end{document}\\cite{c}",
        "more.tex": "\\cite{d}",
    }
    assert scan_project("main.tex", files).cited_keys() == ("a", "b")


def test_include_expansion_is_bounded() -> None:
    n = 30  # 2**30 expansions without a bound
    files = {f"f{i}.tex": f"\\input{{f{i + 1}}}\\input{{f{i + 1}}}" for i in range(n)}
    files[f"f{n}.tex"] = "\\cite{z}"
    proj = scan_project("f0.tex", files)
    assert [d.code for d in proj.diagnostics] == ["tex.include_limit"]
    assert len(proj.order) <= 10_000


def test_citation_order_is_bounded() -> None:
    files = {"main.tex": "\\input{a}" * 5, "a.tex": "\\cite{x}" * 10}
    proj = scan_project("main.tex", files, max_order=25)
    assert len(proj.order) == 25
    assert [d.code for d in proj.diagnostics] == ["tex.include_limit"]


# -- verbatim-like arguments and xparse wrappers --------------------------------------------------


@pytest.mark.parametrize(
    "src",
    [
        r"A \lstinline[language=TeX]{\cite{x}} B \cite{real}.",
        r"A \lstinline[language=TeX]|\cite{x}| B \cite{real}.",
        r"A \mintinline{latex}{\cite{y}} B \cite{real}.",
        r"A \mintinline{latex}|\cite{y}| B \cite{real}.",
        r"A \url {http://a/\cite{z}} B \cite{real}.",
        r"A \Verb|\cite{w}| B \cite{real}.",
        r"A \verb*|\cite{v}| B \cite{real}.",
        r"A \path{x\cite{p}} B \cite{real}.",
        r"A \path {x\cite{p}} B \cite{real}.",
    ],
)
def test_verbatim_like_arguments_hide_citations(src: str) -> None:
    assert keys(src) == ("real",)


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        (
            r"\NewDocumentCommand{\mycite}{o m}{\cite[#1]{#2}} T \mycite[p.~3]{alpha} and \mycite{beta}.",
            ("alpha", "beta"),
        ),
        (r"\NewDocumentCommand\mycite{m}{\citep{#1}} Text \mycite{gamma}.", ("gamma",)),
        (r"\DeclareDocumentCommand{\mycite}{m}{\citep{#1}} Text \mycite{gamma}.", ("gamma",)),
        (r"\RenewDocumentCommand{\mycite}{s m}{\citep{#2}} Text \mycite*{delta}.", ("delta",)),
        (r"\ProvideDocumentCommand{\fixed}{}{\citep{fixedkey}} Text \fixed.", ("fixedkey",)),
    ],
)
def test_xparse_wrappers_are_resolved(src: str, expected: tuple[str, ...]) -> None:
    sc = scan_tex(src)
    assert sc.cited_keys() == expected
    assert "tex.macro_cite_command" in codes(sc)
