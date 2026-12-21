"""Paste-track checks run beside the scorer (EVALUATION.md sections 2.17 and 13.28).

``prepare``: a paste build whose text documents are the corrected lists of a run. Every
``paste-*`` partition of the run with at least one applied change gets its corrected document
(the rendered text with each changed reference replaced by its corrected text) in place of the
rendered text, with the gold sha256 updated; ``partitions.txt`` lists them.
Replaying those partitions leniently against the same deposit (``citeproof-bench run
--lenient --partition "$(cat partitions.txt)"`` with ``CITEPROOF_BENCH_PASTE`` set to the new build)
checks the corrected list again with the same registry answers.

``count``: the applied changes of such a re-check run (VERIFICATION_PROTOCOL.md section 14.6
rule 7 says there are none).

``compare``: per reference, the paste verdicts against the corpus-track verdicts of the same
reference (``outcomes.csv`` of two bench reports): the accusing verdicts and
``METADATA_MISMATCH`` the paste path gives where no corpus track of the case does.

Usage::

    python bench/devtools/paste_recheck.py prepare RUN BUILD OUT
    python bench/devtools/paste_recheck.py count RUN
    python bench/devtools/paste_recheck.py compare PASTE_OUTCOMES CORPUS_OUTCOMES
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ACCUSING = frozenset(
    {
        "LIKELY_FABRICATED",
        "ID_POINTS_ELSEWHERE",
        "IDENTIFIER_CONFLICT",
        "HYBRID_SUSPECTED",
        "METADATA_MISMATCH",
    }
)


def _projection(part: Path) -> dict[str, Any]:
    with gzip.open(part / "outcome.json.gz", "rt", encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)
    return data.get("projection") or {}


def _order(row: dict[str, Any]) -> int:
    tail = str(row.get("record_id") or "").rpartition(":")[2]
    return int(tail) if tail.isdigit() else 0


def _applied(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for r in rows for c in r.get("changes") or [] if c.get("applied")]


_CODECS = {
    "utf-8": "utf-8",
    "utf-8-crlf": "utf-8",
    "utf-8-sig": "utf-8-sig",
    "cp1252": "cp1252",
    "utf-16": "utf-16",
}


def _corrected_document(src: Path, encoding: str | None, rows: list[dict[str, Any]]) -> str:
    """The document with every changed reference's text replaced by its corrected text (the
    text around the references, blank lines and headings kept); UTF-8 with LF line ends. When a
    reference's text is not found as given, the list is rebuilt from the references alone."""
    original = src.read_bytes().decode(_CODECS.get(str(encoding), "utf-8")).replace("\r\n", "\n")
    out = original
    for r in rows:
        if r.get("corrected") is None:
            continue
        old = str(r.get("text") or "")
        if not old or old not in out:
            return "\n".join(str(x.get("corrected") or x.get("text") or "").rstrip("\n") for x in rows) + "\n"
        out = out.replace(old, str(r["corrected"]), 1)
    return out


def prepare(run: Path, build: Path, out: Path) -> int:
    if out.exists():
        shutil.rmtree(out)
    (out / "gold").mkdir(parents=True)
    rows_in = [
        json.loads(x) for x in (build / "gold" / "paste.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    docs = {d["document_id"]: d for d in rows_in if "document_id" in d}
    chosen: list[str] = []
    for part in sorted((run / "partitions").iterdir()):
        pid = part.name
        if ".paste-" not in pid or pid not in docs:
            continue
        rows = sorted(_projection(part).get("reflist") or [], key=_order)
        if not _applied(rows):
            continue
        doc = docs[pid]
        text = _corrected_document(build / "cases" / doc["case_id"] / doc["file"], doc.get("encoding"), rows)
        dest = out / "cases" / doc["case_id"] / doc["file"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode("utf-8")
        dest.write_bytes(data)
        doc["sha256"] = hashlib.sha256(data).hexdigest()
        doc["encoding"] = "utf-8"
        chosen.append(pid)
    lines = [json.dumps(d, sort_keys=True, separators=(",", ":")) for d in rows_in]
    (out / "gold" / "paste.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "partitions.txt").write_text(",".join(chosen) + "\n", encoding="utf-8")
    print(f"{len(chosen)} partition(s) with an applied change written to {out}")
    return 0


def count(run: Path) -> int:
    total = 0
    for part in sorted((run / "partitions").iterdir()):
        applied = _applied(_projection(part).get("reflist") or [])
        for c in applied:
            print(f"{part.name}\t{c.get('field')}\t{c.get('before')!r} -> {c.get('after')!r}")
        total += len(applied)
    print(f"applied changes on re-check: {total}")
    return 0


def compare(paste_csv: Path, corpus_csv: Path) -> int:
    corpus: dict[tuple[str, str], set[str]] = defaultdict(set)
    with corpus_csv.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            corpus[(row["case_id"], row["key"])].add(row["verdict"])
    only: Counter[tuple[str, str, str, str]] = Counter()
    both: Counter[tuple[str, str, str, str]] = Counter()
    with paste_csv.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if not row.get("style") or row["verdict"] not in ACCUSING:
                continue
            seen = corpus.get((row["case_id"], row["key"]))
            if seen is None:
                continue
            k = (
                row["split"],
                row["gold_class"],
                row["verdict"],
                "acceptable" if row["acceptable"] == "True" else "not acceptable",
            )
            if seen & ACCUSING:
                both[k] += 1
            else:
                only[k] += 1
    print("split\tgold_class\tverdict\tgold\tpaste_only\talso_corpus")
    for k in sorted(set(only) | set(both)):
        print("\t".join(k) + f"\t{only[k]}\t{both[k]}")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 1 and argv[0] == "prepare" and len(argv) == 4:
        return prepare(Path(argv[1]), Path(argv[2]), Path(argv[3]))
    if len(argv) == 2 and argv[0] == "count":
        return count(Path(argv[1]))
    if len(argv) == 3 and argv[0] == "compare":
        return compare(Path(argv[1]), Path(argv[2]))
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
