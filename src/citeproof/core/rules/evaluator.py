"""Kleene three-valued evaluator for the rule condition AST (RULE_SPECIFICATION.md section 3).

* Truth values are ``True``/``False``/``None`` (unknown). ``all``/``any``/``not`` follow
  strong Kleene logic and evaluate EVERY child: there is no short-circuit, so the trace is
  complete and its content does not depend on the order of children.
* Refs resolve to a value, to null (missing/None/empty collection), or to *unresolvable*
  (an absent provider, or any attribute but ``outcome``/``unavailable_reason`` of an
  unavailable provider). Unresolvable makes every operator ``unknown``: an unreachable
  registry can never make a condition true or false.
* ``matches`` uses RE2 (linear time, no backreferences); patterns are compiled once.
* ``similarity`` scores are rounded to 6 decimals; ``compare`` rounds floats to 6 decimals.
* ``check`` nodes call the registered pure check; its outcome is recorded (for issue
  sub-findings, expected values and message arguments). A check that raises is an
  internal error (exit 70), never a silent unknown.
* Every node appends one :class:`~citeproof.model.matching.TraceStep` in document order
  (pre-order), with resolved operands truncated to 200 code points.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Final

from anyascii import anyascii
from pydantic import BaseModel
from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from citeproof.core.rules.registry import CheckRegistry
from citeproof.errors import InternalError
from citeproof.model.base import canonical_dumps
from citeproof.model.enums import Outcome
from citeproof.model.matching import TraceStep
from citeproof.model.re2_fallback import load_re2
from citeproof.model.rules import (
    AllOf,
    AnyOf,
    Check,
    Compare,
    Equals,
    Exists,
    InList,
    Matches,
    NotOp,
    Similarity,
    re2_options,
)
from citeproof.model.rules_context import CheckInput, CheckOutcome, FieldFacts, ProviderFacts, ref_value_kind

re2 = load_re2()

__all__ = [
    "NULL",
    "UNRESOLVABLE",
    "CheckRecord",
    "Evaluation",
    "Evaluator",
    "kleene_all",
    "kleene_any",
    "kleene_not",
    "normalize_text",
    "resolve",
    "safe_text",
    "similarity_score",
    "tri",
]

TRACE_VALUE_LIMIT: Final[int] = 200


class _Sentinel:
    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


#: The path exists but holds no value (None, an empty collection, an absent field).
NULL: Final = _Sentinel("NULL")
#: The path runs through something that is not known for this subject.
UNRESOLVABLE: Final = _Sentinel("UNRESOLVABLE")

_PROVIDER_ALWAYS_KNOWN: Final[frozenset[str]] = frozenset({"outcome", "unavailable_reason"})


# --------------------------------------------------------------------------- Kleene logic
def kleene_all(values: list[bool | None]) -> bool | None:
    if any(v is False for v in values):
        return False
    if any(v is None for v in values):
        return None
    return True


def kleene_any(values: list[bool | None]) -> bool | None:
    if any(v is True for v in values):
        return True
    if any(v is None for v in values):
        return None
    return False


def kleene_not(value: bool | None) -> bool | None:
    return None if value is None else not value


def tri(value: bool | None) -> str:
    """Wire form of a Kleene value (``model.enums.TriState`` values)."""
    return "unknown" if value is None else ("true" if value else "false")


# --------------------------------------------------------------------------- text helpers
_OBJECT_REPR = re.compile(r"\b0x(?=[0-9a-fA-F]{6,}\b)")
_ABS_PATH = re.compile(r"(?<![\w/:.~-])/(?!work(?:/|\b))(?=[A-Za-z0-9_.~-]+/)")


def safe_text(text: str) -> str:
    """Neutralize host-path and object-address look-alikes so the text is DeterministicText.

    Rule messages and traces quote bibliographic values verbatim; a value such as
    ``/home/x/paper.pdf`` would otherwise be rejected by ``check_deterministic_text``. The
    rewrite is deterministic (``/home/`` -> ``./home/``, ``0x7f..`` -> ``0x 7f..``).
    """
    text = _OBJECT_REPR.sub("0x ", text)
    return _ABS_PATH.sub("./", text)


def _collapse(s: str) -> str:
    return " ".join(s.split())


def normalize_text(s: str, how: str) -> str:
    """The four rule normalizations of RULE_SPECIFICATION.md section 3.5."""
    if how == "none":
        return s
    if how == "casefold":
        return _collapse(s.casefold())
    if how == "nfkc_casefold":
        return _collapse(unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", s).casefold()))
    if how == "ascii_fold":
        return _collapse(anyascii(unicodedata.normalize("NFKC", s)).casefold())
    raise ValueError(f"unknown normalization {how!r}")


def similarity_score(a: str, b: str, metric: str) -> float:
    """Similarity in [0, 1], rounded to 6 decimals."""
    if metric == "indel_ratio":
        score = fuzz.ratio(a, b) / 100.0
    elif metric == "levenshtein_ratio":
        score = float(Levenshtein.normalized_similarity(a, b))
    elif metric == "token_jaccard":
        ta, tb = set(a.split()), set(b.split())
        union = ta | tb
        score = 1.0 if not union else len(ta & tb) / len(union)
    else:
        raise ValueError(f"unknown metric {metric!r}")
    r = round(score, 6)
    return 0.0 if r == 0 else r


# --------------------------------------------------------------------------- resolution
def _wire(v: Any) -> Any:
    return v.value if isinstance(v, Enum) else v


def _is_empty(v: Any) -> bool:
    return v is None or (isinstance(v, (tuple, list, dict)) and len(v) == 0)


def resolve(subject: CheckInput, ref: str) -> Any:
    """Resolve ``ref`` against the subject: a value, :data:`NULL` or :data:`UNRESOLVABLE`.

    The returned value is the raw Python value (enums kept); empty collections are NULL.
    """
    root, *segments = ref.split(".")
    cur: Any = getattr(subject, root, None)
    if cur is None:
        return UNRESOLVABLE
    if root == "evidence":
        if not segments:
            return cur if cur else NULL
        provider = cur.get(segments[0])
        if provider is None:
            return UNRESOLVABLE  # not enabled / not queried
        assert isinstance(provider, ProviderFacts)
        if (
            len(segments) > 1
            and provider.outcome is Outcome.UNAVAILABLE
            and segments[1] not in _PROVIDER_ALWAYS_KNOWN
        ):
            return UNRESOLVABLE
    for seg in segments:
        if cur is None:
            return NULL
        if isinstance(cur, Mapping):
            if seg in cur:
                cur = cur[seg]
            else:
                match = [k for k in cur if isinstance(k, Enum) and k.value == seg]
                if not match:
                    return NULL
                cur = cur[match[0]]
        elif isinstance(cur, BaseModel):
            if seg not in type(cur).model_fields:
                return UNRESOLVABLE  # illegal path (the loader prevents this)
            cur = getattr(cur, seg)
        else:
            return UNRESOLVABLE
    return NULL if _is_empty(cur) else cur


def _scalar(subject: CheckInput, ref: str) -> Any:
    """Resolve for value operators: ``entry.fields.<name>`` denotes its ``.value``."""
    v = resolve(subject, ref)
    if isinstance(v, FieldFacts):
        return NULL if v.value is None else v.value
    return v


def _show(v: Any) -> str:
    if v is NULL:
        return "null"
    if v is UNRESOLVABLE:
        return "unresolvable"
    v = _wire(v)
    if isinstance(v, bool):
        text = "true" if v else "false"
    elif isinstance(v, BaseModel):
        text = "<" + type(v).__name__ + ">"
    elif isinstance(v, (tuple, list)):
        text = "[" + ", ".join(str(_wire(x)) for x in v) + "]"
    elif isinstance(v, dict):
        text = "{" + ", ".join(str(_wire(k)) for k in v) + "}"
    else:
        text = str(v)
    return text if len(text) <= TRACE_VALUE_LIMIT else text[:TRACE_VALUE_LIMIT]


def _equal(a: Any, b: Any, norm: str) -> bool:
    a, b = _wire(a), _wire(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return round(float(a), 6) == round(float(b), 6)
    sa = str(a) if isinstance(a, (int, float)) else a
    sb = str(b) if isinstance(b, (int, float)) else b
    if isinstance(sa, str) and isinstance(sb, str):
        return normalize_text(sa, norm) == normalize_text(sb, norm)
    return bool(sa == sb)


def _number(v: Any) -> float | int | None:
    v = _wire(v)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return round(v, 6) if isinstance(v, float) else v


_CMP: Final[dict[str, Any]] = {
    "lt": lambda a, b: a < b,
    "le": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "ge": lambda a, b: a >= b,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
}


def _children(values: list[bool | None]) -> str:
    """Order-free summary of ``all``/``any`` children (the trace set is permutation invariant)."""
    t = sum(1 for v in values if v is True)
    f = sum(1 for v in values if v is False)
    return f"children: true={t} false={f} unknown={len(values) - t - f}"


# --------------------------------------------------------------------------- evaluation
@dataclass(frozen=True, slots=True)
class CheckRecord:
    """A check node's outcome, in document order."""

    name: str
    version: str
    outcome: CheckOutcome


@dataclass(slots=True)
class Evaluation:
    """Mutable accumulator for one condition tree on one subject."""

    phase: str
    rule_label: str
    trace: list[TraceStep] = field(default_factory=list)
    checks: list[CheckRecord] = field(default_factory=list)


class Evaluator:
    """Evaluates condition trees against :class:`CheckInput` subjects.

    Holds per-run caches (compiled RE2 patterns, validated check params); it never holds
    results, so one instance can evaluate any number of rules and subjects.
    """

    __slots__ = ("_params", "_patterns", "_registry")

    def __init__(self, registry: CheckRegistry) -> None:
        self._registry = registry
        self._patterns: dict[str, Any] = {}
        self._params: dict[tuple[str, bytes], BaseModel] = {}

    def _pattern(self, pattern: str) -> Any:
        compiled = self._patterns.get(pattern)
        if compiled is None:
            compiled = re2.compile(pattern, re2_options())
            self._patterns[pattern] = compiled
        return compiled

    def _validated(self, name: str, params: Mapping[str, Any]) -> BaseModel:
        key = (name, canonical_dumps(dict(params)))
        cached = self._params.get(key)
        if cached is None:
            cached = self._registry.validate_params(name, params)
            self._params[key] = cached
        return cached

    def evaluate(self, cond: Any, subject: CheckInput, ev: Evaluation) -> bool | None:
        """Kleene value of ``cond``; appends trace steps (pre-order) and check records to ``ev``."""
        slot = len(ev.trace)
        ev.trace.append(TraceStep(step="", rule="", result=""))  # placeholder, filled below
        op, label, value, detail = self._node(cond, subject, ev)
        ev.trace[slot] = TraceStep(
            step=f"{ev.phase}.{op}", rule=label, result=tri(value), detail=safe_text(detail)
        )
        return value

    def _node(self, c: Any, s: CheckInput, ev: Evaluation) -> tuple[str, str, bool | None, str]:
        rl = ev.rule_label
        if isinstance(c, AllOf):
            vals = [self.evaluate(x, s, ev) for x in c.all]
            return "all", rl, kleene_all(vals), _children(vals)
        if isinstance(c, AnyOf):
            vals = [self.evaluate(x, s, ev) for x in c.any]
            return "any", rl, kleene_any(vals), _children(vals)
        if isinstance(c, NotOp):
            v = self.evaluate(c.not_, s, ev)
            return "not", rl, kleene_not(v), f"child={tri(v)}"
        if isinstance(c, Exists):
            r = resolve(s, c.exists)
            val: bool | None = None if r is UNRESOLVABLE else r is not NULL
            return "exists", rl, val, f"ref={c.exists} value={_show(r)}"
        if isinstance(c, Equals):
            return ("equals", rl, *self._equals(c, s))
        if isinstance(c, Matches):
            return ("matches", rl, *self._matches(c, s))
        if isinstance(c, InList):
            return ("in_list", rl, *self._in_list(c, s))
        if isinstance(c, Similarity):
            return ("similarity", rl, *self._similarity(c, s))
        if isinstance(c, Compare):
            return ("compare", rl, *self._compare(c, s))
        if isinstance(c, Check):
            return self._check(c, s, ev)
        raise InternalError(f"unknown condition node {type(c).__name__}")

    def _equals(self, c: Equals, s: CheckInput) -> tuple[bool | None, str]:
        a = c.equals
        left = _scalar(s, a.ref)
        if a.other is not None:
            right = _scalar(s, a.other)
            detail = f"ref={a.ref} value={_show(left)} other={a.other} value={_show(right)}"
        else:
            right = a.value
            detail = f"ref={a.ref} value={_show(left)} expected={_show(right)}"
        if left is UNRESOLVABLE or right is UNRESOLVABLE or left is NULL or right is NULL:
            return None, detail
        return _equal(left, right, a.normalize), detail

    def _matches(self, c: Matches, s: CheckInput) -> tuple[bool | None, str]:
        a = c.matches
        v = _wire(_scalar(s, a.ref))
        detail = f"ref={a.ref} value={_show(v)} pattern={a.pattern}"
        if v is NULL or v is UNRESOLVABLE or isinstance(v, bool):
            return None, detail
        if isinstance(v, (int, float)):
            v = str(v)
        if not isinstance(v, str):
            return None, detail
        return self._pattern(a.pattern).search(v) is not None, detail

    def _in_list(self, c: InList, s: CheckInput) -> tuple[bool | None, str]:
        a = c.in_list
        kind = ref_value_kind(a.ref)
        raw = resolve(s, a.ref) if kind == "collection" else _scalar(s, a.ref)
        detail = f"ref={a.ref} value={_show(raw)} values=[{', '.join(str(x) for x in a.values)}]"
        if raw is UNRESOLVABLE:
            return None, detail
        if kind == "collection":
            if raw is NULL:
                return False, detail  # an empty collection has no member
            elements = list(raw.keys()) if isinstance(raw, Mapping) else list(raw)
            return any(_equal(e, x, a.normalize) for e in elements for x in a.values), detail
        if raw is NULL:
            return None, detail
        return any(_equal(raw, x, a.normalize) for x in a.values), detail

    def _similarity(self, c: Similarity, s: CheckInput) -> tuple[bool | None, str]:
        a = c.similarity
        left, right = _wire(_scalar(s, a.ref)), _wire(_scalar(s, a.other))
        bound = f"gte={a.gte}" if a.gte is not None else f"lt={a.lt}"
        detail = (
            f"ref={a.ref} value={_show(left)} other={a.other} value={_show(right)} metric={a.metric} {bound}"
        )
        if not isinstance(left, str) or not isinstance(right, str):
            return None, detail
        nl, nr = normalize_text(left, a.normalize), normalize_text(right, a.normalize)
        if not nl and not nr:
            return None, detail
        score = similarity_score(nl, nr, a.metric)
        detail += f" score={score}"
        if a.gte is not None:
            return score >= round(a.gte, 6), detail
        assert a.lt is not None
        return score < round(a.lt, 6), detail

    def _compare(self, c: Compare, s: CheckInput) -> tuple[bool | None, str]:
        a = c.compare
        left = _number(_scalar(s, a.ref))
        if a.other is not None:
            right_raw = _scalar(s, a.other)
            right = _number(right_raw)
            detail = (
                f"ref={a.ref} value={_show(_scalar(s, a.ref))} op={a.op} "
                f"other={a.other} value={_show(right_raw)}"
            )
        else:
            right = _number(a.value)
            detail = f"ref={a.ref} value={_show(_scalar(s, a.ref))} op={a.op} value={a.value}"
        if left is None or right is None:
            return None, detail
        return bool(_CMP[a.op](left, right)), detail

    def _check(self, c: Check, s: CheckInput, ev: Evaluation) -> tuple[str, str, bool | None, str]:
        spec = self._registry.get(c.check.name)
        if spec is None:
            raise InternalError(f"check {c.check.name!r} is not registered (rule {ev.rule_label})")
        params = self._validated(spec.name, c.check.params)
        try:
            outcome = spec.fn(s, params)
        except Exception as exc:  # a failing check is a bug, never an unknown
            raise InternalError(
                f"check {spec.name}@{spec.version} raised {type(exc).__name__} (rule {ev.rule_label})"
            ) from exc
        if not isinstance(outcome, CheckOutcome):
            raise InternalError(f"check {spec.name}@{spec.version} did not return a CheckOutcome")
        ev.checks.append(CheckRecord(name=spec.name, version=spec.version, outcome=outcome))
        parts = [f"name={spec.name}"]
        if c.check.params:
            parts.append("params=" + _show(canonical_dumps(dict(c.check.params)).decode("utf-8").strip()))
        if outcome.findings:
            parts.append(f"findings={len(outcome.findings)}")
        if outcome.expected is not None:
            parts.append(f"expected={_show(outcome.expected)}")
        return "check", f"{spec.name}@{spec.version}", outcome.value, " ".join(parts)
