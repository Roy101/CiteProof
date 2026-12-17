"""Shared builders for the style comparison tests: the style rule pack, documents from small
projects, recording fake engines (for tests that need no TeX) and full pipeline runs."""

from __future__ import annotations

import collections
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions, StyleConfig
from citeproof.core.normalize.records import normalize_records
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.context import build_engine_input, ctx_facts
from citeproof.core.rules.engine import EngineResult, run_rules
from citeproof.core.rules.loader import RuleSet, RuleSource, load_rules
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.document import Document
from citeproof.model.enums import RenderStatus, RunMode, StyleKind
from citeproof.model.evidence import EngineInfo, Evidence, EvidenceRef
from citeproof.model.issue import Issue
from citeproof.model.record import BibRecord
from citeproof.model.render import EngineFinding, RenderedEntry, RenderResult, StyleComparison
from citeproof.model.rules_context import SubFinding
from citeproof.pipeline.engines import RenderEngines
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages import render
from citeproof.render.base import RenderRequest
from citeproof.render.bibtex import BibtexEngine, BibtexRenderOutcome
from citeproof.render.citeproc_py import CslRenderer
from citeproof.render.pandoc import CslRenderOutcome
from citeproof.render.styles import BstLookup, StyleResolver
from tests.integration.extraction.helpers import (
    CORPUS,
    PDF_FIXTURES,
    PDF_SOURCES,
    Front,
    corpus_project,
    run_context,
    run_front,
)

__all__ = [
    "AS_OF",
    "CORPUS",
    "PDF_FIXTURES",
    "PDF_SOURCES",
    "FakeBibtex",
    "FakeCsl",
    "Front",
    "bib_records",
    "corpus_project",
    "fake_engines",
    "issues",
    "pipeline",
    "rule_counts",
    "run_context",
    "run_front",
    "run_style_rules",
    "style_rules",
]

AS_OF = "2026-12-11"
ROOT = Path(__file__).resolve().parents[3]
STYLE_PACK = ROOT / "src" / "citeproof" / "data" / "rules" / "style-compliance.yaml"
BIB_ARTIFACT = "ab" * 32


# --------------------------------------------------------------------------- rules
def style_rules() -> RuleSet:
    source = RuleSource(
        name="style-compliance.yaml", text=STYLE_PACK.read_text(encoding="utf-8"), builtin=True
    )
    return load_rules([source], builtin_registry())


def bib_records(text: str) -> tuple[BibRecord, ...]:
    """``text`` read and normalized with the real reader and records stage."""
    read = read_bib(text.encode("utf-8"), artifact_id=BIB_ARTIFACT, path="refs.bib")
    return normalize_records(read.records, [read.bib_file])


def run_style_rules(
    document: Document,
    *,
    comparisons: Sequence[StyleComparison] = (),
    render_findings: Sequence[EngineFinding] = (),
    stage_findings: Mapping[str, Sequence[SubFinding]] | None = None,
    style_facts: render.StyleFacts | None = None,
) -> EngineResult:
    """The style pack over ``document`` with the given render facts."""
    facts = style_facts
    kwargs: dict[str, Any] = {}
    if facts is not None:
        kwargs = {
            "style": facts.style,
            "backend": facts.backend,
            "style_class": facts.style_class,
            "reference_order": facts.reference_order,
            "title_case_transform": facts.title_case_transform,
            "style_fields": facts.style_fields,
        }
    ctx = ctx_facts(AS_OF, input_formats=[a.format.value for a in document.artifacts], **kwargs)
    inp = build_engine_input(
        document,
        ctx,
        comparisons=comparisons,
        render_findings=render_findings,
        stage_findings=stage_findings,
    )
    return run_rules(style_rules().rules, builtin_registry(), inp, as_of_date=AS_OF)


def issues(items: Iterable[Issue], rule_id: str) -> list[Issue]:
    return [i for i in items if i.rule_id == rule_id]


def rule_counts(items: Iterable[Issue]) -> dict[str, int]:
    return dict(sorted(collections.Counter(i.rule_id for i in items).items()))


# --------------------------------------------------------------------------- fake engines
def _render_evidence(engine: str) -> tuple[Evidence | None, EvidenceRef]:
    """Fakes record no evidence; the result still points at an evidence id, as a real one does."""
    return None, EvidenceRef(evidence_id="e" * 64, provider=engine)


def engine_info(name: str) -> EngineInfo:
    return EngineInfo(name=name, version="test", isolation="bwrap")


Renderer = Callable[
    [RenderRequest], tuple[RenderStatus, tuple[RenderedEntry, ...], tuple[EngineFinding, ...]]
]


class FakeBibtex(BibtexEngine):
    """A bibtex engine whose output is given by ``renderer`` (no process is started)."""

    def __init__(self, renderer: Renderer | None, *, unavailable: str | None = None) -> None:
        super().__init__()
        self.renderer = renderer
        self.unavailable = unavailable
        self.requests: list[RenderRequest] = []
        self.macros: list[tuple[tuple[str, str], ...]] = []

    def render_outcome(
        self, request: RenderRequest, *, macros: Sequence[tuple[str, str]] = ()
    ) -> BibtexRenderOutcome:
        self.requests.append(request)
        self.macros.append(tuple(macros))
        if self.unavailable is not None or self.renderer is None:
            return BibtexRenderOutcome(
                RenderResult(
                    style=request.style.ref,
                    status=RenderStatus.UNAVAILABLE,
                    reason=self.unavailable or "bibtex not found (TeX Live not installed)",
                )
            )
        status, entries, findings = self.renderer(request)
        ev, ref = _render_evidence("bibtex")
        keep = entries if status not in (RenderStatus.TIMEOUT, RenderStatus.RESOURCE_LIMIT) else ()
        result = RenderResult(
            style=request.style.ref,
            status=status,
            engine=engine_info("bibtex"),
            reason=None if status in (RenderStatus.OK, RenderStatus.OK_WITH_WARNINGS) else "bibtex failed",
            entries=keep,
            findings=findings,
            evidence=ref,
        )
        return BibtexRenderOutcome(result, evidence=ev)


class FakeCsl(CslRenderer):
    """A CSL renderer whose output is given by ``renderer`` (citeproc-py gaps optional)."""

    def __init__(self, renderer: Renderer | None, *, gaps: tuple[str, ...] = ()) -> None:
        super().__init__(engines=[object()])  # type: ignore[list-item]
        self.renderer = renderer
        self.gaps = gaps
        self.requests: list[RenderRequest] = []

    def render_outcome(self, request: RenderRequest) -> CslRenderOutcome:
        self.requests.append(request)
        if self.renderer is None:
            return CslRenderOutcome(
                RenderResult(
                    style=request.style.ref,
                    status=RenderStatus.UNAVAILABLE,
                    reason="no CSL engine is available",
                )
            )
        status, entries, findings = self.renderer(request)
        name = "citeproc_py" if self.gaps else "pandoc"
        ev, ref = _render_evidence(name)
        result = RenderResult(
            style=request.style.ref,
            status=status,
            engine=engine_info(name),
            entries=entries,
            findings=findings,
            evidence=ref,
            suppressed_categories=self.gaps,
        )
        return CslRenderOutcome(result, evidence=ev)


def fake_resolver(bst: Mapping[str, bytes] | None = None, tmp: Path | None = None) -> StyleResolver:
    """A resolver whose ``.bst`` files are ``bst`` (written below ``tmp``); CSL from the snapshot."""
    files: dict[str, str] = {}
    if bst and tmp is not None:
        for name, data in bst.items():
            path = tmp / f"{name}.bst"
            path.write_bytes(data)
            files[name] = str(path)

    def locate(name: str) -> BstLookup:
        if name in files:
            return BstLookup(files[name])
        return BstLookup(None, f"BibTeX style '{name}.bst' is not installed (kpsewhich found no file)")

    return StyleResolver(bst_locator=locate)


def fake_engines(
    *,
    bibtex: FakeBibtex | None = None,
    csl: FakeCsl | None = None,
    resolver: StyleResolver | None = None,
) -> RenderEngines:
    return RenderEngines(
        resolver=resolver or fake_resolver(),
        bibtex=bibtex or FakeBibtex(None),
        csl=csl or FakeCsl(None),
    )


def entries_from(texts: Mapping[str, str], labels: Mapping[str, str] | None = None) -> Renderer:
    """A renderer that returns ``texts[key]`` for every requested key that has one."""

    def renderer(
        request: RenderRequest,
    ) -> tuple[RenderStatus, tuple[RenderedEntry, ...], tuple[EngineFinding, ...]]:
        out = tuple(
            RenderedEntry(key=k, label=(labels or {}).get(k), text=texts[k])
            for k in request.cite_keys
            if k in texts
        )
        return RenderStatus.OK, out, ()

    return renderer


# --------------------------------------------------------------------------- pipeline
def pipeline(
    root: Path,
    paths: Sequence[str],
    *,
    style: str | None = None,
    command: str = "render",
    config: CiteProofConfig | None = None,
    self_check: bool = False,
) -> RunOutcome:
    """An offline run of ``command`` over ``paths`` below ``root`` (no network)."""
    cfg = config or (CiteProofConfig(style=StyleConfig(style=style)) if style else CiteProofConfig())
    clock = FakeClock(datetime(2026, 12, 11, 9, 0, tzinfo=UTC))
    options = RunOptions(
        command=command, mode=RunMode.OFFLINE, as_of=AS_OF, dry_run=True, self_check=self_check
    )
    return run_pipeline(
        list(paths),
        config=cfg,
        options=options,
        runtime=Runtime(clock=clock, sleeper=clock, project_root=str(root)),
    )


def copy_corpus(tmp: Path, name: str, extensions: Iterable[str]) -> list[str]:
    return corpus_project(tmp, name, extensions)


def copy_file(src: Path, dst_dir: Path, name: str | None = None) -> str:
    target = dst_dir / (name or src.name)
    shutil.copy(src, target)
    return target.name


__all__ += ["StyleKind", "copy_corpus", "copy_file", "engine_info", "entries_from", "fake_resolver"]
