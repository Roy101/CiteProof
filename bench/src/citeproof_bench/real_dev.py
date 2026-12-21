"""Reader metrics on real, human-formatted reference strings (``real-dev``, EVALUATION.md 2.18).

The stress set renders references with CSL styles; ``real-dev`` holds reference strings written
by people: Crossref deposited ``unstructured`` references whose deposit also names the DOI the
publisher matched (built by the sourcing stage, disjoint by work from the held-out set). This
module reads them offline and reports what the reader did; it never sends a request.

**Input** (``--input DIR``): every ``*.jsonl`` file of the folder (sorted by name), one object
per reference string, with

* ``text`` or ``unstructured``: the string as deposited (required);
* ``doi``: the DOI the deposit matched (required);
* ``id``: a stable id (default: file name and line number);
* ``list_id`` or ``citing_doi`` (optional): the strings of one citing work form one list, in
  the order of ``position``/``order``/``ordinal`` when given, else file order; without it the
  strings form lists of 20 in file order;
* ``record`` or ``gold`` (optional): the registry record of the deposited DOI as recorded under
  the folder, with ``title``, ``authors`` (``[{"family": ...}]`` or strings), ``year`` and
  ``container`` (``container-title`` accepted).

**Metrics** per input file stem (its "source") and overall: read tiers (``readable``,
``identifier_only``, ``unreadable``; a string no record aligned with is ``unreadable``);
segmentation (each string is one paragraph, so every string should be one record); the DOI read
at high confidence against the deposited DOI when the string prints that DOI
(``doi_disagree``); and, when a registry record is given, ``core_wrong``: read ``readable``
with a title, first author or year asserted at high confidence that differs from the record.
The registry record is what the work is, not what the string prints (a string may abbreviate or
misspell), so ``core_wrong`` here is an upper bound of the reader's errors, to be inspected,
never a gate by itself. The grammar each list was read with is reported.

``citeproof-bench real-dev --input DIR --out DIR`` writes ``summary.json``, ``tables.md`` and
``failures.jsonl``, byte-identical from run to run.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Final

import typer

__all__ = ["load_items", "main_real_dev", "run_real_dev"]

LIST_SIZE: Final = 20
_DOI: Final = re.compile(r"10\.\d{4,9}/\S+")


def _authors(value: Any) -> list[str]:
    out: list[str] = []
    for a in value or []:
        if isinstance(a, Mapping):
            fam = a.get("family") or a.get("literal") or a.get("name")
            if fam:
                out.append(str(fam))
        elif str(a).strip():
            out.append(str(a))
    return out


def _record(obj: Mapping[str, Any]) -> dict[str, Any] | None:
    rec = obj.get("record") or obj.get("gold")
    if not isinstance(rec, Mapping):
        return None
    title = rec.get("title")
    if isinstance(title, list):
        title = title[0] if title else None
    container = rec.get("container") or rec.get("container-title") or rec.get("container_title")
    if isinstance(container, list):
        container = container[0] if container else None
    year = rec.get("year")
    m = re.search(r"\d{4}", str(year)) if year is not None else None
    return {
        "title": None if title is None else str(title),
        "authors": _authors(rec.get("authors") or rec.get("author")),
        "year": int(m.group(0)) if m else None,
        "container": None if container is None else str(container),
    }


def load_items(folder: Path) -> list[dict[str, Any]]:
    """The reference strings of ``folder`` (module docstring), in file and line order."""
    out: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.jsonl")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            obj = json.loads(line)
            text = obj.get("text") or obj.get("unstructured")
            doi = obj.get("doi")
            if not text or not doi:
                continue
            out.append(
                {
                    "id": str(obj.get("id") or f"{path.name}:{n}"),
                    "source": path.stem,
                    "text": " ".join(str(text).split()),
                    "doi": str(doi).strip().lower(),
                    "list": obj.get("list_id") or obj.get("citing_doi"),
                    "position": obj.get("position", obj.get("order", obj.get("ordinal"))),
                    "record": _record(obj),
                    "seq": len(out),
                }
            )
    return out


def _lists(items: Sequence[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    loose: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        if it["list"]:
            grouped.setdefault(f"{it['source']}/{it['list']}", []).append(it)
        else:
            loose.setdefault(str(it["source"]), []).append(it)
    out: list[tuple[str, list[dict[str, Any]]]] = []
    for name in sorted(grouped):
        rows = grouped[name]
        rows.sort(key=lambda r: (r["position"] is None, _num(r["position"]), r["seq"]))
        out.append((name, rows))
    for src in sorted(loose):
        rows = loose[src]
        for i in range(0, len(rows), LIST_SIZE):
            out.append((f"{src}/{i // LIST_SIZE:04d}", rows[i : i + LIST_SIZE]))
    return out


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _gold_entries(rows: Sequence[Mapping[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    parts: list[str] = []
    entries: list[dict[str, Any]] = []
    line = 1
    for order, r in enumerate(rows, 1):
        rec = r["record"] or {}
        carries = r["doi"] in re.sub(r"\s+", "", str(r["text"])).lower().replace("%2f", "/")
        entries.append(
            {
                "order": order,
                "key": r["id"],
                "line": line,
                "end_line": line,
                "doi_input": carries,
                "damaged": None,
                "fields": {
                    "title": rec.get("title"),
                    "authors": [{"family": a} for a in rec.get("authors") or []],
                    "year": rec.get("year"),
                    "container": rec.get("container"),
                    "doi": r["doi"] if carries else None,
                },
            }
        )
        parts.append(str(r["text"]))
        line += 2
    return "\n\n".join(parts) + "\n", entries


def run_real_dev(folder: Path, out: Path) -> dict[str, Any]:
    """Read every list of ``folder`` and write the report into ``out`` (module docstring)."""
    from citeproof_bench.score.common import align_paste_records
    from citeproof_bench.score.extraction import ASSERTED, fields_equal, fold_family, paste_reading
    from citeproof_bench.stress import read_list

    items = load_items(folder)
    counts: dict[str, Counter[str]] = {}
    grammars: dict[str, Counter[str]] = {}
    failures: list[dict[str, Any]] = []
    for list_id, rows in _lists(items):
        text, gold = _gold_entries(rows)
        reading, records = read_list(text)
        keymap = align_paste_records(records, gold)
        by_key = {k: rid for rid, k in keymap.items()}
        recs = {str(r["record_id"]): r for r in records}
        src = list_id.split("/", 1)[0]
        g = reading.style or "none"
        for scope in (src, "all"):
            grammars.setdefault(scope, Counter())[g] += 1
        for e, row in zip(gold, rows, strict=True):
            c = Counter[str]()
            rid = by_key.get(e["key"])
            rec = recs.get(rid) if rid is not None else None
            t = (rec or {}).get("text") or {}
            tier = t.get("read_tier") if rec is not None else None
            c["strings"] += 1
            c[tier or "missing"] += 1
            c["unreadable_all"] += int(tier in (None, "unreadable"))
            c["one_record"] += int(
                rec is not None and (t.get("line"), t.get("end_line")) == (e["line"], e["end_line"])
            )
            c["doi_printed"] += int(e["doi_input"])
            reading_ = paste_reading(t.get("fields") or {})
            kinds: list[str] = []
            wrong: list[dict[str, Any]] = []
            doi = reading_.get("doi")
            if e["doi_input"] and doi is not None and doi[1] in ASSERTED:
                c["doi_asserted"] += 1
                if not fields_equal("doi", doi[0], e["fields"]["doi"]):
                    c["doi_disagree"] += 1
                    kinds.append("doi_disagree")
                    wrong.append({"field": "doi", "read": doi[0], "gold": e["fields"]["doi"]})
            if row["record"] is not None:
                c["with_record"] += 1
                if tier == "readable":
                    c["readable_with_record"] += 1
                    for name in ("title", "authors", "year"):
                        got = reading_.get(name)
                        want = e["fields"]["authors"] if name == "authors" else e["fields"].get(name)
                        if got is None or got[1] not in ASSERTED or not want:
                            continue
                        if name == "authors":
                            first = [
                                x for x in got[0] if str(x).strip().casefold() not in ("others", "et al.")
                            ]
                            ok = bool(first) and fold_family(str(first[0])) == fold_family(
                                str(want[0]["family"])
                            )
                        else:
                            ok = fields_equal(name, got[0], want)
                        if not ok:
                            wrong.append({"field": name, "read": got[0], "gold": want})
                    if any(w["field"] != "doi" for w in wrong):
                        c["core_wrong"] += 1
                        kinds.append("core_wrong_vs_record")
            if tier in (None, "unreadable"):
                kinds.append("unreadable" if tier else "missing")
            for scope in (src, "all"):
                counts.setdefault(scope, Counter()).update(c)
            if kinds:
                failures.append(
                    {
                        "id": e["key"],
                        "list": list_id,
                        "kind": kinds,
                        "tier": tier,
                        "grammar": g,
                        "text": row["text"],
                        "doi": row["doi"],
                        "wrong": [
                            {k: (list(v) if isinstance(v, tuple) else v) for k, v in w.items()} for w in wrong
                        ],
                    }
                )
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "input": folder.name,
        "strings": len(items),
        "counts": {k: dict(sorted(v.items())) for k, v in sorted(counts.items())},
        "grammars": {k: dict(sorted(v.items())) for k, v in sorted(grammars.items())},
    }
    (out / "summary.json").write_text(json.dumps(summary, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    failures.sort(key=lambda f: (f["list"], f["id"]))
    (out / "failures.jsonl").write_text(
        "".join(json.dumps(f, sort_keys=True, ensure_ascii=False) + "\n" for f in failures), encoding="utf-8"
    )
    (out / "tables.md").write_text(_tables(summary), encoding="utf-8")
    return summary


def _pct(a: int, b: int) -> str:
    if not b:
        return "n/a"
    whole = 10000 * a // b
    return f"{whole // 100}.{whole % 100:02d}%"


def _tables(summary: Mapping[str, Any]) -> str:
    lines = [
        "# real-dev reader metrics (offline)\n",
        "\n| source | strings | readable | id only | unreadable | one record | DOI read wrong "
        "(of printed and read) | core wrong vs registry record (readable with record) |\n",
        "|---|---|---|---|---|---|---|---|\n",
    ]
    for scope, c in summary["counts"].items():
        n = int(c.get("strings", 0))
        lines.append(
            f"| {scope} | {n} | {_pct(c.get('readable', 0), n)} | {_pct(c.get('identifier_only', 0), n)} | "
            f"{_pct(c.get('unreadable_all', 0), n)} | {_pct(c.get('one_record', 0), n)} | "
            f"{c.get('doi_disagree', 0)}/{c.get('doi_asserted', 0)} | "
            f"{c.get('core_wrong', 0)}/{c.get('readable_with_record', 0)} |\n"
        )
    lines.append("\n| source | grammars (lists) |\n|---|---|\n")
    for scope, g in summary["grammars"].items():
        top = ", ".join(f"{k} {v}" for k, v in sorted(g.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"| {scope} | {top} |\n")
    return "".join(lines)


def main_real_dev(
    input_dir: Annotated[Path, typer.Option("--input", help="Folder of real-dev *.jsonl files.")],
    out: Annotated[Path, typer.Option("--out", help="Folder to write.")],
) -> None:
    """Reader metrics on real reference strings (EVALUATION.md section 2.18), offline."""
    if not input_dir.is_dir():
        typer.echo(f"error: no folder {input_dir}", err=True)
        raise typer.Exit(2)
    summary = run_real_dev(input_dir.resolve(), out.resolve())
    typer.echo(f"real-dev: {summary['strings']} strings -> {out}")
