"""Parse rule YAML text into validated :class:`~citeproof.model.rules.Rule` models.

Input is text plus a display name (no file I/O here; adapters read the files). Behaviour
(RULE_SPECIFICATION.md sections 2 and 3.2, ARCHITECTURE.md section 22):

* ruamel.yaml round-trip mode (YAML 1.2, only plain mappings, sequences and scalars are
  built); duplicate keys and explicit tags (``!!python/object``, ``!foo``) are rejected;
* the top level is a mapping with the single key ``rules`` holding a list of rules;
* every pydantic error is mapped to its YAML node: ``file:line:col: loc: message``;
* after the model validated, the loader enforces what needs the run's
  :class:`~citeproof.core.rules.registry.CheckRegistry` or more than one rule: check names
  exist, check params validate against the check's ``params_model``, check scope equals the
  rule scope, message names are known (fixed per scope plus the called checks'
  ``message_args``), ``CP-`` ids only in built-in packs, unique ids and names across every
  loaded pack, and ``replaced_by`` ids that exist.

All errors of a pack are collected and raised together as one
:class:`~citeproof.errors.RuleLoadError` (exit code 2), sorted by line and column.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq, TaggedScalar
from ruamel.yaml.error import MarkedYAMLError
from ruamel.yaml.events import AliasEvent

from citeproof.core.rules.registry import CheckRegistry
from citeproof.errors import RuleLoadError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.rules import (
    AllOf,
    AnyOf,
    Check,
    Deprecation,
    NotOp,
    Rule,
    RuleFileAdapter,
)

__all__ = [
    "MESSAGE_NAMES",
    "RuleSet",
    "RuleSource",
    "load_rule_text",
    "load_rules",
    "message_names",
    "rules_hash",
    "validate_rule_set",
]

#: Fixed ``${name}``s per scope (RULE_SPECIFICATION.md section 2.3, table ``message-names``).
MESSAGE_NAMES: Final[dict[str, tuple[str, ...]]] = {
    "entry": ("key", "type", "field", "original", "expected", "provider", "verdict", "style", "backend"),
    "citation": ("keys", "labels", "page", "expected", "style", "backend"),
    "group": ("keys", "canonical", "count", "expected", "style", "backend"),
    "document": ("expected", "style", "backend"),
}


@dataclass(frozen=True, slots=True)
class RuleSource:
    """One rule pack: its display name (``rules/acme.yaml``), YAML text and origin."""

    name: str
    text: str
    builtin: bool = False


@dataclass(frozen=True, slots=True)
class RuleSet:
    """Every loaded rule (deprecated ones included), sorted by id, and the rules hash."""

    rules: tuple[Rule, ...]
    rules_hash: str

    def by_id(self) -> dict[str, Rule]:
        return {r.id: r for r in self.rules}


@dataclass(frozen=True, slots=True, order=True)
class _Err:
    source: str
    line: int
    col: int
    text: str


def message_names(template: str) -> tuple[str, ...]:
    """The ``${name}``/``$name`` placeholders of a ``string.Template`` text, in order."""
    out: list[str] = []
    for m in string.Template.pattern.finditer(template):
        name = m.group("named") or m.group("braced")
        if name:
            out.append(name)
    return tuple(out)


def rules_hash(rules: Iterable[Rule]) -> str:
    """SHA-256 of the canonical JSON of every rule, sorted by id (RULE_SPECIFICATION.md 2.1)."""
    ordered = sorted(rules, key=lambda r: r.id)
    payload = [r.model_dump(mode="json", by_alias=True) for r in ordered]
    return sha256_hex(canonical_dumps(payload))


# --------------------------------------------------------------------------- YAML layer
def _yaml() -> YAML:
    y = YAML(typ="rt")
    y.allow_duplicate_keys = False
    return y


def _mark(exc: MarkedYAMLError) -> tuple[int, int]:
    mark = exc.problem_mark or exc.context_mark
    if mark is None:
        return 1, 1
    return mark.line + 1, mark.column + 1


def _tag_of(node: Any) -> str | None:
    tag = getattr(node, "tag", None)
    value = getattr(tag, "value", None)
    return value if isinstance(value, str) and value else None


def _tag_errors(node: Any, source: str, line: int, col: int) -> Iterator[_Err]:
    """Explicit tags anywhere in the document are rejected (no object construction)."""
    tag = _tag_of(node)
    if tag is not None or isinstance(node, TaggedScalar):
        yield _Err(
            source, line, col, f"{source}:{line}:{col}: yaml: explicit tag {tag or '?'} is not allowed"
        )
        return
    if isinstance(node, CommentedMap):
        for key in node:
            kl, kc = node.lc.key(key)
            vl, vc = node.lc.value(key)
            if _tag_of(key) is not None or isinstance(key, TaggedScalar):
                yield _Err(
                    source, kl + 1, kc + 1, f"{source}:{kl + 1}:{kc + 1}: yaml: explicit tag is not allowed"
                )
            yield from _tag_errors(node[key], source, vl + 1, vc + 1)
    elif isinstance(node, CommentedSeq):
        for i, item in enumerate(node):
            il, ic = node.lc.item(i)
            yield from _tag_errors(item, source, il + 1, ic + 1)


def _plain(node: Any) -> Any:
    """Convert ruamel containers and scalar subclasses into plain Python values."""
    if isinstance(node, dict):
        return {(_plain(k) if not isinstance(k, str) else str(k)): _plain(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_plain(v) for v in node]
    if isinstance(node, bool):
        return bool(node)
    if isinstance(node, int):
        return int(node)
    if isinstance(node, float):
        return float(node)
    if isinstance(node, str):
        return str(node)
    return node


def _lc_lookup(root: Any, loc: Sequence[int | str]) -> tuple[int, int]:
    """1-based (line, col) of the YAML node addressed by a pydantic error ``loc``."""
    line, col = 1, 1
    node = root
    prev: int | str | None = None
    for part in loc:
        if isinstance(part, str) and part == prev:
            continue  # the discriminator tag repeats the operator key
        prev = part
        try:
            if isinstance(part, int) and isinstance(node, CommentedSeq):
                ln, cl = node.lc.item(part)
            elif isinstance(part, str) and isinstance(node, CommentedMap) and part in node:
                ln, cl = node.lc.key(part)
            else:
                break
        except (KeyError, IndexError, TypeError, AttributeError):
            break
        line, col = ln + 1, cl + 1
        node = node[part]
    return line, col


_REF_IN_MESSAGE = re.compile(r"\b(?:entry|evidence|ctx|group|citation|document)(?:\.[A-Za-z0-9_\-]+)+")


def _ref_position(node: Any, message: str) -> tuple[int, int] | None:
    """Position of the first scalar in ``node`` equal to a ref path named in ``message``."""
    wanted = _REF_IN_MESSAGE.findall(message)
    if not wanted:
        return None

    def walk(n: Any) -> tuple[int, int] | None:
        if isinstance(n, CommentedMap):
            for k in n:
                v = n[k]
                if isinstance(v, str) and v in wanted:
                    ln, cl = n.lc.value(k)
                    return ln + 1, cl + 1
                hit = walk(v)
                if hit:
                    return hit
        elif isinstance(n, CommentedSeq):
            for i, v in enumerate(n):
                if isinstance(v, str) and v in wanted:
                    ln, cl = n.lc.item(i)
                    return ln + 1, cl + 1
                hit = walk(v)
                if hit:
                    return hit
        return None

    return walk(node)


def _loc_text(loc: Sequence[int | str]) -> str:
    parts: list[str] = []
    prev: int | str | None = None
    for part in loc:
        if isinstance(part, str) and part == prev:
            continue
        prev = part
        parts.append(str(part))
    return "/".join(["rules", *parts])


#: Deepest nesting a rule or suppression file may have (flow brackets, or indentation levels
#: of two spaces); real files stay far below it. Deeper texts are refused before parsing: the
#: YAML parser recurses once per level.
MAX_YAML_DEPTH: Final = 50


def yaml_depth_position(text: str) -> tuple[int, int] | None:
    """``(line, column)`` (1-based) where a YAML text nests deeper than :data:`MAX_YAML_DEPTH`
    (open ``[`` or ``{``, or indentation), else None. A cheap scan: quoted text and comments
    are skipped."""
    depth = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        indent = len(line) - len(line.lstrip(" "))
        if indent > 2 * MAX_YAML_DEPTH:
            return lineno, indent + 1
        quote = ""
        for col, ch in enumerate(line, start=1):
            if quote:
                if ch == quote:
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == "#" and (col == 1 or line[col - 2] in " \t"):
                break
            elif ch in "[{":
                depth += 1
                if depth > MAX_YAML_DEPTH:
                    return lineno, col
            elif ch in "]}":
                depth = max(0, depth - 1)
    return None


def yaml_anchor_position(text: str) -> tuple[int, int] | None:
    """``(line, column)`` (1-based) of the first anchor or alias of a YAML text, else None.

    Rule and suppression files never need anchors, and an alias can expand exponentially
    when the document is built (a "billion laughs" text of a few hundred bytes), so they
    are refused from the event stream, before anything is constructed.
    """
    for event in YAML(typ="rt").parse(text):
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None) is not None:
            mark = event.start_mark
            return (mark.line + 1, mark.column + 1) if mark is not None else (1, 1)
    return None


def _parse(text: str, source: str) -> tuple[Any, list[_Err]]:
    deep = yaml_depth_position(text)
    if deep is not None:
        line, col = deep
        return None, [_Err(source, line, col, f"{source}:{line}:{col}: yaml: too deeply nested")]
    try:
        anchor = yaml_anchor_position(text)
        if anchor is not None:
            line, col = anchor
            return None, [
                _Err(source, line, col, f"{source}:{line}:{col}: yaml: anchors and aliases are not allowed")
            ]
        doc = _yaml().load(text)
    except RecursionError:
        return None, [_Err(source, 1, 1, f"{source}:1:1: yaml: too deeply nested")]
    except MarkedYAMLError as exc:
        line, col = _mark(exc)
        problem = " ".join(str(exc.problem or exc.context or "invalid YAML").split())
        return None, [_Err(source, line, col, f"{source}:{line}:{col}: yaml: {problem}")]
    errors = list(_tag_errors(doc, source, 1, 1))
    if errors:
        return None, errors
    if not isinstance(doc, CommentedMap) or list(doc) != ["rules"]:
        return None, [
            _Err(
                source,
                1,
                1,
                f"{source}:1:1: rules: the top level must be a mapping with the single key 'rules'",
            )
        ]
    if not isinstance(doc["rules"], CommentedSeq):
        line, col = _lc_lookup(doc, ["rules"])
        return None, [
            _Err(source, line, col, f"{source}:{line}:{col}: rules: 'rules' must be a list of rules")
        ]
    return doc, []


# --------------------------------------------------------------------------- semantic checks
def _raw_checks(node: Any, path: tuple[int | str, ...]) -> Iterator[tuple[tuple[int | str, ...], Any]]:
    """(path, raw check mapping) for every ``check`` node of a raw condition tree."""
    if not isinstance(node, dict) or len(node) != 1:
        return
    op = next(iter(node))
    arg = node[op]
    if op == "check":
        yield (*path, "check"), arg
    elif op in ("all", "any") and isinstance(arg, list):
        for i, child in enumerate(arg):
            yield from _raw_checks(child, (*path, op, i))
    elif op == "not":
        yield from _raw_checks(arg, (*path, "not"))


def _rule_checks(rule: Rule) -> list[Check]:
    out: list[Check] = []

    def walk(c: Any) -> None:
        if isinstance(c, Check):
            out.append(c)
        elif isinstance(c, AllOf):
            for x in c.all:
                walk(x)
        elif isinstance(c, AnyOf):
            for x in c.any:
                walk(x)
        elif isinstance(c, NotOp):
            walk(c.not_)

    for root in (rule.preconditions, rule.conditions):
        if root is not None:
            walk(root)
    return out


def _semantic_errors(
    rule: Rule,
    raw_rule: Any,
    loc_prefix: tuple[int | str, ...],
    root: Any,
    source: str,
    registry: CheckRegistry,
    builtin: bool,
) -> list[_Err]:
    errs: list[_Err] = []

    def err(path: tuple[int | str, ...], loc: str, msg: str) -> None:
        line, col = _lc_lookup(root, ["rules", *path]) if root is not None else (1, 1)
        errs.append(_Err(source, line, col, f"{source}:{line}:{col}: {loc}: {msg}"))

    idx = loc_prefix
    if rule.id.startswith("CP-") and not builtin:
        err(
            (*idx, "id"),
            _loc_text((*idx, "id")),
            f"rule id {rule.id!r}: the 'CP-' prefix is reserved for built-in rules",
        )

    allowed_names = set(MESSAGE_NAMES[rule.scope])
    raw_map = raw_rule if isinstance(raw_rule, dict) else {}
    for section in ("preconditions", "conditions"):
        for path, raw_check in _raw_checks(raw_map.get(section), (section,)):
            full = (*idx, *path)
            name = raw_check.get("name") if isinstance(raw_check, dict) else None
            spec = registry.get(name) if isinstance(name, str) else None
            if spec is None:
                err(full, _loc_text(full), f"unknown check {name!r}")
                continue
            allowed_names.update(spec.message_args)
            if spec.scope != rule.scope:
                err(
                    full,
                    _loc_text(full),
                    f"check {name!r} has scope {spec.scope!r}, the rule has {rule.scope!r}",
                )
            params = raw_check.get("params", {}) if isinstance(raw_check, dict) else {}
            try:
                registry.validate_params(spec.name, _plain(params) if params is not None else {})
            except ValidationError as exc:
                for e in exc.errors():
                    sub = tuple(e["loc"])
                    target = (*full, "params", *sub) if sub else (*full, "params")
                    line, col = _lc_lookup(root, ["rules", *target])
                    if (line, col) == _lc_lookup(root, ["rules", *full]) and sub:
                        line, col = _lc_lookup(root, ["rules", *full, "params"])
                    loc = _loc_text((*full, "params", *sub))
                    errs.append(
                        _Err(
                            source,
                            line,
                            col,
                            f"{source}:{line}:{col}: {loc}: invalid params for {name!r}: {e['msg']}",
                        )
                    )

    unknown = sorted(set(message_names(rule.message)) - allowed_names)
    if unknown:
        err(
            (*idx, "message"),
            _loc_text((*idx, "message")),
            f"unknown message name(s) {unknown} for scope {rule.scope!r}",
        )
    return errs


def _check_set(rules: Sequence[Rule], locs: Sequence[tuple[str, int, int]] | None = None) -> list[_Err]:
    """Cross-rule checks: unique ids and names, replaced_by targets exist."""
    where_of = list(locs) if locs is not None else [("<rules>", 0, 0)] * len(rules)
    errs: list[_Err] = []
    seen_ids: dict[str, str] = {}
    seen_names: dict[str, str] = {}

    def at(n: int) -> tuple[str, int, int, str]:
        src, line, col = where_of[n]
        return src, line, col, (f"{src}:{line}:{col}" if line else src)

    for n, r in enumerate(rules):
        src, line, col, where = at(n)
        if r.id in seen_ids:
            errs.append(
                _Err(src, line, col, f"{where}: {r.id}: duplicate rule id (also at {seen_ids[r.id]})")
            )
        else:
            seen_ids[r.id] = where
        if r.name in seen_names:
            errs.append(
                _Err(
                    src,
                    line,
                    col,
                    f"{where}: {r.id}: duplicate rule name {r.name!r} (also {seen_names[r.name]})",
                )
            )
        else:
            seen_names[r.name] = r.id
    ids = set(seen_ids)
    for n, r in enumerate(rules):
        if isinstance(r.deprecated, Deprecation):
            missing = sorted(set(r.deprecated.replaced_by) - ids)
            if missing:
                src, line, col, where = at(n)
                errs.append(
                    _Err(src, line, col, f"{where}: {r.id}: replaced_by names unknown rule(s) {missing}")
                )
    return errs


def _raise(errors: list[_Err]) -> None:
    if errors:
        ordered = sorted(set(errors))
        raise RuleLoadError("\n".join(e.text for e in ordered))


def _load_one(
    text: str, source: str, registry: CheckRegistry, builtin: bool
) -> tuple[tuple[Rule, ...], list[tuple[str, int, int]], list[_Err]]:
    doc, errors = _parse(text, source)
    if doc is None:
        return (), [], errors
    raw_rules = doc["rules"]
    try:
        rules = tuple(RuleFileAdapter.validate_python(_plain(raw_rules)))
    except ValidationError as exc:
        out: list[_Err] = []
        for e in exc.errors():
            loc = tuple(e["loc"])
            msg = " ".join(str(e["msg"]).split())
            line, col = _lc_lookup(doc, ["rules", *loc])
            if len(loc) == 1 and isinstance(loc[0], int):
                line, col = _ref_position(raw_rules[loc[0]], msg) or (line, col)
            out.append(_Err(source, line, col, f"{source}:{line}:{col}: {_loc_text(loc)}: {msg}"))
        return (), [], out
    locs: list[tuple[str, int, int]] = []
    for i, rule in enumerate(rules):
        line, col = _lc_lookup(doc, ["rules", i])
        locs.append((source, line, col))
        errors.extend(_semantic_errors(rule, raw_rules[i], (i,), doc, source, registry, builtin))
    return rules, locs, errors


def load_rule_text(
    text: str, source: str, registry: CheckRegistry, *, builtin: bool = False
) -> tuple[Rule, ...]:
    """Load and fully validate ONE rule pack; returns its rules in file order."""
    rules, locs, errors = _load_one(text, source, registry, builtin)
    _raise(errors)
    _raise(_check_set(rules, locs))
    return rules


def load_rules(sources: Iterable[RuleSource], registry: CheckRegistry) -> RuleSet:
    """Load every pack, validate across packs, and return the rules sorted by id with their hash."""
    all_rules: list[Rule] = []
    all_locs: list[tuple[str, int, int]] = []
    errors: list[_Err] = []
    for src in sources:
        rules, locs, errs = _load_one(src.text, src.name, registry, src.builtin)
        errors.extend(errs)
        all_rules.extend(rules)
        all_locs.extend(locs)
    _raise(errors)
    _raise(_check_set(all_rules, all_locs))
    ordered = tuple(sorted(all_rules, key=lambda r: r.id))
    return RuleSet(rules=ordered, rules_hash=rules_hash(ordered))


def validate_rule_set(rules: Sequence[Rule], registry: CheckRegistry) -> None:
    """Re-check already-built rules against a registry (used by the engine before a run).

    Rules constructed in code (tests, plugins) bypass the YAML loader; this enforces the
    registry-dependent constraints (check existence, params, scope, message names) and the
    cross-rule constraints, reporting ``<rule id>`` locations instead of line numbers.
    """
    errors: list[_Err] = []
    for rule in rules:
        allowed = set(MESSAGE_NAMES[rule.scope])
        for chk in _rule_checks(rule):
            spec = registry.get(chk.check.name)
            if spec is None:
                errors.append(_Err("", 0, 0, f"{rule.id}: unknown check {chk.check.name!r}"))
                continue
            allowed.update(spec.message_args)
            if spec.scope != rule.scope:
                errors.append(
                    _Err(
                        "",
                        0,
                        0,
                        f"{rule.id}: check {spec.name!r} has scope {spec.scope!r}, "
                        f"the rule has {rule.scope!r}",
                    )
                )
            try:
                registry.validate_params(spec.name, chk.check.params)
            except ValidationError as exc:
                msg = "; ".join(" ".join(str(e["msg"]).split()) for e in exc.errors())
                errors.append(_Err("", 0, 0, f"{rule.id}: invalid params for {spec.name!r}: {msg}"))
        unknown = sorted(set(message_names(rule.message)) - allowed)
        if unknown:
            errors.append(
                _Err("", 0, 0, f"{rule.id}: unknown message name(s) {unknown} for scope {rule.scope!r}")
            )
    _raise(errors)
    _raise(_check_set(list(rules)))
