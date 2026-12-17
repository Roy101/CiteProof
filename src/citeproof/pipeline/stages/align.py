"""Stage 'align': Align records across artifacts (core.consistency.alignment) -> RecordLinks.

The links are made by :func:`citeproof.core.consistency.alignment.align_document` with the
run's fixed matching weights (``matching`` configuration). The stage also resolves citations
along the links (:func:`~citeproof.core.consistency.alignment.resolve_citations`): ``document``
is the input document with every citation extended by the records linked to the ones it
already names. ``findings`` are the stage findings of the alignment (``extract.anchor_mismatch``
for rule CP-EXT-003), keyed by code.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from citeproof.core.consistency.alignment import align_document, resolve_citations
from citeproof.model.document import Document
from citeproof.model.links import RecordLink
from citeproof.model.rules_context import SubFinding
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.normalize import replace_document

__all__ = ["AlignIn", "AlignOut", "run"]


@dataclass(frozen=True, slots=True)
class AlignIn:
    document: Document


@dataclass(frozen=True, slots=True)
class AlignOut:
    links: tuple[RecordLink, ...]
    document: Document | None = None
    findings: Mapping[str, tuple[SubFinding, ...]] = field(default_factory=dict)


def run(ctx: RunContext, inp: AlignIn) -> AlignOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    doc = inp.document
    result = align_document(doc, ctx.config.matching)
    citations = resolve_citations(doc.citations, result.links)
    document = doc if citations == doc.citations else replace_document(doc, citations=citations)
    return AlignOut(links=result.links, document=document, findings=dict(result.findings))
