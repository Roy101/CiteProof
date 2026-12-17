"""AST scan of ``src/``: every emitted diagnostic and reason code must be registered.

Every module relies on this check: a module that emits
an unregistered code fails here, with its file and line.
"""

from __future__ import annotations

from pathlib import Path

import citeproof
from citeproof.core.diagnostics import TEMPLATES
from citeproof.core.refparse.reasons import REASONS
from tests.unit.registries.scan import CodeUse, scan_source, scan_tree

SRC_ROOT = Path(citeproof.__file__).resolve().parent
# The checked constructor core.diagnostics.diagnostic() validates its code at runtime before
# building Diagnostic(code=code); that one dynamic use is the registry itself.
DYNAMIC_ALLOWED = {"core/diagnostics.py"}


def _fmt(uses: list[CodeUse]) -> str:
    return "\n".join(f"  {u.path}:{u.line}: {u.kind} {u.code!r}" for u in uses)


# -- the real gate ----------------------------------------------------------------------------


def test_src_scan_finds_known_uses() -> None:
    uses = scan_tree(SRC_ROOT)
    # model/provider.py declares PrivacyPolicy.blocked_title_reasons with literal codes.
    assert any(
        u.kind == "reason" and u.path == "model/provider.py" and u.code == "column_order_uncertain"
        for u in uses
    )


def test_src_emits_only_registered_diagnostic_codes() -> None:
    uses = [u for u in scan_tree(SRC_ROOT) if u.kind == "diagnostic"]
    dynamic = [u for u in uses if u.code is None and u.path not in DYNAMIC_ALLOWED]
    assert not dynamic, (
        "Diagnostic(code=...) must be a literal or module constant; use "
        "core.diagnostics.diagnostic() for runtime-checked codes:\n" + _fmt(dynamic)
    )
    unknown = [u for u in uses if u.code is not None and u.code not in TEMPLATES]
    assert not unknown, "unregistered diagnostic codes (add them to core.diagnostics.TEMPLATES):\n" + _fmt(
        unknown
    )


def test_src_emits_only_registered_reason_codes() -> None:
    uses = [u for u in scan_tree(SRC_ROOT) if u.kind == "reason"]
    unknown = [u for u in uses if u.code not in REASONS]
    assert not unknown, (
        "unregistered uncertainty reasons (add them to core.refparse.reasons.REASONS):\n" + _fmt(unknown)
    )


# -- the scanner itself -----------------------------------------------------------------------


def _codes(src: str, kind: str) -> list[str | None]:
    return [u.code for u in scan_source(src) if u.kind == kind]


def test_scanner_diagnostic_literal_keyword() -> None:
    src = 'from citeproof.model.fields import Diagnostic\nd = Diagnostic(code="bib.duplicate_key", args={})\n'
    assert scan_source(src, "m.py") == [CodeUse("diagnostic", "m.py", 2, "bib.duplicate_key")]


def test_scanner_diagnostic_attribute_callee_and_conditional() -> None:
    src = 'x = fields.Diagnostic(code="pdf.encrypted" if enc else "pdf.no_text_layer")\n'
    assert sorted(c for c in _codes(src, "diagnostic") if c) == ["pdf.encrypted", "pdf.no_text_layer"]


def test_scanner_diagnostic_module_constant() -> None:
    src = 'CODE: Final = "tex.unbalanced_braces"\ndef f():\n    return Diagnostic(code=CODE)\n'
    assert _codes(src, "diagnostic") == ["tex.unbalanced_braces"]


def test_scanner_flags_dynamic_diagnostic_codes() -> None:
    src = 'def f(kind):\n    return Diagnostic(code=f"engine.{kind}")\n'
    assert scan_source(src, "m.py") == [CodeUse("diagnostic", "m.py", 2, None)]


def test_scanner_helper_literal_checked_dynamic_allowed() -> None:
    src = (
        'a = diagnostic("bib.size_limit", {"size": "1", "limit": "2"})\n'
        "b = diagnostic(code_var)\n"
        'c = diagnostics.diagnostic(code="bad.code")\n'
    )
    assert _codes(src, "diagnostic") == ["bib.size_limit", "bad.code"]


def test_scanner_unregistered_code_is_detected() -> None:
    src = 'Diagnostic(code="bib.not_a_registered_code")\n'
    uses = scan_source(src)
    assert [u for u in uses if u.code not in TEMPLATES] == uses and uses


def test_scanner_reason_keywords() -> None:
    src = (
        'u = Uncertainty(confidence=c, reasons=("numbering_gap", "year_ambiguous"))\n'
        'q = OutboundQuery(title=t, title_reasons=["column_order_uncertain"])\n'
        'f = EntryFacts(extraction_reasons=tuple(sorted({"entry_too_long"})))\n'
    )
    assert _codes(src, "reason") == [
        "numbering_gap",
        "year_ambiguous",
        "column_order_uncertain",
        "entry_too_long",
    ]


def test_scanner_reason_dynamic_values_are_skipped() -> None:
    src = "u = Uncertainty(confidence=c, reasons=tuple(found))\n"
    assert _codes(src, "reason") == []


def test_scanner_reason_concat_conditional_and_constants() -> None:
    src = (
        'BASE = ("label_only_identity",)\n'
        'u = Uncertainty(reasons=BASE + (("numbering_gap",) if gap else ()))\n'
    )
    assert sorted(c for c in _codes(src, "reason") if c) == ["label_only_identity", "numbering_gap"]


def test_scanner_reason_field_defaults_and_dict_updates() -> None:
    src = (
        "class P:\n"
        '    blocked_title_reasons: SortedStrs = ("field_boundary_ambiguous",)\n'
        'q2 = q.model_copy(update={"title_reasons": ("split_by_hyperref_anchor",)})\n'
        'reasons = ["math_font_line_skipped"]\n'
    )
    assert _codes(src, "reason") == [
        "field_boundary_ambiguous",
        "split_by_hyperref_anchor",
        "math_font_line_skipped",
    ]


def test_scanner_reason_collection_mutation() -> None:
    src = (
        "reasons: list[str] = []\n"
        'reasons.append("dehyphenation_ambiguous")\n'
        'self.title_reasons.add("title_boundary_guessed")\n'
        'reasons.extend(["year_ambiguous"])\n'
        'NO_EVIDENCE_REASONS.add("disabled")\n'
        'other.append("not_a_reason")\n'
    )
    assert _codes(src, "reason") == ["dehyphenation_ambiguous", "title_boundary_guessed", "year_ambiguous"]


def test_scanner_ignores_review_required_reasons() -> None:
    src = 'r = ReviewRequired(record_id=x, reasons=("verdict:UNRESOLVED",))\n'
    assert _codes(src, "reason") == []


def test_scanner_checked_reasons_helper() -> None:
    src = 'r = checked_reasons(["page_label_unavailable", "bogus_reason"])\n'
    assert sorted(c for c in _codes(src, "reason") if c) == ["bogus_reason", "page_label_unavailable"]


def test_scanner_is_deterministic(tmp_path: Path) -> None:
    (tmp_path / "b.py").write_text('Diagnostic(code="pdf.encrypted")\n', encoding="utf-8")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text('Uncertainty(reasons=("numbering_gap",))\n', encoding="utf-8")
    first = scan_tree(tmp_path)
    assert first == scan_tree(tmp_path)
    assert first == sorted(first)
    assert {u.path for u in first} == {"b.py", "pkg/a.py"}
