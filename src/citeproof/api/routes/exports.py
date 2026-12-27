"""/runs/{rid}/exports and /runs/{rid}/exports/{format}: the report files of a finished run.

Formats: ``json``, ``csv``, ``sarif``, ``html``, ``bib-corrected``, ``bib-extracted``,
``bib-review``, ``diff``, ``migration-map``, ``suggestions``, ``duplicates`` and ``reflist``
(the corrected, annotated and ``.bib`` forms of a pasted or ``.txt``/``.docx`` reference list). The files are
produced from the stored report by the same report stage as ``citeproof check --format``, so
they are byte-identical to the files of the command line for the same run.

* ``GET /runs/{rid}/exports`` lists the formats and the files each one produces.
* ``GET /runs/{rid}/exports/{format}`` downloads the format's main file (``report.json`` for
  ``json``, ``report.sarif`` for ``sarif``, ``changes.diff`` for ``diff``, ...). ``?file=``
  picks another file of the format, and ``?archive=true`` (or a format with several files and
  no main file, such as ``csv``) gives every file of the format in one ZIP archive. Archives
  are deterministic: no timestamps, sorted names.

Notes:

* ``bib-corrected`` and ``diff`` need the bytes of the run's inputs. They are read from the
  project folder and checked against the content hashes the run recorded; when an input was
  changed since the run, the answer is ``409`` (start a new run).
* ``evidence.json`` (part of ``json``) lists the evidence records the report cites, read from
  the local evidence store. Runs replayed from an imported snapshot store no evidence, so for
  them ``evidence.json`` is not available (``404``, and archives leave it out and say so in the
  ``X-CiteProof-Omitted`` header).
* Approved corrections are written into the corrected copies; corrections that qualify for
  automatic application are applied as well, exactly as in a run's own report files. The input
  files are never changed.
* ``?decisions=current`` (``bib-corrected``, ``diff`` and ``bib-review`` only) uses the decisions
  stored in the project now instead of the ones the run recorded, so that a correction approved
  after the run (one by one, or with "Accept all safe fixes") is in the download without a new
  run. The diff header then names the stored decisions (``approvals_sha256``). Without it the
  files are those of the run (``decisions=run``, the default).
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator, Mapping
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from citeproof.adapters.fs.inputs import read_input
from citeproof.api.app import ApiSettings, get_services, get_settings, json_response
from citeproof.api.routes.snapshots import user_store
from citeproof.api.routes.suppressions import project_config, project_of_run
from citeproof.config.models import RunOptions
from citeproof.errors import InputError, IntegrityError, UsageError
from citeproof.model.base import CPModel, export_jsonable, sha256_hex
from citeproof.model.enums import InputFormat, RunMode
from citeproof.model.evidence import Evidence
from citeproof.model.manifest import Report
from citeproof.pipeline.admin import check_registry
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.service_impl import LocalServices, NotFoundError
from citeproof.pipeline.stages import report as report_stage
from citeproof.pipeline.wiring import load_relevance_table
from citeproof.report.bib_exports import bibliography_inputs, corrected_name, with_decisions
from citeproof.report.reflist_exports import CSV_FILE, JSON_FILE, reference_lists
from citeproof.report.reflist_exports import list_file_names as reflist_file_names

__all__ = ["EXPORT_FORMATS", "MAIN_FILE", "ExportFormat", "ExportList", "router", "zip_archive"]

router = APIRouter(tags=["exports"])

#: Formats served by ``/runs/{rid}/exports/{format}``.
EXPORT_FORMATS: Final[tuple[str, ...]] = report_stage.FORMATS
#: The file downloaded for a format when neither ``file`` nor ``archive`` is given.
MAIN_FILE: Final[Mapping[str, str]] = {
    "json": "report.json",
    "sarif": "report.sarif",
    "html": "report.html",
    "bib-extracted": "extracted.bib",
    "bib-review": "review-required.bib",
    "diff": report_stage.DIFF_FILE,
    "migration-map": "migration-map.json",
    "suggestions": "suggestions.json",
    "duplicates": "duplicates.json",
    "reflist": "references.corrected.txt",
}
_SOURCE_FORMATS: Final = frozenset({"bib-corrected", "diff"})
#: Formats that can be produced with the decisions stored now (``?decisions=current``).
_DECISION_FORMATS: Final = frozenset({"bib-corrected", "diff", "bib-review"})
_DECISIONS: Final = ("run", "current")
_EVIDENCE_FILE: Final = "evidence.json"
_MEDIA: Final[Mapping[str, str]] = {
    ".json": "application/json",
    ".sarif": "application/sarif+json",
    ".html": "text/html; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".bib": "application/x-bibtex; charset=utf-8",
    ".diff": "text/x-diff; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}
_ZIP_DATE: Final = (1980, 1, 1, 0, 0, 0)


class ExportFormat(CPModel):
    format: str
    files: tuple[str, ...]
    main_file: str | None = None
    available: bool = True
    reason: str | None = None


class ExportList(CPModel):
    run_id: str
    formats: tuple[ExportFormat, ...]


def zip_archive(files: Mapping[str, bytes]) -> bytes:
    """A deterministic ZIP archive (stored, fixed timestamps and permissions, sorted names)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name])
    return buf.getvalue()


def _evidence_ids(value: Any) -> Iterator[str]:
    """Every evidence id the exported report cites."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "evidence_id" and isinstance(item, str):
                yield item
            elif key == "evidence_ids" and isinstance(item, list):
                yield from (i for i in item if isinstance(i, str))
            else:
                yield from _evidence_ids(item)
    elif isinstance(value, list):
        for item in value:
            yield from _evidence_ids(item)


def _evidence(services: LocalServices, report: Report) -> tuple[tuple[Evidence, ...], tuple[str, ...]]:
    """The cited evidence found in the local store, and the ids that are missing."""
    wanted = sorted(set(_evidence_ids(export_jsonable(report))))
    if not wanted:
        return (), ()
    path = services.env.user_store
    if path is None or not path.is_file():
        return (), tuple(wanted)
    found: list[Evidence] = []
    missing: list[str] = []
    with user_store(services) as store:
        for evidence_id in wanted:
            ev = store.evidence(evidence_id)
            if ev is None:
                missing.append(evidence_id)
            else:
                found.append(ev)
    return tuple(found), tuple(missing)


def _sources(services: LocalServices, project_id: str, run_id: str, report: Report) -> dict[str, bytes]:
    """The bytes of the run's ``.bib`` and LaTeX inputs, checked against the recorded hashes."""
    root = services.registry.root(project_id)
    wanted = {a.artifact_id: a for a in bibliography_inputs(report)}
    wanted.update({a.artifact_id: a for a in report.manifest.inputs if a.format is InputFormat.LATEX})
    out: dict[str, bytes] = {}
    for artifact in sorted(wanted.values(), key=lambda a: (a.path, a.artifact_id)):
        try:
            raw = read_input(root, artifact.path, services.env.input_limits)
        except InputError:
            raise IntegrityError(
                f"{artifact.path} is no longer in the project folder, so the corrected copies of run "
                f"{run_id} cannot be produced: start a new run"
            ) from None
        if sha256_hex(raw.data) != artifact.artifact_id:
            raise IntegrityError(
                f"{artifact.path} changed after run {run_id}: start a new run to export corrected copies "
                "and the diff"
            )
        out[artifact.artifact_id] = raw.data
    return out


def _render(
    services: LocalServices, settings: ApiSettings, run_id: str, fmt: str, *, current: bool = False
) -> tuple[dict[str, bytes], tuple[str, ...]]:
    """``(file name -> bytes, omitted file names)`` of one format; ``current`` uses the
    decisions stored in the project now."""
    project_id = project_of_run(services, run_id)
    report = services.runs.report(run_id)
    if current:
        stored = {cid: state for cid, (state, _) in services.approvals.decisions(project_id).items()}
        report = with_decisions(report, stored)
    config = project_config(services, settings, project_id)
    sources = _sources(services, project_id, run_id, report) if fmt in _SOURCE_FORMATS else {}
    evidence: tuple[Evidence, ...] = ()
    missing: tuple[str, ...] = ()
    if fmt == "json":
        evidence, missing = _evidence(services, report)
    ctx = RunContext(
        config=config,
        options=RunOptions(command=report.manifest.command, mode=RunMode.OFFLINE, dry_run=True),
        as_of_date=report.manifest.as_of_date,
        checks=check_registry(services.env.plugins),
        plugins=services.env.plugins,
        relevance=load_relevance_table(),
    )
    outputs = report_stage.run(
        ctx,
        report_stage.ReportIn(
            report,
            (fmt,),
            sources=sources,
            evidence=evidence,
            merge_probable=config.duplicates.merge_probable,
        ),
    ).outputs
    omitted: tuple[str, ...] = ()
    if missing:
        outputs.pop(_EVIDENCE_FILE, None)
        omitted = (_EVIDENCE_FILE,)
    return outputs, omitted


def _format(value: str) -> str:
    name = value.strip().lower()
    if name not in EXPORT_FORMATS:
        raise NotFoundError(f"unknown export format {value!r} (use one of: {', '.join(EXPORT_FORMATS)})")
    return name


def _media_type(name: str) -> str:
    dot = name.rfind(".")
    return _MEDIA.get(name[dot:] if dot != -1 else "", "application/octet-stream")


def _attachment(data: bytes, name: str, media_type: str, extra: Mapping[str, str] | None = None) -> Response:
    base = name.rsplit("/", 1)[-1]
    safe = "".join(c if c.isascii() and (c.isalnum() or c in "._-") else "_" for c in base) or "export"
    headers = {"Content-Disposition": f'attachment; filename="{safe}"', **(extra or {})}
    return Response(data, media_type=media_type, headers=headers)


@router.get("/runs/{run_id}/exports")
def list_exports(run_id: str, services: Annotated[LocalServices, Depends(get_services)]) -> Response:
    """The export formats of a run and the files each one produces."""
    report = services.runs.report(run_id)
    bibs = tuple(sorted(corrected_name(a.path) for a in bibliography_inputs(report)))
    formats = []
    lists = reflist_file_names(reference_lists(report))
    listed = tuple(
        sorted({name for names in lists for name in names} | ({JSON_FILE, CSV_FILE} if lists else set()))
    )
    for fmt in EXPORT_FORMATS:
        if fmt == "bib-corrected":
            files, reason = bibs, "the run has no .bib input"
        elif fmt == "reflist":
            files, reason = listed, "the run read no pasted or .txt/.docx/.odt reference list"
        else:
            files, reason = tuple(sorted(report_stage.FORMAT_FILES[fmt])), "the run has no .bib input"
        main = MAIN_FILE.get(fmt) if fmt != "reflist" or len(lists) == 1 else None
        formats.append(
            ExportFormat(
                format=fmt,
                files=files,
                main_file=main or (files[0] if len(files) == 1 else None),
                available=bool(files),
                reason=None if files else reason,
            )
        )
    return json_response(ExportList(run_id=run_id, formats=tuple(formats)))


@router.get("/runs/{run_id}/exports/{export_format}")
def get_export(
    run_id: str,
    export_format: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    file: Annotated[str | None, Query(max_length=300, description="One file of the format.")] = None,
    archive: bool = False,
    decisions: Annotated[
        str,
        Query(
            max_length=20,
            description="'run' (the decisions the run recorded) or 'current' (the decisions stored now).",
        ),
    ] = "run",
) -> Response:
    """One export format of a run, as a file or a ZIP archive."""
    fmt = _format(export_format)
    if file is not None and archive:
        raise UsageError("give either file or archive=true, not both")
    which = decisions.strip().lower()
    if which not in _DECISIONS:
        raise UsageError(f"decisions must be 'run' or 'current', not {decisions!r}")
    if which == "current" and fmt not in _DECISION_FORMATS:
        raise UsageError(
            f"decisions=current applies to {', '.join(sorted(_DECISION_FORMATS))} only, not to {fmt}"
        )
    outputs, omitted = _render(services, settings, run_id, fmt, current=which == "current")
    if file is not None:
        name = file.strip()
        if name in omitted:
            raise NotFoundError(
                f"{name} is not available for run {run_id}: its evidence is not in the local evidence store "
                "(runs replayed from an imported snapshot store none)"
            )
        if name not in outputs:
            raise NotFoundError(
                f"format {fmt} of run {run_id} has no file {name!r} "
                f"(files: {', '.join(sorted(outputs)) or 'none'})"
            )
        return _attachment(outputs[name], name, _media_type(name))
    main = MAIN_FILE.get(fmt)
    if not archive and main is not None and main in outputs:
        return _attachment(outputs[main], main, _media_type(main))
    if not archive and len(outputs) == 1:
        (name,) = outputs
        return _attachment(outputs[name], name, _media_type(name))
    if not outputs:
        raise NotFoundError(f"format {fmt} produces no file for run {run_id}")
    extra = {"X-CiteProof-Omitted": ",".join(omitted)} if omitted else None
    return _attachment(zip_archive(outputs), f"{run_id}-{fmt}.zip", "application/zip", extra)
