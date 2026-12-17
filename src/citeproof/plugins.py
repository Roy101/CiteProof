"""Entry-point plugin discovery (the ONLY place that reads installed-package metadata).

Groups: ``citeproof.providers``, ``citeproof.checks``, ``citeproof.rulepacks``,
``citeproof.styles``. Discovery returns an immutable :class:`PluginSet` value (sorted by
group, then entry-point name, then distribution) that the pipeline passes on: the check
registry is built from it per run, provider names extend the config validation, and
``versions()`` goes into ``SoftwareVersions.plugins``. Nothing is registered globally.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Any

__all__ = ["GROUPS", "LoadedPlugin", "PluginSet", "discover"]

GROUPS: tuple[str, ...] = (
    "citeproof.checks",
    "citeproof.providers",
    "citeproof.rulepacks",
    "citeproof.styles",
)


@dataclass(frozen=True, slots=True)
class LoadedPlugin:
    group: str
    name: str
    distribution: str
    version: str
    obj: Any


@dataclass(frozen=True, slots=True)
class PluginSet:
    plugins: tuple[LoadedPlugin, ...] = ()

    def group(self, group: str) -> tuple[LoadedPlugin, ...]:
        return tuple(p for p in self.plugins if p.group == group)

    def versions(self) -> dict[str, str]:
        return {f"{p.distribution}:{p.group}:{p.name}": p.version for p in self.plugins}


def _dist(ep: EntryPoint) -> tuple[str, str]:
    d = ep.dist
    return (d.metadata["Name"], d.version) if d is not None else ("unknown", "0")


def discover(enabled: bool = True) -> PluginSet:
    """Load every plugin entry point in deterministic order (or none when disabled)."""
    if not enabled:
        return PluginSet()
    found: list[LoadedPlugin] = []
    for group in GROUPS:
        eps = sorted(entry_points(group=group), key=lambda e: (e.name, _dist(e)[0]))
        for ep in eps:
            dist, version = _dist(ep)
            obj = ep.load()
            found.append(LoadedPlugin(group=group, name=ep.name, distribution=dist, version=version, obj=obj))
    return PluginSet(tuple(found))
