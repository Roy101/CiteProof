"""Per-reference scoring items: one gold reference read through one partition.

:func:`reference_items` joins the gold references of a case with the verifications of a
partition that read the case (bib, bbl or PDF track). A gold reference that the PDF extraction
did not produce (no aligned record) is kept with ``verdict = None`` (``not_extracted``): it
counts in denominators, is never an accusation and has no link. Records that align with no
gold entry are returned separately as ``unaligned`` (they are extraction artefacts; an
accusation among them is listed in the report).

The B&M set (suite X) has its own items (:func:`external_items`), keyed by the converted
``\\bibitem`` keys.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from citeproof_bench.score.common import (
    DATA_DIR,
    GoldSet,
    Projection,
    gold_work_tokens,
    record_key_map,
    tokens_of_ids,
)

__all__ = [
    "ScoredRef",
    "attach_input_dois",
    "external_items",
    "input_doi_map",
    "load_relations",
    "namespace",
    "paste_items",
    "reference_items",
    "source_file",
    "track_family",
]

#: Verdicts whose link is the best match's work cluster (EVALUATION.md section 6.1).
LINK_VERDICTS: Final = frozenset({"VERIFIED", "VERIFIED_WITH_CORRECTIONS", "METADATA_MISMATCH"})


def namespace(token: str) -> str:
    """The identifier scheme of a token; arXiv DataCite DOIs count as arXiv ids."""
    if token.startswith("doi:10.48550/arxiv."):
        return "arxiv"
    return token.split(":", 1)[0]


#: Track families of the paste track (EVALUATION.md 2.17).
PASTE_FAMILIES: Final = frozenset({"paste", "docx"})


def track_family(track: str) -> str:
    """``bib``, ``bbl``, ``pdf``, ``tex``, ``paste`` or ``docx`` for a partition track."""
    if track.startswith("bbl"):
        return "bbl"
    if track.startswith("pdf"):
        return "pdf"
    head = track.split("-", 1)[0]
    if head in PASTE_FAMILIES:
        return head
    return track


def is_paste(p: Projection) -> bool:
    """Whether a partition belongs to the paste track (scored by :func:`paste_items` only)."""
    return track_family(p.track) in PASTE_FAMILIES


@dataclass(frozen=True)
class ScoredRef:
    """One gold reference in one partition, with what CiteProof concluded about it."""

    partition_id: str
    case_id: str
    split: str
    track: str
    track_detail: str
    key: str
    gold: Mapping[str, Any]
    verdict: str | None
    link: frozenset[str] | None
    gold_tokens: frozenset[str]
    related_tokens: frozenset[str]
    record_id: str | None
    logical_key: str | None
    signals: tuple[Mapping[str, Any], ...]
    coverage: tuple[Mapping[str, Any], ...]
    incomplete: bool
    title_confidence: str | None
    best_rule: str | None
    retrievals: tuple[str, ...]
    snapshot_id: str | None
    input_doi: str | None = None
    #: Paste track only: the gold entry of the pasted document (printed fields, span, style,
    #: noise, ``doi_input``, ``damaged``) with the document's ``layout``, ``track`` and
    #: ``numbered``; the record's text facts (line span, read tier, field readings); the
    #: verification's read tier and ``identity_fields_high``.
    paste: Mapping[str, Any] | None = None
    record_text: Mapping[str, Any] | None = None
    read_tier: str | None = None
    identity_fields_high: bool | None = None
    #: Whether the rendered input of this track (the ``.bib`` entry, or the ``.bbl`` item that
    #: the bbl and pdf tracks are built from) carries a DOI; ``None`` when not determined.
    doi_in_input: bool | None = None
    best_candidate: str | None = None

    @property
    def gold_class(self) -> str:
        return str(self.gold["gold_class"])

    @property
    def suite(self) -> str:
        return str(self.gold["suite"])

    @property
    def extracted(self) -> bool:
        return self.verdict is not None

    @property
    def link_strict(self) -> bool:
        return bool(self.link and self.gold_tokens and (self.link & self.gold_tokens))

    @property
    def link_lenient(self) -> bool:
        return self.link_strict or bool(
            self.link and self.related_tokens and (self.link & self.related_tokens)
        )

    @property
    def link_decidable(self) -> bool:
        """Whether the identifier rule can decide the link: it shares an identifier with the gold
        work (or a recorded version of it), or both have an identifier of a common scheme. A
        link whose schemes are disjoint from the gold's (a DOI against a DBLP-only gold work)
        cannot be judged by identifiers alone."""
        if not self.link or not self.gold_tokens:
            return False
        if self.link_lenient:
            return True
        return bool({namespace(t) for t in self.link} & {namespace(t) for t in self.gold_tokens})

    @property
    def requests(self) -> int:
        return sum(int(c.get("requests") or 0) for c in self.coverage)

    def in_gen(self) -> bool:
        """Member of the genuine set GEN (EVALUATION.md section 2.2)."""
        g = self.gold
        if g.get("in_gen") is not None:
            return bool(g["in_gen"])
        cls = g["gold_class"]
        if cls in {
            "genuine_clean",
            "genuine_unindexed",
            "genuine_correctable",
            "genuine_identity_error",
            "genuine_broken_doi",
            "version_mismatch",
        }:
            return True
        return cls in ("wrong_doi", "identifier_conflict") and bool(g.get("describes_real_work"))


def load_relations(pool_dir: Path = DATA_DIR / "pools" / "genuine") -> dict[str, frozenset[str]]:
    """Gold relations between versions of a work (``preprint_of`` and the reverse), as
    identifier tokens: work token -> tokens of its related versions."""
    pairs: list[tuple[str, str]] = []
    for path in sorted(pool_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            for rel in row.get("relations") or []:
                if rel.get("kind") in ("preprint_of", "has_preprint"):
                    pairs.append((str(row["work_id"]), str(rel["work_id"])))
    out: dict[str, set[str]] = {}
    for a, b in pairs:
        ta, tb = tokens_of_ids([a]), tokens_of_ids([b])
        for t in ta:
            out.setdefault(t, set()).update(tb)
        for t in tb:
            out.setdefault(t, set()).update(ta)
    return {k: frozenset(v) for k, v in out.items()}


def _link(v: Mapping[str, Any]) -> frozenset[str] | None:
    verdict = v.get("verdict")
    if verdict in LINK_VERDICTS:
        return frozenset(v.get("link_tokens") or ()) or None
    if verdict == "ID_POINTS_ELSEWHERE" and v.get("best_decision") == "match":
        return frozenset(v.get("link_tokens") or ()) or None
    return None


def _item(
    p: Projection,
    key: str,
    gold: Mapping[str, Any],
    v: Mapping[str, Any] | None,
    rec: Mapping[str, Any] | None,
    relations: Mapping[str, frozenset[str]],
) -> ScoredRef:
    gt = frozenset(gold_work_tokens(gold.get("gold_work")))
    related: set[str] = set(tokens_of_ids(f"doi:{d}" for d in gold.get("alternate_dois") or ()))
    for t in gt:
        related |= relations.get(t, frozenset())
    return ScoredRef(
        partition_id=p.partition_id,
        case_id=p.case_id,
        split=p.split,
        track=track_family(p.track),
        track_detail=p.track,
        key=key,
        gold=gold,
        verdict=None if v is None else str(v.get("verdict")),
        link=None if v is None else _link(v),
        gold_tokens=gt,
        related_tokens=frozenset(related - gt),
        record_id=None if v is None else str(v.get("record_id")),
        logical_key=None if v is None else v.get("logical_key"),
        signals=tuple(v.get("signals") or ()) if v else (),
        coverage=tuple(v.get("coverage") or ()) if v else (),
        incomplete=bool(v and v.get("incomplete")),
        title_confidence=None if rec is None else rec.get("title_confidence"),
        best_rule=None if v is None else v.get("best_rule"),
        retrievals=tuple(v.get("retrievals") or ()) if v else (),
        snapshot_id=p.data.get("snapshot_id"),
        input_doi=None if rec is None else (rec.get("doi") or None),
        best_candidate=None if v is None else v.get("best_candidate"),
    )


def reference_items(
    projections: Iterable[Projection], gold: GoldSet, relations: Mapping[str, frozenset[str]]
) -> tuple[list[ScoredRef], list[dict[str, Any]]]:
    """(items, unaligned records) of every reference-suite partition (cases ``R-*``)."""
    items: list[ScoredRef] = []
    unaligned: list[dict[str, Any]] = []
    for p in projections:
        if not p.case_id.startswith("R-") or not p.ok or is_paste(p):
            continue
        golds = gold.references_of(p.case_id, p.track)
        keymap = record_key_map(p, gold)
        verifs = {str(v["record_id"]): v for v in p.data.get("verifications") or []}
        recs = {str(r["record_id"]): r for r in p.data.get("records") or []}
        by_key: dict[str, str] = {}
        for rid, key in sorted(keymap.items()):
            by_key.setdefault(key, rid)
        for rid in sorted(verifs):
            if rid not in keymap or keymap[rid] not in golds:
                v = verifs[rid]
                unaligned.append(
                    {
                        "partition_id": p.partition_id,
                        "record_id": rid,
                        "title": (recs.get(rid) or {}).get("title"),
                        "verdict": v.get("verdict"),
                    }
                )
        for key in sorted(golds):
            rid_or_none = by_key.get(key)
            v = verifs.get(rid_or_none) if rid_or_none is not None else None
            rec = recs.get(rid_or_none) if rid_or_none is not None else None
            items.append(_item(p, key, golds[key], v, rec, relations))
    return items, unaligned


#: Verdicts also right for a reference whose pasted text omits authors without a marker
#: (gold rule ``authors-omitted@1``).
OMITTED_AUTHORS_ACCEPTABLE: Final = ("METADATA_MISMATCH", "VERIFIED_WITH_CORRECTIONS")


def paste_items(
    projections: Iterable[Projection], gold: GoldSet, relations: Mapping[str, frozenset[str]]
) -> tuple[list[ScoredRef], list[dict[str, Any]]]:
    """(items, unaligned records) of the paste-track partitions (EVALUATION.md 2.17).

    One item per reference of the pasted document (a single-reference file has one), aligned by
    :func:`citeproof_bench.score.common.align_paste_records`; a reference no record aligned with
    is kept with ``verdict = None`` (not extracted). Every record that aligns with no reference
    of the document is returned as unaligned, with its verdict, read tier and
    ``identity_fields_high``: an accusation among them counts as a false accusation."""
    items: list[ScoredRef] = []
    unaligned: list[dict[str, Any]] = []
    for p in projections:
        if not is_paste(p) or not p.ok:
            continue
        doc = gold.paste.get(p.partition_id)
        if doc is None:
            continue
        golds = gold.references_of(p.case_id)
        keymap = record_key_map(p, gold)
        verifs = {str(v["record_id"]): v for v in p.data.get("verifications") or []}
        recs = {str(r["record_id"]): r for r in p.data.get("records") or []}
        by_key = {key: rid for rid, key in sorted(keymap.items())}
        for rid in sorted(set(verifs) | set(recs)):
            if rid in keymap:
                continue
            v = verifs.get(rid) or {}
            rec = recs.get(rid) or {}
            unaligned.append(
                {
                    "identity_fields_high": v.get("identity_fields_high"),
                    "layout": doc["layout"],
                    "numbered": doc["numbered"],
                    "partition_id": p.partition_id,
                    "read_tier": v.get("read_tier") or (rec.get("text") or {}).get("read_tier"),
                    "record_id": rid,
                    "span": [(rec.get("text") or {}).get("line"), (rec.get("text") or {}).get("end_line")],
                    "style": doc["style"],
                    "noise": doc["noise"],
                    "title": rec.get("title"),
                    "track": track_family(p.track),
                    "verdict": v.get("verdict"),
                }
            )
        facts = {"layout": doc["layout"], "numbered": doc["numbered"], "document_track": doc["track"]}
        for entry in doc["entries"]:
            key = str(entry["key"])
            if key not in golds:
                continue
            aligned = by_key.get(key)
            v = verifs.get(aligned) if aligned is not None else None
            rec = recs.get(aligned) if aligned is not None else None
            g = golds[key]
            if entry.get("authors_omitted") and g.get("gold_class") not in ("fabricated", "hybrid"):
                # gold rule ``authors-omitted@1``: the pasted text really omits authors without a
                # marker, so a metadata mismatch (or a correction) on them is a right answer
                extra = [
                    x for x in OMITTED_AUTHORS_ACCEPTABLE if x not in (g.get("acceptable_verdicts") or [])
                ]
                g = {**g, "acceptable_verdicts": [*(g.get("acceptable_verdicts") or []), *extra]}
            it = _item(p, key, g, v, rec, relations)
            items.append(
                dataclasses.replace(
                    it,
                    paste={**entry, **facts},
                    record_text=None if rec is None else rec.get("text"),
                    read_tier=None if v is None else v.get("read_tier"),
                    identity_fields_high=None if v is None else v.get("identity_fields_high"),
                    doi_in_input=bool(entry["doi_input"]),
                )
            )
    return items, unaligned


def external_items(projections: Iterable[Projection], gold: GoldSet) -> list[ScoredRef]:
    """Items of the B&M partitions (suite X)."""
    out: list[ScoredRef] = []
    for p in projections:
        if p.suite != "X" or not p.ok:
            continue
        golds = gold.external_of(p.case_id)
        recs = {str(r.get("key")): r for r in p.data.get("records") or [] if r.get("key")}
        verifs = {str(v["record_id"]): v for v in p.data.get("verifications") or []}
        for key in sorted(golds):
            rec = recs.get(key)
            v = verifs.get(str(rec["record_id"])) if rec is not None else None
            out.append(_item(p, key, golds[key], v, rec, {}))
    return out


_DOI_TEXT: Final = re.compile(r"10\.\d{4,9}/")
_BIB_START: Final = re.compile(r"@\s*([A-Za-z]+)\s*[{(]\s*([^,\s]+)\s*,")
_BIBITEM: Final = re.compile(r"\\bibitem\s*(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\s*\{([^}]*)\}")


def source_file(track: str) -> str | None:
    """The case file a track is rendered from: ``refs.bib`` for the bib track, the ``.bbl`` of the
    style for the bbl track and for the pdf track (whose PDF is typeset from that ``.bbl``)."""
    if track == "bib":
        return "refs.bib"
    for prefix in ("bbl-", "pdf-"):
        if track.startswith(prefix):
            return f"refs.{track[len(prefix) :]}.bbl"
    return None


def input_doi_map(text: str, *, bbl: bool) -> dict[str, bool]:
    """Key -> whether the entry (``.bib``) or ``\\bibitem`` block (``.bbl``) contains a DOI
    (``10.NNNN/``, in a ``doi`` field, a ``\\doi`` command or a resolver URL)."""
    out: dict[str, bool] = {}
    pattern = _BIBITEM if bbl else _BIB_START
    marks = list(pattern.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        key = m.group(1) if bbl else m.group(2)
        if not bbl and m.group(1).casefold() in ("comment", "preamble", "string"):
            continue
        block = text[m.end() : end]
        if bbl:
            block = block.split("\\end{thebibliography}", 1)[0]
        out[key.strip()] = bool(_DOI_TEXT.search(block))
    return out


def attach_input_dois(items: Sequence[ScoredRef], cases_dir: Path) -> list[ScoredRef]:
    """``items`` with :attr:`ScoredRef.doi_in_input` set from the rendered case files."""
    cache: dict[tuple[str, str], dict[str, bool]] = {}
    out: list[ScoredRef] = []
    for it in items:
        name = source_file(it.track_detail)
        path = cases_dir / it.case_id / name if name else None
        if path is None or not path.is_file():
            out.append(it)
            continue
        ck = (it.case_id, str(name))
        if ck not in cache:
            cache[ck] = input_doi_map(path.read_text(encoding="utf-8"), bbl=str(name).endswith(".bbl"))
        out.append(dataclasses.replace(it, doi_in_input=cache[ck].get(it.key)))
    return out


def by_partition(items: Sequence[ScoredRef]) -> dict[str, list[ScoredRef]]:
    out: dict[str, list[ScoredRef]] = {}
    for it in items:
        out.setdefault(it.partition_id, []).append(it)
    return out
