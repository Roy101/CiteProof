"""Mechanical gold for suite E: ``.bbl`` items, JATS reference lists, the hyperref oracle."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from citeproof_bench.pdf_fetch import DocumentSource
from citeproof_bench.score.extraction import (
    BblItem,
    GoldAnchor,
    GoldEntry,
    GoldFields,
    LinkCitation,
    _aux_citations,
    _eprint_files,
    _link_citations,
    bbl_items,
    bibliography_text,
    cite_destinations,
    collapse_links,
    derive_gold,
    generated_jobs,
    gold_from_bbl,
    gold_from_generator,
    gold_from_jats,
    hyperref_oracle,
    item_fields,
    latex_to_text,
    split_authors,
)

if TYPE_CHECKING:
    from citeproof_bench.gold import GoldExtraction

BBL = r"""
\begin{thebibliography}{10}
% \bibitem{commented} Not an item.
\bibitem{vaswani2017}
Ashish Vaswani, Noam Shazeer, and Illia Polosukhin.
\newblock Attention is all you need.
\newblock In {\em Advances in Neural Information Processing Systems}, pages
  5998--6008, 2017.

\bibitem[Bahdanau et~al.(2015)Bahdanau, Cho, and Bengio]{bahdanau}
Bahdanau, D., Cho, K., and Bengio, Y. (2015).
\newblock Neural machine translation by jointly learning to align and translate.
\newblock {\em arXiv:1409.0473}.

\bibitem{ieee} A.~Krizhevsky, I.~Sutskever and G.~E. Hinton, ``ImageNet classification
  with deep convolutional neural networks,'' in \emph{NIPS}, 2012, doi: 10.1145/3065386.

\end{thebibliography}
"""


def test_bbl_items_order_keys_labels_and_comments() -> None:
    items = bbl_items(BBL)
    assert [i.key for i in items] == ["vaswani2017", "bahdanau", "ieee"]
    assert items[1].label is not None and "2015" in items[1].label
    assert "commented" not in BBL.split("\\begin")[0]
    assert "\\end{thebibliography}" not in items[-1].latex


def test_harvard_items() -> None:
    text = (
        r"\harvarditem[Fellegi and Sunter]{Fellegi and Sunter}{1969}{fellegi1969}"
        r" Fellegi, I. P. and Sunter, A. B. (1969), `A theory'."
    )
    items = bbl_items(text)
    assert [i.key for i in items] == ["fellegi1969"]
    assert items[0].label == "Fellegi and Sunter (1969)"
    assert items[0].latex.startswith("Fellegi")


def test_item_fields_from_newblocks_natbib_and_quotes() -> None:
    a, b, c = (item_fields(i) for i in bbl_items(BBL))
    assert a[1] == "bbl-blocks"
    assert a[0].title == "Attention is all you need"
    assert a[0].authors == ("Vaswani", "Shazeer", "Polosukhin")
    assert a[0].year == 2017
    assert b[0].authors == ("Bahdanau", "Cho", "Bengio")
    assert b[0].year == 2015 and b[0].arxiv == "1409.0473"
    assert c[1] == "bbl-quoted"
    assert c[0].title == "ImageNet classification with deep convolutional neural networks"
    assert c[0].authors == ("Krizhevsky", "Sutskever", "Hinton")
    assert c[0].doi == "10.1145/3065386"


def test_item_fields_from_bibinfo() -> None:
    latex = (
        r"\bibinfo{author}{\bibfnamefont{J.}~\bibnamefont{Smith}}"
        r" \bibinfo{author}{\bibfnamefont{A.}~\bibnamefont{Jones}}"
        r" (\bibinfo{year}{2020}), \bibinfo{title}{A study of things}, \bibinfo{journal}{Journal of Things}"
        r" \bibinfo{volume}{12} \bibinfo{pages}{1--10}."
    )
    fields, method = item_fields(BblItem("k", None, latex))
    assert method == "bbl-bibinfo"
    assert fields.title == "A study of things"
    assert fields.authors == ("Smith", "Jones")
    assert (fields.year, fields.container, fields.volume, fields.pages) == (
        2020,
        "Journal of Things",
        "12",
        "1\u201310",
    )


def test_item_fields_from_inverted_bibinfo_persons() -> None:
    latex = (
        r"\bibinfo{author}{Ban, X.J.}, \bibinfo{author}{Groen, F.C.A.}, \bibinfo{year}{2012}."
        r" \bibinfo{title}{Continuous-time point-queue models}."
    )
    fields, method = item_fields(BblItem("k", None, latex))
    assert method == "bbl-bibinfo"
    assert fields.authors == ("Ban", "Groen")


def test_unreadable_structure_stays_unknown() -> None:
    fields, _ = item_fields(
        BblItem("k", None, r"S.~Author, {\it Some text without blocks}, Ann. Math. 12 (2001) 1--3.")
    )
    assert fields.title is None and fields.authors is None
    assert fields.year == 2001


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A. Vaswani, N. Shazeer, and I. Polosukhin", ("Vaswani", "Shazeer", "Polosukhin")),
        ("Vaswani, A., Shazeer, N., and Polosukhin, I.", ("Vaswani", "Shazeer", "Polosukhin")),
        ("Vaswani A, Shazeer N, Polosukhin I", ("Vaswani", "Shazeer", "Polosukhin")),
        ("Bachman, P.; Hjelm, R. D.; and Buchwalter, W. 2019.", ("Bachman", "Hjelm", "Buchwalter")),
        ("Quoc V. Le and Geoffrey E Hinton", ("Le", "Hinton")),
        ("J. Smith Jr. and A. Jones et al.", ("Smith", "Jones")),
        ("Alan Akbik, Duncan Blythe, and Roland Vollgraf. 2018.", ("Akbik", "Blythe", "Vollgraf")),
        ("Bakker, B., Whiteson, S., Groen, F.C.A.", ("Bakker", "Whiteson", "Groen")),
        ("Ban, X.J., Pang, J.S.", ("Ban", "Pang")),
        ("Quoc V. Le and Jimmy Ba", ("Le", "Ba")),
        ("Ramos, G.d.O., Bazzan, A.L.C.", ("Ramos", "Bazzan")),
        ("In Proceedings of the 2020 Conference", None),
        ("", None),
    ],
)
def test_split_authors(text: str, expected: tuple[str, ...] | None) -> None:
    assert split_authors(text) == expected


def test_latex_to_text() -> None:
    assert latex_to_text(r"{\LaTeX}: A Document Preparation System") == "LaTeX: A Document Preparation System"
    assert latex_to_text(r"Book \showISBNx{0-201-52983-1}") == "Book"
    assert latex_to_text(r"J.~M{\"u}ller and {\em Title} \newblock 1--2") == "J. Müller and Title 1\u20132"
    assert latex_to_text(r"see \url{https://x.org/a}") == "see https://x.org/a"


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_eprint_selects_the_main_bbl() -> None:
    main = b"\\documentclass{article}\\begin{document}x\\bibliography{refs}\\end{document}"
    data = _tar(
        {"main.tex": main, "main.bbl": BBL.encode(), "other.bbl": b"\\bibitem{x} X.", "fig.png": b"\x89PNG"}
    )
    files = _eprint_files(data)
    assert set(files) == {"main.tex", "main.bbl", "other.bbl"}
    assert bibliography_text(files) == ("main.bbl", BBL)


def test_eprint_inline_bibliography_and_single_gzip() -> None:
    tex = "\\documentclass{article}\\begin{document}" + BBL + "\\end{document}"
    files = _eprint_files(gzip.compress(tex.encode()))
    found = bibliography_text(files)
    assert found is not None and found[0] == "main.tex"
    assert len(gold_from_bbl(found[1])) == 3
    assert bibliography_text({"a.tex": "\\documentclass{article}\\begin{document}\\end{document}"}) is None


JATS = b"""<?xml version="1.0"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink"><body>
<p>Shown before [<xref ref-type="bibr" rid="r1">1</xref>-<xref ref-type="bibr" rid="r4">4</xref>]
and by <xref ref-type="bibr" rid="r2 r3">2,3</xref>; see also <xref ref-type="fig" rid="f1">Fig 1</xref>
and <xref ref-type="bibr" rid="r1">1</xref>.</p></body>
<back><ref-list>
<ref id="r1"><label>1</label><element-citation publication-type="journal">
 <person-group person-group-type="author"><name><surname>Smith</surname><given-names>J</given-names></name>
 <name><surname>van der Berg</surname><given-names>A</given-names></name><etal/></person-group>
 <article-title>A study</article-title><source>J Things</source><year>2020</year><volume>3</volume>
 <issue>2</issue><fpage>10</fpage><lpage>20</lpage>
 <pub-id pub-id-type="doi">10.1/ABC</pub-id></element-citation></ref>
<ref id="r2"><mixed-citation publication-type="book"><person-group person-group-type="editor"><name>
 <surname>Ed</surname></name></person-group>. <source>A Book</source>. <year>1999</year>.
 </mixed-citation></ref>
<ref id="r3"><mixed-citation publication-type="journal"><string-name><surname>Roe</surname>, R.</string-name>
 (<year>2001a</year>). <article-title>Paper</article-title>. <source>Mag</source>,
 <elocation-id>e12</elocation-id>.</mixed-citation></ref>
<ref id="r4"><mixed-citation><collab>WHO</collab>. Report. 2010.</mixed-citation></ref>
</ref-list></back></article>"""


def test_gold_from_jats() -> None:
    entries, cits = gold_from_jats(JATS)
    assert [e.key for e in entries] == ["r1", "r2", "r3", "r4"]
    a, b, c, d = (e.fields for e in entries)
    assert a == GoldFields(
        title="A study",
        authors=("Smith", "van der Berg"),
        year=2020,
        container="J Things",
        volume="3",
        issue="2",
        pages="10-20",
        doi="10.1/abc",
    )
    assert b.title == "A Book" and b.authors is None and b.container is None
    assert c.authors == ("Roe",) and c.year == 2001 and c.pages == "e12" and c.container == "Mag"
    assert d.authors == ("WHO",) and d.title is None
    # [1]-[4] is a range (1, 2, 3, 4); "2,3" is one xref with two ids; the figure xref is ignored.
    assert sorted(x.index for x in cits) == [1, 1, 2, 2, 3, 3, 4]
    assert all(x.page is None for x in cits)
    # Field boundaries of element-citation records become spaces; inline formatting does not.
    assert entries[0].text == "Smith J van der Berg A A study J Things 2020 3 2 10 20 10.1/ABC"
    assert entries[2].text == "Roe , R. ( 2001a ). Paper . Mag , e12 ."


def test_jats_entry_text_keeps_inline_formatting_inside_words() -> None:
    xml = (
        b"<article><back><ref-list><ref id='r1'><element-citation><article-title>H<sub>2</sub>O in"
        b" <italic>E. coli</italic></article-title><year>2001</year></element-citation></ref>"
        b"</ref-list></back></article>"
    )
    (entry,), _ = gold_from_jats(xml)
    assert entry.text == "H2O in E. coli 2001"


def test_jats_refuses_entities() -> None:
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        b'<article><back><ref-list><ref id="r"><mixed-citation>&e;</mixed-citation></ref></ref-list>'
        b"</back></article>"
    )
    entries, _ = gold_from_jats(evil)
    assert "root:" not in (entries[0].text or "")


def test_aux_citations_one_instance_per_key_per_command() -> None:
    aux = "\\citation{a,b}\n\\citation{a}\n\\citation{zzz}\n"
    got = _aux_citations(aux, {"a": 1, "b": 2})
    assert [(c.page, c.index) for c in got] == [(None, 1), (None, 1), (None, 2)]


# -- hyperref oracle ------------------------------------------------------------------------------


def link(
    page: int, dest: str, x0: float, x1: float, top: float, right: float = 300.0, gap: str = ""
) -> LinkCitation:
    return LinkCitation(page=page, dest=dest, x0=x0, x1=x1, top=top, right_edge=right, gap_text=gap)


def test_collapse_links_merges_pieces_of_one_citation() -> None:
    links = [
        link(1, "cite.a", 100, 130, 50),  # \citet name
        link(1, "cite.a", 135, 150, 50),  # \citet year: same line, within 40 pt -> merged
        link(1, "cite.a", 260, 299, 70),  # ends at the right edge ...
        link(1, "cite.a", 72, 90, 82),  # ... continues on the next line -> merged
        link(1, "cite.a", 200, 210, 120),  # a later repeat on the page stays separate
        link(2, "cite.a", 200, 210, 120),  # another page
        link(2, "cite.b", 215, 225, 120),
    ]
    out = collapse_links(links)
    assert [(c.page, c.dest, c.top) for c in out] == [
        (1, "cite.a", 50),
        (1, "cite.a", 70),
        (1, "cite.a", 120),
        (2, "cite.a", 120),
        (2, "cite.b", 120),
    ]


def test_link_citations_expand_printed_ranges() -> None:
    anchors = {
        k: GoldAnchor(name=f"cite.{k}", key=k, page=3, x=0, top=10.0 * i) for i, k in enumerate("abcde", 1)
    }
    entries = [
        GoldEntry(index=i, key=k, text=None, fields=GoldFields(), field_method="bib", anchor=anchors[k])
        for i, k in enumerate("abcde", 1)
    ]
    links = [
        link(1, "cite.a", 10, 15, 50),
        link(1, "cite.d", 20, 25, 50, gap="\u2013"),
        link(1, "cite.e", 30, 35, 50, gap=", "),
    ]
    got = _link_citations(links, entries, list(anchors.values()))
    assert [c.index for c in got] == [1, 2, 3, 4, 5]


def test_hyperref_oracle_on_a_fixture(fixtures_dir: Path) -> None:
    anchors = cite_destinations((fixtures_dir / "unsrt_cite.pdf").read_bytes())
    keys = [i.key for i in bbl_items((fixtures_dir / "unsrt_cite.bbl").read_text(encoding="utf-8"))]
    assert sorted(a.key for a in anchors) == sorted(keys)
    assert all(a.page in (3, 4) for a in anchors)
    anchors2, links = hyperref_oracle(fixtures_dir / "unsrt_cite.pdf")
    assert anchors2 == anchors
    assert all(x.dest.startswith("cite.") for x in links)
    no_anchors, no_links = hyperref_oracle(fixtures_dir / "splncs04_llncs.pdf")
    assert no_anchors == () and no_links == ()


def _fixture_doc(name: str) -> DocumentSource:
    return DocumentSource(
        id=f"synth-{name.replace('_', '-')}",
        group="synthetic",
        title=name,
        licence="MIT",
        attribution="fixture",
        selection="test",
        pdf_path=f"tests/fixtures/pdf/{name}.pdf",
        gold_kind="fixture",
        gold_path=f"tests/fixtures/pdf/{name}",
    )


def test_derive_gold_for_fixtures(repo_root: Path, tmp_path: Path) -> None:
    g = derive_gold(_fixture_doc("unsrt_cite"), tmp_path, repo_root)
    assert g.entries_source == "fixture:bbl+bib" and len(g.entries) == 16
    assert g.anchors_valid and all(e.anchor is not None for e in g.entries)
    # 15 \cite commands with 20 keys in the source; the links give the same 20 instances.
    assert len(g.source_citations) == 20 and len(g.link_citations) == 20
    assert g.entries[0].fields.title == "Attention is All you Need"
    assert g.entries[0].fields.authors is not None and g.entries[0].fields.authors[0] == "Vaswani"
    harvard = derive_gold(_fixture_doc("harvard_agsm"), tmp_path, repo_root)
    assert len(harvard.entries) == 6 and not harvard.anchors_valid
    biblatex = derive_gold(_fixture_doc("biblatex_authoryear"), tmp_path, repo_root)
    assert len(biblatex.entries) == 6 and biblatex.source_citation_kind is None
    assert all(e.text is None for e in biblatex.entries)


def test_derive_gold_for_negative_and_missing_sources(tmp_path: Path, repo_root: Path) -> None:
    neg = DocumentSource(
        id="neg",
        group="negative",
        title="n",
        licence="MIT",
        attribution="a",
        selection="s",
        pdf_path="tests/fixtures/pdf/image_only.pdf",
        expect_no_references=True,
    )
    g = derive_gold(neg, tmp_path, repo_root)
    assert g.expect_no_references and g.entries == ()
    assert g.entries_source == "none-expected"
    none = DocumentSource(
        id="x",
        group="arxiv",
        title="x",
        licence="CC-BY-4.0",
        attribution="a",
        selection="s",
        pdf_path="tests/fixtures/pdf/unsrt_cite.pdf",
        notes="no source",
    )
    g2 = derive_gold(none, tmp_path, repo_root)
    assert g2.entries_source == "none" and not g2.has_entries and g2.notes == ("no source",)


def _generated_extraction(fixtures_dir: Path, document_id: str = "k-0001") -> GoldExtraction:
    from citeproof_bench.gold import GoldAuthor, GoldExtractedEntry, GoldExtraction
    from citeproof_bench.gold import GoldCitation as GenCitation
    from citeproof_bench.gold import GoldFields as GenFields

    keys = [i.key for i in bbl_items((fixtures_dir / "unsrt_cite.bbl").read_text(encoding="utf-8"))]
    return GoldExtraction(
        document_id=document_id,
        case_id="k-0001",
        split="dev",
        style="unsrt",
        layout="onecolumn",
        cite_mode="numeric",
        entries=tuple(
            GoldExtractedEntry(
                order=i,
                key=k,
                fields=GenFields(
                    title=f"T{i}",
                    authors=(GoldAuthor(family="Doe", initials="J"),),
                    year=2000 + i,
                    entry_type="article",
                ),
            )
            for i, k in enumerate(keys, 1)
        ),
        citations=(
            GenCitation(order=1, command="cite", keys=(keys[0], keys[1])),
            GenCitation(order=2, command="nocite", keys=(keys[2],)),
            GenCitation(order=3, command="citep", keys=(keys[0],)),
        ),
        generator="manuscript@1.0",
        seed=1,
    )


def test_gold_from_generator(fixtures_dir: Path) -> None:
    extraction = _generated_extraction(fixtures_dir)
    g = gold_from_generator(extraction, fixtures_dir / "unsrt_cite.pdf")
    assert g.entries_source == "generator:manuscript@1.0" and g.split == "dev"
    assert (
        len(g.entries) == 16 and g.entries[0].fields.authors == ("Doe",) and g.entries[0].fields.year == 2001
    )
    assert [c.index for c in g.source_citations] == [1, 1, 2]
    assert g.source_citation_kind == "generator"
    assert g.anchors_valid and g.pages


def _deposit(tmp_path: Path, fixtures_dir: Path, *, pin: str | None = None) -> tuple[Path, Path]:
    data = (fixtures_dir / "unsrt_cite.pdf").read_bytes()
    deposit = tmp_path / "deposit"
    (deposit / "pdf").mkdir(parents=True)
    (deposit / "pdf" / "K-dev-001.pdf").write_bytes(data)
    digest = pin if pin is not None else hashlib.sha256(data).hexdigest()
    (deposit / "deposit-manifest.json").write_text(
        json.dumps({"files": {"pdf/K-dev-001.pdf": digest}}), encoding="utf-8"
    )
    gold = tmp_path / "corpus" / "gold" / "extraction.jsonl"
    gold.parent.mkdir(parents=True)
    gold.write_text(
        _generated_extraction(fixtures_dir, "K-dev-001.pdf").model_dump_json() + "\n", encoding="utf-8"
    )
    bbl = (fixtures_dir / "unsrt_cite.bbl").read_bytes()
    case = tmp_path / "corpus" / "cases" / "k-0001"
    case.mkdir(parents=True)
    (case / "main.bbl").write_bytes(bbl)
    row = {"case_id": "k-0001", "inputs": {"main.bbl": hashlib.sha256(bbl).hexdigest()}}
    (gold.parent / "cases.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    return gold, deposit


def test_generated_jobs_check_pins_and_name_documents(tmp_path: Path, fixtures_dir: Path) -> None:
    gold, deposit = _deposit(tmp_path, fixtures_dir)
    (job,) = generated_jobs(gold, deposit)
    assert job.doc_id == "gen-K-dev-001" and job.pdf == deposit / "pdf" / "K-dev-001.pdf"
    g = job.make_gold()
    assert g.doc_id == "gen-K-dev-001" and g.group == "generated" and len(g.entries) == 16
    # Entry texts come from the pinned case .bbl, matched by key.
    assert all(e.text for e in g.entries)
    first = bbl_items((fixtures_dir / "unsrt_cite.bbl").read_text(encoding="utf-8"))[0]
    assert g.entries[0].text == latex_to_text(first.latex)


def test_generated_jobs_refuse_an_altered_bbl(tmp_path: Path, fixtures_dir: Path) -> None:
    gold, deposit = _deposit(tmp_path, fixtures_dir)
    (gold.parent.parent / "cases" / "k-0001" / "main.bbl").write_text("altered", encoding="utf-8")
    with pytest.raises(ValueError, match=r"k-0001/main\.bbl"):
        generated_jobs(gold, deposit)


def test_generated_jobs_refuse_altered_or_unlisted_pdfs(tmp_path: Path, fixtures_dir: Path) -> None:
    gold, deposit = _deposit(tmp_path, fixtures_dir, pin="0" * 64)
    with pytest.raises(ValueError, match="SHA-256"):
        generated_jobs(gold, deposit)
    (deposit / "deposit-manifest.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="not listed"):
        generated_jobs(gold, deposit)
