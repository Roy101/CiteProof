"""Acceptance on the rendered corpus: ``corpus/corpus.bib`` typeset by 19 BibTeX styles.

For every style the list's style family is detected, and for every reference the author
family names, the year and the title equal the source ``.bib`` values (titles up to letter
case, which the styles change). A title that the grammar cannot delimit uniquely must say so
(``field_boundary_ambiguous``, confidence LOW, the other readings as alternatives) and still
give the shortest reading as its value; it is never silently guessed.
"""

from __future__ import annotations

import shutil

import pytest

from citeproof.core.refparse.detect import detect_style, parse_reference_list
from citeproof.model.enums import Confidence
from tests.support.engines import engine_missing
from tests.unit.refparse import corpus_build
from tests.unit.refparse.helpers import expected, rendered, same_title

STYLES = sorted(rendered())

#: Catalogue style the detector should pick for each corpus style.
DETECTED: dict[str, str] = {
    "ACM-Reference-Format": "acm",
    "IEEEtran": "ieee",
    "abbrv": "plain",
    "abbrvnat": "natbib",
    "agsm": "harvard",
    "alpha": "alpha",
    "apalike": "apa",
    "chicago": "chicago",
    "dcu": "harvard",
    "elsarticle-harv": "elsevier-harv",
    "elsarticle-num": "elsevier-num",
    "ieeetr": "ieee",
    "plain": "plain",
    "plainnat": "natbib",
    "siam": "siam",
    "splncs04": "lncs",
    "unsrt": "plain",
    "unsrtnat": "natbib",
    "vancouver": "vancouver",
}


def test_corpus_covers_every_style_and_entry() -> None:
    keys = set(expected())
    assert len(keys) == 18
    assert set(DETECTED) == set(STYLES)
    for style in STYLES:
        assert {it["key"] for it in rendered()[style]["items"]} == keys, style


@pytest.mark.parametrize("style", STYLES)
def test_style_family_detected(style: str) -> None:
    data = rendered()[style]
    det = detect_style([it["text"] for it in data["items"]])
    assert det.family == data["family"]
    assert det.style == DETECTED[style]
    assert det.confidence in (Confidence.HIGH, Confidence.MEDIUM)
    assert "style_undetected" not in det.reasons


@pytest.mark.parametrize("style", STYLES)
def test_authors_year_title_match_source(style: str) -> None:
    items = rendered()[style]["items"]
    parsed = parse_reference_list([it["text"] for it in items])
    assert len(parsed) == len(items)
    for item, p in zip(items, parsed, strict=True):
        exp = expected()[item["key"]]
        ctx = f"{style}: {item['text']}"
        assert p.authors is not None, ctx
        families = p.authors.families
        if p.authors.truncated:  # "et al.": the printed names are a prefix of the list
            assert len(families) < len(exp.families), ctx
            assert families == exp.families[: len(families)], ctx
        else:
            assert families == exp.families, ctx
        assert p.value("year") == exp.year, ctx
        title = p.field("title")
        assert title is not None, ctx
        assert same_title(title.value, exp.title), ctx


@pytest.mark.parametrize("style", STYLES)
def test_ambiguous_titles_are_flagged_not_guessed(style: str) -> None:
    items = rendered()[style]["items"]
    for item, p in zip(items, parse_reference_list([it["text"] for it in items]), strict=True):
        title = p.field("title")
        assert title is not None
        unc = title.uncertainty
        if unc.confidence is Confidence.LOW:
            assert "field_boundary_ambiguous" in unc.reasons, item["text"]
            assert unc.alternatives, item["text"]
            assert all(a.reading and a.field_assignments == {"title": a.reading} for a in unc.alternatives)
            # alternatives are longer readings, in grammar order
            lengths = [len(a.reading or "") for a in unc.alternatives]
            assert lengths == sorted(lengths)
            assert all(n > len(title.value or "") for n in lengths)
            assert p.uncertainty.confidence is Confidence.LOW
            assert "field_boundary_ambiguous" in p.uncertainty.reasons
        else:
            assert "field_boundary_ambiguous" not in unc.reasons
            assert not unc.alternatives


def test_unique_titles_are_high_for_most_entries() -> None:
    """The grammars are not uselessly cautious: most corpus titles are delimited uniquely."""
    total = high = 0
    for style in STYLES:
        texts = [it["text"] for it in rendered()[style]["items"]]
        for p in parse_reference_list(texts):
            title = p.field("title")
            assert title is not None
            total += 1
            high += title.uncertainty.confidence.rank >= Confidence.HIGH.rank
    assert high / total > 0.9


def test_spans_point_at_the_values() -> None:
    for style in STYLES:
        texts = [it["text"] for it in rendered()[style]["items"]]
        for text, p in zip(texts, parse_reference_list(texts), strict=True):
            assert p.raw_text == text
            for f in p.fields:
                assert f.span is not None
                s, e = f.span
                assert 0 <= s <= e <= len(text)
                if f.name in ("author", "editor") or f.value is None:
                    continue
                assert " ".join(text[s:e].split()) == f.value, (style, f)


@pytest.mark.tex
def test_rendered_corpus_is_reproducible() -> None:
    if shutil.which("bibtex") is None:  # pragma: no cover - gated by the tex marker
        engine_missing("bibtex not installed")
    fresh = corpus_build.dump(corpus_build.build())
    assert fresh == corpus_build.RENDERED.read_text(encoding="utf-8")
