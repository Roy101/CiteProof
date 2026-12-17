"""Builders for the duplicate-engine tests: records read from BibTeX text with the real reader
and normalizer, and engine runs with fixed configuration."""

from __future__ import annotations

from collections.abc import Mapping

from citeproof.config.models import DuplicatesConfig, MatchingConfig
from citeproof.core.duplicates.engine import DuplicateAnalysis, RecordFacts, analyze
from citeproof.core.duplicates.linkage import DupRecord, PairOutcome, classify, dup_record
from citeproof.core.duplicates.relations import RecordEvidence
from citeproof.core.normalize.records import normalize_records
from citeproof.core.normalize.venues import VenueIndex
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.duplicates import KeyComparison
from citeproof.model.enums import Verdict
from citeproof.model.record import BibRecord
from citeproof.pipeline.stages.normalize import entry_work_kind

ARTIFACT = "ab" * 32
DCFG = DuplicatesConfig()
MCFG = MatchingConfig()


def records(text: str, *, artifact: str = ARTIFACT, path: str = "refs.bib") -> tuple[BibRecord, ...]:
    """``text`` read and normalized like the parse and normalize stages do."""
    read = read_bib(text.encode("utf-8"), artifact_id=artifact, path=path)
    return normalize_records(read.records, [read.bib_file])


def by_key(recs: tuple[BibRecord, ...]) -> dict[str, BibRecord]:
    return {r.key: r for r in recs if r.key}


def dups(text: str) -> dict[str, DupRecord]:
    return {r.key: dup_record(r, entry_work_kind(r)) for r in records(text) if r.key}


def pair(text: str, a: str, b: str, *, venue_index: VenueIndex | None = None) -> PairOutcome:
    """Classify the entries ``a`` and ``b`` of ``text``."""
    d = dups(text)
    return classify(d[a], d[b], DCFG, MCFG, venue_index=venue_index)


def run(
    text: str | tuple[BibRecord, ...],
    *,
    citations: Mapping[str, int] | None = None,
    evidence: Mapping[str, RecordEvidence] | None = None,
    verdicts: Mapping[str, Verdict] | None = None,
    config: DuplicatesConfig = DCFG,
    mode: KeyComparison = "bibtex_casefold",
    venue_index: VenueIndex | None = None,
) -> tuple[DuplicateAnalysis, dict[str, BibRecord]]:
    """Run the engine over one population; ``citations``, ``evidence`` and ``verdicts`` are by key."""
    recs = records(text) if isinstance(text, str) else text
    facts = {}
    for r in recs:
        key = r.key or ""
        facts[r.record_id] = RecordFacts(
            work_kind=entry_work_kind(r),
            evidence=(evidence or {}).get(key),
            verdict=(verdicts or {}).get(key),
            citation_count=(citations or {}).get(key, 0) if citations is not None else None,
            file_order=("refs.bib", r.ordinal),
        )
    result = analyze(
        [recs],
        facts,
        config=config,
        matching=MCFG,
        venue_index=venue_index,
        key_comparison=mode,
        cited_known=citations is not None,
        tool_version="test",
        config_hash="0" * 64,
    )
    return result, {r.record_id: r for r in recs}


def group_keys(result: DuplicateAnalysis) -> list[tuple[str, list[str]]]:
    """``(class, sorted member keys)`` per group, sorted."""
    return sorted((g.cls.value, sorted(m.key or "" for m in g.members)) for g in result.groups)
