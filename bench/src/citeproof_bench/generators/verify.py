"""``citeproof-bench verify``: integrity, licences, gold schemas, splits and byte-identical rebuild.

Integrity errors (exit 3):

* a file listed in ``manifest.json`` is missing or has another SHA-256, or a file is not listed
* the tree hash or a pool SHA-256 in the manifest does not match
* a gold line does not validate against its model, or a case input hash does not match
* a reference's split differs from the split function of its work anchor, or one work anchor
  appears in two splits
* a source id is not in ``SOURCES.toml`` or a licence is not on its allow-list

Determinism errors (exit 70): a rebuild from the pools with the manifest's seed and as-of date
produces different bytes. The bbl/pdf tracks need TeX Live and the sandbox; when TeX is
missing, or the TeX version differs from the manifest's, the rebuild is skipped with a reason
(never reported as passing).
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import tempfile
import tomllib
from dataclasses import dataclass, field
from typing import Any, Final

from citeproof_bench.generators import compile as tex
from citeproof_bench.generators.build import BuildOptions, build_corpus, tree_files, tree_hash
from citeproof_bench.generators.sources.generation import identity_keys
from citeproof_bench.gold import GoldCase, GoldReference, load_gold
from citeproof_bench.pools import PoolWork, load_works
from citeproof_bench.splits import SPLIT_SALT, SplitScheme

__all__ = ["GOLD_FILES", "VerifyReport", "verify_corpus"]

#: gold file -> model kind of :func:`citeproof_bench.gold.load_gold`.
GOLD_FILES: Final[dict[str, str]] = {
    "gold/references.jsonl": "reference",
    "gold/issues.jsonl": "issue",
    "gold/duplicates.jsonl": "duplicates",
    "gold/extraction.jsonl": "extraction",
    "gold/cases.jsonl": "case",
}


@dataclass
class VerifyReport:
    errors: list[str] = field(default_factory=list)
    determinism_errors: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"ok: {c}" for c in self.checked]
        out += [f"skipped: {s}" for s in self.skipped]
        out += [f"error: {e}" for e in self.errors]
        out += [f"determinism error: {e}" for e in self.determinism_errors]
        out.append(
            "corpus verified"
            if not (self.errors or self.determinism_errors)
            else f"{len(self.errors)} integrity errors, {len(self.determinism_errors)} determinism errors"
        )
        return out


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_manifest(
    corpus: pathlib.Path, manifest: dict[str, Any], files: dict[str, bytes], report: VerifyReport
) -> None:
    listed: dict[str, str] = manifest.get("files", {})
    for rel, digest in sorted(listed.items()):
        if rel not in files:
            report.errors.append(f"{rel}: listed in the manifest but missing")
        elif _sha(files[rel]) != digest:
            report.errors.append(f"{rel}: SHA-256 differs from the manifest")
    for rel in sorted(set(files) - set(listed)):
        report.errors.append(f"{rel}: not listed in the manifest")
    if tree_hash(files) != manifest.get("tree_hash"):
        report.errors.append("tree hash differs from the manifest")
    report.checked.append(f"manifest ({len(listed)} files)")


def _pools_dir(data: pathlib.Path, manifest: dict[str, Any]) -> pathlib.Path:
    return data / str(manifest.get("pools_dir", "pools"))


def _check_pools(data: pathlib.Path, manifest: dict[str, Any], report: VerifyReport) -> None:
    pools = _pools_dir(data, manifest)
    for name, digest in sorted(manifest.get("pools", {}).items()):
        path = pools / name
        if not path.is_file():
            report.errors.append(f"pool {name}: missing")
        elif _sha(path.read_bytes()) != digest:
            report.errors.append(
                f"pool {name}: SHA-256 differs from the manifest (pools changed after the build)"
            )
    report.checked.append(f"pool hashes ({len(manifest.get('pools', {}))} files)")


def _check_gold(corpus: pathlib.Path, files: dict[str, bytes], report: VerifyReport) -> dict[str, list[Any]]:
    loaded: dict[str, list[Any]] = {}
    for rel, kind in GOLD_FILES.items():
        path = corpus / rel
        if not path.is_file():
            report.errors.append(f"{rel}: missing")
            loaded[rel] = []
            continue
        try:
            loaded[rel] = load_gold(path, kind)
        except ValueError as exc:
            report.errors.append(str(exc))
            loaded[rel] = []
    cases: list[GoldCase] = loaded["gold/cases.jsonl"]
    for case in cases:
        for name, digest in sorted(case.inputs.items()):
            rel = f"cases/{case.case_id}/{name}"
            if rel not in files:
                report.errors.append(f"{rel}: input of case {case.case_id} missing")
            elif _sha(files[rel]) != digest:
                report.errors.append(f"{rel}: SHA-256 differs from gold/cases.jsonl")
    ids = {c.case_id for c in cases}
    for rel, rows in loaded.items():
        if rel == "gold/cases.jsonl":
            continue
        for row in rows:
            if row.case_id not in ids:
                report.errors.append(f"{rel}: case {row.case_id} has no gold/cases.jsonl row")
    report.checked.append(
        "gold schemas (" + ", ".join(f"{len(v)} {k.split('/')[1]}" for k, v in loaded.items()) + ")"
    )
    return loaded


def _check_splits(
    refs: list[GoldReference], cases: list[GoldCase], report: VerifyReport, scheme: SplitScheme | None = None
) -> None:
    """Split v1: every reference's split is the split of its work anchor. Split v2: the same
    for anchors that are pool works (by their split unit); synthetic anchors (``gen:``) carry
    the split they were generated in."""
    scheme = scheme or SplitScheme()
    case_split = {c.case_id: c.split for c in cases}
    seen: dict[str, str] = {}
    for r in refs:
        if scheme.salt != SPLIT_SALT and r.work_anchor.startswith("gen:"):
            expected = r.split
        else:
            expected = scheme.split(r.work_anchor)
        if r.split != expected:
            report.errors.append(
                f"{r.case_id}/{r.key}: split {r.split}, but {r.work_anchor} belongs to {expected}"
            )
        if case_split.get(r.case_id) not in (None, r.split):
            report.errors.append(f"{r.case_id}/{r.key}: split differs from its case")
        other = seen.setdefault(r.work_anchor, r.split)
        if other != r.split:
            report.errors.append(f"{r.work_anchor}: appears in splits {other} and {r.split}")
    report.checked.append(f"splits ({len(refs)} references, {len(seen)} work anchors)")


def reference_identity(r: GoldReference) -> set[str]:
    """Identity keys of a gold reference's work (anchor, gold work identifiers, title)."""
    from citeproof_bench.generators.text import title_key

    keys: set[str] = set()
    if not r.work_anchor.startswith("gen:"):
        keys.add(r.work_anchor)
    gw = r.gold_work
    if gw is not None:
        for name in ("doi", "arxiv", "dblp", "pmid"):
            value = getattr(gw, name, None)
            if value:
                keys.add(f"{name}:{str(value).lower()}")
    if r.describes_real_work:
        tk = title_key(r.gold_fields.title or "")
        if len(tk.split()) >= 3:
            keys.add(f"title:{tk}")
    return keys


#: Pool and corpus folders of every benchmark major, in order.
_EARLIER: Final[tuple[tuple[str, str], ...]] = (
    ("pools", "corpus"),
    ("pools-v2", "corpus-v2"),
    ("pools-v3", "corpus-v3"),
)


def _check_disjoint(
    data: pathlib.Path,
    refs: list[GoldReference],
    works: list[PoolWork],
    report: VerifyReport,
    major: int = 2,
) -> None:
    """Benchmark v2 and later: no work of the pools or gold shares an identity with an earlier
    benchmark (work id, DOI, arXiv id, DBLP key, PMID, normalized title, related versions)."""
    earlier: set[str] = set()
    for pools_name, corpus_name in _EARLIER[: major - 1]:
        for w in load_works(sorted((data / pools_name / "genuine").glob("*.jsonl"))):
            earlier |= identity_keys(w)
        gold = data / corpus_name / "gold" / "references.jsonl"
        if gold.is_file():
            for g in load_gold(gold, "reference"):
                if isinstance(g, GoldReference):
                    earlier |= reference_identity(g)
    overlaps: set[str] = set()
    for w in works:
        overlaps |= identity_keys(w) & earlier
    for r in refs:
        overlaps |= reference_identity(r) & earlier
    names = ", ".join(f"v{n}" for n in range(1, major))
    for key in sorted(overlaps):
        report.errors.append(f"{key}: also in benchmark {names} (v{major} must be disjoint by work identity)")
    report.checked.append(
        f"disjoint from benchmark {names} ({len(works)} pool works, {len(refs)} references)"
    )


def _check_sources(
    data: pathlib.Path, refs: list[GoldReference], report: VerifyReport, pools_dir: pathlib.Path | None = None
) -> None:
    pools_dir = pools_dir or data / "pools"
    path = data / "SOURCES.toml"
    if not path.is_file():
        report.errors.append("SOURCES.toml: missing")
        return
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    allowed = set(doc.get("meta", {}).get("allowed_licences", ()))
    ids = {s["id"] for s in doc.get("source", ())}
    for s in doc.get("source", ()):
        pool = s.get("pool")
        if pool and not (data / "pools").joinpath(pool.removeprefix("pools/")).is_file():
            report.errors.append(f"SOURCES.toml: pool {pool} of {s['id']} missing")
    works = load_works(sorted((pools_dir / "genuine").glob("*.jsonl")))
    used = {(w.source_id, w.licence) for w in works} | {
        (r.provenance.source, r.provenance.licence) for r in refs
    }
    for source, licence in sorted(used):
        if source not in ids:
            report.errors.append(f"source {source!r} is not listed in SOURCES.toml")
        if licence not in allowed:
            report.errors.append(f"licence {licence!r} of {source!r} is not on the allow-list")
    report.checked.append(f"sources and licences ({len(used)} source/licence pairs)")


def _rebuild(
    data: pathlib.Path,
    corpus: pathlib.Path,
    manifest: dict[str, Any],
    files: dict[str, bytes],
    report: VerifyReport,
) -> None:
    compile_tex = manifest.get("tex") is not None
    if compile_tex:
        tools = tex.TexTools()
        if not tools.available:
            report.skipped.append(
                "rebuild: the corpus has bbl/pdf tracks and TeX Live or the sandbox is unavailable"
            )
            return
        if tex.tex_version(tools) != manifest["tex"]:
            report.skipped.append(
                f"rebuild: TeX version {tex.tex_version(tools)!r} differs from the manifest's "
                f"{manifest['tex']!r}"
            )
            return
    suites = manifest.get("suites_built", "all")
    with tempfile.TemporaryDirectory(prefix="citeproof-bench-verify-") as tmp:
        out = pathlib.Path(tmp) / "corpus"
        build_corpus(
            BuildOptions(
                data=data,
                out=out,
                seed=int(manifest["suite_seed"]),
                suites=() if suites == "all" else tuple(suites),
                compile_tex=compile_tex,
                as_of=str(manifest["as_of_date"]),
                version=int(manifest.get("benchmark_major", 1)),
                splits=tuple(manifest.get("splits_built", ())),
                pools=_pools_dir(data, manifest),
            )
        )
        rebuilt = tree_files(out)
        manifest2 = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    for rel in sorted(set(files) | set(rebuilt)):
        if files.get(rel) != rebuilt.get(rel):
            report.determinism_errors.append(f"{rel}: rebuild differs")
    if manifest2.get("tree_hash") != manifest.get("tree_hash"):
        report.determinism_errors.append("rebuild tree hash differs")
    report.checked.append("byte-identical rebuild")


def verify_corpus(data: pathlib.Path, corpus: pathlib.Path, *, rebuild: bool = True) -> VerifyReport:
    report = VerifyReport()
    mpath = corpus / "manifest.json"
    if not mpath.is_file():
        report.errors.append(f"{mpath}: missing (run citeproof-bench build)")
        return report
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    files = tree_files(corpus)
    _check_manifest(corpus, manifest, files, report)
    _check_pools(data, manifest, report)
    loaded = _check_gold(corpus, files, report)
    refs: list[GoldReference] = loaded["gold/references.jsonl"]
    pools_dir = _pools_dir(data, manifest)
    scheme: SplitScheme | None = None
    if int(manifest.get("benchmark_major", 1)) > 1:
        works = load_works(sorted((pools_dir / "genuine").glob("*.jsonl")))
        scheme = SplitScheme.v2(works)
        _check_disjoint(data, refs, works, report, int(manifest.get("benchmark_major", 1)))
    _check_splits(refs, loaded["gold/cases.jsonl"], report, scheme)
    _check_sources(data, refs, report, pools_dir)
    if rebuild:
        _rebuild(data, corpus, manifest, files, report)
    else:
        report.skipped.append("rebuild (--no-rebuild)")
    return report
