"""The deterministic generators of suites C, F, W, H, D, S, K and the CP-SYN stratum."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import Any

import pytest
from citeproof_bench.generators import (
    corrupt,
    duplicates,
    fabricated,
    genuine,
    hybrid,
    manuscript,
    style,
    syntax,
    wrongdoi,
)
from citeproof_bench.generators.common import entry_from_fields, format_bib, latex_text, make_key
from citeproof_bench.generators.items import double_check
from citeproof_bench.generators.venues import NOT_REGISTERED, DoiProbes, venue_table
from citeproof_bench.gold import ADJUDICATION_PENDING
from citeproof_bench.pools import PoolWork, load_surnames
from citeproof_bench.seeds import item_rng, item_seed
from citeproof_bench.splits import split_for

SEED = 20261211


def _rng(gen: str, i: int) -> random.Random:
    return item_rng(SEED, gen, "1.0", 0, i)


def test_latex_text_escapes_specials() -> None:
    assert latex_text("A & B 50% #1 $x_y") == "A \\& B 50\\% \\#1 \\$x\\_y"
    assert "{" not in latex_text("{odd") and "\\" not in latex_text("a\\b").replace("\\textbackslash", "")


def test_genuine_items_carry_pending_adjudication(works: list[PoolWork]) -> None:
    classes: Counter[str] = Counter()
    for i, w in enumerate(works):
        item = genuine.genuine_item(w, item_seed(SEED, "genuine", "1.0", 0, i))
        classes[item.gold_class] += 1
        assert item.adjudication == ADJUDICATION_PENDING
        assert item.anchor == w.work_id
        assert item.double_check == double_check(w.work_id)
        if item.gold_class == "genuine_unindexed":
            assert item.gold_work is None or not item.gold_work.doi
    assert classes["genuine_clean"] > 0 and classes["genuine_unindexed"] >= 50
    share = sum(double_check(w.work_id) for w in works) / len(works)
    assert 0.15 < share < 0.25


def test_corrupt_items_are_deterministic_and_labelled(works: list[PoolWork]) -> None:
    ctx = corrupt.Context(
        by_domain={d: [w for w in works if w.domain == d] for d in {w.domain for w in works}}, as_of_year=2026
    )
    eligible = [w for w in works if corrupt.eligible(w)][:120]
    made = 0
    for i, w in enumerate(eligible):
        a = corrupt.corrupt_item(w, i, _rng("corrupt", i), i, ctx)
        b = corrupt.corrupt_item(w, i, _rng("corrupt", i), i, ctx)
        assert a == b
        if a is None:
            continue
        made += 1
        assert a.suite == "C" and a.corruptions
        assert set(a.corruptions) <= set(corrupt.CODES) | {"REAL"}
        assert a.gold_class in ("genuine_correctable", "genuine_identity_error")
        assert a.entry != entry_from_fields(w.fields)
        for diff in a.expected_diffs:
            assert diff.corruption in a.corruptions
    assert made >= 100


def test_fabricated_items_never_name_a_registered_work(works: list[PoolWork], data_dir) -> None:  # type: ignore[no-untyped-def]
    import json

    by_domain: dict[str, list[PoolWork]] = {
        d: [w for w in works if w.domain == d] for d in sorted({w.domain for w in works})
    }
    probes = DoiProbes.load(data_dir / "pools" / "probes" / "doi-ra.jsonl")
    vocab = json.loads((data_dir / "pools" / "vocab" / "titles.json").read_text(encoding="utf-8"))
    from citeproof_bench.generators.build import _relevance_table

    ctx = fabricated.FabContext(
        by_domain=by_domain,
        venues=venue_table(works),
        vocab=vocab,
        surnames=load_surnames(data_dir / "pools" / "names" / "surnames.jsonl"),
        probes=probes,
        as_of_year=2026,
        relevant=_relevance_table()[0],
    )
    types: Counter[str] = Counter()
    for i in range(60):
        item = fabricated.fabricated_item(i, 60, sorted(by_domain)[i % 4], _rng("fabricated", i), i, ctx)
        types[(item.generator_type or "").split("+")[0]] += 1
        assert item.gold_class == "fabricated" and item.gold_work is None and not item.describes_real_work
        assert item.detectable_by_design is not None
        doi = item.entry.values.get("doi")
        if item.detectable_by_design:
            assert doi and probes.answers.get(doi.lower()) == NOT_REGISTERED
    assert set(types) == {"F-TOTAL", "F-RECOMB", "F-REALAUTH", "F-PLACEHOLDER", "F-FUTURE"}


def test_wrong_doi_items(works: list[PoolWork], data_dir) -> None:  # type: ignore[no-untyped-def]
    probes = DoiProbes.load(data_dir / "pools" / "probes" / "doi-ra.jsonl")
    ctx = wrongdoi.WContext(works=works, by_id={w.work_id: w for w in works}, probes=probes)
    by_id = ctx.by_id
    seen = set()
    for i in range(40):
        code = wrongdoi.code_for_index(i, 40)
        item = wrongdoi.wrong_doi_item(code, _rng("wrongdoi", i), i, ctx, set())
        if item is None:
            continue
        seen.add(code)
        assert item.corruptions == (code,)
        doi = item.entry.values.get("doi")
        anchor = by_id[item.anchor]
        if code in ("W-HIJACK", "W-NEAR"):
            assert doi and doi != anchor.fields.doi and item.gold_class == "wrong_doi"
            assert any(by_id[r].fields.doi == doi for r in item.related_works)
        if code == "W-TYPO-UNREG":
            assert item.gold_class == "genuine_broken_doi" and doi is not None
            assert probes.answers[doi.lower()] == NOT_REGISTERED
        if code == "W-PDFBREAK":
            assert item.pdfbreak and item.gold_class == "genuine_clean"
    assert {"W-HIJACK", "W-NEAR", "W-TYPO-UNREG", "W-PDFBREAK"} <= seen


def test_hybrid_partner_rules(works: list[PoolWork]) -> None:
    pool = [w for w in works if hybrid.eligible(w)]
    made = 0
    for i, x in enumerate(pool[:80]):
        code = hybrid.code_for_index(i, 80)
        item = hybrid.hybrid_item(code, x, pool, _rng("hybrid", i), i)
        if item is None:
            continue
        made += 1
        assert item.gold_class == "hybrid"
        partner = item.extra["other_source"]
        assert partner in item.related_works and item.extra["title_source"] == x.work_id
        y = next(w for w in pool if w.work_id == partner)
        assert split_for(y.work_id) == split_for(x.work_id)
        assert item.entry.values.get("title")
    assert made >= 40


def test_duplicate_file_groups_and_negatives(works: list[PoolWork]) -> None:
    split_works = [w for w in works if split_for(w.work_id) == "test"]
    by_id = {w.work_id: w for w in works}
    a = duplicates.build_file(
        "D-test-001", "test", 1, _rng("duplicates", 1), split_works, by_id, with_tex=True
    )
    b = duplicates.build_file(
        "D-test-001", "test", 1, _rng("duplicates", 1), split_works, by_id, with_tex=True
    )
    assert a.bib == b.bib and a.gold == b.gold and a.tex == b.tex
    assert a.gold is not None and a.tex is not None
    assert len(a.gold.groups) >= 8
    keys = {duplicates.logical(k, n) for k, n in _logical_keys(a.entries)}
    for g in a.gold.groups:
        assert set(g.keys) <= keys and g.canonical_key in g.keys
    assert 40 <= a.gold.entries <= 80
    assert any(r.kind == "unrelated" for r in a.gold.related) or a.gold.cannot_link


def _logical_keys(entries: Iterable[tuple[str, Any]]) -> Iterator[tuple[str, int]]:
    counts: Counter[str] = Counter()
    for key, _ in entries:
        folded = key.casefold()
        yield key, counts[folded]
        counts[folded] += 1


def test_manuscript_defects_and_controls(works: list[PoolWork]) -> None:
    pool = [w for w in works if split_for(w.work_id) == "dev"]
    m = manuscript.build_manuscript("K-dev-001", "dev", 7, _rng("manuscript", 7), pool, author_year=True)
    again = manuscript.build_manuscript("K-dev-001", "dev", 7, _rng("manuscript", 7), pool, author_year=True)
    assert m.tex == again.tex and m.bib == again.bib and m.issues == again.issues
    assert m.style == "plainnat" and "\\begin{document}" in m.tex
    assert {i.polarity for i in m.issues} == {"expected", "forbidden"}
    assert all(i.code in manuscript.DEFECTS or i.code.startswith("CONTROL-") for i in m.issues)
    for c in m.citations:
        for k in c.keys:
            assert k in m.tex


def test_style_perturbations_record_their_issues() -> None:
    bbl = (
        "\\begin{thebibliography}{2}\n\n"
        "\\bibitem[Smith(2020)]{a}\nJohn Smith and Ann Jones.\n\\newblock A title on graphs.\n"
        "\\newblock \\emph{Journal of Graphs}, 5(2):10--20, 2020.\n\n"
        "\\bibitem[Brown(2019)]{b}\nBob Brown.\n\\newblock Another title.\n"
        "\\newblock \\emph{Journal of Trees}, 7:1--9, 2019.\n\n\\end{thebibliography}\n"
    )
    from citeproof_bench import pools as pf

    work = PoolWork(
        work_id="doi:10.1000/a",
        domain="cs",
        work_kind="journal_article",
        identifiers={"doi": "10.1000/a"},
        registry="crossref",
        fields=pf.PoolFields(
            entry_type="article",
            title="A title on graphs",
            year=2020,
            authors=(pf.PoolAuthor(family="Smith", given="John"),),
        ),
        source_id="dblp-dump",
        licence="CC0-1.0",
        source_record="test",
        verifying_url="https://doi.org/10.1000/a",
    )
    applied = 0
    for n in range(12):
        res = style.perturb_bbl(
            bbl,
            {"a": work, "b": work},
            {"a": "key:a", "b": "key:b"},
            _rng("style", n),
            case_id="S-x-dev",
            split="dev",
            ordered=True,
        )
        expected = [i for i in res.issues if i.polarity == "expected"]
        assert (res.bbl != bbl) == bool(expected)
        applied += len(expected)
        for issue in expected:
            assert issue.rule_ids and issue.code in (*style.PERTURBATIONS, "S-ORDER")
            assert issue.logical_key in ("key:a", "key:b", None)
    assert applied > 0


@pytest.mark.parametrize("code", [c for c, _ in syntax.DEFECTS])
def test_syntax_defects_change_the_entry(code: str, works: list[PoolWork]) -> None:
    applied = 0
    for w in works[:300]:
        if w.fields.entry_type not in ("article", "inproceedings") or not w.fields.title:
            continue
        e = entry_from_fields(w.fields)
        key = make_key(e, "t")
        clean = format_bib([(key, e)])
        text = syntax.apply_defect(code, key, e, random.Random(1))  # noqa: S311 - deterministic test input
        if text is not None:
            assert text != clean and key in text
            applied += 1
    assert applied >= 5, code
