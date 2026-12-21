"""Builders shared by the rule-engine tests (TEST USE ONLY)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ConfigDict

from citeproof.core.rules.checks import FACT_CHECKS, builtin_registry
from citeproof.core.rules.engine import EngineInput, EntrySubject
from citeproof.core.rules.evaluator import NULL, UNRESOLVABLE, resolve
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.enums import Outcome, RecordSourceFormat
from citeproof.model.location import SourceLocation
from citeproof.model.rules import Rule, RuleFileAdapter
from citeproof.model.rules_context import (
    CheckInput,
    CheckOutcome,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    FieldFacts,
    ProviderFacts,
    SubFinding,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "rules_engine"
RULES_DIR = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "data" / "rules"
AS_OF = "2026-12-11"


def ctx(**kw: Any) -> CtxFacts:
    base: dict[str, Any] = {"as_of_year": 2026, "input_formats": ("bibtex",), "backend": "bibtex"}
    base.update(kw)
    return CtxFacts(**base)


def fields(**values: str | None) -> dict[str, FieldFacts]:
    return {k: FieldFacts(value=v, raw=v) for k, v in values.items()}


def entry_facts(
    key: str, type_: str = "article", fmt: RecordSourceFormat = RecordSourceFormat.BIBTEX_ENTRY, **kw: Any
) -> EntryFacts:
    base: dict[str, Any] = {
        "key": key,
        "logical_key": f"key:{key.casefold()}",
        "type": type_,
        "original_type": type_,
        "source_format": fmt,
    }
    base.update(kw)
    return EntryFacts(**base)


def entry(
    key: str,
    type_: str = "article",
    *,
    evidence: dict[str, ProviderFacts] | None = None,
    line: int = 1,
    record_id: str | None = None,
    **kw: Any,
) -> EntrySubject:
    return EntrySubject(
        record_id=record_id or f"{'a' * 16}:{line}",
        facts=entry_facts(key, type_, **kw),
        evidence=evidence or {},
        location=SourceLocation(path="refs.bib", line=line, column=1),
    )


def found(**kw: Any) -> ProviderFacts:
    return ProviderFacts(outcome=Outcome.FOUND, **kw)


def document(**kw: Any) -> DocumentFacts:
    base: dict[str, Any] = {"record_count": 0, "citation_count": 0}
    base.update(kw)
    return DocumentFacts(**base)


def engine_input(entries: tuple[EntrySubject, ...] = (), **kw: Any) -> EngineInput:
    c = kw.pop("ctx", None) or ctx()
    doc = kw.pop("document", None) or document(record_count=len(entries))
    return EngineInput(ctx=c, document=doc, entries=entries, **kw)


def rule(**kw: Any) -> Rule:
    base: dict[str, Any] = {
        "id": "TEST-META-001",
        "name": "test-rule",
        "description": "A test rule.",
        "category": "metadata",
        "severity": "warning",
        "message": "Entry ${key} matched.",
        "conditions": {"exists": "entry.fields.title"},
        "applicable_formats": ["bibtex", "biblatex", "bbl", "latex", "pdf"],
        "version": "1.0.0",
    }
    base.update(kw)
    return RuleFileAdapter.validate_python([base])[0]


# --------------------------------------------------------------------------- test-only checks
class RefParams(CPModel):
    ref: str


class YearParams(CPModel):
    ref: str
    min_year: int = 1450
    max_offset: int = 1


class LooseParams(CPModel):
    """Accepts any params (stand-in for checks defined in other modules)."""

    model_config = ConfigDict(extra="allow", frozen=True)


def _value(s: CheckInput, ref: str) -> str | None:
    v = resolve(s, ref)
    if v is NULL or v is UNRESOLVABLE or v is None:
        return None
    if isinstance(v, FieldFacts):
        return v.value
    return str(v)


def page_range_valid(s: CheckInput, p: RefParams) -> CheckOutcome:
    """docs/research/10 section 7.2 prototype (single page or ascending range)."""
    import re2

    v = _value(s, p.ref)
    if v is None:
        return CheckOutcome(value=None)
    m = re2.fullmatch(r"\s*([0-9]+)\s*(?:-{1,3}|\x{2013})\s*([0-9]+)\s*", v)
    if m:
        return CheckOutcome(value=int(m.group(1)) <= int(m.group(2)))
    return CheckOutcome(value=re2.fullmatch(r"\s*[0-9]+\s*", v) is not None)


def year_plausible(s: CheckInput, p: YearParams) -> CheckOutcome:
    """docs/research/10 section 7.2 prototype, reading ctx.as_of_year (never the clock)."""
    import re2

    v = _value(s, p.ref)
    if v is None:
        return CheckOutcome(value=None)
    if not re2.fullmatch(r"[0-9]{4}", v.strip()):
        return CheckOutcome(value=False)
    return CheckOutcome(value=p.min_year <= int(v) <= s.ctx.as_of_year + p.max_offset)


def tokens_found(s: CheckInput, p: LooseParams) -> CheckOutcome:
    """Detector returning one sub-finding per upper-case token of the title."""
    assert s.entry is not None
    title = s.entry.fields.get("title")
    if title is None or title.value is None:
        return CheckOutcome(value=None)
    toks = sorted({t for t in title.value.split() if t.isupper() and len(t) > 1})
    return CheckOutcome(
        value=bool(toks),
        expected="{" + title.value + "}",
        message_args={"token": toks[0] if toks else ""},
        findings=tuple(
            SubFinding(discriminator=t, field="title", original=t, message_args={"token": t}) for t in toks
        ),
    )


def boom(s: CheckInput, p: LooseParams) -> CheckOutcome:
    raise RuntimeError("bug")


TEST_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec("note.page_range_valid", "1.0.0", "entry", RefParams, page_range_valid),
    CheckSpec("note.year_plausible", "1.0.0", "entry", YearParams, year_plausible),
    CheckSpec("test.tokens", "1.0.0", "entry", LooseParams, tokens_found, message_args=("token",)),
    CheckSpec("test.boom", "1.0.0", "entry", LooseParams, boom),
)


def make_registry() -> CheckRegistry:
    """Fact projections plus the test-only checks above (never the module CHECKS)."""
    return CheckRegistry([*FACT_CHECKS, *TEST_CHECKS])


def full_registry() -> CheckRegistry:
    """The real built-in registry plus the test-only checks (their ``note.``/``test.``
    namespaces never collide with built-in names, whichever check modules have landed)."""
    return builtin_registry(TEST_CHECKS)
