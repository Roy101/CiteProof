"""Coverage facts: unresolved keys and labels, cited-but-missing, uncited entries, the
``\\nocite{*}`` wildcard, manuscripts without citations and page numbers of PDF citations."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.core.consistency.coverage import (
    NO_CITATIONS,
    analyze_coverage,
    display_key,
    match_author_year_label,
    numeric_label,
    parse_author_year_label,
    pdf_label_status,
    primary_records,
)
from citeproof.model.document import Document, InputArtifact
from citeproof.model.duplicates import DuplicateGroup
from citeproof.model.enums import InputFormat, InputRole, RecordSourceFormat
from citeproof.pipeline.stages.consistency import consistency_facts
from tests.integration.extraction.helpers import (
    BIB_ID,
    PDF_ID,
    WORKS,
    corpus_project,
    normalized,
    printed,
    record,
    run_front,
)
from tests.unit.consistency.helpers import facts_of, project

BIB = r"""
@article{alpha2020, author = {Alpha, Ann}, title = {First}, journal = {J. One}, year = {2020}}
@article{Beta2021, author = {Beta, Bob}, title = {Second}, journal = {J. Two}, year = {2021}}
@article{gamma2022, author = {Gamma, Gil}, title = {Third}, journal = {J. Three}, year = {2022}}
"""


def test_unresolved_keys_cited_but_missing_and_uncited(tmp_path: Path) -> None:
    tex = r"""\documentclass{article}\begin{document}
A \cite{alpha2020,nothere}. B \citep{beta2021}. C \cite{alsomissing}.
\bibliographystyle{plain}\bibliography{refs}\end{document}
"""
    p = project(tmp_path, {"paper.tex": tex, "refs.bib": BIB})
    cits = p.citations
    assert [c.unresolved_keys for c in cits] == [("nothere",), (), ("alsomissing",)]
    assert [c.resolved for c in cits] == [False, True, False]
    doc = p.out.document_facts
    assert doc.cited_but_missing == ("alsomissing", "nothere")
    # 'beta2021' resolves case-insensitively to 'Beta2021' (bibtex keys are case-insensitive)
    assert doc.uncited == ("gamma2022",)
    assert NO_CITATIONS not in doc.stage_findings


def test_clean_manuscript_has_no_coverage_findings(tmp_path: Path) -> None:
    tex = r"""\documentclass{article}\begin{document}
\cite{alpha2020} \cite{Beta2021} \cite{gamma2022}
\bibliographystyle{plain}\bibliography{refs}\end{document}
"""
    p = project(tmp_path, {"paper.tex": tex, "refs.bib": BIB})
    assert all(c.unresolved_keys == () and c.resolved for c in p.citations)
    assert p.out.document_facts.cited_but_missing == ()
    assert p.out.document_facts.uncited == ()


def test_nocite_wildcard_is_never_missing_and_cites_everything(tmp_path: Path) -> None:
    tex = r"""\documentclass{article}\begin{document}
\cite{alpha2020}\nocite{*}
\bibliographystyle{plain}\bibliography{refs}\end{document}
"""
    p = project(tmp_path, {"paper.tex": tex, "refs.bib": BIB})
    assert all(c.unresolved_keys == () for c in p.citations)
    assert p.out.document_facts.cited_but_missing == ()
    assert p.out.document_facts.uncited == ()


def test_manuscript_without_bibliography_is_not_judged(tmp_path: Path) -> None:
    tex = r"""\documentclass{article}\begin{document}\cite{a,b}\end{document}"""
    p = project(tmp_path, {"paper.tex": tex})
    assert p.citations[0].unresolved_keys == ()
    assert p.out.document_facts.cited_but_missing == ()


@pytest.mark.parametrize(
    ("files", "disc", "detail"),
    [
        (
            {"paper.tex": "\\documentclass{article}\\begin{document}No citations.\\end{document}\n"},
            "latex",
            "no citation command was found in 'paper.tex'",
        ),
    ],
)
def test_no_citations_finding(tmp_path: Path, files: dict[str, str], disc: str, detail: str) -> None:
    p = project(tmp_path, {**files, "refs.bib": BIB})
    found = p.out.document_facts.stage_findings[NO_CITATIONS]
    assert [f.discriminator for f in found] == [disc]
    assert found[0].message_args["detail"] == detail
    assert found[0].location is not None and found[0].location.path == "paper.tex"
    # no citations: coverage is not applicable, so nothing is reported as uncited
    assert p.out.document_facts.uncited == ()


def test_no_citations_in_an_image_only_pdf(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "image_only", ("pdf",)))
    found = analyze_coverage(front.document).findings
    assert [f.discriminator for f in found] == ["pdf"]
    assert "image_only.pdf" in found[0].message_args["detail"]


def test_bibliography_alone_reports_nothing(tmp_path: Path) -> None:
    p = project(tmp_path, {"refs.bib": BIB})
    assert p.out.document_facts.stage_findings == {}
    assert p.out.document_facts.uncited == ()


# -- PDF labels -----------------------------------------------------------------------------------


def _pdf_refs() -> tuple:
    return normalized(
        [
            record(PDF_ID, 0, RecordSourceFormat.PDF_REFERENCE, fields=printed("he2016deep")),
            record(PDF_ID, 1, RecordSourceFormat.PDF_REFERENCE, fields=printed("lecun2015deep")),
        ]
    )


def test_author_year_label_parsing() -> None:
    lab = parse_author_year_label("Smith et al. (2019a)")
    assert (
        lab is not None
        and lab.families == ("Smith",)
        and lab.et_al
        and lab.year == 2019
        and lab.suffix == "a"
    )
    lab = parse_author_year_label("e.g. LeCun, Bengio & Hinton, 2015")
    assert lab is not None and lab.families == ("LeCun", "Bengio", "Hinton") and not lab.et_al
    lab = parse_author_year_label("van der Berg and Smith 2001")
    assert lab is not None and lab.families == ("van der Berg", "Smith")
    assert parse_author_year_label("12") is None
    assert parse_author_year_label("(2019)") is None


def test_pdf_label_status() -> None:
    refs = _pdf_refs()
    numbered = tuple(r.model_copy(update={"label": f"[{i + 1}]"}) for i, r in enumerate(refs))
    assert pdf_label_status("2", numbered, unresolved_targets=False) == "resolved"
    assert pdf_label_status("3", numbered, unresolved_targets=False) == "missing"
    assert pdf_label_status("[1]", numbered, unresolved_targets=False) == "resolved"
    # author-year labels resolved by the extractor are trusted
    assert pdf_label_status("Nobody 1999", refs, unresolved_targets=False) == "resolved"
    assert pdf_label_status("He et al. 2016", refs, unresolved_targets=True) == "resolved"
    assert pdf_label_status("He et al. 2017", refs, unresolved_targets=True) == "attributed"
    assert pdf_label_status("Nobody 1999", refs, unresolved_targets=True) == "missing"
    match = match_author_year_label("LeCun et al., 2015", refs)
    assert match is not None and match.exact and match.record is refs[1]


def test_pdf_number_inside_the_printed_numbering_is_not_missing() -> None:
    # Minimised from R-dev-004 (IEEEtran PDF): the extractor recovered [1]..[7], [10]..[16],
    # [18]..[37]; '[9]' was printed but not separated, so "Citation '9' does not exist in the
    # bibliography" was false.
    refs = _pdf_refs()
    gap = (refs[0].model_copy(update={"label": "[1]"}), refs[1].model_copy(update={"label": "[10]"}))
    assert pdf_label_status("9", gap, unresolved_targets=False) == "resolved"
    # beyond the numbering of a list that is not 1..N it is not judged either
    assert pdf_label_status("11", gap, unresolved_targets=False) == "resolved"
    # beyond the numbering of a continuous list it is missing
    numbered = tuple(r.model_copy(update={"label": f"[{i + 1}]"}) for i, r in enumerate(refs))
    assert pdf_label_status("9", numbered, unresolved_targets=False) == "missing"


def test_display_key_and_numeric_label() -> None:
    refs = _pdf_refs()
    assert display_key(refs[0]) == "He 2016"
    assert display_key(refs[0].model_copy(update={"label": "[1]"})) == "[1]"
    assert numeric_label("[12]") == 12 and numeric_label("3.") == 3 and numeric_label("Knu84") is None


def test_primary_records_prefers_bib_and_counts_groups_once() -> None:
    recs = normalized(
        [
            record(BIB_ID, 0, RecordSourceFormat.BIBTEX_ENTRY, key="a", fields=WORKS["he2016deep"]),
            record(BIB_ID, 1, RecordSourceFormat.BIBTEX_ENTRY, key="b", fields=WORKS["he2016deep"]),
            record(PDF_ID, 0, RecordSourceFormat.PDF_REFERENCE, fields=printed("he2016deep")),
        ]
    )
    arts = tuple(
        sorted(
            (
                InputArtifact(
                    artifact_id=BIB_ID,
                    path="refs.bib",
                    format=InputFormat.BIBTEX,
                    role=InputRole.BIBLIOGRAPHY,
                    size=1,
                ),
                InputArtifact(
                    artifact_id=PDF_ID,
                    path="paper.pdf",
                    format=InputFormat.PDF,
                    role=InputRole.MANUSCRIPT,
                    size=1,
                ),
            ),
            key=lambda a: a.artifact_id,
        )
    )
    doc = Document(artifacts=arts, records=recs)
    assert [r.key for r in primary_records(doc)] == ["a", "b"]
    ids = (recs[0].record_id, recs[1].record_id)
    group = DuplicateGroup.model_validate(
        {
            "group_id": DuplicateGroup.compute_id(ids),
            "class": "confirmed",
            "members": [
                {"record_id": r.record_id, "logical_key": r.logical_key, "key": r.key, "raw_text": r.raw_text}
                for r in recs[:2]
            ],
            "canonical_record_id": recs[1].record_id,
            "cannot_link_checked_all_pairs": True,
        }
    )
    assert [r.key for r in primary_records(doc, [group])] == ["b"]
    only_pdf = Document(artifacts=arts, records=(recs[2],))
    assert [r.source_format for r in primary_records(only_pdf)] == [RecordSourceFormat.PDF_REFERENCE]


# -- PDF corpus: pages and labels -------------------------------------------------------------------

#: Printed citations of ``unsrt_cite.pdf`` in reading order with their page (checked against the
#: text of each page: page 1 holds the introduction, page 2 the background section).
UNSRT_CITE = [
    (("1", "2", "3", "4"), 1),
    (("4",), 1),
    (("5",), 1),
    (("2", "3"), 1),
    (("6",), 1),
    (("7",), 1),
    (("8",), 1),
    (("9",), 2),
    (("10",), 2),
    (("11", "12"), 2),
    (("13",), 2),
    (("14",), 2),
    (("15",), 2),
    (("16",), 2),
    (("1",), 2),
]


def test_pdf_citation_pages_and_labels_match_the_corpus(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "unsrt_cite", ("pdf",)))
    out = consistency_facts(front.document, front.aligned.links)
    got = [(f.labels, f.page) for _, f in out.citation_facts]
    assert got == UNSRT_CITE
    assert all(f.unresolved_keys == () and f.resolved for _, f in out.citation_facts)
    # refs.bib holds two synthetic entries the manuscript does not cite
    assert out.document_facts.uncited == ("mueller2020robust", "nguyen2018accent")


def test_author_year_pdf_pages_and_labels(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "chicago", ("pdf",)))
    out = consistency_facts(front.document, front.aligned.links)
    got = [(f.labels, f.page) for _, f in out.citation_facts]
    assert got == [
        (("Knuth 1984",), 1),
        (("Lamport 1994",), 1),
        (("Goossens et al. 1994",), 1),
        (("Shannon, 1948",), 1),
        (("Fellegi and Sunter, 1969",), 1),
        (("Hochreiter and Schmidhuber, 1997", "LeCun et al., 2015"), 1),
    ]
    assert all(f.unresolved_keys == () and f.attribution_mismatches == () for _, f in out.citation_facts)
    # the PDF's own references are all cited; the uncited ones are .bib entries
    pdf_display = {
        display_key(r) for r in front.document.records if r.source_format is RecordSourceFormat.PDF_REFERENCE
    }
    assert not pdf_display & set(out.document_facts.uncited)


def test_facts_keep_pages_of_pdf_citations(tmp_path: Path) -> None:
    pdf = (
        Path(__file__).resolve().parents[2] / "golden" / "consistency" / "pdf" / "numeric_planted.pdf"
    ).read_bytes()
    p = project(tmp_path, {"numeric_planted.pdf": pdf})
    assert [(f.labels, f.page) for f in facts_of(p).values()] == [
        (("2",), 1),
        (("1",), 1),
        (("3", "1"), 1),
        (("1",), 1),
        (("4",), 2),
        (("3",), 2),
        (("5",), 2),
    ]
    assert p.out.document_facts.uncited == ("[6]",)
    uncited = [r for r in p.document.records if r.label == "[6]"]
    assert uncited[0].location.pdf_page == 2
