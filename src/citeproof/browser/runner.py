"""Entry point of the browser edition's Web Worker: one analysis from files to report files.

The page writes the user's files into the in-memory file system of the WebAssembly runtime
(nothing leaves the browser), then calls :func:`run_job_json` with the job folder and a JSON
request. The run is prepared exactly as ``citeproof check`` / ``citeproof verify`` prepare
theirs:

* **Inputs.** Every ``.bib``, ``.tex``, ``.aux``, ``.bcf``, ``.bbl`` and ``.pdf`` file of the
  job's ``project`` folder (``.zip`` archives are unpacked first, with size limits), skipping
  hidden files and report folders, as for a folder given on the command line (PDF files in
  subfolders that are not the output of a ``.tex`` file are skipped as figures). Reference
  lists (``.txt``, ``.docx``, ``.odt``) are read only when the request names them
  (``reference_lists``: the pasted list, which the page stores as ``pasted-references.txt``
  in canonical form, and files the user chose one by one), never because a folder or an
  archive holds them, as on the command line. A ``.tex`` file that cites references without
  any bibliography among the inputs is an input error, as in ``check``.
* **Project folder.** The top folder when it holds ``citeproof.toml`` or ``.citeproof``,
  else the closest folder holding every input (command-line rule), so report paths match.
* **Configuration.** Defaults plus the project's ``citeproof.toml``; no user file and no
  environment (secrets come only from the request: the optional contact email); the
  request's ``read_as`` sets ``input.reflist_style``. Every
  report format is produced. In online and offline runs the arXiv API is switched off
  because browsers may not call it (no cross-origin access); arXiv works are still looked
  up through their DataCite ``10.48550`` DOIs. A replay uses the configuration unchanged, so
  it gives the command line's ``result_hash`` for the same inputs and snapshot.
* **Modes.** ``online`` (registries over :class:`~citeproof.adapters.browser.fetch.FetchTransport`),
  ``offline`` (the browser's stored cache only) and ``replay`` (a ``.cpsnap`` snapshot).
  The user store (:class:`~citeproof.adapters.browser.storage.BrowserStore`) is restored from
  and saved to the page's IndexedDB image unless the request turns it off.
* **Engines.** Style rendering needs TeX (bibtex) or pandoc, which do not exist in a browser:
  online and offline runs report them ``unavailable`` with the engine's own reason. A replay
  reuses the renderings recorded in the snapshot, as everywhere. The page ships unmodified
  copies of the TeX distribution's official ``.bst`` files (``tex_tree``), found like
  ``kpsewhich`` finds them, so the fields a style uses are known and a replay finds its
  recorded renderings by the style's exact bytes.

Results are written below the job folder: ``out/<report files>``, ``snapshot.cpsnap`` (the
run's evidence snapshot) and ``store.sqlite`` (the store image to save). The JSON answer
lists them and summarizes the run; an error answer carries the error kind, message and hint.
"""

from __future__ import annotations

import io
import json
import os
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal

from citeproof import __version__
from citeproof.adapters.browser.storage import BrowserStore
from citeproof.adapters.clock import Clock, Sleeper, SystemClock, today_utc
from citeproof.config.loader import SECRET_ENV_EMAIL
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.errors import CiteProofError, InputError, UsageError
from citeproof.model.base import canonical_dumps
from citeproof.model.enums import RenderStatus, RunMode, Severity
from citeproof.model.re2_fallback import engine_name, load_re2
from citeproof.pipeline.attention import Finding, attention, gate_line, publications
from citeproof.pipeline.folders import skipped_note, split_folder_pdfs
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.service_impl import (
    RunResult,
    load_project_config,
    project_id_for,
    report_files,
    tex_bibliography,
)
from citeproof.pipeline.wiring import ReplayInput
from citeproof.plugins import PluginSet
from citeproof.providers.transport import Transport
from citeproof.render.styles import tex_tree_locator
from citeproof.snapshot.bundle import SnapshotBundle, export_bundle, read_bundle

__all__ = [
    "INPUT_SUFFIXES",
    "MAX_INPUT_FILES",
    "REFLIST_SUFFIXES",
    "BrowserLimits",
    "JobRequest",
    "environment_info",
    "find_inputs",
    "named_lists",
    "project_root",
    "run_job",
    "run_job_json",
    "unpack_archives",
]

#: Input files of a check (the command line's list).
INPUT_SUFFIXES: Final[tuple[str, ...]] = (".aux", ".bbl", ".bcf", ".bib", ".pdf", ".tex")
#: Reference lists: read only when the request names them (``JobRequest.reference_lists``).
REFLIST_SUFFIXES: Final[tuple[str, ...]] = (".txt", ".docx", ".odt")
#: Styles a reference list may be read as (``input.reflist_style``).
READ_AS: Final[tuple[str, ...]] = ("detect", "apa", "mla", "harvard", "chicago", "ieee", "vancouver")
#: Most reference lists one request may name.
MAX_REFERENCE_LISTS: Final = 50
#: Folders never searched for inputs (the command line's list, plus the job's output folder).
_SKIP_DIRS: Final[frozenset[str]] = frozenset({"citeproof-out", "node_modules", "__pycache__", "_minted"})
#: Markers of a project folder (``.git`` is not uploaded by the page).
_PROJECT_MARKERS: Final[tuple[str, ...]] = ("citeproof.toml", ".citeproof")
MAX_INPUT_FILES: Final = 500
#: Providers a browser may not call: no cross-origin access (checked live, December 2026).
BROWSER_BLOCKED_PROVIDERS: Final[tuple[str, ...]] = ("arxiv",)
_MIB: Final = 1024 * 1024

Mode = Literal["online", "offline", "replay"]
Command = Literal["check", "verify"]


@dataclass(frozen=True, slots=True)
class BrowserLimits:
    """Limits for archives unpacked in the browser (untrusted input)."""

    max_members: int = 2000
    max_member_bytes: int = 256 * _MIB
    max_total_bytes: int = 512 * _MIB


@dataclass(frozen=True, slots=True)
class JobRequest:
    """What the page asks for (parsed from its JSON request)."""

    command: Command = "check"
    mode: Mode = "online"
    as_of: str | None = None
    strict: bool = True
    contact_email: str | None = None
    use_store: bool = True
    #: Files of the project folder to read as reference lists (relative paths).
    reference_lists: tuple[str, ...] = ()
    read_as: str = "detect"

    @classmethod
    def from_json(cls, text: str) -> JobRequest:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            raise UsageError("the request must be a JSON object")
        command = raw.get("command", "check")
        mode = raw.get("mode", "online")
        if command not in ("check", "verify"):
            raise UsageError(f"unknown analysis {command!r}: choose check or verify")
        if mode not in ("online", "offline", "replay"):
            raise UsageError(f"unknown mode {mode!r}: choose online, offline or replay")
        as_of = raw.get("as_of") or None
        email = raw.get("contact_email") or None
        if as_of is not None and not isinstance(as_of, str):
            raise UsageError("as_of must be a date written YYYY-MM-DD")
        if email is not None and (not isinstance(email, str) or "@" not in email or len(email) > 254):
            raise UsageError("the contact email must look like name@example.org")
        lists = raw.get("reference_lists") or []
        if (
            not isinstance(lists, list)
            or len(lists) > MAX_REFERENCE_LISTS
            or not all(isinstance(p, str) for p in lists)
        ):
            raise UsageError(f"reference_lists must be a list of at most {MAX_REFERENCE_LISTS} file names")
        read_as = raw.get("read_as") or "detect"
        if read_as not in READ_AS:
            raise UsageError(f"unknown reference style {read_as!r}: choose {', '.join(READ_AS)}")
        return cls(
            command=command,
            mode=mode,
            as_of=as_of,
            strict=bool(raw.get("strict", True)),
            contact_email=email,
            use_store=bool(raw.get("use_store", True)),
            reference_lists=tuple(lists),
            read_as=read_as,
        )


@dataclass
class _Progress:
    callback: Callable[[str, int, int], None] | None = None
    notes: list[str] = field(default_factory=list)

    def stage(self, name: str, done: int = 0, total: int = 0) -> None:
        if self.callback is not None:
            self.callback(name, done, total)


# ----------------------------------------------------------------------------- inputs
def _safe_member(name: str) -> PurePosixPath | None:
    """The relative path of an archive member, or ``None`` when it must be skipped."""
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(p in ("", ".", "..") for p in path.parts):
        return None
    if path.parts[0] == "__MACOSX" or any(p.startswith(".") and p != ".citeproof" for p in path.parts):
        return None
    if ":" in path.parts[0]:  # a drive letter
        return None
    return path


def unpack_archives(root: Path, limits: BrowserLimits = BrowserLimits()) -> list[str]:
    """Unpack every ``.zip`` directly inside ``root`` next to it (then remove the archive).

    Members with absolute or parent paths, hidden members and nested archives are skipped;
    the limits bound the member count and the unpacked sizes. Returns notes for the page.
    """
    notes: list[str] = []
    for archive in sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() == ".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(archive.read_bytes()))
        except zipfile.BadZipFile:
            raise InputError(f"{archive.name} is not a readable .zip archive") from None
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > limits.max_members:
                raise InputError(f"{archive.name} has more than {limits.max_members} files")
            total = 0
            skipped = 0
            for info in infos:
                rel = _safe_member(info.filename)
                if rel is None or rel.suffix.lower() == ".zip":
                    skipped += 1
                    continue
                if info.file_size > limits.max_member_bytes:
                    raise InputError(f"{archive.name}: {rel} is larger than {limits.max_member_bytes} bytes")
                with zf.open(info) as fh:
                    data = fh.read(limits.max_member_bytes + 1)
                if len(data) > limits.max_member_bytes:
                    raise InputError(f"{archive.name}: {rel} is larger than {limits.max_member_bytes} bytes")
                total += len(data)
                if total > limits.max_total_bytes:
                    raise InputError(f"{archive.name} unpacks to more than {limits.max_total_bytes} bytes")
                target = root.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        archive.unlink()
        if skipped:
            notes.append(f"{archive.name}: {skipped} hidden, unsafe or nested-archive entries were skipped.")
    return notes


def find_inputs(root: Path) -> list[Path]:
    """The input files below ``root`` (sorted), as for a folder on the command line."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if name.startswith(".") or not name.lower().endswith(INPUT_SUFFIXES):
                continue
            found.append(Path(dirpath) / name)
            if len(found) > MAX_INPUT_FILES:
                raise InputError(f"more than {MAX_INPUT_FILES} input files: give the paper's own files only")
    return sorted(found, key=lambda p: p.as_posix())


def named_lists(top: Path, names: Sequence[str]) -> list[Path]:
    """The reference lists the request names: files of ``top`` with a list suffix (a name
    that is unsafe, missing or of another kind is an input error)."""
    found: list[Path] = []
    for name in names:
        rel = _safe_member(name)
        if rel is None or rel.suffix.lower() not in REFLIST_SUFFIXES:
            raise InputError(f"{name!r} is not a reference list: name a .txt, .docx or .odt file")
        path = top.joinpath(*rel.parts)
        if not path.is_file():
            raise InputError(f"the reference list {rel.as_posix()} was not among the files")
        if path not in found:
            found.append(path)
    return found


def project_root(top: Path, files: Sequence[Path]) -> Path:
    """The project folder of the inputs (see the module docstring)."""
    if any((top / marker).exists() for marker in _PROJECT_MARKERS):
        return top
    return Path(os.path.commonpath([str(f.parent) for f in files]))


def _require_bibliography(files: Sequence[Path], root: Path) -> None:
    """``check`` needs a bibliography: refuse a ``.tex`` that cites but has none."""
    if any(f.suffix.lower() in (".bib", ".bbl", ".pdf", *REFLIST_SUFFIXES) for f in files):
        return
    for tex in (f for f in files if f.suffix.lower() == ".tex"):
        bib = tex_bibliography(tex)
        if bib.found or not bib.cites or bib.has_bibitems:
            continue
        name = tex.relative_to(root).as_posix()
        if bib.missing:
            raise InputError(
                f"{name} uses the bibliography {', '.join(bib.missing)}, but it was not among the files",
                hint="Add the .bib file (or drop the whole folder or a .zip of it).",
            )
        raise InputError(
            f"{name} cites references but names no bibliography and has no .bbl file next to it",
            hint="Add the .bib or .bbl file (or drop the whole folder or a .zip of it).",
        )


# ----------------------------------------------------------------------------- the run
def _config(root: Path, request: JobRequest) -> CiteProofConfig:
    flags: dict[str, Any] = {"report.formats": ["all"]}
    if request.read_as != "detect":
        flags["input.reflist_style"] = request.read_as
    if request.mode != "replay":
        for name in BROWSER_BLOCKED_PROVIDERS:
            flags[f"providers.{name}.enabled"] = False
    env: dict[str, str] = {}
    if request.contact_email:
        env[SECRET_ENV_EMAIL] = request.contact_email
    loaded = load_project_config(root, plugins=PluginSet(), env=env, flag_values=flags)
    return loaded.config


def _network(config: CiteProofConfig, clock: Clock) -> Transport:
    from citeproof.adapters.browser.fetch import FetchTransport

    return FetchTransport.from_config(config, clock=clock)


def run_job(
    job_dir: Path,
    request: JobRequest,
    *,
    clock: Clock | None = None,
    sleeper: Sleeper | None = None,
    network: Transport | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
    tex_tree: Path | None = None,
) -> dict[str, Any]:
    """Run one analysis over ``job_dir/project``; returns the JSON-ready answer.

    ``job_dir/snapshot-in.cpsnap`` is the snapshot of a replay and ``job_dir/store-in.sqlite``
    the saved store image (both optional); see the module docstring for the outputs.
    ``tex_tree`` is the folder of TeX distribution styles shipped with the page (``None``:
    ``kpsewhich`` of a local TeX installation).
    """
    clk: Clock = clock if clock is not None else SystemClock()
    slp: Sleeper = sleeper if sleeper is not None else SystemClock()
    progress = _Progress(on_progress)
    started = time.monotonic()
    top = job_dir / "project"
    out_dir = job_dir / "out"
    if not top.is_dir():
        raise InputError(
            "nothing was given: paste a reference list, or drop a .bib, .tex, .bbl or .pdf file, a folder "
            "or a .zip"
        )
    progress.stage("inputs")
    lists = named_lists(top, request.reference_lists)  # before archives are unpacked next to them
    progress.notes.extend(unpack_archives(top))
    files, figures = split_folder_pdfs(top, find_inputs(top))
    if figures:
        progress.notes.append(skipped_note(top, figures))
    files = sorted({*files, *lists}, key=lambda p: p.as_posix())
    if not files:
        raise InputError(
            "none of the files is an input: CiteProof reads .bib, .tex, .aux, .bcf, .bbl and .pdf files, "
            "and reference lists (.txt, .docx, .odt) chosen one by one",
            hint="Paste the reference list, or drop the paper's .bib file, its .tex sources, its .pdf, a "
            "folder or a .zip of the folder.",
        )
    root = project_root(top, files)
    if request.command == "check":
        _require_bibliography(files, root)
    paths = tuple(f.relative_to(root).as_posix() for f in files)
    config = _config(root, request)
    mode = RunMode(request.mode)

    replay: ReplayInput | None = None
    snapshot_ref: str | None = None
    if mode is RunMode.REPLAY:
        snap = job_dir / "snapshot-in.cpsnap"
        if not snap.is_file():
            raise UsageError("a replay needs a snapshot: choose a .cpsnap file")
        bundle = read_bundle(snap.read_bytes())
        replay = ReplayInput(manifest=bundle.manifest, source=bundle)
        snapshot_ref = bundle.manifest.snapshot_id
    as_of = request.as_of
    if as_of is None and mode is not RunMode.REPLAY:
        as_of = today_utc(clk)
    options = RunOptions(
        command=request.command,
        mode=mode,
        snapshot=snapshot_ref,
        strict_replay=request.strict and mode is RunMode.REPLAY,
        as_of=as_of,
        dry_run=True,
        no_store=not request.use_store,
    )

    store: BrowserStore | None = None
    if request.use_store and mode is not RunMode.REPLAY:
        image_path = job_dir / "store-in.sqlite"
        image = image_path.read_bytes() if image_path.is_file() else None
        store = BrowserStore.open(image)
    try:
        progress.stage("analysis")
        runtime = Runtime(
            clock=clk,
            sleeper=slp,
            project_root=str(root),
            plugins=PluginSet(),
            user_conn=store.conn if store is not None else None,
            network=(network if network is not None else _network(config, clk))
            if mode is RunMode.ONLINE
            else None,
            replay=replay,
            on_progress=lambda done, total: progress.stage("lookups", done, total),
            bst_locator=tex_tree_locator(tex_tree) if tex_tree is not None else None,
        )
        outcome = run_pipeline(paths, config=config, options=options, runtime=runtime)
        progress.stage("reports")
        outputs = _outputs(outcome, root, config)
        written = _write_outputs(out_dir, outputs)
        snapshot_bytes = (
            export_bundle(SnapshotBundle.from_builder(outcome.wiring.builder, outcome.snapshot))
            if replay is None
            else None
        )
        if snapshot_bytes is not None:
            (job_dir / "snapshot.cpsnap").write_bytes(snapshot_bytes)
        if store is not None:
            (job_dir / "store.sqlite").write_bytes(store.image())
    finally:
        if store is not None:
            store.close()
    return {
        "ok": True,
        "result_hash": outcome.result_hash,
        "snapshot_id": outcome.manifest.snapshot_id,
        "command": request.command,
        "mode": mode.value,
        "as_of": outcome.manifest.as_of_date,
        "inputs": list(paths),
        "outputs": written,
        "snapshot": None if snapshot_bytes is None else "snapshot.cpsnap",
        "store": None if store is None else "store.sqlite",
        "summary": summarize(outcome, config=config, root=root),
        "notes": progress.notes,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def _outputs(outcome: RunOutcome, root: Path, config: CiteProofConfig) -> dict[str, bytes]:
    if outcome.outputs:
        return dict(outcome.outputs)
    # ``verify`` has no report stage: render the report files from the finished report.
    result = _run_result(outcome, root)
    return dict(report_files(result, config, plugins=PluginSet(), write=False).outcome.outputs)


_MEDIA_TYPES: Final[dict[str, str]] = {
    ".bib": "application/x-bibtex",
    ".csv": "text/csv",
    ".diff": "text/x-diff",
    ".html": "text/html",
    ".json": "application/json",
    ".md": "text/markdown",
    ".sarif": "application/sarif+json",
}


def _write_outputs(out_dir: Path, outputs: Mapping[str, bytes]) -> list[dict[str, Any]]:
    listed: list[dict[str, Any]] = []
    for name in sorted(outputs):
        rel = PurePosixPath(name)
        if rel.is_absolute() or ".." in rel.parts:  # pragma: no cover - report names are fixed
            continue
        target = out_dir.joinpath(*rel.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(outputs[name])
        listed.append(
            {
                "name": rel.as_posix(),
                "size": len(outputs[name]),
                "media_type": _MEDIA_TYPES.get(rel.suffix.lower(), "application/octet-stream"),
            }
        )
    return listed


def _run_result(outcome: RunOutcome, root: Path) -> RunResult:
    return RunResult(
        outcome=outcome,
        project_id=project_id_for(root),
        run_id=None,
        output_dir=root / "citeproof-out",
        written=(),
        created_user_store=False,
    )


def _finding_line(f: Finding) -> dict[str, str]:
    return {"tone": f.tone, "label": f.label, "key": f.key, "detail": f.detail, "where": f.where}


def summarize(
    outcome: RunOutcome, *, config: CiteProofConfig | None = None, root: Path | None = None
) -> dict[str, Any]:
    """Counts for the page's summary line, and what the command line lists under "Needs
    attention" with its final "Passed:" or "Failed:" line, in the command line's words
    (:mod:`citeproof.pipeline.attention`). The report files hold everything else."""
    result = outcome.result
    verdicts: dict[str, int] = {}
    for v in result.verifications:
        verdicts[v.verdict.value] = verdicts.get(v.verdict.value, 0) + 1
    severities = {s.value: 0 for s in (Severity.ERROR, Severity.WARNING, Severity.INFO)}
    for issue in result.issues:
        if issue.severity.value in severities:
            severities[issue.severity.value] += 1
    unavailable = sorted(
        {f"{r.style.name}: {r.reason}" for r in result.renders if r.status is RenderStatus.UNAVAILABLE}
    )
    summary: dict[str, Any] = {
        "references": len(result.records),
        "citations": len(result.citations),
        "verdicts": dict(sorted(verdicts.items())),
        "issues": severities,
        "corrections": len(result.corrections),
        "duplicate_groups": len(result.duplicate_groups),
        "renders_unavailable": unavailable,
        "providers": list(outcome.manifest.providers_enabled),
    }
    if config is None:
        return summary
    run = _run_result(outcome, root if root is not None else Path("."))
    needs = attention(run, config)
    gate = gate_line(run, config)
    summary["publications"] = len(publications(run))
    summary["attention"] = {
        "count": needs.attention,
        "incomplete": list(needs.incomplete),
        "findings": [_finding_line(f) for f in (*needs.findings, *needs.unreadable)],
        "closer_look": [_finding_line(f) for f in needs.closer],
        "uncited": list(needs.uncited),
    }
    if not gate.text:  # the command line stops with an input error (exit status 3)
        names = ", ".join(a.path for a in outcome.manifest.inputs) or "the inputs"
        text = f"Failed: no references could be read from {names} (exit status 3)."
        summary["gate"] = {"text": text, "failed": True, "tone": "error", "exit_status": 3}
    else:
        summary["gate"] = {
            "text": gate.text,
            "failed": gate.failed,
            "tone": gate.tone,
            "exit_status": 1 if gate.failed else 0,
        }
    return summary


def environment_info() -> dict[str, Any]:
    """Versions and engines of this runtime, for the page footer and the bundle check."""
    import platform

    return {
        "citeproof": __version__,
        "python": platform.python_version(),
        "regex_engine": engine_name(load_re2()),
    }


def _error_answer(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, CiteProofError):
        return {
            "ok": False,
            "error": {"kind": exc.code, "message": str(exc), "hint": exc.hint},
        }
    return {
        "ok": False,
        "error": {
            "kind": "internal",
            "message": f"internal error ({type(exc).__name__}); please report it with its input",
            "hint": None,
        },
    }


def run_job_json(
    job_dir: str,
    request_json: str,
    on_progress: Callable[[str, int, int], None] | None = None,
    tex_tree: str | None = None,
) -> str:
    """:func:`run_job` for the worker: JSON in, JSON out, never raises."""
    try:
        request = JobRequest.from_json(request_json)
        tree = Path(tex_tree) if tex_tree else None
        answer = run_job(Path(job_dir), request, on_progress=on_progress, tex_tree=tree)
    except Exception as exc:  # every failure becomes an answer the page can show
        answer = _error_answer(exc)
    return canonical_dumps(answer).decode("utf-8")
