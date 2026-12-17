"""Engine construction per run mode (``pipeline.engines``)."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace

import pytest

from citeproof.config.models import CiteProofConfig, StyleConfig
from citeproof.model.enums import RunMode, StyleKind
from citeproof.model.snapshot import RenderRun
from citeproof.pipeline.engines import RenderEngines, build_engines, style_resolver
from citeproof.plugins import LoadedPlugin, PluginSet
from citeproof.render.base import ResolvedStyle
from citeproof.render.bibtex import BibtexEngine
from citeproof.render.citeproc_py import CslRenderer


class Sink:
    def __init__(self) -> None:
        self.runs: list[RenderRun] = []

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None:
        self.runs.append(run)


class Source:
    def render(self, fingerprint: str) -> RenderRun | None:
        return None

    def blob(self, sha256: str) -> bytes:
        raise KeyError(sha256)


@pytest.mark.parametrize("mode", [RunMode.ONLINE, RunMode.OFFLINE])
def test_live_modes_record_into_the_sink(mode: RunMode) -> None:
    sink = Sink()
    engines = build_engines(CiteProofConfig(), mode=mode, sink=sink)
    assert isinstance(engines, RenderEngines)
    assert not engines.replay
    assert isinstance(engines.bibtex, BibtexEngine) and engines.bibtex.sink is sink
    assert engines.bibtex.source is None
    assert isinstance(engines.csl, CslRenderer) and engines.csl.source is None
    assert [e.name for e in engines.csl.engines] == ["pandoc", "citeproc_py"]
    assert all(e.sink is sink for e in engines.csl.engines)


def test_replay_answers_from_the_snapshot_and_records_nothing() -> None:
    source = Source()
    engines = build_engines(CiteProofConfig(), mode=RunMode.REPLAY, source=source, strict=True)
    assert engines.replay
    assert engines.bibtex.source is source and engines.bibtex.sink is None and engines.bibtex.strict
    assert engines.csl.source is source
    assert all(e.sink is None for e in engines.csl.engines)


def test_mode_and_source_must_agree() -> None:
    with pytest.raises(ValueError, match="replay"):
        build_engines(CiteProofConfig(), mode=RunMode.REPLAY)
    with pytest.raises(ValueError, match="only a replay"):
        build_engines(CiteProofConfig(), mode=RunMode.OFFLINE, source=Source())


def test_csl_engine_order_comes_from_the_configuration() -> None:
    config = CiteProofConfig(style=StyleConfig(csl_engine_order=("citeproc_py",)))
    engines = build_engines(config, mode=RunMode.OFFLINE)
    assert [e.name for e in engines.csl.engines] == ["citeproc_py"]


def test_engine_for_kind_never_crosses_kinds() -> None:
    engines = build_engines(CiteProofConfig(), mode=RunMode.OFFLINE)
    assert engines.for_kind(StyleKind.BST) is engines.bibtex
    assert engines.for_kind(StyleKind.CSL) is engines.csl
    assert engines.for_kind(StyleKind.BST).style_kind is StyleKind.BST
    assert engines.for_kind(StyleKind.CSL).style_kind is StyleKind.CSL


def test_plugin_styles_are_known_to_the_resolver() -> None:
    csl = (
        b'<?xml version="1.0" encoding="utf-8"?>\n'
        b'<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0">'
        b"<info><title>Lab</title><id>http://example.org/lab</id><updated>2020-01-01T00:00:00+00:00</updated>"
        b'<category citation-format="numeric"/></info>'
        b'<citation><layout><text variable="citation-number"/></layout></citation>'
        b'<bibliography><layout><text variable="title"/></layout></bibliography></style>'
    )
    plugin = LoadedPlugin(
        group="citeproof.styles",
        name="labstyle",
        distribution="lab",
        version="1.0",
        obj=SimpleNamespace(kind="csl", data=csl),
    )
    resolver = style_resolver(PluginSet(plugins=(plugin,)))
    resolved = resolver.resolve("csl:labstyle")
    assert isinstance(resolved, ResolvedStyle)
    assert resolved.ref.source == "plugin:labstyle"
