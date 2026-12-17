"""Parse and validate metric definition YAML text into :class:`MetricDefinition` models.

One YAML document per metric (``data/metrics/<key>.yaml``, docs/STATISTICS.md section 6). The
packaged files are read by the pipeline through ``adapters.data``; this module only sees their
text, so it stays pure.

Checks beyond the model validators:

* the document is a plain mapping (no tags, no anchors that would hide content);
* the file name is ``<key>.yaml``;
* no mapping anywhere in the document has a ``weight`` / ``weights`` key: metrics are
  descriptive counts and ratios, never weighted scores (docs/STATISTICS.md section 1);
* keys are unique across a set of definitions.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from citeproof.model.metrics import MetricDefinition

__all__ = [
    "CATALOGUE_KEYS",
    "FORBIDDEN_KEYS",
    "MetricDefinitionError",
    "parse_metric_definition",
    "parse_metric_definitions",
]

#: The normative catalogue of docs/STATISTICS.md section 4, in catalogue order.
CATALOGUE_KEYS: Final[tuple[str, ...]] = (
    "bibliography_size",
    "unique_publications",
    "duplicate_groups",
    "duplicate_rate",
    "related_link_count",
    "year_distribution",
    "type_distribution",
    "venue_distribution",
    "publisher_distribution",
    "author_distribution",
    "citation_occurrence_count",
    "citation_frequency",
    "cited_entry_ratio",
    "self_citation_ratio",
    "doi_coverage",
    "field_completeness",
    "entry_completeness",
    "verdict_distribution",
    "verified_ratio",
    "provider_outcome_distribution",
    "retraction_status_distribution",
    "style_violation_count",
    "style_violation_rate",
)

#: Keys that would turn a metric into a weighted score.
FORBIDDEN_KEYS: Final[frozenset[str]] = frozenset({"weight", "weights"})


class MetricDefinitionError(ValueError):
    """A metric definition document is malformed (``name`` names the file)."""

    def __init__(self, name: str, problem: str) -> None:
        super().__init__(f"{name}: {problem}")
        self.name = name
        self.problem = problem


def _plain(node: Any, name: str, path: str) -> Any:
    """Convert the YAML tree to plain Python data, rejecting forbidden keys on the way."""
    if isinstance(node, Mapping):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if not isinstance(k, str):
                raise MetricDefinitionError(name, f"{path or '<root>'}: mapping keys must be strings")
            if k.casefold() in FORBIDDEN_KEYS:
                raise MetricDefinitionError(name, f"{path}{k}: weighted metrics are not allowed")
            out[k] = _plain(v, name, f"{path}{k}.")
        return out
    if isinstance(node, list):
        return [_plain(v, name, f"{path}{i}.") for i, v in enumerate(node)]
    if node is None or isinstance(node, (str, int, float, bool)):
        return node
    raise MetricDefinitionError(name, f"{path or '<root>'}: unsupported YAML value {type(node).__name__}")


def _file_key(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    for suffix in (".yaml", ".yml"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def parse_metric_definition(text: str, name: str) -> MetricDefinition:
    """One definition from YAML ``text``; ``name`` is the file name used in errors and must be
    ``<key>.yaml``."""
    yaml = YAML(typ="safe", pure=True)
    try:
        raw = yaml.load(text)
    except YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}" if mark is not None else "unknown position"
        raise MetricDefinitionError(name, f"invalid YAML at {where}") from exc
    if not isinstance(raw, Mapping):
        raise MetricDefinitionError(name, "a metric definition must be a YAML mapping")
    data = _plain(raw, name, "")
    try:
        definition = MetricDefinition.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}" for err in exc.errors()
        )
        raise MetricDefinitionError(name, problems) from exc
    if _file_key(name) != definition.key:
        raise MetricDefinitionError(name, f"file name must be {definition.key}.yaml")
    return definition


def parse_metric_definitions(
    files: Mapping[str, str] | Iterable[tuple[str, str]],
) -> tuple[MetricDefinition, ...]:
    """Every definition of ``files`` (name -> YAML text), sorted by key; keys must be unique."""
    items = sorted(files.items() if isinstance(files, Mapping) else files)
    seen: dict[str, str] = {}
    out: list[MetricDefinition] = []
    for name, text in items:
        definition = parse_metric_definition(text, name)
        if definition.key in seen:
            raise MetricDefinitionError(
                name, f"metric {definition.key!r} is also defined in {seen[definition.key]}"
            )
        seen[definition.key] = name
        out.append(definition)
    return tuple(sorted(out, key=lambda d: d.key))
