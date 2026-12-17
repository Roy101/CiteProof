"""Construction of the style engines of one run, per run mode.

:func:`build_engines` returns the :class:`RenderEngines` the render stage uses:

* a :class:`~citeproof.render.styles.StyleResolver` (``.bst`` through ``kpsewhich``, CSL from
  the vendored snapshot, user files, and the styles of ``citeproof.styles`` plugins);
* the bibtex engine (:class:`~citeproof.render.bibtex.BibtexEngine`) for ``.bst`` styles;
* the CSL renderer (:class:`~citeproof.render.citeproc_py.CslRenderer`, pandoc first, then
  citeproc-py, in the order of ``style.csl_engine_order``) for CSL styles.

Online and offline runs render for real, in the sandbox of ``sandbox`` configuration, and
record every engine run (:class:`~citeproof.model.snapshot.RenderRun` plus its output blobs)
into the run's snapshot sink. A replay never starts an engine: both engines answer from the
recorded runs of the snapshot (``source``); bibtex compares the recorded engine identity with
the local one and, under ``--strict``, refuses a different one. An official ``.bst`` recorded in
the snapshot (:func:`recorded_bst_styles`) is taken from there, so the replay needs no TeX
installation. One sandbox runner is shared
by every engine of the run, so bubblewrap is probed at most once.

Engines are probed lazily, on the first rendering; a missing engine is reported by the engine
itself as ``unavailable`` with a reason, never replaced by another engine of a different kind.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from citeproof.adapters.clock import Clock
from citeproof.adapters.sandbox.runner import SandboxRunner
from citeproof.config.models import CiteProofConfig
from citeproof.model.enums import RunMode, SnapshotEntryKind, StyleKind
from citeproof.model.snapshot import RenderRun, SnapshotEntry
from citeproof.plugins import PluginSet
from citeproof.render.base import EngineStatus
from citeproof.render.bibtex import (
    OFFICIAL_BST_SOURCE,
    STYLE_LOOKUP_ENGINE,
    STYLE_NAME,
    BibtexEngine,
    recorded_unavailable_reason,
    style_lookup_fingerprint,
)
from citeproof.render.citeproc_py import CslRenderer
from citeproof.render.styles import BstLocator, StyleResolver, plugin_styles

__all__ = [
    "RenderEngines",
    "RenderSink",
    "RenderSource",
    "build_engines",
    "recorded_bst_styles",
    "recorded_missing_bst_styles",
    "style_resolver",
]

#: Entry-point group of plugin styles.
STYLE_PLUGIN_GROUP = "citeproof.styles"


class RenderSink(Protocol):
    """Where live engine runs are recorded (the run's snapshot sink)."""

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None: ...


class RenderSource(Protocol):
    """Recorded engine runs of a replayed snapshot."""

    def render(self, fingerprint: str) -> RenderRun | None: ...

    def blob(self, sha256: str) -> bytes: ...


@dataclass(frozen=True, slots=True)
class RenderEngines:
    """The style resolver and the two engine families of one run."""

    resolver: StyleResolver
    bibtex: BibtexEngine
    csl: CslRenderer
    replay: bool = False

    def for_kind(self, kind: StyleKind) -> BibtexEngine | CslRenderer:
        """The engine that renders styles of ``kind`` (never one of the other kind)."""
        return self.bibtex if kind is StyleKind.BST else self.csl

    def statuses(self) -> tuple[EngineStatus, ...]:
        """Availability of bibtex and of every CSL engine (probes them; for ``engines`` listings)."""
        return (self.bibtex.probe(), *self.csl.statuses())


def style_resolver(
    plugins: PluginSet,
    *,
    bst_locator: BstLocator | None = None,
    recorded_bst: Mapping[str, bytes] | None = None,
    recorded_missing_bst: Mapping[str, str] | None = None,
) -> StyleResolver:
    """A resolver that also knows the validated styles of ``citeproof.styles`` plugins.

    ``bst_locator`` replaces ``kpsewhich`` (default) for finding ``.bst`` styles;
    ``recorded_bst`` (replays) are the official styles recorded in the snapshot and
    ``recorded_missing_bst`` the official styles the recorded run could not find.
    """
    loaded = [(p.name, p.obj) for p in plugins.group(STYLE_PLUGIN_GROUP)]
    return StyleResolver(
        plugins=plugin_styles(loaded),
        bst_locator=bst_locator,
        recorded_bst=recorded_bst,
        recorded_missing_bst=recorded_missing_bst,
    )


def recorded_missing_bst_styles(entries: Iterable[SnapshotEntry], source: RenderSource) -> dict[str, str]:
    """Official ``.bst`` styles a recorded run could not find: style name -> the recorded reason.

    Only runs of :data:`~citeproof.render.bibtex.STYLE_LOOKUP_ENGINE` whose fingerprint is the
    lookup fingerprint of their style name count; a name recorded with two reasons is left out.
    """
    found: dict[str, str] = {}
    conflicting: set[str] = set()
    for entry in sorted(entries, key=lambda e: e.sort_key()):
        if entry.kind is not SnapshotEntryKind.RENDER:
            continue
        run = source.render(entry.fingerprint)
        if run is None or run.engine.name != STYLE_LOOKUP_ENGINE:
            continue
        name = run.engine.detail.get("style")
        if not name or run.fingerprint != style_lookup_fingerprint(name):
            continue
        reason = recorded_unavailable_reason(run, source)
        if reason is None:
            continue
        if name in found and found[name] != reason:
            conflicting.add(name)
        found[name] = reason
    return {name: reason for name, reason in sorted(found.items()) if name not in conflicting}


def recorded_bst_styles(entries: Iterable[SnapshotEntry], source: RenderSource) -> dict[str, bytes]:
    """Official ``.bst`` styles recorded in a snapshot: style name -> the exact file bytes.

    A bibtex run records its official style as the output ``style.bst``. A style is used only
    when the recorded bytes hash to the style hash of the run (and of its engine detail); a name
    recorded with two different files is left out, so the replay falls back to ``kpsewhich``
    and the recorded runs decide by fingerprint as before.
    """
    found: dict[str, bytes] = {}
    conflicting: set[str] = set()
    for entry in sorted(entries, key=lambda e: e.sort_key()):
        if entry.kind is not SnapshotEntryKind.RENDER:
            continue
        run = source.render(entry.fingerprint)
        if run is None or run.engine.name != BibtexEngine.name:
            continue
        detail = run.engine.detail
        name = detail.get("style")
        if (
            not name
            or detail.get("style_kind") != StyleKind.BST.value
            or detail.get("style_source") != OFFICIAL_BST_SOURCE
            or detail.get("style_sha256") != run.style_sha256
        ):
            continue
        sha = dict(run.outputs).get(STYLE_NAME)
        if sha is None or sha != run.style_sha256:
            continue
        data = source.blob(sha)
        if hashlib.sha256(data).hexdigest() != sha:
            continue
        if name in found and found[name] != data:
            conflicting.add(name)
        found[name] = data
    return {name: data for name, data in sorted(found.items()) if name not in conflicting}


def build_engines(
    config: CiteProofConfig,
    *,
    mode: RunMode,
    sink: RenderSink | None = None,
    source: RenderSource | None = None,
    strict: bool = False,
    clock: Clock | None = None,
    plugins: PluginSet | None = None,
    runner: SandboxRunner | None = None,
    resolver: StyleResolver | None = None,
) -> RenderEngines:
    """The engines of one run.

    ``mode`` ``replay`` needs ``source`` (the snapshot) and records nothing; the other modes
    need no source and record into ``sink``. ``runner`` and ``resolver`` are injectable for
    tests; by default the runner uses the ``sandbox`` configuration.
    """
    replay = mode is RunMode.REPLAY
    if replay and source is None:
        raise ValueError("a replay renders from the snapshot: give its source")
    if not replay and source is not None:
        raise ValueError("only a replay renders from a snapshot source")
    res = resolver if resolver is not None else style_resolver(plugins or PluginSet())
    if replay:
        bibtex = BibtexEngine(source=source, strict=strict, clock=clock, config=config.sandbox)
        csl = CslRenderer(order=config.style.csl_engine_order, source=source, clock=clock)
        return RenderEngines(resolver=res, bibtex=bibtex, csl=csl, replay=True)
    shared = runner if runner is not None else SandboxRunner(config.sandbox, clock=clock)
    bibtex = BibtexEngine(shared, sink=sink, clock=clock, config=config.sandbox)
    csl = CslRenderer(order=config.style.csl_engine_order, runner=shared, sink=sink, clock=clock)
    return RenderEngines(resolver=res, bibtex=bibtex, csl=csl)
