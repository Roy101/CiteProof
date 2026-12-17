"""Reference and citation extraction on the PDF fixture corpus, against exact ground truth.

Ground truth comes from each fixture's own sources (:mod:`tests.unit.pdf_refs.oracle`): the
``.bbl`` items, the ``.bib`` records and the citation commands of the ``.tex`` file. The
thresholds are those of the reference and citation acceptance criteria:

* entry count 100 % on every fixture;
* entry boundary agreement 100 % on hyperref fixtures and at least 98 % on the others;
* in-text citations, instance level: precision >= 0.99 and recall >= 0.98, both for the text
  patterns alone and with hyperref links merged in;
* title, first-author family name and year exactly right for at least 97 % of the fields;
* footnote markers are never citations;
* every disagreement with the ground truth carries an uncertainty reason.
"""

from __future__ import annotations

from collections import Counter
from fractions import Fraction

import pytest

from citeproof.core.refparse.reasons import REASONS
from citeproof.extract.pdf.anchors import cite_links, locate_anchors
from citeproof.extract.pdf.layout import analyze_layout
from citeproof.extract.pdf.sections import locate_reference_section
from citeproof.extract.pdf.selfcheck import ExtractedEntry
from citeproof.model.enums import Confidence
from tests.integration.pdf_adapters.corpus_support import HYPERREF, NAMES, meta, read_fixture
from tests.unit.pdf_refs.oracle import (
    alnum,
    bbl_items,
    bbl_keys,
    extracted_first_family,
    extraction,
    fold,
    gold_instances,
    item_text,
    predicted_instances,
    truth_for,
)

WITH_REFS = [n for n in NAMES if meta(n)["references"] > 0]
HYPERREF_WITH_REFS = [n for n in HYPERREF if n in WITH_REFS]
NO_HYPERREF = [n for n in WITH_REFS if n not in HYPERREF]

#: Reasons that only describe how an entry was found; they do not explain a wrong value.
INFORMATIONAL = {
    "author_list_truncated",
    "entry_split_by_indent",
    "entry_split_by_spacing",
    "split_by_hyperref_anchor",
    "page_label_unavailable",
}

START_CHARS = 30


def _explains(e: ExtractedEntry) -> bool:
    return bool(set(e.uncertainty.reasons) - INFORMATIONAL)


#: The parsed field each checked value comes from.
_FIELD_OF = {"title": "title", "family": "author", "year": "year"}


def _explains_field(e: ExtractedEntry, field: str) -> bool:
    """The wrong value is explained by its own field: below-high confidence, a reason or an
    alternative reading on that field. A field that was not read at all needs an entry reason."""
    fv = next((f for f in e.fields if f.name == _FIELD_OF[field]), None)
    if fv is None:
        return _explains(e)
    u = fv.uncertainty
    weak = u.confidence in (Confidence.MEDIUM, Confidence.LOW, Confidence.UNKNOWN)
    return weak or bool(set(u.reasons) - INFORMATIONAL) or bool(u.alternatives)


# -- entries ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", WITH_REFS)
def test_entry_count_is_exact(name: str) -> None:
    x = extraction(name)
    assert x.status == "ok"
    assert len(x.entries) == meta(name)["references"] == len(bbl_items(name))
    assert [e.ordinal for e in x.entries] == list(range(1, len(x.entries) + 1))


def _boundary_ok(name: str) -> list[bool]:
    """Per entry: it starts where its ``.bbl`` item starts and does not run into the next item."""
    x = extraction(name)
    items = bbl_items(name)
    out: list[bool] = []
    starts = [alnum(item_text(t))[:START_CHARS] for _, t in items]
    for i, e in enumerate(x.entries):
        text = alnum(e.raw_text)
        label = alnum(e.label or "") if e.raw_text.startswith(("[", e.label or "\0")) else ""
        body = text[len(label) :] if label and text.startswith(label) else text
        ok = body.startswith(starts[i])
        if i + 1 < len(starts):
            ok = ok and starts[i + 1] not in body
        else:
            ok = ok and len(body) <= len(alnum(item_text(items[i][1]))) + 40
        out.append(ok)
    return out


@pytest.mark.parametrize("name", [n for n in HYPERREF_WITH_REFS if bbl_items(n)[0][1]])
def test_entry_boundaries_on_hyperref_fixtures_are_exact(name: str) -> None:
    assert all(_boundary_ok(name)), name


@pytest.mark.parametrize("name", HYPERREF_WITH_REFS)
def test_entries_carry_their_hyperref_keys(name: str) -> None:
    x = extraction(name)
    assert [e.key for e in x.entries] == list(bbl_keys(name))
    assert x.anchors_agree is True


def test_entry_boundaries_without_hyperref_reach_the_threshold() -> None:
    flags = [ok for n in NO_HYPERREF for ok in _boundary_ok(n)]
    assert len(flags) == sum(meta(n)["references"] for n in NO_HYPERREF)
    assert Fraction(sum(flags), len(flags)) >= Fraction(98, 100)


def test_biblatex_entries_follow_the_bbl_keys() -> None:
    x = extraction("biblatex_authoryear")
    assert [e.key for e in x.entries] == list(bbl_keys("biblatex_authoryear"))
    truths = truth_for("biblatex_authoryear")
    for i, (e, t) in enumerate(zip(x.entries, truths, strict=True)):
        text = fold(e.raw_text)
        assert text.startswith(fold(t.first_family))
        assert fold(t.title) in text
        # the entry stops before the next item: neither its title nor its first author follow
        if i + 1 < len(truths):
            nxt = truths[i + 1]
            assert fold(nxt.title) not in text
            assert fold(nxt.first_family + " ") not in text[len(fold(t.first_family)) + 1 :] or (
                nxt.first_family == t.first_family
            )


# -- fields ----------------------------------------------------------------------------------------


def _field_results() -> list[tuple[str, int, str, bool, ExtractedEntry]]:
    out = []
    for name in WITH_REFS:
        x = extraction(name)
        for e, t in zip(x.entries, truth_for(name), strict=True):
            title = e.value("title")
            family = extracted_first_family(e)
            year = e.value("year")
            out.append((name, e.ordinal, "title", title is not None and fold(title) == fold(t.title), e))
            out.append(
                (name, e.ordinal, "family", family is not None and fold(family) == fold(t.first_family), e)
            )
            out.append((name, e.ordinal, "year", year == t.year, e))
    return out


def test_title_first_author_and_year_reach_the_threshold() -> None:
    results = _field_results()
    good = sum(1 for r in results if r[3])
    assert Fraction(good, len(results)) >= Fraction(97, 100), [r[:3] for r in results if not r[3]]
    for field in ("title", "family", "year"):
        sub = [r for r in results if r[2] == field]
        assert Fraction(sum(1 for r in sub if r[3]), len(sub)) >= Fraction(95, 100), field


def test_every_wrong_field_carries_an_uncertainty_reason() -> None:
    silent = [(n, o, f) for n, o, f, ok, e in _field_results() if not ok and not _explains_field(e, f)]
    assert silent == []


def test_entry_reasons_are_registered_and_sorted() -> None:
    for name in WITH_REFS:
        for e in extraction(name).entries:
            assert list(e.uncertainty.reasons) == sorted(set(e.uncertainty.reasons))
            assert set(e.uncertainty.reasons) <= set(REASONS)
            for f in e.fields:
                if f.text_span is not None:
                    s, t = f.text_span
                    assert 0 <= s <= t <= len(e.raw_text)


# -- citations -------------------------------------------------------------------------------------


def _pooled(text_only: bool) -> tuple[Fraction, Fraction]:
    tp = pred = gold = 0
    for name in WITH_REFS:
        g = gold_instances(name)
        p = predicted_instances(extraction(name), text_only=text_only)
        tp += sum((g & p).values())
        pred += sum(p.values())
        gold += sum(g.values())
    return Fraction(tp, pred), Fraction(tp, gold)


@pytest.mark.parametrize("text_only", [True, False], ids=["text_patterns", "with_links"])
def test_citation_precision_and_recall(text_only: bool) -> None:
    precision, recall = _pooled(text_only)
    assert precision >= Fraction(99, 100), float(precision)
    assert recall >= Fraction(98, 100), float(recall)


def test_every_citation_disagreement_carries_a_reason() -> None:
    """A citation the text patterns miss is either recovered from its hyperref link or its
    entry's parse is marked uncertain; an extra citation says why it was accepted."""
    for name in WITH_REFS:
        x = extraction(name)
        g = gold_instances(name)
        p = predicted_instances(x, text_only=True)
        recovered = predicted_instances(x) - p
        for entry in (g - p - recovered).elements():
            assert _explains(x.entries[entry - 1]), (name, entry)
        for entry in (p - g).elements():  # extra: the citation must say why
            cites = [c for c in x.citations if entry in c.entries]
            assert any(set(c.uncertainty.reasons) - INFORMATIONAL for c in cites), (name, entry)


@pytest.mark.parametrize("name", HYPERREF_WITH_REFS)
def test_text_citations_agree_with_hyperref_links(name: str) -> None:
    x = extraction(name)
    assert not [d for d in x.diagnostics if d.code == "pdf.anchor_mismatch"]
    keys = list(bbl_keys(name))
    for c in x.citations:
        for t in c.targets:
            if t.key is not None and len(t.entries) == 1:
                assert keys[t.entries[0] - 1] == t.key


def test_footnote_markers_are_never_citations() -> None:
    x = extraction("superscript_cite")
    sup = [c for c in x.citations if c.kind == "superscript"]
    assert predicted_instances(x) == gold_instances("superscript_cite")
    assert all(c.text != "^{1}" for c in sup)
    (d,) = [d for d in x.diagnostics if d.code == "pdf.selfcheck.superscript_ambiguous"]
    assert d.args == {"number": "1", "page": "1"}
    for name in WITH_REFS:
        for c in extraction(name).citations:
            assert c.context != "footnote" or c.kind != "superscript"


def test_superscript_citations_are_gated_and_marked() -> None:
    for name in WITH_REFS:
        for c in extraction(name).citations:
            if c.kind == "superscript":
                assert "superscript_citation_gated" in c.uncertainty.reasons


def test_citation_pages_and_labels() -> None:
    x = extraction("roman_frontmatter")
    labels = meta("roman_frontmatter")["page_labels"]
    for c in x.citations:
        assert c.page_label == labels[c.page - 1]
        assert ("page_label_unavailable" in c.uncertainty.reasons) == (c.page_label is None)
    assert {c.page_label for c in x.citations} >= {"1"}
    unsrt = extraction("unsrt_cite")
    assert {c.page for c in unsrt.citations} == {1, 2}
    assert all(
        c.page_label is None and "page_label_unavailable" in c.uncertainty.reasons for c in unsrt.citations
    )


def test_compressed_and_ieee_ranges_expand() -> None:
    first = extraction("unsrt_cite").citations[0]
    assert first.text == "[1\u20134]" and first.entries == (1, 2, 3, 4)
    ieee = [c for c in extraction("ieeetran_conf").citations if len(c.entries) > 1]
    # "[13], [14]" prints two bracket groups: two citation instances, not one group
    assert [c.entries for c in ieee] == [(3, 4, 5, 6)]
    singles = [c.entries for c in extraction("ieeetran_conf").citations if len(c.entries) == 1]
    assert (13,) in singles and (14,) in singles


def test_citations_are_sorted_and_numbered_in_reading_order() -> None:
    for name in WITH_REFS:
        cites = extraction(name).citations
        assert [c.ordinal for c in cites] == list(range(1, len(cites) + 1))
        keys = [(c.line_order, c.offset) for c in cites]
        assert keys == sorted(keys)


# -- anchors and links -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", HYPERREF_WITH_REFS)
def test_every_anchor_marks_the_first_line_of_its_entry(name: str) -> None:
    raw = read_fixture(name)
    layout = analyze_layout(raw)
    section = locate_reference_section(layout).section
    assert section is not None
    anchors = locate_anchors(raw, layout, section.lines)
    assert [a.key for a in anchors] == list(bbl_keys(name))
    firsts = {e.key: e for e in extraction(name).entries}
    by_order = {ln.order: ln for ln in section.lines}
    for a in anchors:
        assert a.line_order is not None
        line = by_order[a.line_order]
        assert alnum(firsts[a.key].raw_text).startswith(alnum(line.text)[:20])


@pytest.mark.parametrize("name", HYPERREF_WITH_REFS)
def test_merged_links_count_one_per_linked_citation(name: str) -> None:
    raw = read_fixture(name)
    layout = analyze_layout(raw)
    section = locate_reference_section(layout).section
    assert section is not None
    links = cite_links(raw, layout, (section.start, section.end))
    order = {k: i for i, k in enumerate(bbl_keys(name), 1)}
    got = Counter(order[lk.key] for lk in links)
    gold = gold_instances(name)
    # Compressed ranges link only their end points ([1-4] links 1 and 4); otherwise exact.
    assert not got - gold
    if name in ("acm_reference", "chicago", "plainnat_twocol", "roman_frontmatter", "biblatex_authoryear"):
        assert got == gold


# -- self-checks -----------------------------------------------------------------------------------


def test_selfcheck_reports_on_the_corpus() -> None:
    codes = {n: {d.code for d in extraction(n).diagnostics} for n in WITH_REFS}
    for name in WITH_REFS:
        assert "pdf.numbering_gap" not in codes[name]
        assert "pdf.selfcheck.anchor_count" not in codes[name]
        assert "pdf.selfcheck.entry_too_long" not in codes[name]
    assert "pdf.selfcheck.excluded_lines" in codes["fullwidth_float"]


def test_unreadable_and_textless_fixtures() -> None:
    x = extraction("image_only")
    assert x.status == "no_text_layer" and x.entries == () and x.citations == ()
    assert any(d.code == "pdf.no_text_layer" for d in x.diagnostics)


def _doi_field(name: str, key: str) -> tuple[str | None, tuple[str | None, ...], tuple[str, ...]]:
    x = extraction(name)
    (e,) = [e for e in x.entries if e.key == key or (e.key is None and key in e.raw_text)]
    (f,) = [f for f in e.fields if f.name == "doi"]
    return f.value, tuple(a.reading for a in f.uncertainty.alternatives), f.uncertainty.reasons


def test_doi_broken_across_lines_has_alternative_readings() -> None:
    value, alts, reasons = _doi_field("biblatex_authoryear", "hochreiter1997long")
    assert value == "10.1162/neco.1997.9.8.1735"
    assert alts == ("10.1162/neco",) and "doi_reading_alternatives" in reasons
    value, alts, reasons = _doi_field("splncs04_llncs", "Shannon")
    assert value == "10.1002/j.1538-7305.1948.tb01338.x"
    assert alts == ("10.1002/j.15387305.1948.tb01338.x",) and "doi_reading_alternatives" in reasons
    # a break after "/" is certain
    value, alts, reasons = _doi_field("plainnat_twocol", "devlin2019bert")
    assert value == "10.18653/v1/N19-1423" and alts == () and "doi_reading_alternatives" not in reasons


def test_dehyphenation_decisions_are_logged_with_the_word_list_hash() -> None:
    x = extraction("unsrt_cite")
    (jumper,) = [e for e in x.entries if e.key == "jumper2021highly"]
    (d,) = [d for d in jumper.decisions if d.result == "AlphaFold"]
    assert d.ambiguous and d.alternative == "Al-phaFold"
    assert "dehyphenation_ambiguous" in jumper.uncertainty.reasons
    (title,) = [f for f in jumper.fields if f.name == "title"]
    assert [a.reading for a in title.uncertainty.alternatives] == [
        "Highly accurate protein structure prediction with Al-phaFold"
    ]
    assert x.wordlist.name == "wordlists/scowl-american-english.txt"
    assert x.wordlist.sha256 == "9e66281f7e51445eab6857488ff6e3d768afffadb7fb1adbef5e4617bee4a53b"
