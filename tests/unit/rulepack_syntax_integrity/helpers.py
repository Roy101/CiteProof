"""Builders for the syntax and integrity rule-pack tests (TEST USE ONLY).

Fixture ``.bib`` text goes through the real reader (:func:`read_bib`) and the real context
builder (:func:`entry_facts`), then the real engine runs the two packaged packs
(``bibtex-syntax.yaml``, ``reference-integrity.yaml``) loaded as built-ins.

The records stage  is not part of these tests. :func:`with_values` therefore fills
``FieldValue.value`` the way that stage is specified to (ARCHITECTURE.md ADR-021): ``@string``
macros expanded from the reader's macro table (month macros predefined), the result LaTeX
decoded, and ``None`` when a macro is undefined or the value is malformed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from citeproof.core.normalize.dates import MONTH_MACROS, MONTH_NAMES
from citeproof.core.normalize.latex import decode_field
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.checks.common import split_value
from citeproof.core.rules.context import entry_facts
from citeproof.core.rules.engine import EngineInput, EngineResult, EntrySubject, run_rules
from citeproof.core.rules.loader import RuleSet, RuleSource, load_rules
from citeproof.core.rules.registry import CheckRegistry
from citeproof.formats.bibtex.reader import BibReadResult, read_bib
from citeproof.model.issue import Issue
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import (
    CheckInput,
    CheckOutcome,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    FieldFacts,
    SubFinding,
)
from citeproof.model.verdict import VerificationResult

ROOT = Path(__file__).resolve().parents[3]
RULES_DIR = ROOT / "src" / "citeproof" / "data" / "rules"
PACKS = ("bibtex-syntax.yaml", "reference-integrity.yaml")
FIXTURES = Path(__file__).resolve().parent / "fixtures"
AS_OF = "2026-12-11"
ARTIFACT = "ab" * 32


def registry() -> CheckRegistry:
    return builtin_registry()


def rule_set() -> RuleSet:
    sources = [
        RuleSource(name=n, text=(RULES_DIR / n).read_text(encoding="utf-8"), builtin=True) for n in PACKS
    ]
    return load_rules(sources, registry())


def ctx(**kw: Any) -> CtxFacts:
    base: dict[str, Any] = {"as_of_year": 2026, "input_formats": ("bibtex",), "backend": "bibtex"}
    base.update(kw)
    return CtxFacts(**base)


# --------------------------------------------------------------------------- .bib -> records
def _expand(raw: str, macros: Mapping[str, str]) -> str | None:
    pieces = split_value(raw)
    if pieces is None:
        return None
    out: list[str] = []
    for p in pieces:
        if p.kind != "bare" or p.text.isdigit():
            out.append(p.text)
            continue
        name = p.text.casefold()
        if name in macros:
            out.append(macros[name])
        elif name in MONTH_MACROS:
            out.append(MONTH_NAMES[MONTH_MACROS.index(name)].capitalize())
        else:
            return None
    return "".join(out)


def with_values(read: BibReadResult) -> tuple[BibRecord, ...]:
    """Records with ``value`` filled as the records stage specifies (see module docstring)."""
    macros: dict[str, str] = {}
    for m in read.bib_file.macros:
        inner = _expand(m.raw, macros)
        if inner is not None:
            macros[m.name] = inner
    out: list[BibRecord] = []
    for rec in read.records:
        fields: dict[str, Any] = {}
        for name, fv in rec.fields.items():
            text = _expand(fv.raw, macros) if fv.raw is not None else None
            value = None if text is None else decode_field(name, text).text
            fields[name] = {**fv.model_dump(), "value": value}
        out.append(BibRecord.model_validate({**rec.model_dump(), "fields": fields}))
    return tuple(out)


def read(text: str) -> BibReadResult:
    return read_bib(text.encode("utf-8"), artifact_id=ARTIFACT, path="refs.bib")


def records(text: str, **overrides: Mapping[str, Any]) -> tuple[BibRecord, ...]:
    """Parse ``text``; ``overrides`` maps a key to record fields set by later stages
    (``logical_key``, ``parents``, ``source_format``)."""
    recs = with_values(read(text))
    out = []
    for r in recs:
        upd = overrides.get(r.key or "")
        out.append(BibRecord.model_validate({**r.model_dump(), **upd}) if upd else r)
    return tuple(out)


def subjects(
    recs: Iterable[BibRecord], verifications: Mapping[str, VerificationResult] | None = None
) -> tuple[EntrySubject, ...]:
    vs = verifications or {}
    return tuple(
        EntrySubject(
            record_id=r.record_id,
            facts=entry_facts(r, verification=vs.get(r.key or "")),
            location=r.location,
        )
        for r in recs
    )


# --------------------------------------------------------------------------- running
def run(
    entries: Sequence[EntrySubject],
    *,
    context: CtxFacts | None = None,
    stage_findings: Mapping[str, tuple[SubFinding, ...]] | None = None,
) -> EngineResult:
    doc = DocumentFacts(
        record_count=len(entries), citation_count=0, stage_findings=dict(stage_findings or {})
    )
    inp = EngineInput(ctx=context or ctx(), document=doc, entries=tuple(entries))
    return run_rules(rule_set().rules, registry(), inp, as_of_date=AS_OF)


def run_bib(text: str, *, context: CtxFacts | None = None, **overrides: Mapping[str, Any]) -> EngineResult:
    return run(subjects(records(text, **overrides)), context=context)


def issues(result: EngineResult, rule_id: str, key: str | None = None) -> list[Issue]:
    return [i for i in result.issues if i.rule_id == rule_id and (key is None or i.key == key)]


def counts(result: EngineResult, rule_id: str) -> dict[str, int]:
    a = next(x for x in result.applicability if x.rule_id == rule_id)
    return {
        "evaluated": a.evaluated,
        "not_applicable": a.not_applicable,
        "passed": a.passed,
        "findings": a.findings,
        "unknown": a.unknown,
    }


# --------------------------------------------------------------------------- direct check calls
def facts(key: str | None = "k", type_: str = "article", **kw: Any) -> EntryFacts:
    base: dict[str, Any] = {
        "key": key,
        "logical_key": f"key:{key.casefold()}" if key is not None else "label:1",
        "type": type_,
        "original_type": type_,
        "source_format": "bibtex_entry",
    }
    base.update(kw)
    return EntryFacts(**base)


def bib_fields(**raws: str) -> dict[str, FieldFacts]:
    """Fields written in a .bib file: ``raw`` as written, ``delimiter`` inferred, ``value``
    left to the caller (``None`` = not decoded / undefined macro)."""
    out: dict[str, FieldFacts] = {}
    for name, raw in raws.items():
        stripped = raw.strip()
        if ("#" in stripped and not stripped.startswith(("{", '"'))) or " # " in stripped:
            delim = "concat"
        elif stripped.startswith("{"):
            delim = "brace"
        elif stripped.startswith('"'):
            delim = "quote"
        else:
            delim = "bare"
        out[name] = FieldFacts(raw=raw, delimiter=delim)
    return out


def call(name: str, entry: EntryFacts, context: CtxFacts | None = None, **params: object) -> CheckOutcome:
    reg = registry()
    spec = reg.get(name)
    assert spec is not None, name
    subject = CheckInput(scope="entry", entry=entry, evidence={}, ctx=context or ctx())
    return spec.fn(subject, reg.validate_params(name, params))
