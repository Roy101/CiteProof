"""Diagnosis tables and failure listings of paste-track replays (development sets only).

``citeproof-bench paste-diagnose RUN... --paste BUILD --gold CORPUS --out DIR`` reads run folders
of the paste track (``run --strict --keep-reports``; for the engine that reads lists in full run
``citeproof`` through :mod:`citeproof_bench.devtools.full_reading`) and writes what a developer
needs to find the cause of every miss, with the scorer's own definitions
(:mod:`citeproof_bench.score.paste`, gold rule ``printed-doi@4``):

* ``summary.json``: integer counts per split, style and noise profile, and per split for every
  style and every noise profile (``refs``, read tiers, ``core_wrong`` (T-P4), ``silent_doi``
  (T-P3, genuine references), ``integrity_genuine`` over ``gen_correct_id`` (T-P13),
  ``accused_genuine`` (T-P1, aligned), ``accusing_unreliable`` (T-P2), ``merged_readable``
  (T-P5), ``false_mm_clean`` over ``genuine_clean``, ``patches``/``patches_correct``/
  ``patches_harmful`` (T-P9), the integrity verdicts of unaligned records);
* ``tables.md``: the same as tables;
* ``basis-wrong.jsonl``: the same for a text-basis field (container, volume, issue, pages;
  ``basis_wrong``, T-P4b);
* ``authors-strict.jsonl``: every reference read ``readable`` whose family names are wrong when
  particles and compound family words count (``authors_strict_wrong``, T-P4s), field by field;
* ``core-wrong.jsonl``: every reference read ``readable`` with a core field wrong, field by
  field (value read, confidence, printed gold value), with the record's reasons and text;
* ``unreadable.jsonl``: every reference read ``unreadable`` or not produced, with the record's
  read reasons (from ``report.json.gz`` when the run kept it);
* ``accusing.jsonl``: every accusing verdict (integrity verdicts and ``METADATA_MISMATCH``) that
  the gold does not accept on a genuine reference, and every one on a record no reference
  aligned with, with the read tier,
  ``identity_fields_high``, the decisive rule and the signals;
* ``harmful-patches.jsonl``: every corrected-list change the scorer counts as harmful, with the
  value before and after and the gold value;
* ``harmful-suggestions.jsonl``: every reported (not applied) suggestion on a genuine reference
  whose value is not the gold value, or that removes the gold DOI (``suggestions_wrong``);
* ``wrong-links.jsonl``: every genuine reference verified (with or without corrections) against
  a record that is neither the gold work nor a recorded version of it (``wrong_link``).

Further counts: ``basis_wrong`` (read ``readable`` with a venue, volume, issue or pages field
asserted and wrong), ``authors_strict_wrong`` (family names wrong when particles count),
``damaged_readable`` (damaged entries read ``readable``, outside the T-P4 denominator),
``accusing_gen`` (accusing verdicts the gold does not accept on genuine references, aligned or
through a merged record, and every accusing verdict on a record no reference aligned with),
``tp14_refs`` (the references counted by ``accusing_gen`` or ``false_mm_clean``, each once, a
genuine reference inside an accused merged record included; an accused record no reference
aligned with counts once: T-P14),
``patches_unjudged`` (applied changes to a field the gold has no value for),
``suggestions_doi_unknown`` (a DOI suggested for a work the gold lists without one: not judged),
``link_undecidable`` (genuine references verified against a record that identifiers cannot
compare with the gold work: not judged by LINK), ``readable_doi_unverified`` (genuine
references with their right DOI printed, read ``readable``, left unverified: a misread that
costs recall only), ``word_refs``/``word_not_readable`` (word-noise references and those not
read ``readable``). Style and noise are the entry's own (real-dev sets them per entry).

All files are sorted and byte-identical for the same input.
"""

from __future__ import annotations

import gzip
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Final

import typer

if TYPE_CHECKING:
    from citeproof_bench.score.common import GoldSet, Projection

__all__ = ["diagnose", "diagnose_projections", "main_paste_diagnose", "register", "tables_md", "write"]

ACCUSING: Final = frozenset(
    {
        "LIKELY_FABRICATED",
        "ID_POINTS_ELSEWHERE",
        "IDENTIFIER_CONFLICT",
        "HYBRID_SUSPECTED",
        "METADATA_MISMATCH",
    }
)
COUNTS: Final[tuple[str, ...]] = (
    "refs",
    "readable",
    "identifier_only",
    "unreadable",
    "core_wrong",
    "silent_doi",
    "gen_correct_id",
    "integrity_genuine",
    "accused_genuine",
    "accusing_unreliable",
    "merged_readable",
    "genuine_clean",
    "false_mm_clean",
    "patches",
    "patches_correct",
    "patches_harmful",
    "patches_unjudged",
    "unaligned_integrity",
    "basis_wrong",
    "authors_strict_wrong",
    "damaged_readable",
    "accusing_gen",
    "tp14_refs",
    "suggestions",
    "suggestions_wrong",
    "suggestions_doi_unknown",
    "wrong_link",
    "link_undecidable",
    "readable_doi_unverified",
    "word_refs",
    "word_not_readable",
)


def _report_records(run_dir: Path | None) -> tuple[dict[str, Mapping[str, Any]], str | None]:
    """Records by id and the grammar (``reflist.style``) of a kept ``report.json.gz``."""
    if run_dir is None:
        return {}, None
    path = run_dir / "report.json.gz"
    if not path.is_file():
        return {}, None
    report = json.loads(gzip.decompress(path.read_bytes()))
    result = report.get("result") or {}
    style = None
    for d in result.get("diagnostics") or []:
        if d.get("code") == "reflist.style":
            style = (d.get("args") or {}).get("style")
            break
    return {str(r["record_id"]): r for r in result.get("records") or []}, style


def diagnose(
    runs: Sequence[Path], *, corpus_dir: Path, paste_dir: Path, external_gold: Path | None = None
) -> dict[str, Any]:
    """Counts and listings of the paste partitions of ``runs`` (module docstring)."""
    from citeproof_bench.score.common import EXTERNAL_GOLD, GoldSet
    from citeproof_bench.score.items import is_paste, load_relations
    from citeproof_bench.score.scorer import corpus_pools, load_run

    gold = GoldSet.load(corpus_dir, external_gold or EXTERNAL_GOLD, paste_dir=paste_dir)
    relations = load_relations(corpus_pools(corpus_dir) / "genuine")
    loaded = [load_run(r) for r in runs]
    dirs: dict[str, Path] = {}
    for run in loaded:
        dirs.update(run.dirs)
    pasted = [p for run in loaded for p in run.projections if is_paste(p)]
    return diagnose_projections(pasted, gold, relations, dirs)


def diagnose_projections(
    pasted: Sequence[Projection],
    gold: GoldSet,
    relations: Mapping[str, frozenset[str]],
    dirs: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """:func:`diagnose` on loaded projections (``dirs``: partition id -> run folder of the
    partition, for the kept ``report.json.gz``)."""
    from citeproof_bench.score.common import record_key_map
    from citeproof_bench.score.extraction import (
        ASSERTED,
        _paste_gold_value,
        paste_field_equal,
        paste_reading,
    )
    from citeproof_bench.score.items import paste_items
    from citeproof_bench.score.paste import (
        UNRELIABLE_FORBIDDEN,
        _acceptable,
        _doc_scores,
        _false_mm,
        _merged_accused,
        _tier,
        _unreliable,
        patch_facts,
    )
    from citeproof_bench.score.verdict import INTEGRITY_VERDICTS, gen_correct_id

    dirs = dirs or {}
    failed = sorted(p.partition_id for p in pasted if not p.ok)
    items, unaligned = paste_items(pasted, gold, relations)
    docs = _doc_scores(pasted, gold)
    patches = patch_facts(pasted, gold, items)

    counts: dict[tuple[str, str, str], Counter[str]] = {}

    def bump(split: str, style: Any, noise: Any, name: str, n: int = 1) -> None:
        counts.setdefault((split, str(style), str(noise)), Counter())[name] += n

    reports: dict[str, tuple[dict[str, Mapping[str, Any]], str | None]] = {}

    def report_of(pid: str) -> tuple[dict[str, Mapping[str, Any]], str | None]:
        if pid not in reports:
            reports[pid] = _report_records(dirs.get(pid))
        return reports[pid]

    item_of = {(it.partition_id, it.key): it for it in items}
    core: list[dict[str, Any]] = []
    basis: list[dict[str, Any]] = []
    strict: list[dict[str, Any]] = []
    for facts, sc, p in docs:
        doc = gold.paste[p.partition_id]
        bump(p.split, facts["style"], facts["noise"], "merged_readable", sc["merged_readable"])
        keymap = record_key_map(p, gold)
        rid_of = {k: rid for rid, k in keymap.items()}
        recs = {str(r["record_id"]): r for r in p.data.get("records") or []}
        entries = {str(e["key"]): e for e in doc["entries"]}

        def where(
            key: str, entries: dict[str, Any] = entries, facts: dict[str, Any] = facts
        ) -> tuple[Any, Any]:
            # the entry's own style and noise (real-dev sets ``nodoi`` per entry inside a
            # ``clean`` document), as the item counts use
            e = entries[key]
            return e.get("style", facts["style"]), e.get("noise", facts["noise"])

        for key in sc["silent_doi"]:
            g_it = item_of.get((p.partition_id, key))
            if g_it is not None and g_it.in_gen():
                bump(p.split, *where(key), "silent_doi")
        # the T-P4/T-P4b denominator from the same population as the numerator: references
        # read ``readable``, damaged entries left out (``paste_document_scores``)
        for key in sc["readable"]:
            bump(p.split, *where(key), "readable")
        for name in ("basis_wrong", "authors_strict_wrong", "damaged_readable"):
            for key in sc.get(name) or ():
                bump(p.split, *where(key), name)
        for key, kind in [
            *((k, "core") for k in sc["core_wrong"]),
            *((k, "basis") for k in sc.get("basis_wrong") or ()),
            *((k, "strict") for k in sc.get("authors_strict_wrong") or ()),
        ]:
            e = entries[key]
            if kind == "core":
                bump(p.split, *where(key), "core_wrong")
            rec = recs.get(rid_of.get(key, ""), {})
            reading = paste_reading((rec.get("text") or {}).get("fields") or {})
            diff = []
            for name, got in sorted(reading.items()):
                if got[1] not in ASSERTED:
                    continue
                want = _paste_gold_value(e.get("fields") or {}, name)
                if want is None and name != "doi":
                    continue
                strict_names = kind == "strict" and name == "authors"
                if want is not None and paste_field_equal(name, got[0], want) and not strict_names:
                    continue
                diff.append(
                    {
                        "field": name,
                        "read": list(got[0]) if isinstance(got[0], tuple) else got[0],
                        "confidence": got[1],
                        "gold": list(want) if isinstance(want, tuple) else want,
                    }
                )
            full, style = report_of(p.partition_id)
            r_full = full.get(str(rec.get("record_id")), {})
            {"core": core, "basis": basis, "strict": strict}[kind].append(
                {
                    "partition_id": p.partition_id,
                    "key": key,
                    "style": e.get("style", facts["style"]),
                    "noise": e.get("noise", facts["noise"]),
                    "grammar": style,
                    "record_id": rec.get("record_id"),
                    "diff": diff,
                    "reasons": list((r_full.get("uncertainty") or {}).get("reasons") or []),
                    "raw": rec.get("raw"),
                }
            )

    unread: list[dict[str, Any]] = []
    accusing: list[dict[str, Any]] = []
    wrong_links: list[dict[str, Any]] = []
    tp14_seen: set[tuple[str, str]] = set()
    for it in items:
        f = it.paste or {}
        split, style, noise = it.split, f.get("style"), f.get("noise")
        bump(split, style, noise, "refs")
        tier = _tier(it)
        if tier == "identifier_only":
            bump(split, style, noise, tier)
        elif tier == "readable":
            pass  # counted from the document scores above (damaged entries left out)
        else:
            bump(split, style, noise, "unreadable")
            full, grammar = report_of(it.partition_id)
            r_full = full.get(str(it.record_id), {}) if it.record_id else {}
            unread.append(
                {
                    "partition_id": it.partition_id,
                    "key": it.key,
                    "gold_class": it.gold_class,
                    "style": style,
                    "noise": noise,
                    "grammar": grammar,
                    "tier": tier,
                    "produced": it.record_id is not None,
                    "damaged": f.get("damaged"),
                    "reasons": list((r_full.get("uncertainty") or {}).get("reasons") or []),
                    "raw": (r_full.get("raw_text") or "")[:400] or None,
                }
            )
        if (
            gen_correct_id(it)
            and tier == "readable"
            and (it.paste or {}).get("doi_input")
            and it.verdict in ("UNVERIFIED", "NOT_CHECKED")
        ):
            # read readable with its right DOI printed, yet not verified: a reader misread that
            # costs recall without any accusation (a diagnostic, no limit)
            bump(split, style, noise, "readable_doi_unverified")
        if gen_correct_id(it):
            bump(split, style, noise, "gen_correct_id")
            if it.verdict in INTEGRITY_VERDICTS:
                bump(split, style, noise, "integrity_genuine")
        if it.in_gen() and it.verdict == "LIKELY_FABRICATED":
            bump(split, style, noise, "accused_genuine")
        if it.verdict in UNRELIABLE_FORBIDDEN and (tier != "readable" or it.identity_fields_high is not True):
            bump(split, style, noise, "accusing_unreliable")
        tp14 = False
        if it.gold_class == "genuine_clean":
            bump(split, style, noise, "genuine_clean")
            if _false_mm(it):
                bump(split, style, noise, "false_mm_clean")
                tp14 = True
        if noise == "word":
            bump(split, style, noise, "word_refs")
            if tier != "readable":
                bump(split, style, noise, "word_not_readable")
        if (
            it.in_gen()
            and it.verdict in ("VERIFIED", "VERIFIED_WITH_CORRECTIONS")
            and it.link
            and not it.link_decidable
        ):
            # LINK cannot judge it by identifiers (reported beside LINK, so that 0 is not read
            # as full coverage)
            bump(split, style, noise, "link_undecidable")
        if (
            it.in_gen()
            and it.verdict in ("VERIFIED", "VERIFIED_WITH_CORRECTIONS")
            and it.link
            and it.link_decidable
            and not it.link_lenient
        ):
            # the reference is presented as verified against a record of another work
            bump(split, style, noise, "wrong_link")
            wrong_links.append(
                {
                    "partition_id": it.partition_id,
                    "key": it.key,
                    "gold_class": it.gold_class,
                    "verdict": it.verdict,
                    "style": style,
                    "noise": noise,
                    "link": sorted(it.link),
                    "gold": sorted(it.gold_tokens),
                }
            )
        if it.in_gen() and it.verdict in ACCUSING and it.verdict not in _acceptable(it):
            bump(split, style, noise, "accusing_gen")
            tp14 = True
        if tp14 and (it.partition_id, it.key) not in tp14_seen:
            # T-P14 counts references: one counted by ACC-gen and MM-clean both counts once
            tp14_seen.add((it.partition_id, it.key))
            bump(split, style, noise, "tp14_refs")
            full, grammar = report_of(it.partition_id)
            r_full = full.get(str(it.record_id), {}) if it.record_id else {}
            accusing.append(
                {
                    "partition_id": it.partition_id,
                    "key": it.key,
                    "gold_class": it.gold_class,
                    "verdict": it.verdict,
                    "style": style,
                    "noise": noise,
                    "grammar": grammar,
                    "tier": tier,
                    "identity_fields_high": it.identity_fields_high,
                    "best_rule": it.best_rule,
                    "signals": sorted({str(s.get("code")) for s in it.signals}),
                    "fields": (it.record_text or {}).get("fields"),
                    "raw": (r_full.get("raw_text") or "")[:400] or None,
                }
            )
    split_of = {p.partition_id: p.split for p in pasted}
    # T-P1 as the scorer counts it (``far_with_unaligned``): an integrity verdict on a record
    # that spans a genuine entry too (merged), unless the aligned genuine item already counts
    for m in _merged_accused(docs, items):
        if m["counted_as_item"] and m["verdict"] == "LIKELY_FABRICATED":
            continue
        bump(split_of.get(str(m["partition_id"]), ""), m.get("style"), m.get("noise"), "accused_genuine")
    for m in _merged_accused(docs, items):
        msplit = split_of.get(str(m["partition_id"]), "")
        if not m["counted_as_item"]:
            # an integrity verdict on a record that spans a genuine entry: an accusation of
            # that genuine reference too
            bump(msplit, m.get("style"), m.get("noise"), "accusing_gen")
        # T-P14 counts each genuine reference the record spans once, whatever else accuses it,
        # also when the record aligned with a reference whose own gold accepts the verdict (a
        # hybrid): the other genuine references it spans are accused all the same
        for key in m["keys"]:
            g = item_of.get((m["partition_id"], key))
            if g is None or not g.in_gen() or (m["partition_id"], key) in tp14_seen:
                continue
            if key == m["aligned_key"] and m["verdict"] in _acceptable(g):
                continue
            tp14_seen.add((m["partition_id"], key))
            bump(msplit, m.get("style"), m.get("noise"), "tp14_refs")
    for u in unaligned:
        split = split_of.get(str(u["partition_id"]), "")
        if u.get("verdict") in INTEGRITY_VERDICTS:
            bump(split, u.get("style"), u.get("noise"), "unaligned_integrity")
        if _unreliable(u.get("verdict"), u.get("read_tier"), u.get("identity_fields_high")):
            # T-P2 counts records no reference aligned with too, as the scorer does
            bump(split, u.get("style"), u.get("noise"), "accusing_unreliable")
        if u.get("verdict") in ACCUSING:
            # an accusing verdict on a fragment or heading is an accusation the gold does not
            # accept (``paste-accusing-gen@1``); no reference aligned with it, so T-P14 counts
            # the record itself, once
            bump(split, u.get("style"), u.get("noise"), "accusing_gen")
            bump(split, u.get("style"), u.get("noise"), "tp14_refs")
            accusing.append(
                {
                    "partition_id": u["partition_id"],
                    "key": None,
                    "record_id": u["record_id"],
                    "verdict": u.get("verdict"),
                    "style": u.get("style"),
                    "noise": u.get("noise"),
                    "tier": u.get("read_tier"),
                    "identity_fields_high": u.get("identity_fields_high"),
                    "title": u.get("title"),
                    "span": u.get("span"),
                }
            )

    by_record = {(it.partition_id, it.record_id): it for it in items if it.record_id is not None}
    changes: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    texts: dict[tuple[str, str], tuple[str, Any]] = {}
    for p in pasted:
        for row in p.data.get("reflist") or []:
            k = (p.partition_id, str(row.get("record_id")))
            changes[k] = [c for c in row.get("changes") or [] if c.get("applied")]
            texts[k] = (str(row.get("text") or ""), row.get("corrected"))
    harmful: list[dict[str, Any]] = []
    seen: Counter[tuple[str, str]] = Counter()
    for pf in patches:
        f = pf["facts"]
        pid = str(pf["partition_id"])
        split = split_of.get(pid, "")
        bump(split, f.get("style"), f.get("noise"), "patches")
        bump(split, f.get("style"), f.get("noise"), "patches_correct", int(bool(pf["correct"])))
        bump(split, f.get("style"), f.get("noise"), "patches_unjudged", int(bool(pf.get("unjudged"))))
        if not pf["harmful"]:
            continue
        bump(split, f.get("style"), f.get("noise"), "patches_harmful")
        k = (pid, str(pf["record_id"]))
        idx = seen[k]
        seen[k] += 1
        applied = changes.get(k) or []
        ch = applied[idx] if idx < len(applied) else {}
        hit = by_record.get(k)
        text, corrected = texts.get(k, ("", None))
        harmful.append(
            {
                "partition_id": pid,
                "record_id": pf["record_id"],
                "key": hit.key if hit is not None else None,
                "gold_class": hit.gold_class if hit is not None else None,
                "style": f.get("style"),
                "noise": f.get("noise"),
                "field": pf["field"],
                "before": ch.get("before"),
                "after": ch.get("after"),
                "basis": ch.get("basis"),
                "review": pf["review"],
                "gold": ((hit.gold.get("gold_fields") or {}).get(pf["field"]) if hit is not None else None),
                "text": text[:400],
                "corrected": None if corrected is None else str(corrected)[:400],
            }
        )

    # reported (not applied) suggestions whose value is not the gold value, on genuine
    # references: the report states a detail of another work (``suggestions_wrong``)
    suggestions: list[dict[str, Any]] = []
    for p in pasted:
        for row in p.data.get("reflist") or []:
            it = by_record.get((p.partition_id, str(row.get("record_id"))))
            if it is None or not it.in_gen():
                continue
            f = it.paste or {}
            gf = it.gold.get("gold_fields") or {}
            for change in row.get("changes") or []:
                if change.get("applied"):
                    continue
                field = str(change.get("field"))
                bump(it.split, f.get("style"), f.get("noise"), "suggestions")
                work_dois = _work_dois(it.gold)
                if field == "doi" and change.get("after") and not gf.get("doi") and not work_dois:
                    # a DOI suggested for a work the gold lists without a DOI: not judged
                    bump(it.split, f.get("style"), f.get("noise"), "suggestions_doi_unknown")
                if not _suggestion_wrong(field, change, gf, work_dois):
                    continue
                bump(it.split, f.get("style"), f.get("noise"), "suggestions_wrong")
                suggestions.append(
                    {
                        "partition_id": p.partition_id,
                        "key": it.key,
                        "gold_class": it.gold_class,
                        "verdict": it.verdict,
                        "style": f.get("style"),
                        "noise": f.get("noise"),
                        "field": field,
                        "op": change.get("op"),
                        "before": change.get("before"),
                        "after": change.get("after"),
                        "note": change.get("note"),
                        "gold": gf.get(_GOLD_NAME.get(field, field)),
                    }
                )

    def key_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False))

    table = [
        {"split": s, "style": st, "noise": n, **{c: int(cnt.get(c, 0)) for c in COUNTS}}
        for (s, st, n), cnt in sorted(counts.items())
    ]
    return {
        "failed_partitions": failed,
        "partitions": len(pasted),
        "cells": table,
        "core_wrong": key_rows(core),
        "basis_wrong": key_rows(basis),
        "authors_strict": key_rows(strict),
        "unreadable": key_rows(unread),
        "accusing": key_rows(accusing),
        "harmful_patches": key_rows(harmful),
        "harmful_suggestions": key_rows(suggestions),
        "wrong_links": key_rows(wrong_links),
    }


#: Gold field name of a change's field (the corrected list names the issue ``number``).
_GOLD_NAME: Final = {"author": "authors", "number": "issue", "journal": "container", "booktitle": "container"}


def _work_dois(gold: Mapping[str, Any]) -> frozenset[str]:
    """The DOIs of the gold work: its own and its recorded alternates, normalised."""
    from citeproof_bench.score.common import norm_doi

    work = gold.get("gold_work") or {}
    out = {norm_doi(str(d)) for d in (work.get("doi"), *(gold.get("alternate_dois") or ())) if d}
    return frozenset(d for d in out if d)


def _suggestion_wrong(
    field: str, change: Mapping[str, Any], gf: Mapping[str, Any], work_dois: frozenset[str] = frozenset()
) -> bool:
    """A reported suggestion whose value is known to be wrong: its new value is not the gold
    value, or it removes the gold DOI. A DOI suggested for a reference printed without one is
    judged against the gold work's DOIs (its own and recorded alternates). A value the gold
    does not know is not judged; a suggestion that only changes the form of the same value is
    not wrong."""
    from citeproof_bench.score.common import norm_doi
    from citeproof_bench.score.correction import diff_correct
    from citeproof_bench.score.paste import _style_only

    after = change.get("after")
    if field == "doi" and after and not gf.get("doi") and work_dois:
        return norm_doi(str(after)) not in work_dois
    if after is None:
        before = change.get("before")
        gold_doi = gf.get("doi")
        return (
            field == "doi" and bool(before and gold_doi) and norm_doi(str(before)) == norm_doi(str(gold_doi))
        )
    if _style_only(field, change.get("before"), after):
        return False
    return diff_correct(field, str(after), gf) is False


def _sum(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {c: sum(int(r.get(c, 0)) for r in rows) for c in COUNTS}


def _pct(a: int, b: int) -> str:
    if not b:
        return "n/a"
    whole = 10000 * a // b
    return f"{whole // 100}.{whole % 100:02d}%"


def _line(name: str, c: Mapping[str, int]) -> str:
    return (
        f"| {name} | {c['refs']} | {_pct(c['readable'], c['refs'])} | {_pct(c['unreadable'], c['refs'])} | "
        f"{c['core_wrong']}/{c['readable']} ({_pct(c['core_wrong'], c['readable'])}) | {c['silent_doi']} | "
        f"{c['integrity_genuine']}/{c['gen_correct_id']} | {c['accused_genuine']} | "
        f"{c['accusing_unreliable']} | "
        f"{c['merged_readable']} | {c['false_mm_clean']}/{c['genuine_clean']} | "
        f"{c['patches_harmful']} ({c['patches_correct']}/{c['patches']}) | {c['unaligned_integrity']} |\n"
    )


_HEAD: Final = (
    "| {0} | refs | readable | unreadable (T-P7) | core wrong (T-P4) | silent DOI (T-P3) | integrity on "
    "genuine (T-P13) | accused genuine (T-P1) | accusing unreliable (T-P2) | merged readable (T-P5) | "
    "false MM clean | harmful changes (correct/applied) (T-P9) | integrity on unaligned |\n"
    "|---|---|---|---|---|---|---|---|---|---|---|---|---|\n"
)


def tables_md(result: Mapping[str, Any]) -> str:
    cells = result["cells"]
    out = ["# Paste-track diagnosis\n\n"]
    out.append(f"Partitions: {result['partitions']}; failed to replay: {len(result['failed_partitions'])}.\n")
    for split in sorted({c["split"] for c in cells}):
        mine = [c for c in cells if c["split"] == split]
        out.append(f"\n## {split}\n\n")
        out.append(_HEAD.format("all"))
        out.append(_line("all", _sum(mine)))
        out.append("\n" + _HEAD.format("style"))
        for st in sorted({c["style"] for c in mine}):
            out.append(_line(st, _sum([c for c in mine if c["style"] == st])))
        out.append("\n" + _HEAD.format("style, clean"))
        for st in sorted({c["style"] for c in mine}):
            out.append(_line(st, _sum([c for c in mine if c["style"] == st and c["noise"] == "clean"])))
        out.append("\n" + _HEAD.format("noise"))
        for n in sorted({c["noise"] for c in mine}):
            out.append(_line(n, _sum([c for c in mine if c["noise"] == n])))
    for name in (
        "core_wrong",
        "basis_wrong",
        "unreadable",
        "accusing",
        "harmful_patches",
        "harmful_suggestions",
        "wrong_links",
    ):
        out.append(f"\n{name.replace('_', ' ')}: {len(result[name])} listed\n")
    return "".join(out)


def write(result: Mapping[str, Any], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)

    def jl(name: str, rows: Sequence[Mapping[str, Any]]) -> None:
        (out / name).write_text(
            "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )

    summary = {k: result[k] for k in ("partitions", "failed_partitions", "cells")}
    (out / "summary.json").write_text(json.dumps(summary, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    jl("core-wrong.jsonl", result["core_wrong"])
    jl("basis-wrong.jsonl", result["basis_wrong"])
    jl("authors-strict.jsonl", result["authors_strict"])
    jl("unreadable.jsonl", result["unreadable"])
    jl("accusing.jsonl", result["accusing"])
    jl("harmful-patches.jsonl", result["harmful_patches"])
    jl("harmful-suggestions.jsonl", result["harmful_suggestions"])
    jl("wrong-links.jsonl", result["wrong_links"])
    (out / "tables.md").write_text(tables_md(result), encoding="utf-8")


def main_paste_diagnose(
    runs: Annotated[list[Path], typer.Argument(help="Run folders of paste-track replays.")],
    paste: Annotated[Path, typer.Option("--paste", help="Paste-track build whose gold scores the runs.")],
    out: Annotated[Path, typer.Option("--out", help="Folder to write.")],
    gold: Annotated[
        Path | None, typer.Option("--gold", help="Corpus folder with gold/ (default: bench/data/corpus).")
    ] = None,
) -> None:
    """Per style and noise tables and per-reference failure listings of paste replays."""
    from citeproof_bench.snapshots import DATA_DIR

    result = diagnose(
        [r.resolve() for r in runs],
        corpus_dir=(gold or DATA_DIR / "corpus").resolve(),
        paste_dir=paste.resolve(),
    )
    write(result, out.resolve())
    typer.echo(
        f"paste-diagnose: {result['partitions']} partitions, {len(result['core_wrong'])} core-wrong, "
        f"{len(result['unreadable'])} unreadable, {len(result['accusing'])} accusing, "
        f"{len(result['harmful_patches'])} harmful -> {out}"
    )


def register(app: typer.Typer) -> None:
    app.command("paste-diagnose")(main_paste_diagnose)
