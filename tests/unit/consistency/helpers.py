"""Builders for the consistency tests: documents read from small projects with the real
ingest, parse, normalize and align stages, and the consistency facts over them."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from citeproof.core.normalize.venues import VenueIndex
from citeproof.model.document import Document
from citeproof.model.rules_context import CitationFacts
from citeproof.pipeline.stages.consistency import ConsistencyOut, consistency_facts
from citeproof.pipeline.wiring import load_venue_index
from tests.integration.extraction.helpers import Front, run_front

__all__ = ["Project", "facts_of", "project", "venue_index"]

_INDEX: list[VenueIndex] = []


def venue_index() -> VenueIndex:
    """The packaged venue abbreviation index (read once)."""
    if not _INDEX:
        _INDEX.append(load_venue_index())
    return _INDEX[0]


class Project:
    """The front stages and the consistency facts of one small project."""

    def __init__(self, front: Front, out: ConsistencyOut) -> None:
        self.front = front
        self.out = out

    @property
    def document(self) -> Document:
        return self.front.document

    @property
    def citations(self) -> list[CitationFacts]:
        return [f for _, f in self.out.citation_facts]


def project(tmp: Path, files: Mapping[str, str | bytes], *, with_index: bool = True) -> Project:
    """Write ``files`` below ``tmp`` and run ingest, parse, normalize, align and consistency."""
    for name, content in files.items():
        data = content.encode("utf-8") if isinstance(content, str) else content
        (tmp / name).write_bytes(data)
    front = run_front(tmp, list(files))
    out = consistency_facts(
        front.document, front.aligned.links, venue_index=venue_index() if with_index else None
    )
    return Project(front, out)


def facts_of(p: Project) -> dict[str, CitationFacts]:
    return dict(p.out.citation_facts)
