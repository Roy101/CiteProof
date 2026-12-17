"""Input files written for bibtex (``job.aux``, ``refs.bib``), ``.blg`` parsing and ``.bbl`` decoding."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.records import normalize_records
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.render import EngineFinding
from citeproof.render.bibtex import (
    ESCAPE_SCHEME,
    KEY_PATTERN,
    bib_source,
    decode_bbl,
    job_aux,
    latex_escape,
    parse_blg,
)
from tests.integration.render_bibtex.helpers import FIXTURES, SAMPLE, macros, records

BBL_FIXTURES = SAMPLE.parents[3] / "fixtures" / "bbl" / "bibtex"


def _records(text: str) -> tuple[object, ...]:
    result = read_bib(text.encode("utf-8"), path="x.bib")
    return normalize_records(result.records, [result.bib_file])


# -- job.aux -------------------------------------------------------------------------------------


def test_job_aux_lists_citations_in_order_with_fixed_names() -> None:
    assert job_aux(("b", "a:1", "c-2")) == (
        b"\\relax\n\\citation{b}\n\\citation{a:1}\n\\citation{c-2}\n\\bibstyle{style}\n\\bibdata{refs}\n"
    )


@pytest.mark.parametrize("key", ["a b", "a,b", "a{b", "a}b", "a\\b", "a%b", "a#b", "a~b", "", "a\nb"])
def test_unsafe_keys_are_refused(key: str) -> None:
    assert not KEY_PATTERN.fullmatch(key)
    with pytest.raises(ValueError, match="unsafe citation key"):
        job_aux((key,))


@pytest.mark.parametrize("key", ["knuth1984", "Knuth:84", "doe-2020_a", "x/y", "ü1"])
def test_safe_keys_are_accepted(key: str) -> None:
    assert KEY_PATTERN.fullmatch(key)


# -- refs.bib ------------------------------------------------------------------------------------


def test_raw_values_are_written_verbatim_for_ascii_input() -> None:
    source = bib_source(records())
    text = source.data.decode("ascii")
    assert "@article{vaswani2017," in text
    assert "  author = {Vaswani, Ashish and Shazeer, Noam" in text
    assert "Kaiser, {\\L}ukasz" in text
    assert "  title = {On {B}ayesian Inference for $\\mathcal{O}(n \\log n)$ Sorting \\& Search}," in text
    assert "  title = {The {\\TeX}book}," in text
    assert source.keys == ("vaswani2017", "goedel2020", "knuth1984", "incomplete")
    assert source.excluded == () and source.unescaped == ()


def test_entry_lines_map_back_to_keys() -> None:
    source = bib_source(records())
    lines = source.data.decode().splitlines()
    for key, first, last in source.lines:
        assert lines[first - 1].endswith("{" + key + ",")
        assert lines[last - 1] == "}"
        assert source.key_at(first) == key and source.key_at(last) == key
    assert source.key_at(10_000) is None


def test_non_ascii_is_escaped_to_latex() -> None:
    path = FIXTURES / "unicode.bib"
    source = bib_source(records(path), macros(path))
    text = source.data.decode("utf-8")
    assert "{\\.Z}{\\'o}{\\l}{\\'c}, {\\L}ukasz" in text
    assert "{\\r{A}}ngstr{\\\"o}m, {\\'E}mile" in text
    assert "{\\O}stby, {\\O}ystein" in text
    assert '{{\\"U}ber Stra{\\ss}e und Br{\\"u}cke}' in text
    # verbatim fields keep their bytes
    assert "  url = {https://example.org/\u00fc}," in source.data.decode("utf-8")


def test_url_is_the_only_non_ascii_value() -> None:
    path = FIXTURES / "unicode.bib"
    data = bib_source(records(path), macros(path)).data.decode("utf-8")
    non_ascii = [line for line in data.splitlines() if any(ord(c) > 127 for c in line)]
    assert non_ascii == ["  url = {https://example.org/\u00fc},"]


def test_string_macros_are_defined_before_the_entries() -> None:
    path = FIXTURES / "unicode.bib"
    data = bib_source(records(path), macros(path)).data.decode("utf-8")
    assert data.startswith("@string{acmcs = {ACM Computing Surveys}}\n")
    assert "  journal = acmcs," in data and "  month = jan," in data


def test_malformed_macros_are_skipped() -> None:
    data = bib_source((), (("ok", "{x}"), ("Bad Name", "{y}"), ("open", "{z"), ("empty", " "))).data
    assert data == b"@string{ok = {x}}\n\n"


def test_unsafe_keys_records_without_key_and_duplicates() -> None:
    recs = _records(
        "@misc{good, title={One}}\n@misc{bad key, title={Two}}\n@misc{good, title={Three}}\n"
        "@misc{x%y, title={Four}}\n"
    )
    source = bib_source(recs)  # type: ignore[arg-type]
    text = source.data.decode()
    assert source.keys == ("good",)
    assert "{One}" in text and "{Three}" not in text
    assert "x%y" not in text and "Four" not in text


def test_character_without_latex_form_is_kept_and_reported() -> None:
    recs = _records("@misc{cjk, title={\u4e2d\u6587 title}, note={caf\u00e9}}\n")
    source = bib_source(recs)  # type: ignore[arg-type]
    assert source.unescaped == (("cjk", "title"),)
    assert "caf{\\'e}" in source.data.decode("utf-8")


def test_latex_escape() -> None:
    assert latex_escape("plain {ASCII} \\emph{x}") == "plain {ASCII} \\emph{x}"
    assert latex_escape("G\u00f6del") == 'G{\\"o}del'
    assert latex_escape("\u00df") == "{\\ss}"
    assert "pylatexenc" in ESCAPE_SCHEME and "braces-all" in ESCAPE_SCHEME


def test_field_without_raw_uses_the_decoded_value() -> None:
    from citeproof.model.enums import ProvenanceKind
    from citeproof.model.fields import FieldValue, Provenance

    extracted_provenance = Provenance(kind=ProvenanceKind.EXTRACTED)

    base = records()[2]
    extracted = base.model_copy(
        update={
            "fields": {
                "title": FieldValue(name="title", value="Caf\u00e9 society", provenance=extracted_provenance),
                "note": FieldValue(name="note", value="unbalanced {", provenance=extracted_provenance),
            }
        }
    )
    text = bib_source((extracted,)).data.decode("ascii")
    assert "  title = {Caf{\\'e} society}," in text
    assert "note" not in text


# -- .blg ----------------------------------------------------------------------------------------

BLG = """This is BibTeX, Version 0.99e (TeX Live 2026)
Capacity: max_strings=200000, hash_size=200000, hash_prime=170003
The top-level auxiliary file: job.aux
The style file: style.bst
Database file #1: refs.bib
Warning--string name "undefmac" is undefined
--line 3 of file refs.bib
Repeated entry---line 17 of file refs.bib
 : @article{Vaswani2017
 :                     , title={dup}}
I'm skipping whatever remains of this entry
Illegal end of database file---line 30 of file refs.bib
 : @article{broken, title={T
I'm skipping whatever remains of this entry
Warning--I didn't find a database entry for "nope"
`journal' is a missing field, not a string, for entry incomplete
while executing---line 1983 of file style.bst
something odd happened for entry knuth1984
while executing---line 12 of file style.bst
Warning--empty journal in incomplete
Warning--No journal in incomplete
Warning--no number and no volume in incomplete
Warning--can't use both author and editor fields
Warning--empty journal in incomplete
You've used 3 entries,
(There were 4 error messages)
"""


def test_blg_findings_have_fixed_codes_and_are_sorted() -> None:
    source = bib_source(
        _records(  # type: ignore[arg-type]
            "@misc{first, title={A}, author={B}, year={2000}, note={x}, journal={J}}\n"
            "@misc{second, title={A}}\n@misc{third, title={A}}\n@misc{fourth, title={A}}\n"
            "@misc{fifth, title={A}}\n@misc{sixth, title={A}}\n"
        )
    )
    findings = parse_blg(BLG, source)
    assert findings == tuple(
        sorted(findings, key=lambda f: (f.code, f.key or "", f.field or "", f.line or 0))
    )
    assert findings == (
        EngineFinding(code="bibtex.error.database_syntax", key=None, line=30),
        EngineFinding(code="bibtex.error.missing_field", key="incomplete", field="journal", line=1983),
        EngineFinding(code="bibtex.error.repeated_entry", key="fourth", line=17),
        EngineFinding(code="bibtex.error.style", key="knuth1984", line=12),
        EngineFinding(code="bibtex.warning.empty_field", key="incomplete", field="journal"),
        EngineFinding(code="bibtex.warning.missing_entry", key="nope"),
        EngineFinding(code="bibtex.warning.other"),
        EngineFinding(code="bibtex.warning.other", key="incomplete"),
        EngineFinding(code="bibtex.warning.undefined_string", key="first", line=3),
    )


def test_blg_fatal_and_style_syntax_errors() -> None:
    blg = (
        "I couldn't open style file style.bst\n"
        "I found no \\citation commands---while reading file job.aux\n"
        "Illegal, another entry command---line 40 of file style.bst\n"
        "Sorry---you've exceeded BibTeX's hash size 100\n"
        'Too many commas in name 1 of "a, b, c, d" for entry x---line 3 of file job.aux\n'
    )
    codes = [(f.code, f.line) for f in parse_blg(blg)]
    assert codes == [
        ("bibtex.error.aux", 3),
        ("bibtex.error.fatal", None),
        ("bibtex.error.style_syntax", 40),
    ]


def test_clean_blg_has_no_findings() -> None:
    assert (
        parse_blg("This is BibTeX, Version 0.99e\nDatabase file #1: refs.bib\n(There was 1 warning)\n") == ()
    )
    assert parse_blg("") == ()


# -- .bbl ----------------------------------------------------------------------------------------


def test_decode_bbl_gives_one_entry_per_bibitem() -> None:
    entries = decode_bbl((BBL_FIXTURES / "IEEEtran.bbl").read_bytes())
    assert [e.key for e in entries] == ["vaswani2017", "goedel2020", "knuth1984"]
    assert [e.label for e in entries] == ["[1]", "[2]", "[3]"]
    knuth = entries[2]
    assert knuth.latex is not None and knuth.latex.startswith("D.~E. Knuth, \\emph{The {\\TeX}book}.")
    assert knuth.text == "D. E. Knuth, The TeXbook. Reading, MA: Addison-Wesley, 1984."


def test_decode_bbl_natbib_labels() -> None:
    entries = decode_bbl((BBL_FIXTURES / "plainnat.bbl").read_bytes())
    assert [e.label for e in entries][:1] == ["Gödel et al. (2020)"]


def test_decode_empty_bbl() -> None:
    assert decode_bbl(b"") == ()
    assert decode_bbl(b"\\begin{thebibliography}{}\n\\end{thebibliography}\n") == ()
