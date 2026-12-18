# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001
"""Property tests for the reference grammars: no exception on arbitrary strings, every span
inside ``raw_text``, registered reason codes, the uncertainty invariants, and deterministic
results within a process and across processes with different hash seeds."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.refparse.author_year import AUTHOR_YEAR_GRAMMARS, parse_author_year
from citeproof.core.refparse.authors import ParsedReference, parse_authors
from citeproof.core.refparse.detect import detect_style, entry_features, parse_reference, parse_reference_list
from citeproof.core.refparse.numeric import NUMERIC_GRAMMARS, parse_numeric
from citeproof.core.refparse.reasons import REASONS
from citeproof.model.enums import Confidence
from tests.unit.refparse.helpers import dump, rendered

pytestmark = pytest.mark.property

ROOT = Path(__file__).resolve().parents[3]

#: Fragments that exercise the grammars' delimiters, cues and name tokens.
FRAGMENTS = [
    *list(" ,.;:&()[]“”‘’\"'«»-–—…?!/\n\t"),
    "A.",
    "J.-P.",
    "Smith",
    "van",
    "de la",
    "Jr.",
    "SR",
    "III",
    "and",
    "et al.",
    "and others",
    "(Eds.)",
    "editors",
    "In:",
    "in",
    "pp.",
    "vol.",
    "no.",
    "2019",
    "2019a",
    "(2019)",
    "1999;",
    "12(3):45–67",
    "30 (2017) 5998",
    "n.d.",
    "doi:10.1000/x(1)",
    "https://doi.org/10.5555/abc",
    "http://example.org/a",
    "arXiv:1706.03762v2",
    "[1]",
    "12.",
    "[Knu84]",
    "———",
    "Ph.D. thesis",
    "Tech. Rep.",
    "Proc.",
    "Łukasz",
    "张伟",
    "Ñeco",
    "Title",
    "of",
    "the",
    "Press",
    "London:",
    "\ud800",
]
reference_like = st.lists(st.sampled_from(FRAGMENTS), max_size=40).map(" ".join)
any_text = st.text(st.characters(exclude_categories=()), max_size=200)
texts = st.one_of(reference_like, any_text)
STYLES = sorted({*NUMERIC_GRAMMARS, *AUTHOR_YEAR_GRAMMARS})


def _check(p: ParsedReference, text: str) -> None:
    assert p.raw_text == text
    n = len(text)
    for f in p.fields:
        if f.span is not None:
            s, e = f.span
            assert 0 <= s <= e <= n, f
        if f.value is None:
            assert f.uncertainty.confidence is Confidence.UNKNOWN, f
        for r in f.uncertainty.reasons:
            assert r in REASONS
        if f.uncertainty.confidence.rank < Confidence.HIGH.rank:
            assert f.uncertainty.reasons, f
        assert f.rule_id.startswith("refparse.") and "@" in f.rule_id
    if p.authors is not None:
        s, e = p.authors.span
        assert 0 <= s <= e <= n
        assert s <= p.authors.end <= n
        for pp in p.authors.persons:
            assert 0 <= pp.span[0] <= pp.span[1] <= n
    for r in p.uncertainty.reasons:
        assert r in REASONS
    starts = [f.span[0] if f.span else -1 for f in p.fields]
    assert starts == sorted(starts)


@given(texts)
def test_numeric_never_raises_and_spans_lie_inside(text: str) -> None:
    _check(parse_numeric(text), text)


@given(texts)
def test_author_year_never_raises_and_spans_lie_inside(text: str) -> None:
    _check(parse_author_year(text), text)


@given(texts, st.sampled_from(STYLES))
def test_every_style_grammar_never_raises(text: str, style: str) -> None:
    p = parse_reference(text, style)
    _check(p, text)
    assert p == parse_reference(text, style)  # deterministic within a process


@given(st.lists(texts, max_size=6))
def test_list_parsing_never_raises(items: list[str]) -> None:
    det = detect_style(items)
    out = parse_reference_list(items, det)
    assert len(out) == len(items)
    for text, p in zip(items, out, strict=True):
        _check(p, text)
    assert out == parse_reference_list(items, det)
    for t in items:
        entry_features(t)


@given(texts)
def test_author_parser_never_raises(text: str) -> None:
    r = parse_authors(text)
    if r is not None:
        assert 0 <= r.span[0] <= r.span[1] <= len(text)
        for pp in r.persons:
            assert pp.person.raw == text[pp.span[0] : pp.span[1]]


_SCRIPT = """
import json, sys
from citeproof.core.refparse.detect import detect_style, parse_reference_list
from tests.unit.refparse.helpers import dump, rendered
out = {}
for style, data in sorted(rendered().items()):
    texts = [it["text"] for it in data["items"]]
    det = detect_style(texts)
    out[style] = [det.style, [dump(p) for p in parse_reference_list(texts, det)]]
sys.stdout.write(json.dumps(out, sort_keys=True, ensure_ascii=False))
"""


def _run(seed: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["PYTHONHASHSEED"] = seed
    # The output holds names outside every legacy code page (cp1252 on Windows): UTF-8 both ways.
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(  # fixed interpreter and script
        [sys.executable, "-c", _SCRIPT],
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=True,
        timeout=300,
        encoding="utf-8",
    )
    return proc.stdout


def test_results_are_identical_across_processes_and_hash_seeds() -> None:
    first = _run("0")
    assert first == _run("1")
    assert first == _run("4242")
    here = {}
    for style, data in sorted(rendered().items()):
        texts = [it["text"] for it in data["items"]]
        det = detect_style(texts)
        here[style] = [det.style, [dump(p) for p in parse_reference_list(texts, det)]]
    assert json.loads(first) == json.loads(json.dumps(here, sort_keys=True, ensure_ascii=False))
