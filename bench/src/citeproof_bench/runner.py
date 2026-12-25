"""Isolated replays, repetitions and timing (EVALUATION.md sections 5.4, 6.12 and 6.14).

``citeproof-bench run`` replays partitions of the snapshot release. Every repetition of every
partition runs in a fresh ``citeproof`` process with its own empty ``HOME`` and ``XDG_*``
folders: the bundle is imported into the empty store (``citeproof snapshot import``) and the
inputs, copied after their SHA-256 is checked, are checked against it (``citeproof check
INPUTS --replay ID [--strict] --as-of AS_OF --project-root RUN --format json,sarif,csv,
bib-corrected --set ...``). The process runs inside a network namespace (``bwrap
--unshare-net``) when bubblewrap is available, and the run records whether it did.

Per partition the run folder holds:

* ``outcome.json.gz``: the scoring projection (:func:`citeproof_bench.score.common.project_report`)
  of the first repetition, with the partition facts and exit code;
* ``reps.json``: per repetition the hash seed, exit code, ``result_hash``, the SHA-256 of each
  export and the outcome of the round-trip and online checks; timing is in its ``volatile``
  part;
* ``corrected.bib``: the ``bib-corrected`` export of bib-track partitions (entry integrity);
* ``report.json.gz`` with ``--keep-reports``.

``citeproof-bench score`` scores run folders (:mod:`citeproof_bench.score.scorer`),
``citeproof-bench ablate`` runs and scores an ablation plan and ``citeproof-bench repro`` runs
the reproducibility protocol and summarizes it.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof_bench.score.common import canonical_dumps, project_report
from citeproof_bench.snapshots import (
    BASE_ENV,
    CORPUS_DIR,
    DEFAULT_DEPOSIT,
    EXTERNAL_DIR,
    Partition,
    check_arguments,
    default_citeproof,
    paste_family,
    plan_partitions,
    stage_inputs,
)
from citeproof_bench.variants import DEFAULT, Variant, load_variants

__all__ = [
    "HASHSEEDS",
    "Job",
    "Release",
    "RunSpec",
    "execute_job",
    "register",
    "run_jobs",
]

#: The hash seeds of the reproducibility protocol (EVALUATION.md section 6.14).
HASHSEEDS: Final[tuple[str, ...]] = ("0", "1", "2", "12345", "unset")
#: Export formats compared by the reproducibility protocol.
EXPORT_FORMATS: Final = "json,sarif,csv,bib-corrected"
#: The reference-list export a paste-track replay adds (its corrected-list changes are scored).
REFLIST_JSON: Final = "reference-list.json"
RUN_FORMAT: Final = 1


# ============================================================================ release


@dataclass(frozen=True)
class Release:
    """The snapshot release (``release.json``) and its deposit folder."""

    root: Path
    data: Mapping[str, Any]

    @classmethod
    def open(cls, root: Path) -> Release:
        path = root / "release.json"
        if not path.is_file():
            raise FileNotFoundError(f"{path} does not exist")
        return cls(root, json.loads(path.read_text(encoding="utf-8")))

    @property
    def sha256(self) -> str:
        return hashlib.sha256((self.root / "release.json").read_bytes()).hexdigest()

    @property
    def as_of(self) -> str:
        return str(self.data["as_of_date"])

    def profile(self, name: str) -> Mapping[str, Any]:
        recs = self.data["recordings"]
        if name not in recs:
            raise KeyError(f"recording profile {name!r} is not in the release")
        return recs[name]  # type: ignore[no-any-return]

    def settings(self, profile: str) -> tuple[str, ...]:
        return tuple(self.profile(profile)["settings"])

    def partition_row(self, profile: str, pid: str) -> Mapping[str, Any] | None:
        return self.profile(profile)["partitions"].get(pid)  # type: ignore[no-any-return]

    def derived_sets(self) -> list[str]:
        return sorted((self.data.get("derived") or {}).get("public", {}))

    def bundle(self, variant: Variant, pid: str) -> tuple[Path, str] | None:
        """The (bundle path, snapshot id) a variant replays for ``pid``, or ``None``."""
        if variant.derived is not None:
            rows = (self.data.get("derived") or {}).get("public", {}).get(variant.derived, {})
            row = (rows.get("partitions") or {}).get(pid)
            if row is None:
                return None
            return self.root / str(row["bundle"]), str(row["snapshot_id"])
        row = self.partition_row(variant.profile, pid)
        if row is None or row.get("published") is None:
            return None
        pub = row["published"]
        return self.root / str(pub["bundle"]), str(pub["snapshot_id"])

    def recorded_bundle(self, pid: str) -> tuple[Path, str, str] | None:
        """(recorded bundle, snapshot id, online result hash) of the reference recording
        (:meth:`reference_profile`)."""
        row = self._reference_row(pid)
        if row is None or row.get("recorded") is None:
            return None
        rec = row["recorded"]
        return self.root / str(rec["bundle"]), str(rec["snapshot_id"]), str(rec["result_hash"])

    def reference_profile(self) -> str | None:
        """The recording whose result hashes a replay is checked against: ``public``, or the
        deposit's only recording when it has no public one (a deposit recorded only under
        another profile, such as a5-gap-openalex); ``None`` when there are several and none
        is public."""
        recs = self.data["recordings"]
        if "public" in recs:
            return "public"
        return next(iter(recs)) if len(recs) == 1 else None

    def _reference_row(self, pid: str) -> Mapping[str, Any] | None:
        profile = self.reference_profile()
        return None if profile is None else self.partition_row(profile, pid)

    def reference_hash(self, pid: str, env_fingerprint: str | None) -> str | None:
        row = self._reference_row(pid)
        if row is None or env_fingerprint is None:
            return None
        value = (row.get("reference_result_hash") or {}).get(env_fingerprint)
        return None if value is None else str(value)


def default_deposit() -> Path | None:
    env = os.environ.get("CITEPROOF_BENCH_DEPOSIT")
    return Path(env).resolve() / DEFAULT_DEPOSIT if env else None


# ============================================================================ jobs


@dataclass(frozen=True)
class RunSpec:
    """What a run replays: the variant, the hash seeds and the optional checks."""

    variant: Variant
    hashseeds: tuple[str, ...] = ("unset",)
    warmup: int = 0
    round_trip: bool = False
    online_check: bool = False
    keep_reports: bool = False
    network_namespace: bool = True
    warm_store: Path | None = None

    def jsonable(self) -> dict[str, Any]:
        return {
            "hashseeds": list(self.hashseeds),
            "keep_reports": self.keep_reports,
            "online_check": self.online_check,
            "round_trip": self.round_trip,
            "variant": self.variant.jsonable(),
            "warm_store": None if self.warm_store is None else "configured",
            "warmup": self.warmup,
        }


@dataclass(frozen=True)
class Job:
    partition: Partition
    bundle: Path | None
    snapshot_id: str | None
    settings: tuple[str, ...]
    out_dir: Path


@dataclass
class ProcResult:
    returncode: int
    stdout: str
    stderr: str
    wall_ns: int
    cpu_ns: int


@dataclass
class Context:
    """Process-level facts shared by every job of one run."""

    binary: str
    python: str
    as_of: str
    corpus_dir: Path
    external_dir: Path
    pdf_dir: Path | None
    scratch: Path
    bwrap: str | None
    release: Release
    echo: Callable[[str], None] = field(default=lambda _m: None)


def _env(root: Path, hashseed: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in BASE_ENV if k in os.environ}
    for key, sub in (
        ("HOME", "home"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_STATE_HOME", "state"),
    ):
        env[key] = str(root / sub)
        (root / sub).mkdir(parents=True, exist_ok=True)
    env["NO_COLOR"] = "1"
    if hashseed != "unset":
        env["PYTHONHASHSEED"] = hashseed
    return env


def _run(argv: Sequence[str], env: Mapping[str, str], cwd: Path, *, timeout: float = 1800) -> ProcResult:
    """Run ``argv`` and measure its wall-clock and CPU time (``os.wait4`` gives the rusage of
    this child alone, so parallel jobs do not mix their CPU times)."""
    out_path = cwd / ".stdout"
    err_path = cwd / ".stderr"
    start = time.perf_counter_ns()
    with out_path.open("wb") as out, err_path.open("wb") as err:
        proc = subprocess.Popen(  # noqa: S603 - fixed argument vector
            list(argv), env=dict(env), cwd=str(cwd), stdout=out, stderr=err, stdin=subprocess.DEVNULL
        )
        deadline = time.monotonic() + timeout
        while True:
            pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
            if pid != 0:
                break
            if time.monotonic() > deadline:
                proc.kill()
                pid, status, usage = os.wait4(proc.pid, 0)
                break
            time.sleep(0.02)
    wall = time.perf_counter_ns() - start
    proc.returncode = os.waitstatus_to_exitcode(status)
    cpu = int((usage.ru_utime + usage.ru_stime) * 1e9)
    stdout = out_path.read_text(encoding="utf-8", errors="replace")
    stderr = err_path.read_text(encoding="utf-8", errors="replace")
    out_path.unlink(missing_ok=True)
    err_path.unlink(missing_ok=True)
    return ProcResult(proc.returncode, stdout, stderr, wall, cpu)


def _summary(res: ProcResult) -> str:
    for text in (res.stderr, res.stdout):
        for line in text.splitlines():
            if line.startswith("error:"):
                return line[:300]
    lines = [ln for ln in (res.stderr or res.stdout).splitlines() if ln.strip()]
    return lines[-1][:300] if lines else ""


def _citeproof_argv(ctx: Context, spec: RunSpec, args: Sequence[str]) -> list[str]:
    if spec.variant.matcher is not None:
        base = [ctx.python, "-I", "-m", "citeproof_bench.variants", "matcher", spec.variant.matcher, "--"]
    else:
        base = [ctx.binary]
    argv = [*base, *args]
    if spec.network_namespace and ctx.bwrap is not None:
        argv = [ctx.bwrap, "--dev-bind", "/", "/", "--unshare-net", "--", *argv]
    return argv


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def export_hashes(out_dir: Path) -> dict[str, str | None]:
    """SHA-256 of each export: ``report.json`` with the manifest's volatile fields
    (``started_at``, ``finished_at``) removed, ``report.sarif``, the CSV files (concatenated in
    name order, each preceded by its name) and the corrected bibliography."""
    out: dict[str, str | None] = {}
    rj = out_dir / "report.json"
    if rj.is_file():
        obj = json.loads(rj.read_bytes())
        man = obj.get("manifest") or {}
        for k in ("started_at", "finished_at"):
            man.pop(k, None)
        out["json"] = hashlib.sha256(canonical_dumps(obj)).hexdigest()
    else:
        out["json"] = None
    out["sarif"] = _sha(out_dir / "report.sarif")
    csvs = sorted(out_dir.glob("*.csv"))
    if csvs:
        h = hashlib.sha256()
        for p in csvs:
            h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
        out["csv"] = h.hexdigest()
    else:
        out["csv"] = None
    bibs = sorted(out_dir.glob("*.corrected.bib"))
    out["bib_corrected"] = _sha(bibs[0]) if bibs else None
    return out


def _replay_once(
    ctx: Context, spec: RunSpec, job: Job, hashseed: str, root: Path, *, settings: Sequence[str] | None = None
) -> tuple[dict[str, Any], Path]:
    """One fresh-process replay; returns the repetition row and the output folder."""
    env = _env(root / "xdg", hashseed)
    if spec.variant.mode == "offline-warm" and spec.warm_store is not None:
        target = Path(env["XDG_CACHE_HOME"]) / "citeproof"
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(spec.warm_store, target / "store.sqlite")
    row: dict[str, Any] = {"hashseed": hashseed}
    if spec.variant.mode == "replay":
        assert job.bundle is not None
        imp = _run(_citeproof_argv(ctx, RunSpec(DEFAULT), ["snapshot", "import", str(job.bundle)]), env, root)
        if imp.returncode != 0:
            row.update(exit_code=imp.returncode, detail="import: " + _summary(imp))
            return row, root / "out"
    run_dir = root / "in"
    out_dir = root / "out"
    stage_inputs(
        job.partition, run_dir, corpus_dir=ctx.corpus_dir, external_dir=ctx.external_dir, pdf_dir=ctx.pdf_dir
    )
    args = check_arguments(
        job.partition,
        as_of=ctx.as_of,
        settings=tuple(settings if settings is not None else job.settings),
        run_dir=run_dir,
        out_dir=out_dir,
        snapshot=job.snapshot_id if spec.variant.mode == "replay" else None,
        strict=spec.variant.strict,
    )
    i = args.index("--format")
    args[i + 1] = EXPORT_FORMATS + (",reflist" if paste_family(job.partition.track) is not None else "")
    if spec.variant.mode != "replay":
        args.append("--offline")
    res = _run(_citeproof_argv(ctx, spec, args), env, root)
    row.update(exit_code=res.returncode, wall_ns=res.wall_ns, cpu_ns=res.cpu_ns)
    report = out_dir / "report.json"
    if res.returncode not in (0, 1) or not report.is_file():
        row["detail"] = _summary(res)
        return row, out_dir
    obj = json.loads(report.read_bytes())
    row["result_hash"] = obj["manifest"]["result_hash"]
    row["snapshot_id"] = obj["manifest"].get("snapshot_id")
    row["exports"] = export_hashes(out_dir)
    return row, out_dir


def env_fingerprint(report: Mapping[str, Any]) -> str:
    versions = (report.get("manifest") or {}).get("versions") or {}
    return hashlib.sha256(canonical_dumps(versions)).hexdigest()


def _round_trip(ctx: Context, job: Job, root: Path, snapshot_id: str) -> dict[str, Any]:
    """Export the imported snapshot, import it into another empty store and replay it."""
    env = _env(root / "xdg", "unset")
    bundle = root / "roundtrip.cpsnap"
    exp = _run([ctx.binary, "snapshot", "export", snapshot_id, "--output", str(bundle)], env, root)
    if exp.returncode != 0 or not bundle.is_file():
        return {"status": "export_failed", "detail": _summary(exp)}
    second = root / "second"
    second.mkdir()
    spec = RunSpec(DEFAULT)
    j2 = Job(job.partition, bundle, snapshot_id, job.settings, job.out_dir)
    row, _ = _replay_once(ctx, spec, j2, "unset", second)
    return {"status": "ok" if "result_hash" in row else "failed", "result_hash": row.get("result_hash")}


def _online_check(ctx: Context, job: Job, root: Path) -> dict[str, Any]:
    """Replay the unredacted recorded bundle strictly; its hash must equal the online run's."""
    rec = ctx.release.recorded_bundle(job.partition.partition_id)
    if rec is None:
        return {"status": "no_recording"}
    bundle, snapshot_id, online_hash = rec
    if not bundle.is_file():
        return {"status": "bundle_missing"}
    j2 = Job(
        job.partition,
        bundle,
        snapshot_id,
        ctx.release.settings(ctx.release.reference_profile() or "public"),
        job.out_dir,
    )
    row, _ = _replay_once(ctx, RunSpec(DEFAULT), j2, "unset", root)
    return {
        "online_result_hash": online_hash,
        "replay_result_hash": row.get("result_hash"),
        "status": "ok" if row.get("result_hash") else "failed",
        "equal": row.get("result_hash") == online_hash,
    }


def execute_job(ctx: Context, spec: RunSpec, job: Job) -> dict[str, Any]:
    """Run every repetition of one partition and write its files; returns the summary row."""
    pid = job.partition.partition_id
    job.out_dir.mkdir(parents=True, exist_ok=True)
    reps: list[dict[str, Any]] = []
    first_report: dict[str, Any] | None = None
    first_evidence: dict[str, Any] | None = None
    first_reflist: dict[str, Any] | None = None
    extra: dict[str, Any] = {}
    plan = [("unset", False)] * spec.warmup + [(s, True) for s in spec.hashseeds]
    for n, (seed, measured) in enumerate(plan):
        with tempfile.TemporaryDirectory(prefix=f"rep-{n}-", dir=ctx.scratch) as tmp:
            root = Path(tmp)
            row, out_dir = _replay_once(ctx, spec, job, seed, root)
            if not measured:
                continue
            row["volatile"] = {"cpu_ns": row.pop("cpu_ns", None), "wall_ns": row.pop("wall_ns", None)}
            reps.append(row)
            if first_report is None and (out_dir / "report.json").is_file():
                first_report = json.loads((out_dir / "report.json").read_bytes())
                ev = out_dir / "evidence.json"
                first_evidence = json.loads(ev.read_bytes()) if ev.is_file() else None
                rl = out_dir / REFLIST_JSON
                first_reflist = json.loads(rl.read_bytes()) if rl.is_file() else None
                for bib in sorted(out_dir.glob("*.corrected.bib")):
                    shutil.copyfile(bib, job.out_dir / "corrected.bib")
                if spec.keep_reports:
                    (job.out_dir / "report.json.gz").write_bytes(
                        gzip.compress((out_dir / "report.json").read_bytes(), mtime=0)
                    )
                if spec.round_trip and spec.variant.mode == "replay" and row.get("result_hash"):
                    extra["round_trip"] = _round_trip(ctx, job, root, str(row["snapshot_id"]))
    if spec.online_check:
        with tempfile.TemporaryDirectory(prefix="online-", dir=ctx.scratch) as tmp:
            extra["online"] = _online_check(ctx, job, Path(tmp))
    fingerprint = env_fingerprint(first_report) if first_report is not None else None
    outcome = {
        "case_id": job.partition.case_id,
        "env_fingerprint": fingerprint,
        "exit_code": reps[0]["exit_code"] if reps else -1,
        "partition_id": pid,
        "projection": (
            project_report(first_report, first_evidence, first_reflist) if first_report is not None else {}
        ),
        "split": job.partition.split,
        "style": job.partition.style,
        "suite": job.partition.suite,
        "track": job.partition.track,
    }
    (job.out_dir / "outcome.json.gz").write_bytes(gzip.compress(canonical_dumps(outcome), mtime=0))
    summary = {
        "env_fingerprint": fingerprint,
        "extra": extra,
        "partition_id": pid,
        "reference_result_hash": ctx.release.reference_hash(pid, fingerprint),
        "reps": reps,
        "snapshot_id": job.snapshot_id,
    }
    (job.out_dir / "reps.json").write_bytes(canonical_dumps(summary))
    hashes = sorted({str(r.get("result_hash")) for r in reps})
    ctx.echo(f"{pid}: exit {outcome['exit_code']}, {len(hashes)} distinct hash(es) over {len(reps)} run(s)")
    return summary


def run_jobs(ctx: Context, spec: RunSpec, jobs: Sequence[Job], workers: int) -> list[dict[str, Any]]:
    """Run ``jobs`` with ``workers`` parallel processes; results in job order."""
    if workers <= 1:
        return [execute_job(ctx, spec, j) for j in jobs]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda j: execute_job(ctx, spec, j), jobs))


# ============================================================================ planning


def select(
    partitions: Sequence[Partition],
    release: Release,
    variant: Variant,
    *,
    suites: Sequence[str] = (),
    splits: Sequence[str] = (),
    tracks: Sequence[str] = (),
    ids: Sequence[str] = (),
) -> list[Partition]:
    """Partitions of the release that the variant can replay, filtered."""
    out: list[Partition] = []
    for p in partitions:
        if suites and p.suite not in suites:
            continue
        if splits and p.split not in splits:
            continue
        if tracks and p.track not in tracks:
            continue
        if ids and p.partition_id not in ids and p.case_id not in ids:
            continue
        if variant.mode == "replay" and release.bundle(variant, p.partition_id) is None:
            continue
        if variant.mode != "replay" and release.partition_row("public", p.partition_id) is None:
            continue
        out.append(p)
    return sorted(out, key=lambda p: p.partition_id)


def make_jobs(release: Release, variant: Variant, partitions: Sequence[Partition], out: Path) -> list[Job]:
    settings = (*release.settings(variant.profile), *variant.overrides)
    jobs: list[Job] = []
    for p in partitions:
        found = release.bundle(variant, p.partition_id) if variant.mode == "replay" else None
        jobs.append(
            Job(
                partition=p,
                bundle=found[0] if found else None,
                snapshot_id=found[1] if found else None,
                settings=settings,
                out_dir=out / "partitions" / p.partition_id,
            )
        )
    return jobs


def _bwrap() -> str | None:
    path = shutil.which("bwrap")
    if path is None:
        return None
    probe = subprocess.run(  # noqa: S603 - fixed argument vector
        [path, "--dev-bind", "/", "/", "--unshare-net", "--", "true"], capture_output=True, check=False
    )
    return path if probe.returncode == 0 else None


def make_context(
    release: Release,
    *,
    scratch: Path,
    pdf_dir: Path | None,
    binary: str | None = None,
    echo: Callable[[str], None] = lambda _m: None,
) -> Context:
    scratch.mkdir(parents=True, exist_ok=True)
    pdf = pdf_dir
    if pdf is None:
        cand = release.root.parent / "corpus-v1" / "pdf"
        pdf = cand if cand.is_dir() else None
    return Context(
        binary=binary or default_citeproof(),
        python=sys.executable,
        as_of=release.as_of,
        corpus_dir=CORPUS_DIR,
        external_dir=EXTERNAL_DIR,
        pdf_dir=pdf,
        scratch=scratch,
        bwrap=_bwrap(),
        release=release,
        echo=echo,
    )


def write_run_manifest(out: Path, release: Release, spec: RunSpec, ctx: Context, jobs: Sequence[Job]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    manifest = {
        "as_of_date": release.as_of,
        "format": RUN_FORMAT,
        "network_namespace": ctx.bwrap is not None and spec.network_namespace,
        "partitions": [j.partition.partition_id for j in jobs],
        "release_sha256": release.sha256,
        "settings": list(jobs[0].settings) if jobs else [],
        "spec": spec.jsonable(),
    }
    (out / "run.json").write_bytes(canonical_dumps(manifest))


def run_variant(
    release: Release,
    variant: Variant,
    out: Path,
    *,
    suites: Sequence[str] = (),
    splits: Sequence[str] = (),
    tracks: Sequence[str] = (),
    ids: Sequence[str] = (),
    hashseeds: Sequence[str] = ("unset",),
    warmup: int = 0,
    round_trip: bool = False,
    online_check: bool = False,
    keep_reports: bool = False,
    workers: int = 1,
    pdf_dir: Path | None = None,
    scratch: Path | None = None,
    warm_store: Path | None = None,
    resume: bool = True,
    echo: Callable[[str], None] = lambda _m: None,
    binary: str | None = None,
) -> list[dict[str, Any]]:
    """Replay a selection of partitions under ``variant`` into ``out`` (``binary``: the
    ``citeproof`` executable, default :func:`default_citeproof`)."""
    ctx = make_context(
        release, scratch=scratch or out / ".scratch", pdf_dir=pdf_dir, echo=echo, binary=binary
    )
    parts = select(
        plan_partitions(CORPUS_DIR, EXTERNAL_DIR, ctx.pdf_dir),
        release,
        variant,
        suites=suites,
        splits=splits,
        tracks=tracks,
        ids=ids,
    )
    spec = RunSpec(
        variant=variant,
        hashseeds=tuple(hashseeds),
        warmup=warmup,
        round_trip=round_trip,
        online_check=online_check,
        keep_reports=keep_reports,
        warm_store=warm_store,
    )
    jobs = make_jobs(release, variant, parts, out)
    write_run_manifest(out, release, spec, ctx, jobs)
    todo = [j for j in jobs if not (resume and (j.out_dir / "reps.json").is_file())]
    results = run_jobs(ctx, spec, todo, workers)
    shutil.rmtree(ctx.scratch, ignore_errors=True)
    return results


# ============================================================================ CLI


def _csv(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or ():
        out += [x.strip() for x in v.split(",") if x.strip()]
    return out


DepositOpt = Annotated[
    Path | None,
    typer.Option(
        "--deposit", help="Snapshot release folder (default: $CITEPROOF_BENCH_DEPOSIT/snapshots-v1)."
    ),
]
SuiteOpt = Annotated[list[str] | None, typer.Option("--suite", help="Only these suites (comma-separated).")]
SplitOpt = Annotated[list[str] | None, typer.Option("--split", help="Only these splits (comma-separated).")]
TrackOpt = Annotated[list[str] | None, typer.Option("--track", help="Only these tracks (comma-separated).")]
PartOpt = Annotated[list[str] | None, typer.Option("--partition", help="Only these partition or case ids.")]
JobsOpt = Annotated[int, typer.Option("--jobs", min=1, help="Parallel replays.")]
PdfOpt = Annotated[Path | None, typer.Option("--pdf-dir", help="Folder of the compiled corpus PDFs.")]


def _release(deposit: Path | None) -> Release:
    root = deposit or default_deposit()
    if root is None:
        raise typer.BadParameter("give --deposit DIR (or set CITEPROOF_BENCH_DEPOSIT)")
    try:
        return Release.open(root.resolve())
    except FileNotFoundError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(5) from None


def smoke_partitions(targets: Path | None = None) -> list[str]:
    """The partition ids of the smoke subset (``smoke.partitions`` of ``targets.yaml``)."""
    from citeproof_bench.report import TARGETS, load_targets

    doc = load_targets(targets or TARGETS)
    ids = [str(x) for x in (doc.get("smoke") or {}).get("partitions") or []]
    if not ids:
        raise ValueError("targets.yaml defines no smoke partitions")
    return sorted(ids)


def cmd_run(
    out: Annotated[Path, typer.Option("--out", help="Run folder to write.")],
    deposit: DepositOpt = None,
    variant: Annotated[
        str, typer.Option("--variant", help="Variant name (bench/data/variants).")
    ] = "default",
    suite: SuiteOpt = None,
    split: SplitOpt = None,
    track: TrackOpt = None,
    partition: PartOpt = None,
    repeat: Annotated[int, typer.Option("--repeat", min=1, help="Repetitions (hash seed unset).")] = 1,
    hashseeds: Annotated[
        str | None,
        typer.Option("--hashseeds", help="Comma-separated PYTHONHASHSEED values ('unset' allowed)."),
    ] = None,
    warmup: Annotated[int, typer.Option("--warmup", min=0, help="Unmeasured warm-up runs first.")] = 0,
    strict: Annotated[
        bool | None, typer.Option("--strict/--lenient", help="Override the variant's replay mode.")
    ] = None,
    round_trip: Annotated[bool, typer.Option("--round-trip", help="Also export, re-import, replay.")] = False,
    online_check: Annotated[
        bool, typer.Option("--online-check", help="Also replay the recorded bundle against the online hash.")
    ] = False,
    keep_reports: Annotated[bool, typer.Option("--keep-reports", help="Keep report.json.gz.")] = False,
    warm_store: Annotated[
        Path | None, typer.Option("--warm-store", help="Cache store copied in for the offline-warm mode.")
    ] = None,
    jobs: JobsOpt = 1,
    pdf_dir: PdfOpt = None,
    smoke: Annotated[
        bool,
        typer.Option("--smoke", help="Only the smoke subset of targets.yaml (EVALUATION.md section 8)."),
    ] = False,
    citeproof: Annotated[
        str | None,
        typer.Option(
            "--citeproof",
            help="The citeproof executable (default: the one next to this interpreter, else on PATH).",
        ),
    ] = None,
) -> None:
    """Replay partitions in isolated processes (EVALUATION.md section 5.4)."""
    ids = _csv(partition)
    if smoke:
        if ids or suite or split or track:
            typer.echo("error: --smoke selects the partitions itself", err=True)
            raise typer.Exit(2)
        ids = smoke_partitions()
    rel = _release(deposit)
    variants = load_variants(derived_sets=rel.derived_sets())
    if variant not in variants:
        typer.echo(f"error: unknown variant {variant!r}", err=True)
        raise typer.Exit(2)
    v = variants[variant]
    if strict is not None:
        desc = v.description
        if v is DEFAULT or desc == DEFAULT.description:
            desc = f"default configuration, {'strict' if strict else 'lenient'} replay of the public track"
        v = Variant(**{**v.__dict__, "strict": strict, "description": desc})
    seeds = _csv([hashseeds]) if hashseeds else ["unset"] * repeat
    results = run_variant(
        rel,
        v,
        out.resolve(),
        suites=_csv(suite),
        splits=_csv(split),
        tracks=_csv(track),
        ids=ids,
        hashseeds=seeds,
        warmup=warmup,
        round_trip=round_trip,
        online_check=online_check,
        keep_reports=keep_reports,
        workers=jobs,
        pdf_dir=pdf_dir,
        warm_store=warm_store,
        echo=typer.echo,
        binary=citeproof,
    )
    failed = [
        r["partition_id"] for r in results if not r["reps"] or r["reps"][0].get("exit_code") not in (0, 1)
    ]
    typer.echo(f"{len(results)} partition(s) replayed, {len(failed)} failed")
    if failed:
        for pid in failed:
            typer.echo(f"  failed: {pid}")
        raise typer.Exit(5 if v.strict else 70)


def cmd_score(
    runs: Annotated[list[Path], typer.Argument(help="Run folders to score.")],
    out: Annotated[Path, typer.Option("--out", help="Score file (JSON) to write.")],
    gold: Annotated[
        Path | None, typer.Option("--gold", help="Corpus folder with gold/ (default: committed).")
    ] = None,
    paste: Annotated[
        Path | None,
        typer.Option(
            "--paste", help="Paste-track build whose gold scores the paste partitions (EVALUATION.md 2.17)."
        ),
    ] = None,
) -> None:
    """Compute every metric of a run folder (EVALUATION.md section 6)."""
    from citeproof_bench.score.scorer import score_runs
    from citeproof_bench.snapshots import PASTE_DIR

    bundle = score_runs([r.resolve() for r in runs], corpus_dir=gold, paste_dir=paste or PASTE_DIR)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(canonical_dumps(bundle))
    typer.echo(f"wrote {out} ({len(bundle['metrics'])} metric rows)")


def cmd_ablate(
    plan: Annotated[Path, typer.Argument(help="Ablation plan (bench/data/ablations/*.yaml).")],
    out: Annotated[Path, typer.Option("--out", help="Folder for the variant runs and scores.")],
    baseline: Annotated[Path, typer.Option("--baseline", help="Run folder of the default configuration.")],
    deposit: DepositOpt = None,
    jobs: JobsOpt = 1,
    pdf_dir: PdfOpt = None,
    warm_store: Annotated[Path | None, typer.Option("--warm-store", help="Cache store for A6 (ii).")] = None,
    rescore: Annotated[
        bool, typer.Option("--rescore", help="Score the variant runs already in --out again; replay nothing.")
    ] = False,
) -> None:
    """Run and score an ablation plan (EVALUATION.md section 7)."""
    from citeproof_bench.score.ablation import run_ablation

    rel = _release(deposit)
    try:
        summary = _run_ablation(run_ablation, plan, rel, out, baseline, jobs, pdf_dir, warm_store, rescore)
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(3) from None
    typer.echo(f"ablation {summary['ablation']}: {len(summary['variants'])} variant(s) scored")


def _run_ablation(
    run_ablation: Any,
    plan: Path,
    rel: Release,
    out: Path,
    baseline: Path,
    jobs: int,
    pdf_dir: Path | None,
    warm_store: Path | None,
    rescore: bool,
) -> Any:
    return run_ablation(
        plan.resolve(),
        rel,
        out.resolve(),
        baseline.resolve(),
        workers=jobs,
        pdf_dir=pdf_dir,
        warm_store=warm_store,
        echo=typer.echo,
        rescore=rescore,
    )


def cmd_repro(
    out: Annotated[
        Path, typer.Option("--out", help="Run folder to write the replays into (always replayed).")
    ],
    deposit: DepositOpt = None,
    n: Annotated[int, typer.Option("--n", min=2, help="Number of hash seeds (from 0,1,2,12345,unset).")] = 5,
    split: SplitOpt = None,
    suite: SuiteOpt = None,
    jobs: JobsOpt = 1,
    pdf_dir: PdfOpt = None,
    cross_machine: Annotated[
        Path | None, typer.Option("--cross-machine", help="repro.json of another machine to compare.")
    ] = None,
) -> None:
    """The reproducibility protocol of EVALUATION.md section 6.14."""
    from citeproof_bench.score.repro import summarize_repro

    rel = _release(deposit)
    seeds = [*HASHSEEDS[:-1][: n - 1], "unset"]
    run_variant(
        rel,
        DEFAULT,
        out.resolve(),
        suites=_csv(suite),
        splits=_csv(split),
        hashseeds=seeds,
        warmup=1,
        round_trip=True,
        online_check=True,
        workers=jobs,
        pdf_dir=pdf_dir,
        echo=typer.echo,
    )
    summary = summarize_repro([out.resolve()], cross_machine=cross_machine)
    (out / "repro.json").write_bytes(canonical_dumps(summary))
    rate = summary["rate"]
    typer.echo(f"reproducibility {rate['numerator']}/{rate['denominator']}")
    if rate["numerator"] != rate["denominator"]:
        raise typer.Exit(70)


def register(app: typer.Typer) -> None:
    """Add ``run``, ``score``, ``ablate`` and ``repro``."""
    app.command("run")(cmd_run)
    app.command("score")(cmd_score)
    app.command("ablate")(cmd_ablate)
    app.command("repro")(cmd_repro)


def timing_stats(values: Sequence[int]) -> dict[str, float | None]:
    """Median and p95 (nearest rank) of nanosecond timings, in seconds."""
    if not values:
        return {"median_s": None, "p95_s": None}
    ordered = sorted(values)
    rank = max(1, -(-95 * len(ordered) // 100))
    return {
        "median_s": round(statistics.median(ordered) / 1e9, 3),
        "p95_s": round(ordered[rank - 1] / 1e9, 3),
    }
