"""End to end: ``citeproof extract`` in fresh processes on the synthetic PDF corpus, scored.

The synthetic documents have exact gold (their own ``.bbl``, ``.bib`` and ``.aux``), so the
reference and citation acceptance criteria of the PDF extraction work apply:

* entry count exact on every document;
* entry boundaries: strict agreement 100 % on hyperref documents (blind condition, scored
  against the anchors), lenient agreement at least 98 % elsewhere;
* in-text citations: precision at least 0.99 and recall at least 0.98 (instance level);
* title and year exactly right for at least 97 % of the fields with gold;
* the image-only negative control yields no entry and an explicit outcome;
* the scoring is deterministic: two scorings of the same runs give identical rows.
"""

from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import pytest
from citeproof_bench.pdf_fetch import DocumentSource, load_sources
from citeproof_bench.score.extraction import (
    CONDITIONS,
    Condition,
    DocScore,
    aggregate,
    derive_gold,
    parse_prediction,
    run_extract,
    score_document,
)

pytestmark = pytest.mark.skipif(
    shutil.which("citeproof") is None
    and not (Path(__file__).resolve().parents[3] / ".venv" / "bin" / "citeproof").is_file(),
    reason="the citeproof command is not installed",
)


def _docs() -> list[DocumentSource]:
    return [d for d in load_sources() if d.group == "synthetic" or d.id == "neg-image-only"]


@pytest.fixture(scope="module")
def scores(tmp_path_factory: pytest.TempPathFactory, repo_root: Path) -> list[DocScore]:
    out = tmp_path_factory.mktemp("e-synth")
    docs = _docs()
    golds = {d.id: derive_gold(d, out, repo_root) for d in docs}
    jobs: list[tuple[DocumentSource, Condition]] = [(d, c) for d in docs for c in CONDITIONS]

    def one(job: tuple[DocumentSource, Condition]) -> DocScore:
        d, cond = job
        run_dir = out / cond / d.id
        rec = run_extract(repo_root / d.pdf_path, run_dir, cond, as_of="2026-12-15")
        report = json.loads((run_dir / "report.json").read_bytes()) if rec.report_path else None
        return score_document(golds[d.id], parse_prediction(report, rec.exit_code), cond)

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(one, jobs))


def _rate(rows: list[dict[str, object]], metric: str, stratum: str, cond: str) -> Fraction:
    row = next(
        r
        for r in rows
        if r["metric"] == metric
        and r["stratum"] == stratum
        and r["split"] == "all"
        and r["variant"] == cond
        and r["method"] == "micro"
    )
    num, den = row["numerator"], row["denominator"]
    assert isinstance(num, int) and isinstance(den, int) and den > 0, row
    return Fraction(num, den)


def test_entry_counts_are_exact(scores: list[DocScore]) -> None:
    wrong = [
        (s.doc_id, s.condition, s.n_pred, s.n_gold)
        for s in scores
        if s.group == "synthetic" and not s.count_exact
    ]
    assert wrong == []


def test_entry_boundaries(scores: list[DocScore]) -> None:
    strict = [s for s in scores if s.group == "synthetic" and s.strict_available]
    assert strict, "no hyperref fixture was scored strictly"
    assert [(s.doc_id, s.strict_tp, s.n_gold) for s in strict if s.strict_tp != s.n_gold] == []
    others = [
        s for s in scores if s.group == "synthetic" and s.condition == "blind" and not s.strict_available
    ]
    lenient = [s for s in others if s.lenient_available]
    tp = sum(s.lenient_tp for s in lenient)
    gold = sum(s.n_gold for s in lenient)
    assert gold and Fraction(tp, gold) >= Fraction(98, 100)


def test_in_text_citations(scores: list[DocScore]) -> None:
    rows = aggregate(scores)
    for cond, source in (("assisted", "aux"), ("blind", "hyperref-links"), ("blind", "aux")):
        assert _rate(rows, f"E5.{source}.precision", "synthetic", cond) >= Fraction(99, 100), (cond, source)
        assert _rate(rows, f"E5.{source}.recall", "synthetic", cond) >= Fraction(98, 100), (cond, source)


def test_title_and_year(scores: list[DocScore]) -> None:
    rows = aggregate(scores)
    for cond in CONDITIONS:
        for field in ("title", "year"):
            assert _rate(rows, f"E4.conditional.{field}.recall", "synthetic", cond) >= Fraction(97, 100), (
                cond,
                field,
            )


def test_negative_control(scores: list[DocScore]) -> None:
    neg = [s for s in scores if s.doc_id == "neg-image-only"]
    assert len(neg) == 2
    assert all(s.n_pred == 0 and s.explicit_outcome for s in neg)


def test_scoring_is_deterministic(scores: list[DocScore]) -> None:
    assert aggregate(scores) == aggregate(list(reversed(scores)))
