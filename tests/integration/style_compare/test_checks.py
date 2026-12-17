"""The ``style.*`` checks on hand-built facts, and the style rule pack end to end over real
records (positive and negative cases for every CP-STYLE rule that has its facts here)."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.checks.style import ENGINE_WARNING_TEXT, content_token_ratio, format_ratio
from citeproof.core.rules.context import entry_facts
from citeproof.model.document import Document, InputArtifact, StyleRef
from citeproof.model.enums import InputFormat, InputRole, RecordSourceFormat, StyleKind
from citeproof.model.render import EngineFinding, StyleComparison, TokenOp
from citeproof.model.rules_context import (
    CheckInput,
    CheckOutcome,
    CitationFacts,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    SubFinding,
)
from citeproof.pipeline.stages.render import StyleFacts
from tests.integration.style_compare.helpers import (
    BIB_ARTIFACT,
    bib_records,
    issues,
    rule_counts,
    run_style_rules,
    style_rules,
)

CTX = CtxFacts(as_of_year=2026, input_formats=("bibtex",))


def call(
    name: str,
    *,
    entry: EntryFacts | None = None,
    citation: CitationFacts | None = None,
    ctx: CtxFacts = CTX,
    **params: Any,
) -> CheckOutcome:
    registry = builtin_registry()
    spec = registry.get(name)
    assert spec is not None
    model = registry.validate_params(name, params)
    if citation is not None:
        subject = CheckInput(
            scope="citation",
            citation=citation,
            ctx=ctx,
            document=DocumentFacts(record_count=0, citation_count=1),
        )
    else:
        subject = CheckInput(scope="entry", entry=entry, evidence={}, ctx=ctx)
    return spec.fn(subject, model)


def entry_of(bib: str) -> EntryFacts:
    (rec,) = bib_records(bib)
    return entry_facts(rec)


def facts(**kw: Any) -> EntryFacts:
    base: dict[str, Any] = {
        "key": "k",
        "logical_key": "key:k",
        "type": "article",
        "original_type": "article",
        "source_format": RecordSourceFormat.PDF_REFERENCE,
    }
    base.update(kw)
    return EntryFacts(**base)


# --------------------------------------------------------------------------- registry
def test_every_style_check_is_registered_with_its_scope() -> None:
    registry = builtin_registry()
    expected = {
        "style.citation_order": "citation",
        "style.engine_warnings": "entry",
        "style.field_format": "entry",
        "style.rendered_diff": "entry",
        "style.unused_field": "entry",
    }
    for name, scope in expected.items():
        spec = registry.get(name)
        assert spec is not None, name
        assert spec.scope == scope
        assert spec.version == "1.0.0"


def test_the_style_pack_loads_with_the_builtin_registry() -> None:
    ids = sorted(r.id for r in style_rules().rules)
    assert ids == [f"CP-STYLE-{n:03d}" for n in range(1, 12)]


@pytest.mark.parametrize(("ratio", "text"), [(1.0, "1"), (0.95, "0.95"), (0.9583333, "0.958333"), (0.0, "0")])
def test_format_ratio(ratio: float, text: str) -> None:
    assert format_ratio(ratio) == text


# --------------------------------------------------------------------------- rendered_diff
def test_rendered_diff_fires_below_one() -> None:
    out = call("style.rendered_diff", entry=facts(style_compared=True, style_token_ratio=0.96))
    assert out.value is True
    assert out.message_args == {"ratio": "0.96"}


def test_rendered_diff_passes_at_one() -> None:
    assert call("style.rendered_diff", entry=facts(style_compared=True, style_token_ratio=1.0)).value is False


def test_rendered_diff_is_unknown_without_a_comparison() -> None:
    assert call("style.rendered_diff", entry=facts()).value is None


# --------------------------------------------------------------------------- citation_order
def test_citation_order_one_sub_finding_per_label() -> None:
    cit = CitationFacts(via="pdf_text", order_violation_labels=("7", "3", "7"))
    out = call("style.citation_order", citation=cit)
    assert out.value is True
    assert [f.discriminator for f in out.findings] == ["3", "7"]
    assert out.findings[0].message_args == {"label": "3"}


def test_citation_order_passes_without_violations() -> None:
    out = call("style.citation_order", citation=CitationFacts(via="latex_command"))
    assert out.value is False
    assert out.findings == ()


# --------------------------------------------------------------------------- unused_field
BIB = """@article{k,
  author = {Doe, Jane},
  title = {A title},
  journal = {Journal},
  year = 2020,
  pages = {1-5},
  doi = {https://doi.org/10.1000/xyz},
  abstract = {Long text},
  mendeley-tags = {a}
}
"""


def test_unused_field_reports_fields_the_style_does_not_declare() -> None:
    ctx = CtxFacts(as_of_year=2026, style_fields=("author", "journal", "pages", "title", "year"))
    out = call("style.unused_field", entry=entry_of(BIB), ctx=ctx, ignore=["abstract", "mendeley-tags"])
    assert out.value is True
    assert [(f.discriminator, f.field) for f in out.findings] == [("doi", "doi")]


def test_unused_field_passes_when_every_field_is_declared_or_ignored() -> None:
    ctx = CtxFacts(as_of_year=2026, style_fields=("author", "doi", "journal", "pages", "title", "year"))
    out = call("style.unused_field", entry=entry_of(BIB), ctx=ctx, ignore=["abstract", "mendeley-tags"])
    assert out.value is False


def test_unused_field_is_unknown_without_the_style_field_list() -> None:
    assert call("style.unused_field", entry=entry_of(BIB), ignore=[]).value is None


def test_unused_field_skips_inherited_fields() -> None:
    bib = """@inproceedings{a, title = {T}, crossref = {p}}
@proceedings{p, booktitle = {Book}, publisher = {Pub}, year = 2020}
"""
    recs = bib_records(bib)
    a = next(r for r in recs if r.key == "a")
    by_id = {r.record_id: r for r in recs}
    entry = entry_facts(a, records_by_id=by_id)
    ctx = CtxFacts(as_of_year=2026, style_fields=("crossref", "title"))
    out = call("style.unused_field", entry=entry, ctx=ctx, ignore=[])
    assert [f.field for f in out.findings] == []


# --------------------------------------------------------------------------- field_format
ASPECTS = ["page_dash", "et_al_literal", "doi_resolver_prefix"]


def test_field_format_finds_each_aspect_once() -> None:
    bib = """@article{k,
  author = {Doe, Jane and Roe, Rick and et al.},
  title = {A title}, journal = {J}, year = 2020,
  pages = {12-15},
  doi = {https://doi.org/10.1000/XYZ}
}
"""
    out = call("style.field_format", entry=entry_of(bib), aspects=ASPECTS)
    assert out.value is True
    got = {(f.discriminator, f.expected) for f in out.findings}
    assert got == {
        ("author:et_al_literal", "Doe, Jane and Roe, Rick and others"),
        ("doi:doi_resolver_prefix", "10.1000/XYZ"),
        ("pages:page_dash", "12--15"),
    }
    assert all(f.message_args["problem"] for f in out.findings)
    assert [f.discriminator for f in out.findings] == sorted(f.discriminator for f in out.findings)


@pytest.mark.parametrize(
    "fields",
    [
        "author = {Doe, Jane and others}, pages = {12--15}, doi = {10.1000/xyz}",
        "author = {Etal, Alan}, pages = {e1234}, doi = {10.1000/xyz}",
        "editor = {Roe, R.}, pages = {12}",
        "pages = {12\\textendash 15}",
    ],
)
def test_field_format_passes_well_formed_fields(fields: str) -> None:
    out = call(
        "style.field_format", entry=entry_of(f"@article{{k, title = {{T}}, {fields}}}\n"), aspects=ASPECTS
    )
    assert out.value is False, out.findings


def test_field_format_only_checks_the_requested_aspects() -> None:
    bib = "@article{k, pages = {1-5}, doi = {doi:10.1000/x}}\n"
    out = call("style.field_format", entry=entry_of(bib), aspects=["doi_resolver_prefix"])
    assert [f.discriminator for f in out.findings] == ["doi:doi_resolver_prefix"]


def test_field_format_comma_et_al_has_no_automatic_expected_value() -> None:
    out = call(
        "style.field_format", entry=entry_of("@article{k, editor = {Doe, J., et al.}}\n"), aspects=ASPECTS
    )
    (finding,) = out.findings
    assert finding.discriminator == "editor:et_al_literal"
    assert finding.expected is None


# --------------------------------------------------------------------------- engine_warnings
def test_engine_warnings_one_sub_finding_per_code() -> None:
    entry = facts(render_findings=("bibtex.warning.empty_field", "bibtex.error.missing_field"))
    out = call("style.engine_warnings", entry=entry)
    assert out.value is True
    assert [f.discriminator for f in out.findings] == [
        "bibtex.error.missing_field",
        "bibtex.warning.empty_field",
    ]
    assert out.findings[1].message_args["warning"] == ENGINE_WARNING_TEXT["bibtex.warning.empty_field"]


def test_engine_warnings_unknown_codes_are_named() -> None:
    out = call("style.engine_warnings", entry=facts(render_findings=("pandoc.warning.x",)))
    assert out.findings[0].message_args["warning"] == "engine message pandoc.warning.x"


def test_engine_warnings_passes_without_findings() -> None:
    assert call("style.engine_warnings", entry=facts()).value is False


# --------------------------------------------------------------------------- the pack over real records
REFS = """@article{good,
  author = {Doe, Jane},
  title = {A good entry},
  journal = {Journal},
  year = 2020,
  pages = {1--5}
}
@article{bad,
  author = {Roe, Rick and et al.},
  title = {A bad entry},
  journal = {Journal},
  year = 2021,
  pages = {7-9},
  doi = {doi:10.1000/abc},
  note = {unused by the style}
}
"""
PRINTED_ID = "cd" * 32


def document(*, printed: bool = False) -> Document:
    recs = list(bib_records(REFS))
    arts = [
        InputArtifact(
            artifact_id=BIB_ARTIFACT,
            path="refs.bib",
            format=InputFormat.BIBTEX,
            role=InputRole.BIBLIOGRAPHY,
            size=1,
        )
    ]
    if printed:
        from tests.integration.extraction.helpers import record

        recs.append(
            record(PRINTED_ID, 0, RecordSourceFormat.PDF_REFERENCE, label="[1]", fields={"title": "x"})
        )
        recs.append(
            record(PRINTED_ID, 1, RecordSourceFormat.PDF_REFERENCE, label="[2]", fields={"title": "y"})
        )
        arts.append(
            InputArtifact(
                artifact_id=PRINTED_ID,
                path="paper.pdf",
                format=InputFormat.PDF,
                role=InputRole.MANUSCRIPT,
                size=1,
            )
        )
    arts.sort(key=lambda a: a.artifact_id)
    recs.sort(key=lambda r: (r.artifact_id, r.ordinal))
    return Document(artifacts=tuple(arts), records=tuple(recs))


STYLE = StyleRef(kind=StyleKind.BST, name="plain", sha256="1" * 64, source="kpsewhich")
FACTS = StyleFacts(
    style="plain",
    backend="bibtex",
    style_class="numeric",
    reference_order="alphabetical",
    title_case_transform="sentence",
    style_fields=("author", "crossref", "doi", "journal", "pages", "title", "year"),
)


def comparison(doc: Document, key: str, ordinal: int, ratio: float) -> StyleComparison:
    left = next(r for r in doc.records if r.key == key)
    right = next(r for r in doc.records if r.artifact_id == PRINTED_ID and r.ordinal == ordinal)
    return StyleComparison(
        expected_record_id=left.record_id,
        actual_record_id=right.record_id,
        key=key,
        link_method="hyperref_anchor",
        style=STYLE,
        level="strict",
        expected="e",
        actual="a",
        token_ratio=ratio,
    )


def test_pack_positive_cases() -> None:
    doc = document(printed=True)
    comps = [comparison(doc, "good", 0, 1.0), comparison(doc, "bad", 1, 0.9)]
    findings = (
        EngineFinding(code="bibtex.warning.empty_field", key="bad", field="volume"),
        EngineFinding(code="bibtex.warning.empty_field", key="nobody"),
    )
    stage = {
        "render.unavailable": (SubFinding(discriminator="csl:apa", message_args={"detail": "no engine"}),),
        "render.error": (SubFinding(discriminator="plain:error", message_args={"detail": "bibtex failed"}),),
    }
    res = run_style_rules(
        doc, comparisons=comps, render_findings=findings, stage_findings=stage, style_facts=FACTS
    )
    counts = rule_counts(res.issues)
    assert counts == {
        "CP-STYLE-001": 1,
        "CP-STYLE-003": 1,
        "CP-STYLE-004": 1,
        "CP-STYLE-005": 2,
        "CP-STYLE-010": 1,
        "CP-STYLE-011": 1,
    }
    (diff,) = issues(res.issues, "CP-STYLE-001")
    assert (
        diff.message == "The printed reference '[2]' differs from the plain rendering (token similarity 0.9)."
    )
    (unused,) = issues(res.issues, "CP-STYLE-003")
    assert unused.message == "Field 'note' of 'bad' is not used by style plain."
    (warn,) = issues(res.issues, "CP-STYLE-010")
    assert warn.message == "plain warns about 'bad': a field the style prints is empty or missing."
    (unavailable,) = issues(res.issues, "CP-STYLE-004")
    assert unavailable.message == "No style comparison was made: no engine."
    (failed,) = issues(res.issues, "CP-STYLE-011")
    assert failed.message == "Rendering with the selected style failed: bibtex failed."
    fmt = sorted(i.message for i in issues(res.issues, "CP-STYLE-005"))
    assert all("of 'bad'" in m for m in fmt)
    assert not any("page range" in m for m in fmt)


def test_pack_negative_cases() -> None:
    doc = document(printed=True)
    clean = StyleFacts(
        style="plain",
        backend="bibtex",
        style_class="numeric",
        reference_order="alphabetical",
        style_fields=("author", "doi", "journal", "note", "pages", "title", "year"),
    )
    comps = [comparison(doc, "good", 0, 1.0), comparison(doc, "bad", 1, 1.0)]
    res = run_style_rules(doc, comparisons=comps, style_facts=clean)
    counts = rule_counts(res.issues)
    # only the field forms of 'bad' remain (they are properties of the .bib, not of a rendering);
    # its single-hyphen page range is not one of them: the style prints it with an en dash
    assert counts == {"CP-STYLE-005": 2}
    assert not any(i.discriminator == "pages:page_dash" for i in res.issues)


def test_pack_without_a_style_raises_no_rendering_rule() -> None:
    res = run_style_rules(document())
    counts = rule_counts(res.issues)
    assert set(counts) <= {"CP-STYLE-005"}
    applic = {a.rule_id: a for a in res.applicability}
    assert applic["CP-STYLE-001"].findings == 0
    assert applic["CP-STYLE-003"].not_applicable == applic["CP-STYLE-003"].evaluated


def _label_comparison(doc: Document, key: str, ordinal: int, expected: str, actual: str, ops: Any) -> Any:
    base = comparison(doc, key, ordinal, 0.986667)
    return base.model_copy(update={"expected": expected, "actual": actual, "ops": ops})


def test_a_numeric_label_that_differs_only_by_position_is_not_a_rendering_difference() -> None:
    # Minimised from S-splncs04-dev ('monfared2020e5qr'): the printed list swaps two entries,
    # so the entry is printed as [7] where splncs04 numbers it [6]; its text is identical. The
    # order is judged by CP-STYLE-008; CP-STYLE-001 must not report the entry itself.
    doc = document(printed=True)
    body = "Monfared, S.K.: BSRNG. In: ICPP Workshops. pp. 1--10. ACM (2020)"
    moved = _label_comparison(
        doc, "bad", 1, f"[6] {body}", f"[7] {body}", (TokenOp(op="replace", expected="6", actual="7"),)
    )
    assert content_token_ratio(moved) == 1.0
    res = run_style_rules(doc, comparisons=[moved], style_facts=FACTS)
    assert issues(res.issues, "CP-STYLE-001") == []
    # a label difference together with a text difference is still reported
    changed = _label_comparison(
        doc,
        "bad",
        1,
        f"[6] {body}",
        f"[7] {body.replace('2020', '2021')}",
        (
            TokenOp(op="replace", expected="6", actual="7"),
            TokenOp(op="replace", expected="2020", actual="2021"),
        ),
    )
    assert content_token_ratio(changed) == changed.token_ratio
    res = run_style_rules(doc, comparisons=[changed], style_facts=FACTS)
    assert len(issues(res.issues, "CP-STYLE-001")) == 1
