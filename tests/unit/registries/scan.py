"""AST scan of ``src/`` for diagnostic codes and uncertainty reason codes .

Every module relies on this scan: a module may only emit codes registered in
``citeproof.core.diagnostics.TEMPLATES`` and ``citeproof.core.refparse.reasons.REASONS``.

What is collected:

* **Diagnostic codes.** Every call ``Diagnostic(code=...)`` (any receiver, e.g.
  ``fields.Diagnostic``) and every call of the checked helper ``diagnostic(<code>, ...)``.
  The code expression may be a string literal, a conditional expression of literals, or a
  name bound to a module-level string constant. Any other expression in a ``Diagnostic(...)``
  call is reported as *dynamic* (the registry cannot be checked statically, so the test
  fails); the ``diagnostic()`` helper checks its code at runtime, so dynamic codes there are
  allowed and skipped.
* **Reason codes.** String literals that reach an uncertainty-reason field:
  - keyword arguments ``reasons=``, ``title_reasons=``, ``extraction_reasons=``,
    ``blocked_title_reasons=`` of any call except the callees in ``NON_UNCERTAINTY_CALLEES``
    (``ReviewRequired.reasons`` is a different vocabulary, e.g. ``verdict:UNRESOLVED``);
  - the same names as keys of dict literals (``model_copy(update={"title_reasons": ...})``);
  - annotated or plain assignments to those names (model field defaults);
  - ``<x>reasons.append("...")`` / ``.add`` / ``.extend`` / ``.update`` on a receiver whose
    name ends in ``reasons``;
  - arguments of the checked helper ``checked_reasons(...)``.
  Inside such a value every string literal in a tuple, list or set display (nested through
  conditional expressions, ``tuple(...)``/``sorted(...)`` calls and ``+`` concatenation) or a
  module-level constant of such a display is collected. Other dynamic values are skipped.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "NON_UNCERTAINTY_CALLEES",
    "REASON_FIELDS",
    "CodeUse",
    "scan_source",
    "scan_tree",
]

REASON_FIELDS: frozenset[str] = frozenset(
    {"reasons", "title_reasons", "extraction_reasons", "blocked_title_reasons"}
)
NON_UNCERTAINTY_CALLEES: frozenset[str] = frozenset({"ReviewRequired"})
_DIAGNOSTIC_CTOR = "Diagnostic"
_DIAGNOSTIC_HELPER = "diagnostic"
_REASONS_HELPER = "checked_reasons"
_COLLECTION_METHODS = frozenset({"append", "add", "extend", "update"})
_PASSTHROUGH_CALLS = frozenset({"tuple", "sorted", "list", "set", "frozenset"})


@dataclass(frozen=True, order=True)
class CodeUse:
    """One code occurrence. ``code`` is ``None`` for a dynamic (statically unknown) code."""

    kind: str  # "diagnostic" or "reason"
    path: str
    line: int
    code: str | None


def _callee_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _receiver_name(func: ast.expr) -> str | None:
    """For ``a.b.append`` return ``b``; for ``reasons.append`` return ``reasons``."""
    if not isinstance(func, ast.Attribute):
        return None
    value = func.value
    if isinstance(value, ast.Name):
        return value.id
    if isinstance(value, ast.Attribute):
        return value.attr
    return None


def _module_constants(tree: ast.Module) -> dict[str, ast.expr]:
    """Module-level ``NAME = <expr>`` / ``NAME: T = <expr>`` bindings (last one wins)."""
    out: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    out[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
            out[node.target.id] = node.value
    return out


class _Scanner:
    def __init__(self, path: str, tree: ast.Module) -> None:
        self.path = path
        self.tree = tree
        self.constants = _module_constants(tree)
        self.uses: list[CodeUse] = []

    # -- diagnostic codes ------------------------------------------------------------------
    def _diag_codes(self, expr: ast.expr, seen: frozenset[str] = frozenset()) -> list[str] | None:
        """Statically known codes of ``expr`` or ``None`` if it is dynamic."""
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return [expr.value]
        if isinstance(expr, ast.IfExp):
            a = self._diag_codes(expr.body, seen)
            b = self._diag_codes(expr.orelse, seen)
            return None if a is None or b is None else a + b
        if isinstance(expr, ast.Name) and expr.id in self.constants and expr.id not in seen:
            return self._diag_codes(self.constants[expr.id], seen | {expr.id})
        return None

    def _add_diag(self, expr: ast.expr, line: int, *, allow_dynamic: bool) -> None:
        codes = self._diag_codes(expr)
        if codes is None:
            if not allow_dynamic:
                self.uses.append(CodeUse("diagnostic", self.path, line, None))
            return
        for code in codes:
            self.uses.append(CodeUse("diagnostic", self.path, line, code))

    # -- reason codes ----------------------------------------------------------------------
    def _reason_literals(self, expr: ast.expr, seen: frozenset[str] = frozenset()) -> Iterator[str]:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            yield expr.value
        elif isinstance(expr, ast.Tuple | ast.List | ast.Set):
            for elt in expr.elts:
                yield from self._reason_literals(elt, seen)
        elif isinstance(expr, ast.Starred):
            yield from self._reason_literals(expr.value, seen)
        elif isinstance(expr, ast.IfExp):
            yield from self._reason_literals(expr.body, seen)
            yield from self._reason_literals(expr.orelse, seen)
        elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add | ast.BitOr):
            yield from self._reason_literals(expr.left, seen)
            yield from self._reason_literals(expr.right, seen)
        elif isinstance(expr, ast.Call) and _callee_name(expr.func) in _PASSTHROUGH_CALLS:
            for arg in expr.args:
                yield from self._reason_literals(arg, seen)
        elif isinstance(expr, ast.Name) and expr.id in self.constants and expr.id not in seen:
            yield from self._reason_literals(self.constants[expr.id], seen | {expr.id})

    def _add_reasons(self, expr: ast.expr, line: int) -> None:
        for code in self._reason_literals(expr):
            self.uses.append(CodeUse("reason", self.path, line, code))

    # -- walk -------------------------------------------------------------------------------
    def run(self) -> list[CodeUse]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                self._visit_call(node)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value in REASON_FIELDS:
                        self._add_reasons(value, node.lineno)
            elif isinstance(node, ast.AnnAssign):
                if (
                    node.value is not None
                    and isinstance(node.target, ast.Name)
                    and node.target.id in REASON_FIELDS
                ):
                    self._add_reasons(node.value, node.lineno)
            elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in REASON_FIELDS for t in node.targets
            ):
                self._add_reasons(node.value, node.lineno)
        return sorted(self.uses)

    def _visit_call(self, node: ast.Call) -> None:
        name = _callee_name(node.func)
        if name == _DIAGNOSTIC_CTOR:
            for kw in node.keywords:
                if kw.arg == "code":
                    self._add_diag(kw.value, node.lineno, allow_dynamic=False)
        elif name == _DIAGNOSTIC_HELPER and isinstance(node.func, ast.Name | ast.Attribute):
            code_expr: ast.expr | None = node.args[0] if node.args else None
            for kw in node.keywords:
                if kw.arg == "code":
                    code_expr = kw.value
            if code_expr is not None:
                self._add_diag(code_expr, node.lineno, allow_dynamic=True)
        elif name == _REASONS_HELPER:
            for arg in node.args:
                self._add_reasons(arg, node.lineno)
        if name not in NON_UNCERTAINTY_CALLEES:
            for kw in node.keywords:
                if kw.arg in REASON_FIELDS:
                    self._add_reasons(kw.value, node.lineno)
        if name in _COLLECTION_METHODS:
            receiver = _receiver_name(node.func)
            if receiver is not None and receiver.lower().endswith("reasons") and receiver.islower():
                for arg in node.args:
                    self._add_reasons(arg, node.lineno)


def scan_source(source: str, path: str = "<string>") -> list[CodeUse]:
    """All code uses in one module's source text, sorted."""
    return _Scanner(path, ast.parse(source, filename=path)).run()


def scan_tree(root: Path) -> list[CodeUse]:
    """All code uses in every ``*.py`` file under ``root`` (paths relative to ``root``), sorted."""
    uses: list[CodeUse] = []
    for file in sorted(root.rglob("*.py")):
        rel = file.relative_to(root).as_posix()
        uses.extend(scan_source(file.read_text(encoding="utf-8"), rel))
    return sorted(uses)
