r"""Key migration on LaTeX sources: the edge cases of research note 11 section 6.4 and more."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import pathlib
import shutil
import subprocess

import pytest

from citeproof.core.diagnostics import diagnostic, render
from citeproof.formats.latex import keymigrate
from citeproof.formats.latex.keymigrate import (
    KeyMap,
    build_key_map,
    combined_diff,
    migrate_files,
    migrate_tex,
    unified_diff,
    verify_preserved,
)
from citeproof.formats.latex.scanner import TexScan, scan_tex

FIXTURES = pathlib.Path(__file__).resolve().parents[2] / "fixtures" / "keymigrate"
UPPER = build_key_map({"a": "A", "b": "B", "c": "C"}, "biber_exact")


def _run(src: str, km: KeyMap = UPPER, **kw: object) -> str:
    m = migrate_tex(src.encode("utf-8"), km, **kw)  # type: ignore[arg-type]
    assert verify_preserved(m.original, m.migrated, m.edits)
    return m.migrated.decode("utf-8")


def _codes(src: str | bytes, km: KeyMap = UPPER, **kw: object) -> list[str]:
    data = src if isinstance(src, bytes) else src.encode("utf-8")
    return [d.code for d in migrate_tex(data, km, **kw).diagnostics]  # type: ignore[arg-type]


# -- the sample manuscript (golden) ----------------------------------------------------------------


def _sample() -> tuple[bytes, KeyMap]:
    data = (FIXTURES / "sample.tex").read_bytes()
    km = build_key_map(json.loads((FIXTURES / "map.json").read_text(encoding="utf-8")))
    return data, km


def test_sample_matches_golden_output_and_diff() -> None:
    data, km = _sample()
    m = migrate_tex(data, km, path="sample.tex")
    assert m.migrated == (FIXTURES / "sample.expected.tex").read_bytes()
    assert m.diff == (FIXTURES / "sample.expected.diff").read_text(encoding="utf-8")
    assert m.renamed() == (
        ("He2015resnet", "he2015deep_arxiv", 2),
        ("HeZRS16", "he2016deep", 14),
        ("beethovenL", "vanbeethoven", 1),
    )
    assert m.changed


def test_sample_leaves_comments_verbatim_and_other_keys_alone() -> None:
    data, km = _sample()
    out = migrate_tex(data, km).migrated.decode("utf-8")
    assert "% Old key in a comment: \\cite{he2016deep} must NOT change" in out
    assert "% trailing \\citep{HeZRS16}" in out
    assert "\\verb|\\cite{HeZRS16}|" in out
    assert "\\lstinline|\\cite{HeZRS16}|" in out
    assert out.count("\\cite{HeZRS16}\n") == 3  # verbatim, lstlisting, minted bodies
    assert "\\cite {HeZRS16x}" in out
    assert "\\nocite{*}" in out
    # comment, \verb, three environments, \lstinline and the different key HeZRS16x
    assert out.count("HeZRS16") == 7


def test_sample_diff_applies_with_patch(tmp_path: pathlib.Path) -> None:
    patch = shutil.which("patch")
    if not patch:
        pytest.skip("patch(1) is not installed")
    data, km = _sample()
    m = migrate_tex(data, km, path="sample.tex")
    (tmp_path / "sample.tex").write_bytes(data)
    (tmp_path / "x.diff").write_text(m.diff, encoding="utf-8")
    subprocess.run([patch, "-p1", "-s", "-i", "x.diff"], cwd=tmp_path, check=True)
    assert (tmp_path / "sample.tex").read_bytes() == m.migrated


def test_repeat_after_merge_is_reported() -> None:
    data, km = _sample()
    m = migrate_tex(data, km)
    rep = [d for d in m.diagnostics if d.code == "tex.migration_repeated_key"]
    assert len(rep) == 1
    assert render(rep[0]) == "After migration, \\cite near line 15 cites 'he2016deep' more than once."
    assert rep[0].location is not None and rep[0].location.line == 15


# -- no-op guarantees ------------------------------------------------------------------------------


def test_identity_map_is_byte_identical() -> None:
    data, _ = _sample()
    identity = build_key_map({k: k for k in ("HeZRS16", "He2015resnet", "beethovenL", "he2016deep")})
    m = migrate_tex(data, identity)
    assert m.migrated == data
    assert hashlib.sha256(m.migrated).digest() == hashlib.sha256(data).digest()
    assert m.edits == () and m.diff == "" and not m.changed


def test_empty_map_is_byte_identical() -> None:
    data, _ = _sample()
    m = migrate_tex(data, build_key_map({}))
    assert m.migrated == data and m.diff == ""


def test_case_only_rename_of_matching_text_is_no_edit() -> None:
    km = build_key_map({"HeZRS16": "hezrs16"}, "bibtex_casefold")
    m = migrate_tex(b"\\cite{hezrs16} \\cite{HeZRS16}", km)
    assert m.migrated == b"\\cite{hezrs16} \\cite{hezrs16}"
    assert len(m.edits) == 1


# -- note 11 section 6.4 edge cases ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("\\cites{a}{b}[p]{c}", "\\cites{A}{B}[p]{C}"),
        ("\\citep[x]{a}", "\\citep[x]{A}"),
        ("\\iffalse \\cite{a} \\fi", "\\iffalse \\cite{A} \\fi"),
        ("\\verb+\\cite{a}+ \\cite{a}", "\\verb+\\cite{a}+ \\cite{A}"),
        ("\\cite[{]}]{a}", "\\cite[{]}]{A}"),
        (
            "\\newcommand{\\mycite}[1]{\\cite{#1}} \\mycite{a}",
            "\\newcommand{\\mycite}[1]{\\cite{#1}} \\mycite{A}",
        ),
        # multi-key cites, spacing and comments inside the key list
        ("\\cite{a,b,c}", "\\cite{A,B,C}"),
        ("\\cite{ a , b ,c }", "\\cite{ A , B ,C }"),
        ("\\cite{a,%\n  b}", "\\cite{A,%\n  B}"),
        ("\\cite{a,% b is next\n  b}", "\\cite{A,% b is next\n  B}"),
        # optional arguments, including brackets inside braces and line breaks
        ("\\citep[see][p.~3]{a}", "\\citep[see][p.~3]{A}"),
        ("\\autocite[cf.][]{a}", "\\autocite[cf.][]{A}"),
        ("\\citep[{see [1]}]{a}", "\\citep[{see [1]}]{A}"),
        ("\\citep[p.~3\n]{\n a\n}", "\\citep[p.~3\n]{\n A\n}"),
        ("\\cite\n{a}", "\\cite\n{A}"),
        ("\\cite % comment\n{a}", "\\cite % comment\n{A}"),
        ("\\citet*{a}", "\\citet*{A}"),
        ("\\parencite*[2]{a}", "\\parencite*[2]{A}"),
        # nested citation in an optional argument
        ("\\citep[see also \\citealp{a}]{b}", "\\citep[see also \\citealp{A}]{B}"),
        # biblatex families
        ("\\textcites(pre)(post)[1]{a}[2][3]{b}", "\\textcites(pre)(post)[1]{A}[2][3]{B}"),
        ("\\volcite[pre]{2}[45]{a}", "\\volcite[pre]{2}[45]{A}"),
        ("\\citefield[x][y]{a}[f]{title}", "\\citefield[x][y]{A}[f]{title}"),
        ("\\defcitealias{a}{Paper~I} \\citetalias{a}", "\\defcitealias{A}{Paper~I} \\citetalias{A}"),
        ("\\nocite{a,b}\\nocite{*}", "\\nocite{A,B}\\nocite{*}"),
        ("\\footcite{a}\\Textcite{b}", "\\footcite{A}\\Textcite{B}"),
        # keys only rewritten when they match exactly (biber) or whole
        ("\\cite{ab,a1,xa}", "\\cite{ab,a1,xa}"),
        # macros named like citation commands are not citation commands
        (
            "\\citexyz{a} \\mycitation{a} \\citeauthorlist{a}",
            "\\citexyz{a} \\mycitation{a} \\citeauthorlist{a}",
        ),
        ("\\cite@x{a}", "\\cite@x{a}"),
        ("\\a{a} \\b \\c{c}", "\\a{a} \\b \\c{c}"),
        # comments, verbatim and verbatim-like material
        ("% \\cite{a}\n\\cite{a}", "% \\cite{a}\n\\cite{A}"),
        ("100\\% \\cite{a}", "100\\% \\cite{A}"),
        (
            "\\begin{verbatim}\n\\cite{a}\n\\end{verbatim}\\cite{a}",
            "\\begin{verbatim}\n\\cite{a}\n\\end{verbatim}\\cite{A}",
        ),
        ("\\begin{verbatim*}\\cite{a}\\end{verbatim*}", "\\begin{verbatim*}\\cite{a}\\end{verbatim*}"),
        (
            "\\begin{lstlisting}\n\\cite{a}\n\\end{lstlisting}",
            "\\begin{lstlisting}\n\\cite{a}\n\\end{lstlisting}",
        ),
        (
            "\\begin{minted}{latex}\n\\cite{a}\n\\end{minted}",
            "\\begin{minted}{latex}\n\\cite{a}\n\\end{minted}",
        ),
        (
            "\\begin{comment}\n\\cite{a}\n\\end{comment}\\cite{b}",
            "\\begin{comment}\n\\cite{a}\n\\end{comment}\\cite{B}",
        ),
        ("\\begin{Verbatim}[x]\\cite{a}\\end{Verbatim}", "\\begin{Verbatim}[x]\\cite{a}\\end{Verbatim}"),
        (
            "\\lstinline|\\cite{a}| \\mintinline{py}{\\cite{a}}",
            "\\lstinline|\\cite{a}| \\mintinline{py}{\\cite{a}}",
        ),
        ("\\url{x%\\cite{a}} \\cite{b}", "\\url{x%\\cite{a}} \\cite{B}"),
        (
            "\\DefineVerbatimEnvironment{code}{Verbatim}{}\n\\begin{code}\n\\cite{a}\n\\end{code}\\cite{b}",
            "\\DefineVerbatimEnvironment{code}{Verbatim}{}\n\\begin{code}\n\\cite{a}\n\\end{code}\\cite{B}",
        ),
        # unicode around the edits
        ("Résumé — \\cite{a} “quoted” \\cite{b}", "Résumé — \\cite{A} “quoted” \\cite{B}"),
        # after \end{document} the key is still renamed consistently
        ("\\begin{document}\\end{document}\n\\cite{a}", "\\begin{document}\\end{document}\n\\cite{A}"),
    ],
)
def test_edge_cases(src: str, expected: str) -> None:
    assert _run(src) == expected


@pytest.mark.parametrize(
    ("src", "reason"),
    [
        ("\\cite{a", "unterminated argument"),
        ("\\cite", "missing braced argument"),
        ("\\cite\n\n{a}", "missing braced argument"),
    ],
)
def test_malformed_commands_are_reported_and_left_unchanged(src: str, reason: str) -> None:
    m = migrate_tex(src.encode(), UPPER)
    assert m.migrated == src.encode()
    bad = [d for d in m.diagnostics if d.code == "tex.malformed_cite_command"]
    assert len(bad) == 1 and bad[0].args["reason"] == reason


def test_definition_bodies_keep_macro_parameters() -> None:
    src = "\\newcommand{\\both}[1]{\\cite{a,#1}} \\def\\fixed{\\cite{c}} \\fixed"
    assert _run(src) == "\\newcommand{\\both}[1]{\\cite{A,#1}} \\def\\fixed{\\cite{C}} \\fixed"


def test_extra_cite_macros() -> None:
    src = "\\mycite{a} \\cite{b}"
    assert _run(src) == "\\mycite{a} \\cite{B}"
    assert _run(src, extra_cite_macros={"mycite": "std"}) == "\\mycite{A} \\cite{B}"


# -- key comparison --------------------------------------------------------------------------------


def test_bibtex_matches_keys_case_insensitively() -> None:
    km = build_key_map({"HeZRS16": "he2016deep"}, "bibtex_casefold")
    assert _run("\\cite{hezrs16,HEZRS16,HeZRS16}", km) == "\\cite{he2016deep,he2016deep,he2016deep}"


def test_biber_matches_keys_exactly() -> None:
    km = build_key_map({"HeZRS16": "he2016deep"}, "biber_exact")
    assert _run("\\cite{hezrs16,HeZRS16}", km) == "\\cite{hezrs16,he2016deep}"


# -- bytes: line endings, encodings ----------------------------------------------------------------


def test_crlf_line_endings_are_preserved() -> None:
    data, km = _sample()
    crlf = data.replace(b"\n", b"\r\n")
    m = migrate_tex(crlf, km)
    assert m.migrated.count(b"\r\n") == crlf.count(b"\r\n")
    assert m.migrated.replace(b"\r\n", b"\n") == (FIXTURES / "sample.expected.tex").read_bytes()
    assert b"\n" not in m.migrated.replace(b"\r\n", b"")


def test_invalid_utf8_bytes_round_trip() -> None:
    src = b"caf\xe9 \xff\xfe % \\cite{a}\n\\cite{a} \\cite{b}\n"
    m = migrate_tex(src, UPPER)
    assert m.encoding == "latin-1"
    assert m.migrated == b"caf\xe9 \xff\xfe % \\cite{a}\n\\cite{A} \\cite{B}\n"
    assert "tex.encoding_fallback" in [d.code for d in m.diagnostics]


def test_non_ascii_target_in_a_latin1_file_is_refused() -> None:
    km = build_key_map({"a": "müller2020"}, "biber_exact")
    src = b"\xe9 \\cite{a}"
    m = migrate_tex(src, km)
    assert m.migrated == src
    codes = [d.code for d in m.diagnostics]
    assert "tex.migration_unencodable_key" in codes


def test_non_ascii_target_in_a_utf8_file_is_written_as_utf8() -> None:
    km = build_key_map({"a": "müller2020"}, "biber_exact")
    m = migrate_tex("é \\cite{a} ü".encode(), km)
    assert m.migrated == "é \\cite{müller2020} ü".encode()
    (edit,) = m.edits
    assert (edit.byte_start, edit.byte_end) == (9, 10)
    assert (edit.start, edit.end) == (8, 9)
    assert (edit.line, edit.column) == (1, 9)


def test_byte_order_mark_is_kept() -> None:
    src = b"\xef\xbb\xbf\\cite{a}"
    assert migrate_tex(src, UPPER).migrated == b"\xef\xbb\xbf\\cite{A}"


def test_str_input_is_encoded_as_utf8() -> None:
    m = migrate_tex("ß \\cite{a}", UPPER)
    assert m.original == "ß \\cite{a}".encode()
    assert m.migrated == "ß \\cite{A}".encode()


# -- repeated keys after a merge -------------------------------------------------------------------

MERGE = build_key_map({"HeZRS16": "he2016deep"}, "bibtex_casefold")


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("\\cite{he2016deep, HeZRS16}", "\\cite{he2016deep}"),
        ("\\cite{HeZRS16, he2016deep}", "\\cite{he2016deep}"),
        ("\\cite{HeZRS16,x,he2016deep,y}", "\\cite{he2016deep,x,y}"),
        ("\\cite{he2016deep , HeZRS16 ,x}", "\\cite{he2016deep  ,x}"),
        ("\\cite{HeZRS16,hezrs16,HEZRS16}", "\\cite{he2016deep}"),
        ("\\cites{HeZRS16}{he2016deep}", "\\cites{he2016deep}{he2016deep}"),  # separate key lists
    ],
)
def test_repeated_keys_can_be_dropped(src: str, expected: str) -> None:
    m = migrate_tex(src.encode(), MERGE, drop_repeated_keys=True)
    assert m.migrated.decode() == expected
    assert verify_preserved(m.original, m.migrated, m.edits)


def test_repeated_keys_are_only_reported_by_default() -> None:
    m = migrate_tex(b"\\cite{he2016deep, HeZRS16}", MERGE)
    assert m.migrated == b"\\cite{he2016deep, he2016deep}"
    (d,) = [d for d in m.diagnostics if d.code.startswith("tex.migration")]
    assert d.code == "tex.migration_repeated_key"
    assert d.args == {"command": "\\cite", "key": "he2016deep", "line": "1"}


def test_repeat_separated_by_a_comment_is_kept() -> None:
    src = b"\\cite{he2016deep,% old key\n HeZRS16}"
    m = migrate_tex(src, MERGE, drop_repeated_keys=True)
    assert m.migrated == b"\\cite{he2016deep,% old key\n he2016deep}"
    assert "tex.migration_repeated_key" in [d.code for d in m.diagnostics]


def test_repeats_that_existed_before_are_not_reported() -> None:
    m = migrate_tex(b"\\cite{x,x} \\cite{HeZRS16}", MERGE, drop_repeated_keys=True)
    assert m.migrated == b"\\cite{x,x} \\cite{he2016deep}"
    assert not [d for d in m.diagnostics if d.code.startswith("tex.migration_repeated")]


def test_dropped_repeat_is_an_edit_with_its_comma() -> None:
    m = migrate_tex(b"\\cite{he2016deep, HeZRS16}", MERGE, drop_repeated_keys=True)
    (edit,) = m.edits
    assert edit.action == "drop" and edit.old_key == "HeZRS16" and edit.new_key == ""
    assert m.original[edit.byte_start : edit.byte_end] == b", HeZRS16"
    assert "tex.migration_repeated_key_dropped" in [d.code for d in m.diagnostics]


# -- \bibitem --------------------------------------------------------------------------------------

BIBITEMS = "\\cite{a}\n\\begin{thebibliography}{9}\n\\bibitem[A 2020]{a} A. Author.\n\\end{thebibliography}\n"


def test_bibitems_are_reported_but_kept_by_default() -> None:
    m = migrate_tex(BIBITEMS.encode(), UPPER)
    assert m.migrated.decode() == BIBITEMS.replace("\\cite{a}", "\\cite{A}")
    (d,) = [d for d in m.diagnostics if d.code == "tex.migration_bibitem_key"]
    assert d.args == {"key": "a", "line": "3"}


def test_bibitems_are_renamed_on_request() -> None:
    m = migrate_tex(BIBITEMS.encode(), UPPER, rewrite_bibitems=True)
    assert m.migrated.decode() == BIBITEMS.replace("{a}", "{A}")
    assert not [d for d in m.diagnostics if d.code == "tex.migration_bibitem_key"]


# -- scanner disagreement --------------------------------------------------------------------------


def test_disputed_command_is_not_rewritten() -> None:
    # An unterminated comment environment: pylatexenc sees the \cite, the fallback lexer does not.
    src = b"\\begin{comment}\\cite{a}"
    m = migrate_tex(src, UPPER)
    assert m.migrated == src
    assert "tex.migration_skipped_disagreement" in [d.code for d in m.diagnostics]


def test_disagreement_diagnostic_only_blocks_its_own_command(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_scan(data: bytes, **kw: object) -> TexScan:
        sc = scan_tex(data, **kw)  # type: ignore[arg-type]
        second = sc.commands[1]
        extra = diagnostic(
            "tex.scanner_disagreement",
            {"line": "1", "detail": "\\cite found only by the parser"},
            sc.location(second.start, second.start + 5),
        )
        return dataclasses.replace(sc, diagnostics=(*sc.diagnostics, extra))

    monkeypatch.setattr(keymigrate, "scan_tex", fake_scan)
    m = migrate_tex(b"\\cite{a} \\cite{b} \\cite{c}", UPPER)
    assert m.migrated == b"\\cite{A} \\cite{b} \\cite{C}"
    skipped = [d for d in m.diagnostics if d.code == "tex.migration_skipped_disagreement"]
    assert [d.args["key"] for d in skipped] == ["b"]


# -- invariant guard -------------------------------------------------------------------------------


def test_verify_preserved_detects_changes_outside_edits() -> None:
    m = migrate_tex(b"x \\cite{a} y", UPPER)
    assert verify_preserved(m.original, m.migrated, m.edits)
    assert not verify_preserved(m.original, m.migrated.replace(b"y", b"z"), m.edits)
    assert not verify_preserved(m.original, m.migrated.replace(b"x", b"w"), m.edits)
    assert not verify_preserved(m.original, m.migrated + b"!", m.edits)
    assert not verify_preserved(m.original, m.migrated, ())
    assert verify_preserved(m.original, m.original, ())


def test_overlapping_edits_are_an_internal_error() -> None:
    from citeproof.errors import InternalError

    sc = scan_tex(b"\\cite{ab}")
    planned = [
        keymigrate._Planned("rename", "ab", "X", "cite", "active", 6, 8),
        keymigrate._Planned("rename", "b", "Y", "cite", "active", 7, 8),
    ]
    with pytest.raises(InternalError):
        keymigrate._finalize(sc, planned)


# -- diffs and several files -----------------------------------------------------------------------


def test_diff_marks_missing_final_newline() -> None:
    m = migrate_tex(b"line\n\\cite{a}", UPPER, path="x.tex")
    assert m.diff == (
        "--- a/x.tex\n+++ b/x.tex\n@@ -1,2 +1,2 @@\n line\n-\\cite{a}\n\\ No newline at end of file\n"
        "+\\cite{A}\n\\ No newline at end of file\n"
    )


def test_diff_has_no_timestamps_and_uses_the_path() -> None:
    m = migrate_tex(b"\\cite{a}\n", UPPER, path="chapters/one.tex", context_lines=0)
    assert m.diff == "--- a/chapters/one.tex\n+++ b/chapters/one.tex\n@@ -1 +1 @@\n-\\cite{a}\n+\\cite{A}\n"


def test_unified_diff_of_identical_bytes_is_empty() -> None:
    assert unified_diff(b"a\nb\n", b"a\nb\n") == ""


def test_migrate_files_sorted_and_combined() -> None:
    files = {"z.tex": b"\\cite{a}\n", "a.tex": b"\\cite{b}\n", "m.tex": b"no citations\n"}
    out = migrate_files(files, UPPER, context_lines=0)
    assert [m.path for m in out] == ["a.tex", "m.tex", "z.tex"]
    assert [m.changed for m in out] == [True, False, True]
    combined = combined_diff(reversed(out))
    assert combined.index("a/a.tex") < combined.index("a/z.tex")
    assert "m.tex" not in combined


def test_migration_is_deterministic() -> None:
    data, km = _sample()
    a = migrate_tex(data, km, path="s.tex", drop_repeated_keys=True)
    b = migrate_tex(data, km, path="s.tex", drop_repeated_keys=True)
    assert a == b


@pytest.mark.parametrize(
    "command",
    ["citeA", "citeNP", "citeANP", "citeyearNP", "shortcite", "shortciteA", "shortciteNP", "fullciteA",
     "nptextcite", "bibentry"],
)  # fmt: skip
def test_apacite_biblatex_apa_and_bibentry_commands_are_migrated(command: str) -> None:
    src = f"See \\{command}{{old}} and \\{command}[p.~2]{{old,keep}}.\n"
    out = migrate_tex(src.encode(), build_key_map({"old": "new"}))
    assert out.migrated.decode() == f"See \\{command}{{new}} and \\{command}[p.~2]{{new,keep}}.\n"
    assert not [d for d in out.diagnostics if d.code == "tex.unknown_cite_command"]


def test_bibentry_writes_no_citation() -> None:
    scan = scan_tex(b"\\bibentry{a} \\citeA{b}")
    assert scan.cited_keys() == ("b",)
