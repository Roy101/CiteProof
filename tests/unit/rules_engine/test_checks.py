"""Built-in check registry assembly and the engine's fact-projection checks."""

from __future__ import annotations

import re
import types
from pathlib import Path

import pytest
from pydantic import ValidationError

from citeproof.core.rules import checks as checks_pkg
from citeproof.core.rules.checks import (
    BUILTIN_CHECK_MODULES,
    FACT_CHECKS,
    STAGE_FINDING_CODES,
    builtin_checks,
    builtin_registry,
)
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.model.enums import CitationVia, Confidence, ReadTier, RelatedKind
from citeproof.model.rules_context import CheckInput, CheckOutcome, CitationFacts, SubFinding
from tests.unit.rules_engine.helpers import TEST_CHECKS, ctx, document, entry_facts

SPEC = Path(__file__).resolve().parents[3] / "RULE_SPECIFICATION.md"


def call(name: str, subject: CheckInput, **params: object) -> CheckOutcome:
    reg = builtin_registry()
    spec = reg.get(name)
    assert spec is not None
    return spec.fn(subject, reg.validate_params(name, params))


def entry_input(**kw: object) -> CheckInput:
    return CheckInput(scope="entry", entry=entry_facts("k", **kw), evidence={}, ctx=ctx())


# --------------------------------------------------------------------------- registry
def test_fixed_module_tuple() -> None:
    names = [m.__name__.rsplit(".", 1)[1] for m in BUILTIN_CHECK_MODULES]
    assert names == ["bibtex", "common", "consistency", "identifiers", "metadata", "status", "style"]


def test_registry_is_built_from_module_checks_plus_fact_projections(monkeypatch: pytest.MonkeyPatch) -> None:
    reg = builtin_registry()
    assert {s.name for s in FACT_CHECKS} <= set(reg.names())
    assert list(reg.names()) == sorted(reg.names())
    assert reg.versions()["facts.stage_findings"] == "1.0.0"
    fake = types.ModuleType("citeproof.core.rules.checks.fake")
    fake.CHECKS = (TEST_CHECKS[0],)  # type: ignore[attr-defined]
    monkeypatch.setattr(checks_pkg, "BUILTIN_CHECK_MODULES", (*BUILTIN_CHECK_MODULES, fake))
    assert TEST_CHECKS[0].name in {s.name for s in builtin_checks()}
    fake.CHECKS = ("not a spec",)  # type: ignore[attr-defined]
    with pytest.raises(TypeError, match="must contain CheckSpec values only"):
        builtin_checks()


def test_plugin_checks_extend_and_duplicates_are_rejected() -> None:
    reg = builtin_registry(TEST_CHECKS)
    assert reg.get("test.tokens") is not None
    with pytest.raises(ValueError, match="duplicate check names"):
        builtin_registry([FACT_CHECKS[0]])
    assert isinstance(reg.extended([]), CheckRegistry)
    with pytest.raises(KeyError):
        reg.validate_params("acme.none", {})


def test_stage_finding_codes_equal_the_specification_table() -> None:
    text = SPEC.read_text(encoding="utf-8")
    table = re.search(r"<!-- stage-codes:begin -->(.*?)<!-- stage-codes:end -->", text, re.S)
    assert table
    codes = sorted(re.findall(r"^\| `([a-z_.]+)` \|", table.group(1), re.M))
    assert tuple(codes) == STAGE_FINDING_CODES


def test_documented_fact_checks_have_their_documented_scope_and_args() -> None:
    text = SPEC.read_text(encoding="utf-8")
    for spec in FACT_CHECKS:
        row = re.search(rf"^\| `{re.escape(spec.name)}` \| (\w+) \|.*$", text, re.M)
        assert row, spec.name
        assert row.group(1) == spec.scope
        cells = [c.strip() for c in row.group(0).strip("|").split("|")]
        assert tuple(re.findall(r"`([^`]+)`", cells[4])) == spec.message_args


# --------------------------------------------------------------------------- fact projections
def test_stage_findings_projection() -> None:
    a = SubFinding(discriminator="b", message_args={"detail": "two"})
    b = SubFinding(discriminator="a", message_args={"detail": "one"})
    dup = SubFinding(discriminator="a", message_args={"detail": "again"})
    doc = CheckInput(
        scope="document", document=document(stage_findings={"render.error": (a, b, dup)}), ctx=ctx()
    )
    out = call("facts.stage_findings", doc, code="render.error")
    assert out.value is True and [f.message_args["detail"] for f in out.findings] == ["one", "two"]
    assert call("facts.stage_findings", doc, code="render.unavailable") == CheckOutcome(value=False)
    with pytest.raises(ValidationError, match="unknown stage-finding code"):
        builtin_registry().validate_params("facts.stage_findings", {"code": "render.nope"})


def test_unresolved_keys_projection() -> None:
    cit = CheckInput(
        scope="citation",
        citation=CitationFacts(via=CitationVia.AUX, keys=("b", "a"), unresolved_keys=("b", "a")),
        ctx=ctx(),
        document=document(),
    )
    out = call("coverage.unresolved_keys", cit)
    assert out.value is True and [f.discriminator for f in out.findings] == ["a", "b"]
    assert out.findings[0].message_args == {"cited_key": "a"}
    ok = cit.model_copy(update={"citation": CitationFacts(via=CitationVia.AUX, keys=("a",))})
    assert call("coverage.unresolved_keys", ok).value is False


def test_near_duplicate_and_related_projections() -> None:
    near = call("duplicates.conflicting_near_duplicates", entry_input(conflicting_near_duplicates=("y", "x")))
    assert near.value is True and near.message_args == {"other_keys": "x, y"}
    assert call("duplicates.conflicting_near_duplicates", entry_input()).value is False

    rel = entry_input(
        related_keys={RelatedKind.PREPRINT_OF: ("pub",), RelatedKind.ERRATUM: ("err",)},
        related_as_source=(RelatedKind.PREPRINT_OF,),
    )
    any_side = call("duplicates.related_records", rel, kinds=["erratum", "preprint_of"])
    assert [f.discriminator for f in any_side.findings] == ["erratum:err", "preprint_of:pub"]
    src = call("duplicates.related_records", rel, kinds=["erratum", "preprint_of"], side="source")
    assert [f.discriminator for f in src.findings] == ["preprint_of:pub"]
    assert call("duplicates.related_records", rel, kinds=["other_version"]).value is False
    with pytest.raises(ValidationError):
        builtin_registry().validate_params("duplicates.related_records", {"kinds": []})


def test_low_confidence_projection() -> None:
    low = entry_input(extraction_confidence=Confidence.LOW, extraction_reasons=("b_reason", "a_reason"))
    out = call("extraction.low_confidence", low, below="high")
    assert out.value is True and out.message_args == {"confidence": "low", "reasons": "a_reason, b_reason"}
    assert call("extraction.low_confidence", low, below="low").value is False
    assert call("extraction.low_confidence", entry_input(), below="high").value is False


def test_read_tier_projection_words_a_doi_only_list_apart() -> None:
    """CP-EXT-004 and CP-EXT-005: a reference of a list checked by DOI only is not called
    unreadable or partly read; its finding says the list is checked by DOI only."""
    plain = entry_input(read_tier=ReadTier.UNREADABLE)
    out = call("extraction.read_tier", plain, tier="unreadable")
    assert out.value is True and str(out.message_args["outcome"]).startswith("could not be read reliably")
    capped = entry_input(read_tier=ReadTier.UNREADABLE, extraction_reasons=("style_checked_by_doi_only",))
    out = call("extraction.read_tier", capped, tier="unreadable")
    assert out.value is True
    assert "checked by DOI only" in str(out.message_args["outcome"])
    assert "could not be read" not in str(out.message_args["outcome"])
    doi = entry_input(read_tier=ReadTier.IDENTIFIER_ONLY, extraction_reasons=("style_checked_by_doi_only",))
    out = call("extraction.read_tier", doi, tier="identifier_only")
    assert out.value is True and "could not be read" not in str(out.message_args["outcome"])
    assert call("extraction.read_tier", doi, tier="unreadable").value is False
    assert call("extraction.read_tier", entry_input(), tier="unreadable").value is None


def test_checks_with_no_params_reject_any() -> None:
    with pytest.raises(ValidationError):
        builtin_registry().validate_params("coverage.unresolved_keys", {"x": 1})
    spec: CheckSpec | None = builtin_registry().get("coverage.unresolved_keys")
    assert spec is not None and spec.message_args == ("cited_key",)
