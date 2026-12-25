"""One summary table of every development measurement of the paste path, with the internal targets.

Usage (``measure-all.sh`` runs it last)::

    python -m citeproof_bench.devtools.measure_summary --out OUT/summary.md \\
        [--diag NAME=DIR ...] [--real-set NAME ...] [--stress DIR] [--real-dev [NAME=]DIR ...]
        [--runs NAME=DIR ...]

``--runs`` names a replay folder whose lenient misses are counted (:func:`replay_misses`).
``--diag`` names a :mod:`citeproof_bench.score.paste_diag` output (``summary.json``) of strict
replays (dev and validation of corpus-v1, ``v2-paste-dev``, ``v3-paste-dev``, and the replays
of real reference lists); ``--real-set`` marks a ``--diag`` set whose gold is the registry
record and not the printed text (``test-real``, ``real-dev``, ``real-dev-2``: its T-P4, T-P4b,
T-P4s and MM-clean figures are upper bounds); ``--stress`` a :mod:`citeproof_bench.stress`
output (``cells.json``); ``--real-dev`` a :mod:`citeproof_bench.real_dev` output
(``summary.json``; reader only, with the grammar each list was read with).

**Internal targets** (stricter than the held-out gates, for the development sets; a count
target fails on any instance):

==========  ========================================================================  =========
target      what                                                                      limit
==========  ========================================================================  =========
T-P1        genuine references called fabricated, and integrity verdicts on records    0
            no reference aligned with
T-P13       integrity verdicts on genuine references whose identifier is right         0
T-P2        accusing verdicts or ``METADATA_MISMATCH`` on a reference not read          0
            reliably
T-P3        DOI read at high confidence that is not the printed DOI (genuine)          0
T-P5        merged records read ``readable``                                           0
T-P9        harmful corrected-list changes                                             0
MM-clean    ``METADATA_MISMATCH`` on ``genuine_clean`` the gold does not accept        0
T-P14       references counted by ACC-gen or MM-clean, each once (the held-out gate)  0
ACC-gen     accusing verdicts (integrity verdicts and ``METADATA_MISMATCH``) on         0
            genuine references the gold does not accept, aligned or through a merged
            record; one believed right needs a recorded adjudication, not a note
SUG         reported suggestions on genuine references whose value is not the gold     0
            value (or that remove the gold DOI)
LINK        genuine references verified against a record of another work              0
T-P4        ``readable`` with a core field (title, authors, year, DOI) wrong, over     <= 0.1%
            the references read ``readable`` (damaged entries left out)
T-P4b       ``readable`` with a venue, volume, issue or pages field asserted wrong     <= 0.1%
T-P4s       ``readable`` with the family names wrong when particles and every word     <= 0.1%
            of a compound family count (``authors_strict_wrong``)
T-P7        unreadable (or not produced) on clean text, over the references            <= 5%
==========  ========================================================================  =========

T-P2 and ACC-gen count records no reference aligned with (fragments, headings) too. A rate
whose denominator is 0 is shown ``n/a 0/0``, not as a pass.

Reported beside the targets, without a limit: ``damaged_readable``, ``patches_unjudged``
(applied changes to a field the gold has no value for; T-P9 cannot judge them),
``suggestions_doi_unknown`` and ``link_undecidable`` (outside SUG and LINK) and, per style,
the share of word-noise references not read ``readable`` (the official T-P4 stratum of a
style is empty when none is).

Each target is evaluated for every set overall, per style (every noise profile; T-P7 on clean
text), per noise profile (every style), and per style x noise cell (the failing cells are
listed). The stress and real-dev sets are reader-only, so
only T-P3, T-P4, T-P5 and T-P7 apply to them.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

__all__ = ["TARGETS", "evaluate", "main", "summary_markdown"]

Counts = Mapping[str, int]
Check = Callable[[Counts], tuple[bool, str] | None]


def _zero(name: str, *keys: str) -> Check:
    def check(c: Counts) -> tuple[bool, str] | None:
        if not any(k in c for k in keys):
            return None
        n = sum(int(c.get(k, 0)) for k in keys)
        return n == 0, str(n)

    check.__name__ = name
    return check


def _refs(name: str, key: str, fallback: Sequence[str]) -> Check:
    """A count of distinct references (``key``); a listing made before that count existed
    gives the sum of the ``fallback`` counts, which may count one reference twice."""
    if_missing = _zero(name, *fallback)

    def check(c: Counts) -> tuple[bool, str] | None:
        if key not in c:
            return if_missing(c)
        n = int(c.get(key, 0))
        return n == 0, str(n)

    check.__name__ = name
    return check


def _rate(num: str, den: str, limit_num: int, limit_den: int) -> Check:
    def check(c: Counts) -> tuple[bool, str] | None:
        if den not in c:
            return None
        a, b = int(c.get(num, 0)), int(c.get(den, 0))
        if b == 0:
            # nothing to count: shown ``n/a``, not as a pass (an empty stratum)
            return True, "n/a"
        return a * limit_den <= b * limit_num, f"{a}/{b}"

    return check


#: (target, applies to clean text only, check on the replay counts, check on the reader counts)
TARGETS: Final[tuple[tuple[str, bool, Check | None, Check | None], ...]] = (
    ("T-P1", False, _zero("T-P1", "accused_genuine", "unaligned_integrity"), None),
    ("T-P13", False, _zero("T-P13", "integrity_genuine"), None),
    ("T-P2", False, _zero("T-P2", "accusing_unreliable"), None),
    ("T-P3", False, _zero("T-P3", "silent_doi"), _zero("T-P3", "silent_doi")),
    ("T-P5", False, _zero("T-P5", "merged_readable"), _zero("T-P5", "merged_readable")),
    ("T-P9", False, _zero("T-P9", "patches_harmful"), None),
    ("MM-clean", False, _zero("MM-clean", "false_mm_clean"), None),
    ("ACC-gen", False, _zero("ACC-gen", "accusing_gen"), None),
    ("T-P14", False, _refs("T-P14", "tp14_refs", ("accusing_gen", "false_mm_clean")), None),
    ("SUG", False, _zero("SUG", "suggestions_wrong"), None),
    ("LINK", False, _zero("LINK", "wrong_link"), None),
    ("T-P4", False, _rate("core_wrong", "readable", 1, 1000), _rate("core_wrong", "readable", 1, 1000)),
    ("T-P4b", False, _rate("basis_wrong", "readable", 1, 1000), None),
    ("T-P4s", False, _rate("authors_strict_wrong", "readable", 1, 1000), None),
    ("T-P7", True, _rate("unreadable", "refs", 1, 20), _rate("unreadable_all", "entries", 1, 20)),
)


def _sum(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        for k, v in r.items():
            if isinstance(v, int) and not isinstance(v, bool):
                out[k] = out.get(k, 0) + v
    return out


def evaluate(
    cells: Sequence[Mapping[str, Any]], *, reader: bool, group: str
) -> list[tuple[str, dict[str, tuple[bool, str] | None]]]:
    """Rows ``(scope, {target: (pass, value) or None})``: ``all``, then per value of ``group``
    (``style`` or ``noise``)."""
    scopes: list[tuple[str, list[Mapping[str, Any]]]] = [("all", list(cells))]
    if group:
        for v in sorted({str(c[group]) for c in cells}):
            scopes.append((v, [c for c in cells if str(c[group]) == v]))
    out: list[tuple[str, dict[str, tuple[bool, str] | None]]] = []
    for name, rows in scopes:
        res: dict[str, tuple[bool, str] | None] = {}
        for target, clean_only, replay, read in TARGETS:
            check = read if reader else replay
            if check is None:
                res[target] = None
                continue
            pool = [r for r in rows if r.get("noise") == "clean"] if clean_only else rows
            res[target] = check(_sum(pool)) if pool else None
        out.append((name, res))
    return out


def _cell(v: tuple[bool, str] | None) -> str:
    if v is None:
        return "-"
    if v[1] == "n/a":
        return "n/a 0/0"
    return f"{'PASS' if v[0] else 'FAIL'} {v[1]}"


def _table(title: str, rows: Sequence[tuple[str, Mapping[str, tuple[bool, str] | None]]]) -> list[str]:
    names = [t for t, *_ in TARGETS]
    lines = [f"| {title} | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for scope, res in rows:
        lines.append(f"| {scope} | " + " | ".join(_cell(res.get(n)) for n in names) + " |")
    return lines


def _failing(rows: Sequence[tuple[str, Mapping[str, tuple[bool, str] | None]]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for scope, res in rows:
        for t, v in res.items():
            if v is not None and not v[0]:
                out.setdefault(t, []).append(scope)
    return out


def replay_misses(runs: Path) -> tuple[dict[str, int], list[str]]:
    """Registry requests a lenient replay did not find in its deposit
    (``unavailable:not_in_snapshot`` of each partition's ``evidence_outcomes``): the count per
    registry and the partitions that had any. A strict replay has none (it fails instead)."""
    import gzip

    per: dict[str, int] = {}
    parts: list[str] = []
    for path in sorted((runs / "partitions").glob("*/outcome.json.gz")):
        doc = json.loads(gzip.decompress(path.read_bytes()))
        outcomes = (doc.get("projection") or {}).get("evidence_outcomes") or {}
        n = 0
        for provider, counts in sorted(outcomes.items()):
            miss = int((counts or {}).get("unavailable:not_in_snapshot", 0))
            if miss:
                per[provider] = per.get(provider, 0) + miss
                n += miss
        if n:
            parts.append(f"{path.parent.name} ({n})")
    return per, parts


def _reader_cells(doc: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        {
            "style": src,
            "noise": "clean",
            "entries": c.get("strings", 0),
            "unreadable_all": c.get("unreadable_all", 0),
            "readable": c.get("readable_with_record", 0),
            "core_wrong": c.get("core_wrong", 0),
            "silent_doi": c.get("doi_disagree", 0),
        }
        for src, c in sorted(doc["counts"].items())
        if src != "all"
    ]


def _cross_failures(cells: Sequence[Mapping[str, Any]], *, reader: bool) -> list[str]:
    """``target: style/noise value, ...`` for every style x noise cell that fails a target."""
    fails: dict[str, list[str]] = {}
    pairs = sorted({(str(c["style"]), str(c["noise"])) for c in cells})
    for style, noise in pairs:
        rows = [c for c in cells if str(c["style"]) == style and str(c["noise"]) == noise]
        for target, res in evaluate(rows, reader=reader, group="")[0][1].items():
            if res is not None and not res[0]:
                fails.setdefault(target, []).append(f"{style}/{noise} {res[1]}")
    names = [t for t, *_ in TARGETS]
    return [f"- {t}: {', '.join(fails[t])}" for t in names if t in fails]


def _grammars(name: str, doc: Mapping[str, Any]) -> list[str]:
    grammars = doc.get("grammars") or {}
    every = grammars.get("all") or {}
    if not every:
        return []
    total = sum(every.values())
    lines = [
        f"\n## {name}: grammar each list was read with\n",
        f"{total} lists: "
        + ", ".join(
            f"{g} {n} ({100 * n / total:.1f}%)"
            for g, n in sorted(every.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "",
        "| source | lists | grammars |",
        "|---|---|---|",
    ]
    for src, counts in sorted(grammars.items()):
        if src == "all":
            continue
        n = sum(counts.values())
        lines.append(
            f"| {src} | {n} | "
            + ", ".join(f"{g} {k}" for g, k in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
            + " |"
        )
    return lines


def summary_markdown(
    diags: Sequence[tuple[str, Path]],
    stress: Path | Sequence[Path] | None,
    real_dev: Path | Sequence[tuple[str, Path]] | None,
    runs: Sequence[tuple[str, Path]] = (),
    real_sets: Sequence[str] = (),
) -> str:
    """The summary (module docstring)."""
    sets: list[tuple[str, list[Mapping[str, Any]], bool, list[str]]] = []
    notes: list[str] = []
    for name, folder in runs:
        per, parts = replay_misses(folder)
        if per:
            total = sum(per.values())
            by = ", ".join(f"{k} {v}" for k, v in sorted(per.items()))
            notes.append(
                f"- {name}: lenient replay, {total} registry request(s) not in the deposit ({by}) in "
                f"{len(parts)} partition(s): {', '.join(parts)}. A missed request counts as an "
                "unavailable registry; check that no reference of these partitions carries a verdict "
                "or a change that rests on another record."
            )
    for name, folder in diags:
        doc = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        failed = doc.get("failed_partitions") or []
        if failed:
            notes.append(f"- {name}: {len(failed)} partition(s) failed to replay: {', '.join(failed[:10])}")
        by_split: dict[str, list[Mapping[str, Any]]] = {}
        for c in doc["cells"]:
            by_split.setdefault(str(c["split"]), []).append(c)
        for split, cells in sorted(by_split.items()):
            label = name if len(by_split) == 1 else f"{name}/{split}"
            extra = [f"partitions {doc.get('partitions')}, failed {len(failed)}", ""]
            if name in real_sets:
                extra.append(
                    "Real reference lists: the gold is the registry record of the deposited DOI, not "
                    "the printed text, so T-P4, T-P4b, T-P4s and MM-clean are upper bounds (a field the "
                    "citing author wrote differently counts); every accusing verdict is a false one."
                )
            sets.append((label, cells, False, extra))
    folders = [] if stress is None else [stress] if isinstance(stress, Path) else list(stress)
    for folder in folders:
        cells = json.loads((folder / "cells.json").read_text(encoding="utf-8"))
        for part in sorted({str(c["part"]) for c in cells}):
            sets.append((part, [c for c in cells if c["part"] == part], True, []))
    readers = (
        [] if real_dev is None else [("real-dev", real_dev)] if isinstance(real_dev, Path) else list(real_dev)
    )
    grammar_lines: list[str] = []
    for name, folder in readers:
        doc = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        sets.append(
            (
                f"{name} (reader)",
                _reader_cells(doc),
                True,
                [
                    "reader only; T-P4 against the registry record (upper bound); "
                    "T-P3 against the deposited DOI"
                ],
            )
        )
        grammar_lines += _grammars(name, doc)

    out: list[str] = ["# Paste path: development measurements against the internal targets", ""]
    out.append(
        "Targets: T-P1, T-P13, T-P2, T-P3, T-P5, T-P9, MM-clean, ACC-gen, T-P14, SUG and LINK are counts "
        "that must be 0; T-P4, T-P4b and T-P4s <= 0.1% of the references read `readable`; T-P7 <= 5% on "
        "clean text. "
        "`-` = not applicable (reader-only sets) or nothing to count. Cells: PASS/FAIL and the "
        "count (or numerator/denominator)."
    )
    out.append("")
    overview: list[tuple[str, Mapping[str, tuple[bool, str] | None]]] = []
    details: list[str] = []
    for label, cells, reader, extra in sets:
        overall = evaluate(cells, reader=reader, group="")[0][1]
        by_style = evaluate(cells, reader=reader, group="style")
        by_noise = evaluate(cells, reader=reader, group="noise")
        merged: dict[str, tuple[bool, str] | None] = {}
        for t, v in overall.items():
            fails_style = _failing(by_style[1:]).get(t, [])
            fails_noise = _failing(by_noise[1:]).get(t, [])
            if v is None:
                merged[t] = None
                continue
            ok = v[0] and not fails_style and not fails_noise
            tail = ""
            if fails_style or fails_noise:
                tail = f" ({len(fails_style)} styles, {len(fails_noise)} noises fail)"
            merged[t] = (ok, v[1] + tail)
        overview.append((label, merged))
        details.append(f"\n## {label}\n")
        details += [f"{e}" for e in extra]
        info = _sum(cells)
        if not reader and "authors_strict_wrong" in info:
            details.append(
                f"authors wrong with particles counted: {info.get('authors_strict_wrong', 0)}; damaged "
                f"entries read readable (outside T-P4): {info.get('damaged_readable', 0)}; applied "
                f"changes the gold cannot judge: {info.get('patches_unjudged', 0)}; DOI suggestions "
                f"for works the gold lists without a DOI (not judged by SUG): "
                f"{info.get('suggestions_doi_unknown', 0)}; verified links identifiers cannot judge "
                f"(outside LINK): {info.get('link_undecidable', 0)}; read readable with the right DOI "
                f"printed yet unverified: {info.get('readable_doi_unverified', 0)}"
            )
        word = [c for c in cells if c.get("noise") == "word"]
        if word and not reader:
            parts = []
            for st in sorted({str(c["style"]) for c in word}):
                w = _sum([c for c in word if str(c["style"]) == st])
                parts.append(f"{st} {w.get('word_not_readable', 0)}/{w.get('word_refs', 0)}")
            details.append("word noise, not read readable per style: " + ", ".join(parts))
        details.append("")
        details += _table("style", by_style)
        details.append("")
        details += _table("noise", by_noise)
        cross = _cross_failures(cells, reader=reader)
        details.append("")
        details.append("Failing style x noise cells: " + ("none" if not cross else ""))
        details += cross
    out.append("## Overview (overall value; FAIL if any style or noise profile fails)")
    out.append("")
    out += _table("set", overview)
    if notes:
        out.append("")
        out += notes
    out += details
    out += grammar_lines
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--diag", action="append", default=[], help="NAME=DIR of a paste-diagnose output")
    ap.add_argument(
        "--real-set", action="append", default=[], help="NAME of a --diag set of real reference lists"
    )
    ap.add_argument(
        "--stress", type=Path, action="append", default=[], help="a stress-format cells.json folder"
    )
    ap.add_argument("--real-dev", action="append", default=[], help="[NAME=]DIR of a real-dev reader output")
    ap.add_argument("--runs", action="append", default=[], help="NAME=DIR of a replay (lenient misses)")
    a = ap.parse_args(argv)
    diags = []
    for d in a.diag:
        name, _, folder = d.partition("=")
        diags.append((name, Path(folder)))
    runs = [(n, Path(f)) for n, _, f in (r.partition("=") for r in a.runs)]
    readers = []
    for r in a.real_dev:
        name, sep, folder = r.partition("=")
        readers.append((name, Path(folder)) if sep else ("real-dev", Path(r)))
    text = summary_markdown(diags, a.stress, readers or None, runs, a.real_set)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
