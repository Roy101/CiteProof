"""Immutable registry of named, versioned, pure check functions.

A :class:`CheckRegistry` is a VALUE built per run (built-ins plus the run's PluginSet,
sorted by name) and passed to the loader and engine. There is no module-level mutable
registry, so results cannot depend on import order or on state left by earlier runs/tests.

Check signature (RULE_SPECIFICATION.md section 5): ``fn(subject, params) -> CheckOutcome``
where ``subject`` is a :class:`citeproof.model.rules_context.CheckInput` carrying exactly
the roots of the check's scope and ``params`` an instance of the check's pydantic
``params_model``. ``message_args`` lists the names the check may put into
``CheckOutcome.message_args``/``SubFinding.message_args``; the loader rejects a rule message
that uses any other ``${name}`` beyond the fixed set.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from citeproof.model.rules_context import CheckOutcome, Scope

__all__ = ["CheckFn", "CheckRegistry", "CheckSpec"]

CheckFn = Callable[[Any, Any], CheckOutcome]


@dataclass(frozen=True, slots=True)
class CheckSpec:
    name: str  # namespaced, e.g. 'bibtex.page_range_valid'
    version: str
    scope: Scope
    params_model: type[BaseModel]
    fn: CheckFn
    message_args: tuple[str, ...] = ()  # ${names} this check may supply to rule messages


class CheckRegistry:
    """Read-only mapping name -> CheckSpec. Combine with :meth:`extended` (returns a new registry)."""

    __slots__ = ("_specs",)

    def __init__(self, specs: Iterable[CheckSpec] = ()) -> None:
        ordered = sorted(specs, key=lambda s: s.name)
        names = [s.name for s in ordered]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate check names: {dupes}")
        self._specs: Mapping[str, CheckSpec] = {s.name: s for s in ordered}

    def names(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def get(self, name: str) -> CheckSpec | None:
        return self._specs.get(name)

    def extended(self, specs: Iterable[CheckSpec]) -> CheckRegistry:
        return CheckRegistry([*self._specs.values(), *specs])

    def validate_params(self, name: str, params: Mapping[str, Any]) -> BaseModel:
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(name)
        return spec.params_model.model_validate(dict(params))

    def versions(self) -> dict[str, str]:
        return {n: s.version for n, s in self._specs.items()}
