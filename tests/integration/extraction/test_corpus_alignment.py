"""Alignment acceptance on the PDF fixture corpus: every PDF reference links to its ``.bib``
entry (all of them for hyperref fixtures, at least 98% otherwise) and no link is wrong.

The oracle is the fixture's ``.bbl``: bibtex writes it in the order the list is typeset, so
item i names the key of PDF entry i (the hyperref fixtures confirm this with their anchors).
"""

from __future__ import annotations

import functools
import re
from fractions import Fraction

import pytest

from citeproof.config.models import CiteProofConfig
from citeproof.model.enums import LinkMethod, RecordSourceFormat
from tests.integration.extraction.helpers import (
    HYPERREF,
    NO_HYPERREF,
    PDF_SOURCES,
    WITH_REFERENCES,
    Front,
    corpus_project,
    meta,
    oracle_keys,
    pdf_to_source,
    run_front,
    scratch_dir,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]

NO_ANCHORS = CiteProofConfig(pdf={"use_hyperref_anchors": False})


@functools.cache
def front(name: str, extensions: tuple[str, ...], anchors: bool = True, shuffled: bool = False) -> Front:
    tmp = scratch_dir("citeproof-align-")
    paths = corpus_project(tmp, name, extensions)
    if shuffled:
        bib = tmp / meta(name)["bib"]
        bib.write_text(shuffle_bib(bib.read_text(encoding="utf-8")), encoding="utf-8")
    return run_front(tmp, paths, None if anchors else NO_ANCHORS)


def shuffle_bib(text: str) -> str:
    """The entries of a ``.bib`` text in a fixed scrambled order (reversed, then odd/even)."""
    head, *entries = re.split(r"(?m)^(?=@)", text)
    entries = [e if e.endswith("\n") else e + "\n" for e in reversed(entries)]
    scrambled = entries[1::2] + entries[0::2]
    assert sorted(scrambled) == sorted(entries) and scrambled != entries
    return head + "".join(scrambled)


def check_precision(name: str, links: dict[int, tuple[str, str]]) -> None:
    oracle = oracle_keys(name)
    wrong = {i: key for i, (key, _m) in links.items() if i >= len(oracle) or oracle[i] != key}
    assert wrong == {}, f"{name}: wrong links {wrong}"


@pytest.mark.parametrize("name", HYPERREF)
def test_hyperref_fixtures_link_every_reference_by_its_anchor(name: str) -> None:
    f = front(name, ("pdf",))
    links = pdf_to_source(f)
    oracle = oracle_keys(name)
    assert len(f.records(RecordSourceFormat.PDF_REFERENCE)) == len(oracle) == meta(name)["references"]
    assert links == {i: (k, "hyperref_anchor") for i, k in enumerate(oracle)}


@pytest.mark.parametrize("name", NO_HYPERREF)
def test_fixtures_without_hyperref_link_by_metadata_without_a_wrong_link(name: str) -> None:
    f = front(name, ("pdf",))
    links = pdf_to_source(f)
    check_precision(name, links)
    n = len(f.records(RecordSourceFormat.PDF_REFERENCE))
    assert Fraction(len(links), n) >= Fraction(98, 100), f"{name}: {len(links)} of {n} linked"
    assert {m for _k, m in links.values()} == {"metadata"}


def test_metadata_alone_links_at_least_98_percent_of_the_corpus_with_precision_one() -> None:
    """With hyperref anchors ignored, every fixture is aligned by metadata only."""
    linked = total = 0
    for name in WITH_REFERENCES:
        f = front(name, ("pdf",), anchors=False)
        links = pdf_to_source(f)
        check_precision(name, links)
        assert {m for _k, m in links.values()} <= {"metadata"}
        linked += len(links)
        total += len(f.records(RecordSourceFormat.PDF_REFERENCE))
    assert total > 100
    assert Fraction(linked, total) >= Fraction(98, 100), f"{linked} of {total}"


@pytest.mark.parametrize("name", WITH_REFERENCES)
def test_with_the_bbl_every_reference_links_to_its_entry_and_its_item(name: str) -> None:
    f = front(name, ("pdf", "bbl"))
    oracle = oracle_keys(name)
    links = pdf_to_source(f)
    check_precision(name, links)
    assert sorted(links) == list(range(len(oracle)))
    by_id = f.by_id()
    rendered = {
        by_id[link.right_record_id].ordinal: by_id[link.left_record_id].ordinal
        for link in f.aligned.links
        if by_id[link.right_record_id].source_format is RecordSourceFormat.PDF_REFERENCE
        and by_id[link.left_record_id].source_format
        in (RecordSourceFormat.BBL_BIBITEM, RecordSourceFormat.BIBLATEX_BBL_ENTRY)
    }
    assert rendered == {i: i for i in range(len(oracle))}
    key_links = [link for link in f.aligned.links if link.method is LinkMethod.KEY]
    assert len(key_links) == len(oracle)  # every .bbl item to its .bib entry
    expected = "hyperref_anchor" if meta(name)["hyperref"] else None
    if expected:
        assert {m for _k, m in links.values()} == {expected}
    assert f.aligned.findings == {}


@pytest.mark.parametrize("name", ["vancouver", "apalike", "ieeetran_conf", "harvard_agsm"])
def test_a_shuffled_bib_aligns_the_same_by_key_and_metadata(name: str) -> None:
    for ext in (("pdf",), ("pdf", "bbl")):
        plain = pdf_to_source(front(name, ext))
        shuffled = front(name, ext, shuffled=True)
        assert pdf_to_source(shuffled) == plain
        assert "order" not in {m for _k, m in pdf_to_source(shuffled).values()}


@pytest.mark.parametrize("name", ["vancouver", "chicago", "splncs04_llncs"])
def test_latex_citations_resolve_to_the_bib_entry_and_its_printed_reference(name: str) -> None:
    f = front(name, ("pdf", "tex"))
    oracle = oracle_keys(name)
    by_id = f.by_id()
    pdf_of_key = {
        k: r.record_id
        for r in f.records(RecordSourceFormat.PDF_REFERENCE)
        for i, k in enumerate(oracle)
        if r.ordinal == i
    }
    assert f.document.citations
    for occ in f.document.citations:
        assert occ.via.value == "latex_command"
        resolved = {by_id[r].key for r in occ.resolved_record_ids if by_id[r].key}
        assert resolved == set(occ.keys)
        for key in occ.keys:
            assert pdf_of_key[key] in occ.resolved_record_ids
    cited = {r for occ in f.document.citations for r in occ.resolved_record_ids}
    assert set(pdf_of_key.values()) <= cited


def test_shuffle_helper_changes_only_the_order() -> None:
    text = (PDF_SOURCES / "refs.bib").read_text(encoding="utf-8")
    out = shuffle_bib(text)
    assert out != text
    assert sorted(re.split(r"(?m)^(?=@)", out)[1:]) == sorted(
        e if e.endswith("\n") else e + "\n" for e in re.split(r"(?m)^(?=@)", text)[1:]
    )
