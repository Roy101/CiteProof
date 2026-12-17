"""Stage 'stats': Metric values over original entries and unique publications (core.stats).

The metric definitions are the packaged ``data/metrics/*.yaml`` documents (read through
``adapters.data``, parsed by :mod:`citeproof.core.stats.definitions`); the values are computed
by :func:`citeproof.core.stats.compute.compute_metrics` from the result of the earlier stages
and the parsed document (input roles for citation data, manuscript authors).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from citeproof.adapters import data as packaged
from citeproof.core.duplicates.engine import key_comparison_for
from citeproof.core.normalize.venues import VenueIndex
from citeproof.core.stats.compute import Backend, StatsInput, compute_metrics
from citeproof.core.stats.definitions import MetricDefinitionError, parse_metric_definitions
from citeproof.errors import InternalError
from citeproof.model.document import Document
from citeproof.model.enums import RuleCategory
from citeproof.model.fields import Diagnostic
from citeproof.model.manifest import AnalysisResult
from citeproof.model.metrics import MetricDefinition, MetricValue
from citeproof.model.rules import Rule
from citeproof.pipeline.context import RunContext

__all__ = ["StatsIn", "StatsOut", "detect_backend", "load_metric_definitions", "run"]


@dataclass(frozen=True, slots=True)
class StatsIn:
    """``document`` supplies the input roles and manuscript authors; ``rules`` the categories and
    scopes of the loaded rules; ``backend`` the render stage's detected backend (``None``:
    derived from the document); ``duplicates_run`` whether the duplicate stage ran."""

    result: AnalysisResult  # without metrics
    document: Document | None = None
    rules: tuple[Rule, ...] = ()
    backend: Backend | None = None
    duplicates_run: bool = True
    venue_index: VenueIndex | None = None
    definitions: tuple[MetricDefinition, ...] | None = None


@dataclass(frozen=True, slots=True)
class StatsOut:
    metrics: tuple[MetricValue, ...]
    diagnostics: tuple[Diagnostic, ...] = ()


@lru_cache(maxsize=1)
def load_metric_definitions() -> tuple[MetricDefinition, ...]:
    """The packaged metric definitions, sorted by key (parsed once per process)."""
    names = packaged.list_files("metrics", suffixes=packaged.RULE_SUFFIXES)
    try:
        return parse_metric_definitions({name: packaged.read_text(name) for name in names})
    except MetricDefinitionError as exc:
        raise InternalError(f"packaged metric definition is invalid: {exc}") from exc


def detect_backend(document: Document | None, reported: Backend | None) -> Backend:
    """The backend that selects the required-field table: the render stage's answer when it
    knows one, else ``biber`` for a project with a ``.bcf``, a biblatex ``.bbl`` or biblatex
    entries, else ``unknown`` (the bibtex table)."""
    if reported is not None and reported != "unknown":
        return reported
    if document is not None and key_comparison_for(document) == "biber_exact":
        return "biber"
    return "unknown"


def _style_rules(rules: Sequence[Rule]) -> dict[str, str]:
    return {r.id: r.scope for r in rules if r.category is RuleCategory.STYLE}


def run(ctx: RunContext, inp: StatsIn) -> StatsOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    definitions = inp.definitions if inp.definitions is not None else load_metric_definitions()
    document = inp.document
    out = compute_metrics(
        definitions,
        StatsInput(
            result=inp.result,
            artifacts=document.artifacts if document is not None else (),
            manuscript_authors=document.manuscript_authors if document is not None else (),
            backend=detect_backend(document, inp.backend),
            duplicates_run=inp.duplicates_run,
            style_rules=_style_rules(inp.rules),
            venue_index=inp.venue_index,
        ),
    )
    return StatsOut(metrics=out.metrics, diagnostics=out.diagnostics)
