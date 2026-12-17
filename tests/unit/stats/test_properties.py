"""Property tests: ratios never exceed 1, distributions sum to their numerator, totals are the
sum of their strata, every subject falls into exactly one class, and the metrics do not depend
on the order of the entries in the bibliography."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.model.enums import Outcome, RetractionStatus, Verdict
from citeproof.model.manifest import AnalysisResult
from citeproof.model.metrics import MetricValue
from tests.unit.stats import helpers as h

pytestmark = pytest.mark.property

TEMPLATES = (
    "@article{%s, author = {Doe, Jane and Roe, R.}, title = {T}, journal = {Nature}, year = {2020}, doi = {10.5555/%s}}",
    "@article{%s, author = {Smith, A.}, title = {T}, journal = {J. Mach. Learn. Res.}, year = {2019}}",
    "@article{%s, author = {Poe, A. and others}, title = {T}, year = {2018}}",
    "@inproceedings{%s, author = {Vaswani, Ashish}, title = {T}, booktitle = {NeurIPS}, year = {2017}}",
    "@inproceedings{%s, author = {He, K.}, title = {T}, year = {in press}}",
    "@book{%s, editor = {Roe, Richard}, title = {T}, publisher = {Springer}, year = {2001}}",
    "@book{%s, author = {Knuth, Donald}, title = {T}, year = {1984}}",
    "@misc{%s, title = {T}, eprinttype = {arXiv}, eprint = {1901.00001}}",
    "@misc{%s, title = {T}}",
    "@phdthesis{%s, author = {Doe}, title = {T}, school = {MIT}, year = {2015}}",
    "@techreport{%s, author = {Lee, Ann}, title = {T}, year = {2010}}",
    "@manual{%s, title = {T}}",
)
VERDICTS = (None, Verdict.VERIFIED, Verdict.UNRESOLVED, Verdict.UNVERIFIED, Verdict.NOT_CHECKED)


@dataclass(frozen=True)
class Spec:
    templates: tuple[int, ...]
    verdicts: tuple[int, ...]
    cites: tuple[int, ...]
    groups: int
    order: tuple[int, ...]


@st.composite
def specs(draw: st.DrawFn) -> Spec:
    n = draw(st.integers(min_value=0, max_value=14))
    templates = tuple(draw(st.lists(st.integers(0, len(TEMPLATES) - 1), min_size=n, max_size=n)))
    verdicts = tuple(draw(st.lists(st.integers(0, len(VERDICTS) - 1), min_size=n, max_size=n)))
    cites = tuple(draw(st.lists(st.integers(0, 2), min_size=n, max_size=n)))
    groups = draw(st.integers(0, n // 2))
    order = tuple(draw(st.permutations(range(n))))
    return Spec(templates, verdicts, cites, groups, order)


def build(spec: Spec, permuted: bool) -> AnalysisResult:
    keys = [f"k{i:02d}" for i in range(len(spec.templates))]
    entries = [
        TEMPLATES[t].replace("%s", key, 1).replace("%s", key)
        for t, key in zip(spec.templates, keys, strict=True)
    ]
    order = spec.order if permuted else tuple(range(len(entries)))
    recs = h.records("\n".join(entries[i] for i in order) + "\n")
    k = h.by_key(recs)
    verifications = []
    for key, v in zip(keys, spec.verdicts, strict=True):
        verdict = VERDICTS[v]
        if verdict is None:
            continue
        outcome = Outcome.FOUND if verdict is Verdict.VERIFIED else Outcome.UNAVAILABLE
        verifications.append(
            h.verification(
                k[key],
                verdict,
                rows=[h.coverage("crossref", outcome)],
                status=RetractionStatus.NONE_FOUND if v % 2 else RetractionStatus.NOT_CHECKED,
            )
        )
    citations = []
    ordinal = 0
    for key, n in zip(keys, spec.cites, strict=True):
        for _ in range(n):
            citations.append(h.cite(ordinal, [k[key]]))
            ordinal += 1
    groups = [
        h.group("confirmed" if g % 2 else "probable", [k[keys[2 * g]], k[keys[2 * g + 1]]], k[keys[2 * g]])
        for g in range(spec.groups)
    ]
    return AnalysisResult.canonical(
        records=recs, verifications=verifications, citations=citations, duplicate_groups=groups
    )


def compute(result: AnalysisResult) -> tuple[MetricValue, ...]:
    return h.compute(result, authors=[h.person("Doe", "Jane")]).metrics


SETTINGS = settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SETTINGS
@given(specs())
def test_invariants(spec: Spec) -> None:
    metrics = compute(build(spec, permuted=False))
    n_e = len(spec.templates)
    sizes = {h.E: n_e, h.U: n_e - spec.groups}
    for m in metrics:
        if m.kind == "ratio":
            assert m.denominator is not None and m.numerator <= m.denominator
            assert m.value is None or m.value <= "1.000000"
            assert (m.value is None) == (m.denominator == 0)
        if m.kind == "distribution":
            assert sum(m.breakdown.values()) == m.numerator
            if m.key != "author_distribution":
                assert m.denominator == m.numerator  # single-valued
            else:
                assert m.denominator is not None and m.numerator >= m.denominator
        if m.kind != "count" and not m.stratum and m.key not in ("field_completeness", "author_distribution"):
            assert m.denominator is not None
            assert m.denominator + m.excluded_unknown + m.not_applicable == sizes[m.population], m.key
    for key in ("field_completeness", "entry_completeness", "duplicate_groups", "related_link_count"):
        for population in (h.E, h.U):
            total = [m for m in metrics if m.key == key and m.population is population and m.stratum == ""]
            strata = [m for m in metrics if m.key == key and m.population is population and m.stratum]
            if not total:
                continue
            assert total[0].numerator == sum(s.numerator for s in strata)
            if total[0].denominator is not None:
                assert total[0].denominator == sum(s.denominator or 0 for s in strata)
    assert h.value(metrics, "unique_publications", h.U).numerator == sizes[h.U]


@SETTINGS
@given(specs())
def test_invariant_under_entry_order(spec: Spec) -> None:
    assert compute(build(spec, permuted=False)) == compute(build(spec, permuted=True))
