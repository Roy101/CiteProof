"""The parse stage for every input format: records, citations (one manuscript source, keys
resolved), detected style, page count, manuscript authors and located diagnostics."""

from __future__ import annotations

import functools
import shutil
from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig
from citeproof.model.enums import CitationVia, InputFormat, ProvenanceKind, RecordSourceFormat, StyleKind
from citeproof.pipeline.stages import ingest, parse
from tests.integration.extraction.helpers import (
    PDF_FIXTURES,
    PDF_SOURCES,
    corpus_project,
    meta,
    oracle_keys,
    run_context,
    scratch_dir,
)

pytestmark = pytest.mark.integration

PDF = RecordSourceFormat.PDF_REFERENCE


def parse_files(root: Path, paths: list[str], config: CiteProofConfig | None = None) -> parse.ParseOut:
    ctx = run_context(config)
    ing = ingest.run(ctx, ingest.IngestIn(paths=tuple(paths), root=str(root)))
    return parse.run(ctx, parse.ParseIn(ing.artifacts, ing.contents))


@functools.cache
def parsed_fixture(name: str, extensions: tuple[str, ...], bib: bool = True) -> parse.ParseOut:
    tmp = scratch_dir("citeproof-parse-")
    paths = corpus_project(tmp, name, extensions, bib=None if bib else "")
    return parse_files(tmp, paths)


def write(tmp: Path, name: str, text: str) -> str:
    (tmp / name).write_text(text, encoding="utf-8")
    return name


# -- PDF --------------------------------------------------------------------------------------------


def test_pdf_references_become_keyless_records_with_anchor_and_label() -> None:
    out = parsed_fixture("ieeetran_conf", ("pdf",), bib=False)
    doc = out.document
    refs = [r for r in doc.records if r.source_format is PDF]
    oracle = oracle_keys("ieeetran_conf")
    assert len(refs) == len(oracle) == 16
    for i, r in enumerate(refs):
        assert r.ordinal == i and r.key is None
        assert r.label == f"[{i + 1}]"
        assert r.location.logical == f"cite.{oracle[i]}"
        assert r.location.pdf_page is not None and r.location.regions
        assert "label" not in r.fields and "title" in r.fields
        assert all(fv.provenance.kind is ProvenanceKind.EXTRACTED for fv in r.fields.values())
        assert all(fv.provenance.location == r.location for fv in r.fields.values())
        assert "entry_type" in r.view_uncertainty
    assert doc.page_count == meta("ieeetran_conf")["pages"]
    (aid,) = out.pdf_extractions
    assert aid == doc.artifacts[0].artifact_id
    assert out.pdf_extractions[aid].status == "ok"


def test_pdf_citations_resolve_to_the_extracted_entries() -> None:
    doc = parsed_fixture("ieeetran_conf", ("pdf",), bib=False).document
    refs = {r.record_id for r in doc.records}
    assert doc.citations
    for occ in doc.citations:
        assert occ.via in (CitationVia.PDF_TEXT, CitationVia.HYPERREF_LINK)
        assert occ.resolved_record_ids and set(occ.resolved_record_ids) <= refs
        assert occ.keys == ()  # every hyperref target is in the list
        assert occ.location.pdf_page is not None


@pytest.mark.parametrize(
    ("name", "first_label"),
    [
        ("splncs04_llncs", "1."),
        ("vancouver", "[1]"),
        ("apalike", "[Bahdanau et al., 2015]"),
        ("chicago", None),
        ("harvard_agsm", None),
    ],
)
def test_printed_labels(name: str, first_label: str | None) -> None:
    doc = parsed_fixture(name, ("pdf",), bib=False).document
    assert doc.records[0].label == first_label


def test_hyperref_anchors_can_be_ignored() -> None:
    tmp = scratch_dir("citeproof-parse-")
    paths = corpus_project(tmp, "ieeetran_conf", ("pdf",), bib="")
    doc = parse_files(tmp, paths, CiteProofConfig(pdf={"use_hyperref_anchors": False})).document
    assert all(r.location.logical is None for r in doc.records)
    assert all(occ.via is CitationVia.PDF_TEXT for occ in doc.citations)
    assert len(doc.records) == 16


def test_the_overlong_entry_limit_is_configurable() -> None:
    tmp = scratch_dir("citeproof-parse-")
    paths = corpus_project(tmp, "vancouver", ("pdf",), bib="")
    doc = parse_files(tmp, paths, CiteProofConfig(pdf={"max_entry_chars": 50})).document
    assert all("entry_too_long" in r.uncertainty.reasons for r in doc.records)
    assert any(d.code == "pdf.selfcheck.entry_too_long" for d in doc.diagnostics)


def test_a_pdf_without_text_gives_diagnostics_and_no_records(tmp_path: Path) -> None:
    shutil.copy(PDF_FIXTURES / "image_only.pdf", tmp_path / "scan.pdf")
    out = parse_files(tmp_path, ["scan.pdf"])
    assert out.document.records == () and out.document.citations == ()
    assert any(d.code == "pdf.no_text_layer" for d in out.document.diagnostics)
    aid = out.document.artifacts[0].artifact_id
    assert all(d.location is not None and d.location.artifact_id == aid for d in out.document.diagnostics)


def test_an_unreadable_pdf_is_reported_not_raised(tmp_path: Path) -> None:
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.7\n1 0 obj << /Type /Catalog >> garbage\n%%EOF\n")
    out = parse_files(tmp_path, ["broken.pdf"])
    assert out.document.records == ()
    assert out.document.diagnostics
    assert next(iter(out.pdf_extractions.values())).status != "ok"


def test_page_count_is_set_for_exactly_one_pdf(tmp_path: Path) -> None:
    shutil.copy(PDF_FIXTURES / "vancouver.pdf", tmp_path / "a.pdf")
    shutil.copy(PDF_FIXTURES / "page_geometry.pdf", tmp_path / "b.pdf")
    doc = parse_files(tmp_path, ["a.pdf", "b.pdf"]).document
    assert doc.page_count is None
    assert len({r.artifact_id for r in doc.records}) == 2


# -- .bbl -----------------------------------------------------------------------------------------


def test_bbl_items_become_keyed_records() -> None:
    doc = parsed_fixture("ieeetran_conf", ("bbl",)).document
    items = [r for r in doc.records if r.source_format is RecordSourceFormat.BBL_BIBITEM]
    assert [r.key for r in items] == oracle_keys("ieeetran_conf")
    assert items[0].label == "[1]"
    assert any(r.source_format is RecordSourceFormat.BIBTEX_ENTRY for r in doc.records)


def test_biblatex_bbl_entries() -> None:
    doc = parsed_fixture("biblatex_authoryear", ("bbl",), bib=False).document
    assert {r.source_format for r in doc.records} == {RecordSourceFormat.BIBLATEX_BBL_ENTRY}
    assert len(doc.records) == 6


# -- LaTeX, .aux and .bcf ---------------------------------------------------------------------------


def test_latex_citations_style_and_authors() -> None:
    doc = parsed_fixture("vancouver", ("tex",)).document
    assert {occ.via for occ in doc.citations} == {CitationVia.LATEX_COMMAND}
    keys = [k for occ in doc.citations for k in occ.keys]
    assert keys[:3] == ["ioannidis2005why", "wilkinson2016fair", "jumper2021highly"]
    by_id = {r.record_id: r for r in doc.records}
    for occ in doc.citations:
        assert [by_id[r].key for r in occ.resolved_record_ids] == list(occ.keys)
    assert doc.detected_style is not None
    assert (doc.detected_style.kind, doc.detected_style.name) == (StyleKind.BST, "vancouver")
    assert doc.manuscript_authors and doc.manuscript_authors_provenance is not None
    assert doc.manuscript_authors_provenance.kind is ProvenanceKind.INPUT


def test_configured_manuscript_authors_override_the_source() -> None:
    tmp = scratch_dir("citeproof-parse-")
    paths = corpus_project(tmp, "vancouver", ("tex",))
    doc = parse_files(tmp, paths, CiteProofConfig(manuscript={"authors": ["Lovelace, Ada"]})).document
    assert [p.family for p in doc.manuscript_authors] == ["Lovelace"]
    assert doc.manuscript_authors_provenance is not None
    assert doc.manuscript_authors_provenance.kind is ProvenanceKind.USER


def test_hand_written_thebibliography_and_key_resolution(tmp_path: Path) -> None:
    tex = write(
        tmp_path,
        "paper.tex",
        "\\documentclass{article}\n\\begin{document}\n"
        "See \\cite{Knuth84,missing} and \\cite{knuth84}.\n"
        "\\begin{thebibliography}{9}\n"
        "\\bibitem[Knu84]{Knuth84} D.~E. Knuth. Literate programming. \\emph{The Computer Journal}, 27(2):97--111, 1984.\n"
        "\\bibitem{lamport94} L.~Lamport. \\emph{LaTeX: A Document Preparation System}. Addison-Wesley, 1994.\n"
        "\\end{thebibliography}\n\\end{document}\n",
    )
    doc = parse_files(tmp_path, [tex]).document
    assert [(r.source_format, r.key, r.label) for r in doc.records] == [
        (RecordSourceFormat.LATEX_THEBIBLIOGRAPHY, "Knuth84", "[Knu84]"),
        (RecordSourceFormat.LATEX_THEBIBLIOGRAPHY, "lamport94", "[1]"),  # a labelled item does not count
    ]
    first, second = doc.citations
    assert first.keys == ("Knuth84", "missing")
    assert first.resolved_record_ids == (doc.records[0].record_id,)
    assert second.resolved_record_ids == (doc.records[0].record_id,)  # case-folded, unique


def test_nocite_all_resolves_to_every_bib_entry(tmp_path: Path) -> None:
    tex = write(tmp_path, "p.tex", "\\documentclass{article}\\begin{document}\\nocite{*}\\end{document}\n")
    bib = write(tmp_path, "refs.bib", "@misc{a, title={A}}\n@misc{b, title={B}}\n")
    doc = parse_files(tmp_path, [tex, bib]).document
    (occ,) = doc.citations
    assert occ.keys == ("*",)
    assert occ.resolved_record_ids == tuple(r.record_id for r in doc.records)


def test_aux_tree_reads_included_files_in_context(tmp_path: Path) -> None:
    main = write(
        tmp_path,
        "main.aux",
        "\\relax\n\\citation{a}\n\\@input{chap.aux}\n\\bibstyle{plain}\n\\bibdata{refs}\n\\bibcite{a}{1}\n",
    )
    chap = write(tmp_path, "chap.aux", "\\relax\n\\citation{b}\n")
    bib = write(tmp_path, "refs.bib", "@misc{a, title={A}}\n@misc{b, title={B}}\n")
    doc = parse_files(tmp_path, [main, chap, bib]).document
    assert {occ.via for occ in doc.citations} == {CitationVia.AUX}
    assert sorted(k for occ in doc.citations for k in occ.keys) == ["a", "b"]
    assert all(occ.resolved_record_ids for occ in doc.citations)
    assert not any(d.code == "aux.no_bibdata" for d in doc.diagnostics)
    assert doc.detected_style is not None and doc.detected_style.name == "plain"


def test_bcf_citations_when_nothing_else_cites() -> None:
    doc = parsed_fixture("biblatex_authoryear", ("bcf",)).document
    assert doc.citations and {occ.via for occ in doc.citations} == {CitationVia.BCF}
    assert all(occ.resolved_record_ids for occ in doc.citations)


@pytest.mark.parametrize(
    ("extensions", "via"),
    [
        (("tex", "pdf", "aux", "bcf"), {CitationVia.LATEX_COMMAND}),
        (("pdf", "aux", "bcf"), {CitationVia.PDF_TEXT, CitationVia.HYPERREF_LINK}),
        (("aux", "bcf"), {CitationVia.AUX}),
    ],
)
def test_citations_come_from_one_manuscript_source(
    extensions: tuple[str, ...], via: set[CitationVia]
) -> None:
    doc = parsed_fixture("biblatex_authoryear", extensions).document
    assert doc.citations
    assert {occ.via for occ in doc.citations} <= via
    assert InputFormat.BIBLATEX in {a.format for a in doc.artifacts} or InputFormat.BIBTEX in {
        a.format for a in doc.artifacts
    }


# -- general ----------------------------------------------------------------------------------------


def test_style_inputs_are_skipped_and_artifact_order_does_not_matter(tmp_path: Path) -> None:
    shutil.copy(PDF_SOURCES / "refs.bib", tmp_path / "refs.bib")
    shutil.copy(PDF_FIXTURES / "vancouver.bbl", tmp_path / "paper.bbl")
    shutil.copy(PDF_SOURCES / "vancouver.tex", tmp_path / "paper.tex")
    write(tmp_path, "mine.bst", "ENTRY { author title } {} { label }\nFUNCTION {presort} { }\nREAD\n")
    ctx = run_context()
    ing = ingest.run(
        ctx, ingest.IngestIn(paths=("refs.bib", "paper.bbl", "paper.tex", "mine.bst"), root=str(tmp_path))
    )
    one = parse.run(ctx, parse.ParseIn(ing.artifacts, ing.contents)).document
    two = parse.run(ctx, parse.ParseIn(tuple(reversed(ing.artifacts)), ing.contents)).document
    assert one == two
    assert one.canonical_json() == two.canonical_json()
    style_ids = {a.artifact_id for a in one.artifacts if a.format is InputFormat.BST}
    assert style_ids and not any(r.artifact_id in style_ids for r in one.records)
