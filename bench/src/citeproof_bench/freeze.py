"""``citeproof-bench freeze``: record the scoring configuration before a held-out replay.

A held-out test set is scored once with a configuration fixed in advance (EVALUATION.md
section 13.25). ``freeze`` writes the SHA-256 of every file that decides a score:

* the scorer and the report code (``citeproof_bench/score/*.py``, ``stats.py``, ``report.py``,
  ``gold.py``, ``adjudicate.py``);
* ``targets.yaml`` and every adjudication log under ``bench/data/adjudications``;
* the paste-track generator (``generators/paste.py``), the build command with its held-out
  guard (``generators/build.py``, ``generators/commands.py``), the seeds (``seeds.py``), the
  partition plan (``snapshots.py``), the runner (``runner.py``), the variants
  (``bench/data/variants``) and the CSL files the generator renders with (``bench/data/csl``
  and the styles packaged with CiteProof, which the CiteProof tree hash below covers too), so a
  held-out paste build is rendered, recorded and replayed with the frozen code;
* the gold files and the manifest of the scored corpus;
* the CiteProof source tree (``src/citeproof``), as one tree hash.

``freeze --check FILE`` recomputes the hashes and exits 1 when any differs. Any change after
the freeze makes a later score a disclosed second scoring.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Annotated, Any, Final

import typer

__all__ = ["freeze_differences", "freeze_record", "register"]

PACKAGE: Final = Path(__file__).resolve().parent
BENCH_ROOT: Final = PACKAGE.parents[1]
DATA_DIR: Final = BENCH_ROOT / "data"
CITEPROOF_SRC: Final = BENCH_ROOT.parent / "src" / "citeproof"
SCORER_FILES: Final = ("stats.py", "report.py", "gold.py", "adjudicate.py")
#: The code that builds, records and replays the held-out paste inputs: the generator, the
#: build command and its held-out guard, the seeds, the partition plan and the runner (which
#: adds the reference-list export T-P9 scores).
BUILD_FILES: Final = (
    "generators/paste.py",
    "generators/build.py",
    "generators/commands.py",
    "seeds.py",
    "snapshots.py",
    "runner.py",
)
GOLD_FILES: Final = (
    "manifest.json",
    "gold/references.jsonl",
    "gold/issues.jsonl",
    "gold/duplicates.jsonl",
    "gold/extraction.jsonl",
    "gold/cases.jsonl",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_hash(root: Path, suffixes: tuple[str, ...]) -> tuple[str, int]:
    files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix in suffixes and "__pycache__" not in p.parts
    )
    text = "".join(f"{p.relative_to(root).as_posix()}\x1f{_sha(p)}\n" for p in files)
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), len(files)


def freeze_record(
    corpus: Path, *, data: Path = DATA_DIR, citeproof_src: Path = CITEPROOF_SRC
) -> dict[str, Any]:
    """The frozen configuration: file -> SHA-256 for every file that decides a score."""
    files: dict[str, str] = {}
    for p in sorted((PACKAGE / "score").glob("*.py")):
        files[f"citeproof_bench/score/{p.name}"] = _sha(p)
    for name in SCORER_FILES:
        files[f"citeproof_bench/{name}"] = _sha(PACKAGE / name)
    for name in BUILD_FILES:
        files[f"citeproof_bench/{name}"] = _sha(PACKAGE / name)
    variants = data / "variants"
    for p in sorted(variants.rglob("*")):
        if p.is_file():
            files[f"data/variants/{p.relative_to(variants).as_posix()}"] = _sha(p)
    for p in sorted((data / "csl").glob("*")):
        if p.is_file():
            files[f"data/csl/{p.name}"] = _sha(p)
    files["data/targets.yaml"] = _sha(data / "targets.yaml")
    adjudications = data / "adjudications"
    for p in sorted(adjudications.rglob("*")):
        if p.is_file():
            files[f"data/adjudications/{p.relative_to(adjudications).as_posix()}"] = _sha(p)
    for rel in GOLD_FILES:
        files[f"corpus/{rel}"] = _sha(corpus / rel)
    tree, n = _tree_hash(citeproof_src, (".py", ".yaml", ".json", ".toml", ".csl", ".txt", ".jinja", ".html"))
    return {
        "corpus": corpus.name,
        "files": dict(sorted(files.items())),
        "citeproof_src": {"tree_hash": tree, "files": n},
    }


def freeze_differences(frozen: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """What changed since the freeze (empty: nothing)."""
    out: list[str] = []
    a: dict[str, str] = frozen.get("files", {})
    b: dict[str, str] = current.get("files", {})
    for name in sorted(set(a) | set(b)):
        if a.get(name) != b.get(name):
            out.append(f"{name}: {'changed' if name in a and name in b else 'added or removed'}")
    if frozen.get("citeproof_src") != current.get("citeproof_src"):
        out.append("src/citeproof: tree hash changed")
    return out


def _freeze(
    corpus: Annotated[Path, typer.Option("--corpus", help="Corpus folder to be scored.")],
    out: Annotated[Path | None, typer.Option("--out", help="Freeze record to write (JSON).")] = None,
    check: Annotated[
        Path | None, typer.Option("--check", help="An earlier freeze record: exit 1 if anything changed.")
    ] = None,
) -> None:
    """Record (or check) the SHA-256 of the scorer, targets, adjudications, gold and CiteProof source."""
    record = freeze_record(corpus)
    if check is not None:
        diffs = freeze_differences(json.loads(check.read_text(encoding="utf-8")), record)
        for d in diffs:
            typer.echo(d)
        typer.echo("freeze unchanged" if not diffs else f"{len(diffs)} differences since the freeze")
        sys.exit(1 if diffs else 0)
    if out is None:
        raise typer.BadParameter("give --out FILE or --check FILE")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    typer.echo(f"wrote {out} ({len(record['files'])} files)")


def register(app: typer.Typer) -> None:
    app.command("freeze")(_freeze)
