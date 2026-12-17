"""Ordering facts: first-citation order (minimal violations), sorted citation groups, numbering
gaps, duplicate labels and alphabetical order of printed lists."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.consistency.ordering import (
    DUPLICATE_LABEL,
    NUMBERING_GAP,
    SORT_ORDER,
    analyze_ordering,
    citation_numbers,
    duplicate_label_findings,
    first_citation_violations,
    increasing_subsequence,
    labels_sorted,
    numbering_gap_findings,
    sort_order_findings,
)
from citeproof.model.citation import CitationOccurrence
from citeproof.model.enums import CitationVia, RecordSourceFormat
from citeproof.model.location import SourceLocation
from tests.integration.extraction.helpers import PDF_ID, corpus_project, normalized, record, run_front
from tests.unit.consistency.helpers import project

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "consistency"
PDF = RecordSourceFormat.PDF_REFERENCE


def _seq(*groups: tuple[int, ...], printed: bool = True) -> list[tuple[str, tuple[int, ...], bool]]:
    return [(f"c{i}", g, printed) for i, g in enumerate(groups)]


@pytest.mark.parametrize(
    ("groups", "expected"),
    [
        (((1,), (2,), (3,)), {}),
        (((1, 2, 3, 4), (4,), (5,), (2, 3)), {}),
        (((2,), (3,), (4,), (5,), (1,)), {"c4": (1,)}),
        (((5,), (1,), (2,), (3,), (4,)), {"c0": (5,)}),
        (((2,), (1,), (3,)), {"c0": (2,)}),
        (((1,), (3, 2)), {}),  # a printed group is read in ascending order
    ],
)
def test_first_citation_violations(
    groups: tuple[tuple[int, ...], ...], expected: dict[str, tuple[int, ...]]
) -> None:
    assert first_citation_violations(_seq(*groups)) == expected


def test_latex_citations_keep_written_order() -> None:
    assert first_citation_violations(_seq((1,), (3, 2), printed=False)) == {"c1": (3,)}


@settings(max_examples=200, deadline=None)
@given(st.lists(st.integers(min_value=1, max_value=30), max_size=40))
def test_increasing_subsequence_is_longest_and_increasing(values: list[int]) -> None:
    idx = increasing_subsequence(values)
    picked = [values[i] for i in idx]
    assert list(idx) == sorted(idx)
    assert all(a < b for a, b in itertools.pairwise(picked))
    # dynamic-programming reference length
    best = [1] * len(values)
    for i in range(len(values)):
        for j in range(i):
            if values[j] < values[i]:
                best[i] = max(best[i], best[j] + 1)
    assert len(idx) == (max(best) if values else 0)
    nondecreasing = [values[i] for i in increasing_subsequence(values, strict=False)]
    assert all(a <= b for a, b in itertools.pairwise(nondecreasing))


@settings(max_examples=100, deadline=None)
@given(st.permutations(list(range(1, 9))))
def test_violations_are_minimal_for_a_permutation(perm: list[int]) -> None:
    out = first_citation_violations(_seq(*[(n,) for n in perm]))
    flagged = {n for v in out.values() for n in v}
    kept = [n for n in perm if n not in flagged]
    assert kept == sorted(kept)
    assert len(kept) == len(increasing_subsequence(perm))


def test_labels_sorted() -> None:
    assert labels_sorted((1, 2, 5)) and labels_sorted((4,)) and not labels_sorted((7, 2, 5))


def _occ(
    n: int,
    *,
    labels: tuple[str, ...] = (),
    keys: tuple[str, ...] = (),
    via: CitationVia = CitationVia.PDF_TEXT,
) -> CitationOccurrence:
    return CitationOccurrence(
        occurrence_id=f"{'a' * 16}:c{n}",
        via=via,
        keys=keys,
        labels=labels,
        command="cite" if via is CitationVia.LATEX_COMMAND else None,
        location=SourceLocation(path="x"),
    )


def test_citation_numbers() -> None:
    assert citation_numbers(_occ(1, labels=("3", "1")), {}) == ((3, 1), True)
    assert citation_numbers(_occ(1, labels=("Smith 2020",)), {}) is None
    latex = _occ(2, keys=("b", "A"), via=CitationVia.LATEX_COMMAND)
    assert citation_numbers(latex, {"a": 1, "b": 2}) == ((2, 1), False)
    assert citation_numbers(latex, {"a": 1}) is None


def _list(*labels: str | None, families: tuple[str, ...] = ()) -> tuple:
    recs = []
    for i, lab in enumerate(labels):
        fam = families[i] if families else f"Name{i}"
        recs.append(
            record(
                PDF_ID,
                i,
                PDF,
                label=lab,
                fields={"author": f"{fam}, A.", "title": f"Title {i}", "year": "2020"},
            )
        )
    return normalized(recs)


def test_numbering_gap() -> None:
    gaps = numbering_gap_findings(_list("[1]", "[2]", "[5]", "[6]", "[8]"))
    assert sorted(f.message_args["detail"] for f in gaps) == ["3-4 (before [5])", "7 (before [8])"]
    assert all(f.discriminator.startswith("before:pdf:") for f in gaps)
    assert numbering_gap_findings(_list("[1]", "[2]", "[3]")) == ()
    assert numbering_gap_findings(_list("[2]", "[3]"))[0].original == "1"
    assert numbering_gap_findings(_list("[Knu84]", "[Lam94]")) == ()


def test_duplicate_labels() -> None:
    dups = duplicate_label_findings(_list("[1]", "[2]", "[2]", "[3]"))
    assert len(dups) == 1 and dups[0].original == "[2]"
    assert dups[0].discriminator.startswith("dup:pdf:")
    assert duplicate_label_findings(_list("[1]", "[2]")) == ()
    # unlabelled author-year list: same first author, author count class and year
    same = _list(None, None, None, families=("Garcia", "Garcia", "Lee"))
    assert len(duplicate_label_findings(same)) == 1
    assert duplicate_label_findings(_list(None, None, families=("Garcia", "Lee"))) == ()


def test_sort_order() -> None:
    ok = _list(None, None, None, families=("Adams", "Brown", "Brown"))
    assert sort_order_findings(ok) == ()
    bad = _list(None, None, None, None, families=("Smith", "Adams", "Brown", "Clark"))
    found = sort_order_findings(bad)
    assert [f.original for f in found] == ["smith"]
    assert "out of alphabetical order" in found[0].message_args["detail"]
    # particles: bibtex sorts 'von Neumann' under v, biblatex under N; either order is accepted
    vn = normalized(
        [
            record(PDF_ID, 0, PDF, fields={"author": "Moore, A.", "title": "a", "year": "2020"}),
            record(PDF_ID, 1, PDF, fields={"author": "von Neumann, J.", "title": "b", "year": "2020"}),
            record(PDF_ID, 2, PDF, fields={"author": "Ziegler, K.", "title": "c", "year": "2020"}),
        ]
    )
    assert sort_order_findings(vn) == ()


def test_numeric_pdf_fixture(tmp_path: Path) -> None:
    p = project(tmp_path, {"numeric_planted.pdf": (GOLDEN / "pdf" / "numeric_planted.pdf").read_bytes()})
    facts = p.citations
    assert [f.order_violation_labels for f in facts] == [("2",), (), (), (), (), (), ()]
    assert [f.labels_sorted for f in facts] == [True, True, False, True, True, True, True]
    assert p.out.document_facts.numeric_order_violations == 1
    assert NUMBERING_GAP not in p.out.document_facts.stage_findings
    assert DUPLICATE_LABEL not in p.out.document_facts.stage_findings


def test_clean_numeric_corpus_pdf(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "unsrt_cite", ("pdf",)))
    out = analyze_ordering(front.document, front.aligned.links)
    assert out.violations == {}
    assert out.violation_count == 0
    assert all(out.sorted_labels.values())
    assert NUMBERING_GAP not in out.findings and DUPLICATE_LABEL not in out.findings


def test_latex_numbers_come_from_the_printed_list(tmp_path: Path) -> None:
    p = project(tmp_path, {"paper.tex": (GOLDEN / "latex_numeric" / "paper.tex").read_text(encoding="utf-8")})
    facts = p.citations
    assert [f.order_violation_labels for f in facts] == [("2",), (), (), (), ()]
    assert all(f.labels_sorted is None for f in facts)  # the printed order of LaTeX citations is unknown
    findings = p.out.document_facts.stage_findings
    assert [f.message_args["detail"] for f in findings[NUMBERING_GAP]] == ["3 (before [4])"]
    assert len(findings[DUPLICATE_LABEL]) == 1 and findings[DUPLICATE_LABEL][0].original == "[5]"


def test_bbl_numbers_and_alphabetical_list(tmp_path: Path) -> None:
    # ieeetran_conf: the .bbl is in citation order, so the citations are in sequence while the
    # list is not alphabetical (the sort-order finding is for alphabetical styles only)
    front = run_front(tmp_path, corpus_project(tmp_path, "ieeetran_conf", ("tex", "bbl")))
    out = analyze_ordering(front.document, front.aligned.links)
    assert out.violation_count == 0 and out.violations == {}
    assert SORT_ORDER in out.findings


def test_alphabetical_corpus_list_is_sorted(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "chicago", ("pdf",)))
    out = analyze_ordering(front.document, front.aligned.links)
    assert SORT_ORDER not in out.findings
    assert DUPLICATE_LABEL not in out.findings
    assert out.violation_count is None  # author-year citations have no numbers


def _with_printed_year(rec, printed: str):  # type: ignore[no-untyped-def]
    """``rec`` with a reference text whose year is printed as ``printed`` (``2020a``)."""
    raw = f"A. Garcia. {rec.fields['title'].value}. Journal, {printed}."
    start = raw.index(printed)
    year = rec.fields["year"].model_copy(update={"text_span": (start, start + 4)})
    return rec.model_copy(update={"raw_text": raw, "fields": {**rec.fields, "year": year}})


def test_year_suffixes_tell_author_year_labels_apart() -> None:
    a, b = _list(None, None, families=("Garcia", "Garcia"))
    assert duplicate_label_findings((_with_printed_year(a, "2020a"), _with_printed_year(b, "2020b"))) == ()
    # the same suffix twice, or no suffix, is still a duplicate label
    same = (_with_printed_year(a, "2020a"), _with_printed_year(b, "2020a"))
    assert len(duplicate_label_findings(same)) == 1
    plain = (_with_printed_year(a, "2020"), _with_printed_year(b, "2020"))
    assert len(duplicate_label_findings(plain)) == 1


SORTED_BIB = r"""
@inproceedings{sonmez2012, author = {Sonmez, A. E. and Webb, A. G.}, title = {Image guided spectroscopies},
  booktitle = {BIBE}, year = {2012}}
@article{vanhuy2017, author = {{Van Huy}, L. and Long, P.}, title = {A customer satisfaction index},
  journal = {International Journal of Strategic Decision Sciences}, year = {2017}}
@article{vivier1993, author = {Vivier, P. M. and Sorrell, R.}, title = {Infant mortality}, journal = {J},
  year = {1993}}
"""

SORTED_BBL = r"""\begin{thebibliography}{3}

\bibitem[Sonmez and Webb(2012)]{sonmez2012}
A.~E. Sonmez and A.~G. Webb.
\newblock Image guided spectroscopies.
\newblock In \emph{BIBE}, 2012.

\bibitem[{Van Huy} and Long(2017)]{vanhuy2017}
L.~{Van Huy} and P.~Long.
\newblock A customer satisfaction index.
\newblock \emph{International Journal of Strategic Decision Sciences}, 2017.

\bibitem[Vivier and Sorrell(1993)]{vivier1993}
P.~M. Vivier and R.~Sorrell.
\newblock Infant mortality.
\newblock \emph{J}, 1993.

\end{thebibliography}
"""


def test_sort_key_comes_from_the_bib_entry(tmp_path: Path) -> None:
    # Minimised from a benchmark manuscript: plainnat sorted '{Van Huy}, L.' under V, but the
    # printed 'L.~{Van Huy}' was read with the family name 'Huy' and the item was reported as
    # out of alphabetical order.
    p = project(tmp_path, {"refs.bib": SORTED_BIB, "main.bbl": SORTED_BBL})
    assert SORT_ORDER not in p.out.document_facts.stage_findings


def test_printed_list_out_of_order_is_still_reported(tmp_path: Path) -> None:
    items = SORTED_BBL.split("\n\n")
    swapped = "\n\n".join([items[0], items[2], items[1], *items[3:]])
    p = project(tmp_path, {"refs.bib": SORTED_BIB, "main.bbl": swapped})
    assert SORT_ORDER in p.out.document_facts.stage_findings
