"""The consistency check functions and the CP-CONS / CP-COV rules (and the ordering rules of the
style pack) evaluated by the rule engine over facts from the consistency stage, with explicit
style facts: every rule has a positive and a negative case."""

from __future__ import annotations

from collections.abc import Sequence
from functools import cache
from pathlib import Path

import pytest

from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.checks.consistency import CHECKS
from citeproof.core.rules.context import build_engine_input, ctx_facts
from citeproof.core.rules.engine import run_rules
from citeproof.core.rules.loader import RuleSet, RuleSource, load_rules
from citeproof.model.enums import CitationVia, RecordSourceFormat
from citeproof.model.issue import Issue
from citeproof.model.rules_context import (
    CheckInput,
    CitationFacts,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    FieldFacts,
)
from tests.unit.consistency.helpers import Project, project

ROOT = Path(__file__).resolve().parents[3]
RULES = ROOT / "src" / "citeproof" / "data" / "rules"
GOLDEN = ROOT / "tests" / "golden" / "consistency"
AS_OF = "2026-12-11"
SPEC = {c.name: c for c in CHECKS}


@cache
def rule_set() -> RuleSet:
    sources = [
        RuleSource(name=name, text=(RULES / name).read_text(encoding="utf-8"), builtin=True)
        for name in ("citation-consistency.yaml", "manuscript-coverage.yaml", "style-compliance.yaml")
    ]
    return load_rules(sources, builtin_registry())


def run(p: Project, **style: str) -> list[Issue]:
    doc = p.document
    ctx = ctx_facts(AS_OF, input_formats=[a.format.value for a in doc.artifacts], **style)  # type: ignore[arg-type]
    inp = build_engine_input(
        doc,
        ctx,
        citation_facts_override=dict(p.out.citation_facts),
        document_facts_override=p.out.document_facts,
    )
    return list(run_rules(rule_set().rules, builtin_registry(), inp, as_of_date=AS_OF).issues)


def ids(issues: Sequence[Issue], rule_id: str) -> list[Issue]:
    return [i for i in issues if i.rule_id == rule_id]


def files(name: str, *names: str) -> dict[str, str | bytes]:
    out: dict[str, str | bytes] = {}
    for n in names:
        path = GOLDEN / name / n
        out[n] = path.read_bytes() if n.endswith(".pdf") else path.read_text(encoding="utf-8")
    return out


AUTHOR_YEAR = {
    "style": "plainnat",
    "style_class": "author-year",
    "reference_order": "alphabetical",
    "title_case_transform": "sentence",
    "backend": "bibtex",
}
NUMERIC_CITATION = {
    "style_class": "numeric",
    "reference_order": "citation",
    "title_case_transform": "sentence",
    "backend": "bibtex",
}


@pytest.fixture(scope="module")
def planted(tmp_path_factory: pytest.TempPathFactory) -> Project:
    return project(
        tmp_path_factory.mktemp("planted"), files("latex_planted", "paper.tex", "refs.bib", "paper.bbl")
    )


@pytest.fixture(scope="module")
def clean(tmp_path_factory: pytest.TempPathFactory) -> Project:
    return project(tmp_path_factory.mktemp("clean"), files("clean", "paper.tex", "refs.bib", "paper.bbl"))


# -- the check functions --------------------------------------------------------------------------


def _ctx(**kw: str) -> CtxFacts:
    return CtxFacts(as_of_year=2026, **kw)  # type: ignore[arg-type]


def _entry(raw_title: str, fmt: RecordSourceFormat = RecordSourceFormat.BIBTEX_ENTRY) -> EntryFacts:
    return EntryFacts(
        key="k",
        logical_key="key:k",
        type="article",
        original_type="article",
        source_format=fmt,
        fields={"title": FieldFacts(value=raw_title.strip("{}"), raw=raw_title, delimiter="brace")},
    )


def _entry_input(entry: EntryFacts, ctx: CtxFacts) -> CheckInput:
    return CheckInput(scope="entry", entry=entry, evidence={}, ctx=ctx)


def test_title_case_protection_check() -> None:
    fn = SPEC["consistency.title_case_protection"]
    entry = _entry("{Fast Bayesian inference for BERT models}")
    out = fn.fn(
        _entry_input(entry, _ctx(title_case_transform="sentence", backend="bibtex")), fn.params_model()
    )
    assert out.value is True
    assert [f.discriminator for f in out.findings] == ["BERT", "Bayesian"]
    assert out.expected == "Fast {Bayesian} inference for {BERT} models"
    assert all(f.field == "title" and f.message_args["token"] == f.discriminator for f in out.findings)
    assert fn.fn(_entry_input(entry, _ctx(title_case_transform="as-is")), fn.params_model()).value is False
    assert fn.fn(_entry_input(entry, _ctx()), fn.params_model()).value is None
    clean = _entry("{Fast {Bayesian} inference for {BERT} models}")
    assert fn.fn(_entry_input(clean, _ctx(title_case_transform="sentence")), fn.params_model()).value is False
    pdf = _entry("Fast Bayesian inference", RecordSourceFormat.PDF_REFERENCE)
    assert fn.fn(_entry_input(pdf, _ctx(title_case_transform="sentence")), fn.params_model()).value is None


def test_title_overprotected_check() -> None:
    fn = SPEC["consistency.title_overprotected"]
    out = fn.fn(_entry_input(_entry("{{Whole Title}}"), _ctx()), fn.params_model())
    assert out.value is True and out.expected == "Whole Title"
    assert fn.fn(_entry_input(_entry("{A {BERT} Title}"), _ctx()), fn.params_model()).value is False


def test_document_and_citation_checks() -> None:
    doc = DocumentFacts(
        record_count=3,
        citation_count=1,
        venue_abbreviation_mix=("J. Mach. Learn. Res.|abbreviated|in full",),
        author_format_mix=("initials|full names|he2015",),
    )
    ctx = _ctx()
    venue = SPEC["consistency.venue_abbreviation_mix"]
    out = venue.fn(CheckInput(scope="document", document=doc, ctx=ctx), venue.params_model())
    assert out.value is True
    assert out.findings[0].discriminator == "j mach learn res"
    assert out.findings[0].message_args == {
        "venue": "J. Mach. Learn. Res.",
        "form": "abbreviated",
        "prevailing": "in full",
    }
    fmt = SPEC["consistency.author_format_mix"]
    out = fmt.fn(CheckInput(scope="document", document=doc, ctx=ctx), fmt.params_model())
    assert out.findings[0].message_args == {"entry": "he2015", "form": "initials", "prevailing": "full names"}
    empty = DocumentFacts(record_count=0, citation_count=0)
    assert (
        venue.fn(CheckInput(scope="document", document=empty, ctx=ctx), venue.params_model()).value is False
    )
    attr = SPEC["consistency.attribution"]
    cit = CitationFacts(
        via=CitationVia.PDF_TEXT, attribution_mismatches=("smith2020:author", "smith2020:year")
    )
    out = attr.fn(CheckInput(scope="citation", citation=cit, ctx=ctx, document=empty), attr.params_model())
    assert [f.message_args["aspect"] for f in out.findings] == ["first author", "year"]
    none = CitationFacts(via=CitationVia.PDF_TEXT)
    assert (
        attr.fn(
            CheckInput(scope="citation", citation=none, ctx=ctx, document=empty), attr.params_model()
        ).value
        is False
    )


# -- rules over the planted and clean projects -------------------------------------------------------

PLANTED_RULES = {
    "CP-COV-001": 1,
    "CP-COV-002": 1,
    "CP-CONS-001": 2,
    "CP-CONS-002": 1,
    "CP-CONS-003": 2,
    "CP-CONS-004": 1,
    "CP-CONS-006": 1,
    "CP-CONS-007": 1,
    "CP-CONS-008": 4,
}


def test_planted_latex_project(planted: Project) -> None:
    issues = run(planted, **AUTHOR_YEAR)
    for rule_id, count in PLANTED_RULES.items():
        assert len(ids(issues, rule_id)) == count, rule_id
    assert {i.key for i in ids(issues, "CP-COV-002")} == {"knuth1984literate"}
    assert "missing2020key" in ids(issues, "CP-COV-001")[0].message
    assert {i.expected for i in ids(issues, "CP-CONS-003")} == {
        "Fast {Bayesian} Inference for {BERT} Language Models"
    }
    assert ids(issues, "CP-CONS-006")[0].expected == "A Wholly Protected Title for Testing"
    assert ids(issues, "CP-CONS-004")[0].message == (
        "An author-year citation of 'smith2019bayes' disagrees with the entry's year."
    )
    assert ids(issues, "CP-CONS-002")[0].message == (
        "Entry 'he2015delving' writes given names as initials; the bibliography mostly uses full names."
    )


@pytest.mark.parametrize("style", [None, "IEEEtran", "abbrv", "splncs04", "apalike"])
def test_author_format_mix_needs_a_style_that_prints_given_names(planted: Project, style: str | None) -> None:
    # The planted .bib writes 'He, K.' among full given names. A style that abbreviates given
    # names prints both forms alike, and an unknown style may: the mix is not claimed.
    kwargs = {k: v for k, v in AUTHOR_YEAR.items() if k != "style"}
    if style is not None:
        kwargs["style"] = style
    assert not ids(run(planted, **kwargs), "CP-CONS-002")


def test_clean_latex_project(clean: Project) -> None:
    issues = run(clean, **AUTHOR_YEAR)
    assert not [i for i in issues if i.rule_id.startswith(("CP-CONS-", "CP-COV-"))]


def test_style_gates(planted: Project) -> None:
    # numeric style: no author-year attribution rule; as-is titles: no protection rules but the mix rule
    issues = run(planted, style_class="numeric", title_case_transform="as-is")
    assert (
        not ids(issues, "CP-CONS-004") and not ids(issues, "CP-CONS-003") and not ids(issues, "CP-CONS-006")
    )
    # unknown style: the title-transform rules are not applicable
    issues = run(planted)
    assert not ids(issues, "CP-CONS-003")


def test_title_case_mix_rule(tmp_path: Path) -> None:
    bib = r"""
@article{a, title = {Deep Residual Learning for Image Recognition}, author = {A, B}, journal = {J}, year = {2016}}
@article{b, title = {Attention Is All You Need in Modern Networks}, author = {A, B}, journal = {J}, year = {2017}}
@article{c, title = {Highly accurate protein structure prediction with deep models}, author = {A, B}, journal = {J}, year = {2021}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    assert len(ids(run(p, title_case_transform="as-is"), "CP-CONS-005")) == 1
    assert not ids(run(p, title_case_transform="sentence"), "CP-CONS-005")
    fixed = bib.replace(
        "Highly accurate protein structure prediction with deep models",
        "Highly Accurate Structure Prediction",
    )
    other = tmp_path / "fixed"
    other.mkdir()
    assert not ids(run(project(other, {"refs.bib": fixed}), title_case_transform="as-is"), "CP-CONS-005")


def test_no_citations_rule(tmp_path: Path) -> None:
    p = project(
        tmp_path,
        {
            "paper.tex": "\\documentclass{article}\\begin{document}Text.\\end{document}\n",
            "refs.bib": "@misc{a, title={T}}\n",
        },
    )
    issues = run(p)
    assert len(ids(issues, "CP-COV-003")) == 1
    assert not ids(issues, "CP-COV-002")  # coverage is not applicable without citations


def test_numeric_latex_ordering_rules(tmp_path: Path) -> None:
    p = project(tmp_path, files("latex_numeric", "paper.tex"))
    issues = run(p, **NUMERIC_CITATION)
    assert [i.message for i in ids(issues, "CP-STYLE-002")] == [
        "Reference [2] is cited for the first time out of sequence."
    ]
    assert len(ids(issues, "CP-STYLE-006")) == 1 and len(ids(issues, "CP-STYLE-007")) == 1
    assert not ids(issues, "CP-STYLE-009")  # LaTeX citation groups have no printed order
    # an alphabetical style does not require first-citation order
    assert not ids(run(p, style_class="numeric", reference_order="alphabetical"), "CP-STYLE-002")


def test_numeric_pdf_rules(tmp_path: Path) -> None:
    p = project(tmp_path, files("pdf", "numeric_planted.pdf"))
    issues = run(p, **NUMERIC_CITATION)
    assert [
        (i.message, i.location.pdf_page if i.location else None) for i in ids(issues, "CP-STYLE-002")
    ] == [("Reference [2] is cited for the first time out of sequence.", 1)]
    assert [i.message for i in ids(issues, "CP-STYLE-009")] == ["Citation [3, 1] is not in ascending order."]
    uncited = ids(issues, "CP-COV-002")
    assert len(uncited) == 1 and uncited[0].location is not None and uncited[0].location.pdf_page == 2
    assert (
        not ids(issues, "CP-STYLE-006")
        and not ids(issues, "CP-STYLE-007")
        and not ids(issues, "CP-STYLE-008")
    )


def test_author_year_pdf_rules(tmp_path: Path) -> None:
    p = project(tmp_path, files("pdf", "authoryear_planted.pdf"))
    issues = run(p, style_class="author-year", reference_order="alphabetical")
    attribution = ids(issues, "CP-CONS-004")
    assert (
        len(attribution) == 1
        and attribution[0].location is not None
        and attribution[0].location.pdf_page == 1
    )
    missing = ids(issues, "CP-COV-001")
    assert [i.message for i in missing] == [
        "Citation key 'Taylor and Moore, 2015' does not exist in the bibliography."
    ]
    assert len(ids(issues, "CP-STYLE-007")) == 1
    assert len(ids(issues, "CP-STYLE-008")) == 2


def test_uncited_is_not_claimed_for_an_unlabelled_pdf_list(tmp_path: Path) -> None:
    # Author-year citations are found by name and year; benchmark PDFs had references cited as
    # 'van IJzendoorn et al.' or 'Legaz-Garcia et al.' reported as never cited.
    p = project(tmp_path, files("pdf", "authoryear_planted.pdf"))
    issues = run(p, style_class="author-year", reference_order="alphabetical")
    assert not ids(issues, "CP-COV-002")


@pytest.mark.parametrize(
    ("source", "reasons", "expected"),
    [
        (RecordSourceFormat.BIBTEX_ENTRY, (), True),
        (RecordSourceFormat.PDF_REFERENCE, (), True),
        (RecordSourceFormat.PDF_REFERENCE, ("dehyphenation_ambiguous",), True),
        (RecordSourceFormat.PDF_REFERENCE, ("entry_split_by_indent",), False),
        (RecordSourceFormat.PDF_REFERENCE, ("entry_split_by_spacing",), False),
    ],
)
def test_citations_detectable_check(
    source: RecordSourceFormat, reasons: tuple[str, ...], expected: bool
) -> None:
    spec = builtin_registry().get("coverage.citations_detectable")
    assert spec is not None
    entry = EntryFacts(
        logical_key="pdf:0123456789abcdef",
        type="misc",
        original_type="misc",
        source_format=source,
        extraction_reasons=reasons,
    )
    subject = CheckInput(scope="entry", entry=entry, evidence={}, ctx=CtxFacts(as_of_year=2026))
    assert spec.fn(subject, spec.params_model()).value is expected
