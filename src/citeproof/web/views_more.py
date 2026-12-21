"""The further pages of the web UI: citations, style, statistics, rules, suppressions and
baseline, snapshots and settings.

Pages of a finished run (plain ``GET`` pages that work without JavaScript):

* ``/runs/{rid}/citations``: every citation found in the manuscript in document order, with
  its file, line or PDF page, what it cites and whether it resolves to a reference, plus the
  coverage of the bibliography (entries never cited, cited keys without an entry).
* ``/runs/{rid}/style``: the style renderings and, for every reference printed in the
  manuscript, the text expected from the bibliography entry next to the text read from the
  manuscript, with the differing tokens marked.
* ``/runs/{rid}/stats``: every metric with its formal definition, numerator and denominator,
  for the original entries and for the unique publications side by side. Values are exact
  counts and ratios; there are no weighted scores.

Pages of the server and its projects:

* ``/rules``: the rule catalogue with search and filters. With a project chosen it is also the
  rule configuration of that project (rule on or off, severity override), saved through the
  services into the project state and applied to every later run. ``/rules/{id}`` shows one
  rule in full, including the parameters of its checks; a rule pack can be validated on the
  catalogue page.
* ``/projects/{pid}/suppressions``: suppressions (each with a mandatory justification), the
  baselines of the project and the comparison of a run with a baseline.
* ``/snapshots``: the evidence snapshots of the local store, with export and import.
* ``/settings``: the contact email, the registries used, their API keys, offline mode and the
  identifier types that may be sent, written to the user configuration file. Secret values are
  write-only: the page says whether one is set and never shows it.

Every page reads and changes data only through the application services
(:mod:`citeproof.pipeline.service_impl` and :mod:`citeproof.pipeline.project_admin`).
State-changing forms carry a CSRF token and redirect back with a fixed notice.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from citeproof.errors import CiteProofError, InputError, IntegrityError, SnapshotError, UsageError
from citeproof.model.citation import CitationOccurrence
from citeproof.model.enums import (
    BaselineState,
    IdentifierType,
    InputRole,
    RuleCategory,
    Severity,
    SuppressionStatus,
)
from citeproof.model.issue import Issue
from citeproof.model.metrics import MetricDefinition, MetricValue
from citeproof.model.record import BibRecord
from citeproof.model.render import StyleComparison, TokenOp
from citeproof.model.rules import Rule
from citeproof.pipeline.admin import CatalogueRule, RuleCatalogue
from citeproof.pipeline.project_admin import (
    BASELINE_STATES,
    AdminServices,
    Comparison,
    ProviderUpdate,
    RuleConfigChange,
    RuleConfigError,
    RuleConfigState,
    SettingsError,
    SettingsUpdate,
)
from citeproof.report.html_report import RecordRef, format_location, record_label
from citeproof.web.filters import record_url, run_url
from citeproof.web.views import (
    LoadedRun,
    NavItem,
    has_page,
    load_run,
    printed_copy_ids,
    render_page,
    require_csrf,
    require_form_cookie,
    run_nav,
    services_of,
)

__all__ = ["DONE_NOTICES", "router"]

router = APIRouter(include_in_schema=False)

#: Fixed messages shown after a redirect (``?done=<code>``); nothing else is ever echoed.
DONE_NOTICES: Final[Mapping[str, tuple[str, str]]] = {
    "rule-config": ("verified", "Rule configuration saved. It applies to the next run of the project."),
    "suppression-added": ("verified", "Suppression added. The next run applies it."),
    "suppression-removed": ("neutral", "Suppression removed. The next run reports the finding again."),
    "baseline-set": ("verified", "Baseline taken from the run. Later runs mark only new findings as new."),
    "baseline-cleared": ("neutral", "The project no longer uses a baseline."),
    "snapshot-imported": ("verified", "Snapshot imported into the local evidence store."),
    "snapshot-removed": ("neutral", "The damaged snapshot record was removed."),
    "settings-saved": ("verified", "Settings saved. They apply to checks started from now on."),
}

_MIB: Final = 1024 * 1024
_CHUNK: Final = 1024 * 1024
_MAX_FIELDS: Final = 4000
_MAX_PACK_BYTES: Final = 1024 * 1024
_SEVERITY_CHOICES: Final = ("error", "warning", "info", "off")
_STATUS_CHOICES: Final = (
    ("accepted", "Accepted"),
    ("under-review", "Under review"),
    ("rejected", "Rejected"),
)
_STATUS_LABEL: Final = {
    SuppressionStatus.ACCEPTED: "Accepted",
    SuppressionStatus.UNDER_REVIEW: "Under review",
    SuppressionStatus.REJECTED: "Rejected",
}
_BASELINE_LABEL: Final = {
    BaselineState.NEW: "New",
    BaselineState.UPDATED: "Updated",
    BaselineState.UNCHANGED: "Unchanged",
    BaselineState.ABSENT: "Absent (fixed)",
}
_BASELINE_TONE: Final = {
    BaselineState.NEW: "warning",
    BaselineState.UPDATED: "info",
    BaselineState.UNCHANGED: "neutral",
    BaselineState.ABSENT: "verified",
}
_IDENTIFIER_LABEL: Final = {
    IdentifierType.DOI: "DOI",
    IdentifierType.ARXIV: "arXiv id",
    IdentifierType.ISBN: "ISBN",
    IdentifierType.ISSN: "ISSN",
    IdentifierType.PMID: "PubMed id (PMID)",
    IdentifierType.PMCID: "PubMed Central id (PMCID)",
    IdentifierType.DBLP: "DBLP key",
    IdentifierType.OPENALEX: "OpenAlex id",
    IdentifierType.S2: "Semantic Scholar paper id",
    IdentifierType.S2_CORPUS: "Semantic Scholar corpus id",
}
_FIELD_LABEL: Final = {"title": "title", "author_surnames": "author surnames (up to 10)", "year": "year"}
_SID: Final = re.compile(r"^[0-9a-f]{16}$")
_PROVIDER: Final = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_UNCITED: Final = "CP-COV-002"
_ERROR_LINE: Final = re.compile(
    r"^(?P<file>.*?):(?P<line>[0-9]+):(?P<column>[0-9]+): (?P<rest>.*)$", re.DOTALL
)


# ----------------------------------------------------------------------------- helpers
def _admin(request: Request) -> AdminServices:
    settings = request.app.state.settings
    return AdminServices(services_of(request), env=getattr(settings, "env", None))


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


def _done(request: Request) -> tuple[tuple[str, str], ...]:
    code = request.query_params.get("done", "")
    return (DONE_NOTICES[code],) if code in DONE_NOTICES else ()


def _project_href(project_id: str) -> str:
    return f"/projects/{quote(project_id, safe='')}"


async def _read_form(request: Request, *, max_files: int = 0) -> FormData:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ("multipart/form-data", "application/x-www-form-urlencoded"):
        raise UsageError("send the form as multipart/form-data")
    require_form_cookie(request)
    return await request.form(max_files=max_files, max_fields=_MAX_FIELDS)


def _text(form: FormData | Mapping[str, Any], name: str, limit: int = 300) -> str:
    value = form.get(name)
    return value.strip()[:limit] if isinstance(value, str) else ""


def _query(request: Request, name: str, limit: int = 200) -> str:
    return request.query_params.get(name, "").strip()[:limit]


def _message(exc: Exception) -> str:
    text = str(exc) or str(getattr(exc, "code", "error"))
    if text[:1].islower():
        text = text[0].upper() + text[1:]
    return text if text.endswith((".", "?", "!", ":")) else text + "."


def _status_of(exc: Exception) -> int:
    if isinstance(exc, CiteProofError) and exc.code == "not_found":
        return 404
    if isinstance(exc, (SnapshotError, IntegrityError)):
        return 409
    if isinstance(exc, InputError):
        return 422
    return 400


def _finished(request: Request, run_id: str) -> LoadedRun | Response:
    loaded = load_run(services_of(request), run_id)
    if isinstance(loaded, LoadedRun):
        return loaded
    return _see_other(f"{run_url(run_id)}/progress")


def _ref(record: BibRecord | None, run_id: str) -> RecordRef | None:
    if record is None:
        return None
    label = record_label(record)
    return RecordRef(label.label, record_url(record.record_id, run_id), label.secondary, label.mono)


def _projects(request: Request) -> tuple[tuple[str, str], ...]:
    infos = services_of(request).projects.projects()
    return tuple(sorted(((p.project_id, p.name) for p in infos), key=lambda p: (p[1].casefold(), p[1], p[0])))


# ============================================================================= citations
@dataclass(frozen=True, slots=True)
class CitationRow:
    number: int
    citation: CitationOccurrence
    file: str
    position: str
    page: str
    cited: tuple[str, ...]
    targets: tuple[RecordRef, ...]
    status: str
    missing: tuple[str, ...]

    @property
    def cites_keys(self) -> bool:
        """True when ``cited`` holds citation keys (monospace), False for printed labels."""
        return bool(self.citation.keys)


_VIA_LABEL: Final = {
    "latex_command": "LaTeX command",
    "aux": ".aux file",
    "bcf": ".bcf file",
    "hyperref_link": "PDF link",
    "pdf_text": "PDF text",
}
_CITATION_STATUS: Final = {
    "resolved": ("neutral", "Resolved"),
    "partial": ("warning", "Partly resolved"),
    "unresolved": ("warning", "Unresolved"),
}


def _page_of(c: CitationOccurrence) -> str:
    loc = c.location
    if loc.pdf_page is None:
        return ""
    if loc.page_label and loc.page_label != str(loc.pdf_page):
        return f"{loc.pdf_page} (printed {loc.page_label})"
    return str(loc.pdf_page)


def _position_of(c: CitationOccurrence) -> str:
    loc = c.location
    if loc.line is None:
        return ""
    return f"line {loc.line}" + (f", column {loc.column}" if loc.column is not None else "")


def _citation_rows(loaded: LoadedRun) -> tuple[CitationRow, ...]:
    result = loaded.report.result
    by_id = {r.record_id: r for r in result.records}
    keys = {r.key.casefold() for r in result.records if r.key}
    rows: list[CitationRow] = []
    printed = printed_copy_ids(loaded.view)
    for n, c in enumerate(result.citations, start=1):
        # a key resolves to the .bib entry and to its printed copy (.bbl item): name it once
        resolved = [rid for rid in dict.fromkeys(c.resolved_record_ids) if rid not in printed]
        targets = tuple(
            ref
            for rid in (resolved or list(dict.fromkeys(c.resolved_record_ids)))
            if (ref := _ref(by_id.get(rid), loaded.run_id)) is not None
        )
        missing = tuple(k for k in c.keys if k.casefold() not in keys)
        if not c.resolved_record_ids:
            status = "unresolved"
        elif missing:
            status = "partial"
        else:
            status = "resolved"
        rows.append(
            CitationRow(
                number=n,
                citation=c,
                file=c.location.path or "",
                position=_position_of(c),
                page=_page_of(c),
                cited=c.keys or c.labels,
                targets=targets,
                status=status,
                missing=missing,
            )
        )
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class CitationFilter:
    q: str = ""
    status: str = ""
    via: str = ""

    @property
    def active(self) -> bool:
        return bool(self.q or self.status or self.via)

    def matches(self, row: CitationRow) -> bool:
        if self.status and row.status != self.status:
            return False
        if self.via and row.citation.via.value != self.via:
            return False
        if self.q:
            hay = " ".join(
                (*row.cited, row.file, row.citation.command or "", *(t.label for t in row.targets))
            )
            if self.q.casefold() not in hay.casefold():
                return False
        return True


def _coverage(loaded: LoadedRun, rows: Sequence[CitationRow]) -> dict[str, Any]:
    result = loaded.report.result
    inputs = loaded.report.manifest.inputs
    has_manuscript = bool(result.citations) or any(a.role is InputRole.MANUSCRIPT for a in inputs)
    cited_ids = {rid for c in result.citations for rid in c.resolved_record_ids}
    by_id = {r.record_id: r for r in result.records}
    uncited_ids = {
        i.record_id
        for i in result.issues
        if i.rule_id == _UNCITED and i.record_id is not None and i.record_id in by_id
    }
    uncited = tuple(
        ref
        for rid in sorted(uncited_ids, key=lambda r: (by_id[r].key or "", r))
        if (ref := _ref(by_id[rid], loaded.run_id)) is not None
    )
    missing: dict[str, int] = {}
    for row in rows:
        for key in row.missing:
            missing[key] = missing.get(key, 0) + 1
    printed = printed_copy_ids(loaded.view)
    listed = [r for r in result.records if r.key and r.record_id not in printed]
    return {
        "has_manuscript": has_manuscript,
        "listed": len(listed),
        "cited": sum(1 for r in listed if r.record_id in cited_ids),
        "uncited": uncited,
        "missing": tuple(sorted(missing.items(), key=lambda kv: (kv[0].casefold(), kv[0]))),
    }


def _citations_page(request: Request, run_id: str) -> Response:
    loaded = _finished(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    rows = _citation_rows(loaded)
    status = _query(request, "status", 20)
    via = _query(request, "via", 40)
    flt = CitationFilter(
        q=_query(request, "q"),
        status=status if status in _CITATION_STATUS else "",
        via=via if via in _VIA_LABEL else "",
    )
    shown = tuple(r for r in rows if flt.matches(r))
    statuses = tuple(
        (code, label, sum(1 for r in rows if r.status == code))
        for code, (_, label) in _CITATION_STATUS.items()
    )
    return render_page(
        request,
        "pages/citations.html.j2",
        {
            "run": loaded,
            "rows": shown,
            "total": len(rows),
            "flt": flt,
            "vias": tuple(sorted({r.citation.via.value for r in rows})),
            "statuses": statuses,
            "status_tone": {k: v[0] for k, v in _CITATION_STATUS.items()},
            "status_label": {k: v[1] for k, v in _CITATION_STATUS.items()},
            "coverage": _coverage(loaded, rows),
            "has_pages": any(r.page for r in rows),
            "has_lines": any(r.position for r in rows),
            "via_label": _VIA_LABEL,
        },
        title=f"Citations of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/citations", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Citations", f"{run_url(run_id)}/citations")),
    )


@router.get("/runs/{run_id}/citations", response_class=HTMLResponse)
async def citations_page(request: Request, run_id: str) -> Response:
    """The citations of a run with their pages and whether they resolve."""
    return await run_in_threadpool(_citations_page, request, run_id)


# ============================================================================= style
@dataclass(frozen=True, slots=True)
class SideToken:
    text: str
    changed: bool


@dataclass(frozen=True, slots=True)
class StyleRow:
    number: int
    comparison: StyleComparison
    expected_ref: RecordRef | None
    actual_ref: RecordRef | None
    expected_tokens: tuple[SideToken, ...]
    actual_tokens: tuple[SideToken, ...]
    changes: int
    actual_location: str
    issues: tuple[Issue, ...]

    @property
    def identical(self) -> bool:
        return self.changes == 0


def side_tokens(
    ops: Sequence[TokenOp], expected: str, actual: str
) -> tuple[tuple[SideToken, ...], tuple[SideToken, ...], int]:
    """The expected and the actual text as tokens, each side marking the tokens that only it
    has, and the number of differing spans."""
    if not ops:
        left_only = (SideToken(expected, False),) if expected else ()
        right_only = (SideToken(actual, False),) if actual else ()
        return left_only, right_only, 0 if expected == actual else 1
    left: list[SideToken] = []
    right: list[SideToken] = []
    changes = 0
    for op in ops:
        if op.op == "equal":
            left.append(SideToken(op.expected, False))
            right.append(SideToken(op.actual or op.expected, False))
            continue
        changes += 1
        if op.op in ("replace", "delete") and op.expected:
            left.append(SideToken(op.expected, True))
        if op.op in ("replace", "insert") and op.actual:
            right.append(SideToken(op.actual, True))
    return tuple(left), tuple(right), changes


def _style_page(request: Request, run_id: str) -> Response:
    loaded = _finished(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    result = loaded.report.result
    by_id = {r.record_id: r for r in result.records}
    style_issues: dict[str, list[Issue]] = {}
    for issue in result.issues:
        if issue.record_id is None or issue.severity is Severity.OFF:
            continue
        if issue.category is RuleCategory.STYLE:
            style_issues.setdefault(issue.record_id, []).append(issue)
    rows: list[StyleRow] = []
    for n, c in enumerate(result.style_comparisons, start=1):
        left, right, changes = side_tokens(c.ops, c.expected, c.actual)
        actual = by_id.get(c.actual_record_id)
        rows.append(
            StyleRow(
                number=n,
                comparison=c,
                expected_ref=_ref(by_id.get(c.expected_record_id), run_id),
                actual_ref=_ref(actual, run_id),
                expected_tokens=left,
                actual_tokens=right,
                changes=changes,
                actual_location=format_location(actual.location) if actual is not None else "",
                issues=(
                    *style_issues.get(c.expected_record_id, ()),
                    *style_issues.get(c.actual_record_id, ()),
                ),
            )
        )

    # in the order of the printed reference list
    def list_order(row: StyleRow) -> tuple[str, int, int, int, int]:
        rec = by_id.get(row.comparison.actual_record_id)
        loc = rec.location if rec is not None else None
        return (
            (loc.path or "") if loc is not None else "",
            (loc.pdf_page or 0) if loc is not None else 0,
            (loc.line or 0) if loc is not None else 0,
            (loc.column or 0) if loc is not None else 0,
            row.number,
        )

    rows.sort(key=list_order)
    show = _query(request, "show", 20)
    show = show if show in ("all", "different", "identical") else "all"
    q = _query(request, "q")
    shown = tuple(
        r
        for r in rows
        if (show == "all" or (show == "different") != r.identical)
        and (
            not q
            or q.casefold()
            in f"{r.comparison.key or ''} {r.comparison.expected} {r.comparison.actual}".casefold()
        )
    )
    return render_page(
        request,
        "pages/style.html.j2",
        {
            "run": loaded,
            "renders": result.renders,
            "rows": shown,
            "total": len(rows),
            "different": sum(1 for r in rows if not r.identical),
            "show": show,
            "q": q,
            "ran": "render" in loaded.view.stages,
            "style_issue_count": sum(len(v) for v in style_issues.values()),
            "issues_href": f"{run_url(run_id)}/issues" if has_page(request, "/runs/{}/issues") else None,
        },
        title=f"Style of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/style", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Style", f"{run_url(run_id)}/style")),
    )


@router.get("/runs/{run_id}/style", response_class=HTMLResponse)
async def style_page(request: Request, run_id: str) -> Response:
    """Expected and printed references side by side with a token-level diff."""
    return await run_in_threadpool(_style_page, request, run_id)


# ============================================================================= statistics
@dataclass(frozen=True, slots=True)
class StratumRow:
    stratum: str
    original: MetricValue | None
    unique: MetricValue | None


@dataclass(frozen=True, slots=True)
class BucketRow:
    bucket: str
    original: int | None
    unique: int | None


@dataclass(frozen=True, slots=True)
class MetricBlock:
    definition: MetricDefinition
    anchor: str
    total_original: MetricValue | None
    total_unique: MetricValue | None
    strata: tuple[StratumRow, ...]
    buckets: tuple[BucketRow, ...]
    computed: bool

    @property
    def populations(self) -> tuple[str, ...]:
        return tuple(p.value for p in self.definition.populations)


def _metric_total(metrics: Sequence[MetricValue], key: str, fallback: int) -> int:
    """The unstratified numerator of the count metric ``key``, or ``fallback`` when it was not computed."""
    for m in metrics:
        if m.key == key and m.stratum == "":
            return m.numerator
    return fallback


def metric_blocks(
    definitions: Sequence[MetricDefinition], metrics: Sequence[MetricValue]
) -> tuple[MetricBlock, ...]:
    """One block per metric definition (sorted by key) with its values of both populations."""
    by_key: dict[str, list[MetricValue]] = {}
    for m in metrics:
        by_key.setdefault(m.key, []).append(m)
    blocks: list[MetricBlock] = []
    for d in definitions:
        values = by_key.get(d.key, [])
        table = {(m.stratum, m.population.value): m for m in values}
        strata = tuple(
            StratumRow(s, table.get((s, "original_entries")), table.get((s, "unique_publications")))
            for s in sorted({m.stratum for m in values if m.stratum})
        )
        total_o = table.get(("", "original_entries"))
        total_u = table.get(("", "unique_publications"))
        buckets: list[BucketRow] = []
        if d.kind == "distribution":
            present = [m for m in (total_o, total_u) if m is not None]
            names = sorted(
                {b for m in present for b in m.breakdown},
                key=lambda b: (-max((m.breakdown.get(b, 0) for m in present), default=0), b),
            )
            buckets = [
                BucketRow(
                    b,
                    total_o.breakdown.get(b, 0) if total_o is not None else None,
                    total_u.breakdown.get(b, 0) if total_u is not None else None,
                )
                for b in names
            ]
        blocks.append(
            MetricBlock(
                definition=d,
                anchor=f"metric-{d.key}",
                total_original=total_o,
                total_unique=total_u,
                strata=strata,
                buckets=tuple(buckets),
                computed=bool(values),
            )
        )
    return tuple(blocks)


def _stats_page(request: Request, run_id: str) -> Response:
    loaded = _finished(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    metrics = loaded.report.result.metrics
    blocks = metric_blocks(_admin(request).metric_definitions(), metrics)
    view = loaded.view
    return render_page(
        request,
        "pages/statistics.html.j2",
        {
            "run": loaded,
            "blocks": blocks,
            "ran": "stats" in view.stages,
            "computed": sum(1 for b in blocks if b.computed),
            "records": _metric_total(metrics, "bibliography_size", len(loaded.report.result.records)),
            "publications": _metric_total(metrics, "unique_publications", len(view.publications)),
            "values": len(loaded.report.result.metrics),
            "listed": len(view.publications),
            "dup_groups": len(loaded.report.result.duplicate_groups),
        },
        title=f"Statistics of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/stats", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Statistics", f"{run_url(run_id)}/stats")),
    )


@router.get("/runs/{run_id}/stats", response_class=HTMLResponse)
async def stats_page(request: Request, run_id: str) -> Response:
    """Every metric with its definition, numerator and denominator, per population."""
    return await run_in_threadpool(_stats_page, request, run_id)


# ============================================================================= rules
@dataclass(frozen=True, slots=True)
class RuleRow:
    entry: CatalogueRule
    stored_severity: str
    file_severity: Severity
    enabled: bool
    configured: bool
    error: str | None

    @property
    def rule(self) -> Rule:
        return self.entry.rule


@dataclass(frozen=True, slots=True)
class RuleFilter:
    q: str = ""
    category: str = ""
    severity: str = ""
    state: str = ""

    @property
    def active(self) -> bool:
        return bool(self.q or self.category or self.severity or self.state)

    def matches(self, row: RuleRow) -> bool:
        rule = row.rule
        if self.category and rule.category.value != self.category:
            return False
        if self.severity and row.entry.effective_severity.value != self.severity:
            return False
        if self.state == "on" and not row.entry.active:
            return False
        if self.state == "off" and row.entry.active:
            return False
        if self.state == "configured" and not row.configured:
            return False
        if self.q:
            hay = f"{rule.id}\n{rule.name}\n{rule.description}\n{' '.join(rule.tags)}"
            if self.q.casefold() not in hay.casefold():
                return False
        return True


def _rule_filter(request: Request) -> RuleFilter:
    category = _query(request, "category", 40)
    severity = _query(request, "severity", 10)
    state = _query(request, "state", 20)
    return RuleFilter(
        q=_query(request, "q"),
        category=category if category in {c.value for c in RuleCategory} else "",
        severity=severity if severity in _SEVERITY_CHOICES else "",
        state=state if state in ("on", "off", "configured") else "",
    )


def _rule_rows(
    catalogue: RuleCatalogue,
    state: RuleConfigState | None,
    errors: Mapping[str, str],
    submitted: Mapping[str, tuple[str, bool]] | None = None,
) -> tuple[RuleRow, ...]:
    rows: list[RuleRow] = []
    for entry in catalogue.rules:
        rid = entry.rule.id
        stored = state.entry(rid) if state is not None else None
        file_severity = entry.rule.severity
        if state is not None:
            file_severity = state.file_overrides.get(rid, entry.rule.severity)
        severity = stored.severity.value if stored is not None and stored.severity is not None else ""
        enabled = not entry.disabled
        if submitted is not None and rid in submitted:
            severity, enabled = submitted[rid]
        rows.append(
            RuleRow(
                entry=entry,
                stored_severity=severity,
                file_severity=file_severity,
                enabled=enabled,
                configured=stored is not None,
                error=errors.get(rid),
            )
        )
    return tuple(rows)


def _project_choice(request: Request, value: str) -> tuple[str | None, str | None]:
    """``(project id, project name)`` of a chosen project, or ``(None, None)``."""
    if not value:
        return None, None
    for pid, name in _projects(request):
        if pid == value:
            return pid, name
    raise StarletteHTTPException(404, f"there is no project {value}")


def _rules_page(
    request: Request,
    *,
    project: str = "",
    errors: Mapping[str, str] | None = None,
    error: str | None = None,
    submitted: Mapping[str, tuple[str, bool]] | None = None,
    pack: Mapping[str, Any] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    admin = _admin(request)
    project_id, project_name = _project_choice(request, project or _query(request, "project", 64))
    catalogue = admin.rule_catalogue(project_id)
    state = admin.rule_config(project_id) if project_id is not None else None
    rows = _rule_rows(catalogue, state, errors or {}, submitted)
    flt = _rule_filter(request) if submitted is None else RuleFilter()
    shown = tuple(r for r in rows if flt.matches(r))
    crumbs: tuple[NavItem, ...] = ()
    if project_id is not None and project_name is not None:
        crumbs = (
            NavItem("Projects", "/"),
            NavItem(project_name, _project_href(project_id)),
            NavItem("Rules", f"/rules?project={quote(project_id, safe='')}"),
        )
    return render_page(
        request,
        "pages/rules.html.j2",
        {
            "detail": None,
            "rows": shown,
            "total": len(rows),
            "active_count": sum(1 for r in rows if r.entry.active),
            "show_state": bool(project_id)
            or any(not r.entry.active or r.rule.deprecated or r.configured for r in rows),
            "configured_count": sum(1 for r in rows if r.configured),
            "flt": flt,
            "categories": tuple(sorted({r.rule.category.value for r in rows})),
            "severities": _SEVERITY_CHOICES,
            "projects": _projects(request),
            "project_id": project_id,
            "project_name": project_name,
            "rules_hash": catalogue.rules_hash,
            "unavailable_packs": catalogue.unavailable_packs,
            "error": error,
            "pack": pack,
        },
        title="Rules" if project_name is None else f"Rules of {project_name}",
        current="/rules",
        breadcrumbs=crumbs,
        scripts=("rules.js",),
        status_code=status_code,
        notices=_done(request),
    )


@router.get("/rules", response_class=HTMLResponse)
async def rules_page(request: Request) -> Response:
    """The rule catalogue; with ``?project=`` also that project's rule configuration."""
    return await run_in_threadpool(_rules_page, request)


def _pack_error(text: str) -> tuple[str, str]:
    """``(file:line:col, message)`` of a rule loader error line."""
    m = _ERROR_LINE.match(text)
    if m is None:
        return "", text
    return f"{m['file']}:{m['line']}:{m['column']}", m["rest"]


def _pack_result(request: Request, name: str, text: str, project: str) -> HTMLResponse:
    admin = _admin(request)
    try:
        check = admin.validate_rule_pack(name, text)
    except CiteProofError as exc:
        failed = {"name": name, "text": text, "error": _message(exc)}
        return _rules_page(request, project=project, pack=failed, status_code=_status_of(exc))
    result = {
        "name": name,
        "text": text,
        "error": None,
        "ok": check.ok,
        "errors": tuple(_pack_error(line) for line in check.errors),
        "counts": check.rule_counts,
    }
    return _rules_page(request, project=project, pack=result)


@router.post("/rules/validate")
async def validate_pack(request: Request) -> Response:
    """Validate a rule pack pasted into the form or chosen as a file."""
    form = await _read_form(request, max_files=1)
    try:
        require_csrf(request, form)
        name = _text(form, "pack_name", 100) or "rules.yaml"
        given = form.get("pack_text")
        text = given if isinstance(given, str) else ""
        project = _text(form, "project", 64)
        upload = form.get("pack_file")
        if isinstance(upload, UploadFile) and upload.filename:
            data = await upload.read(_MAX_PACK_BYTES + 1)
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                failed = {"name": name, "text": "", "error": "The rule file is not UTF-8 text."}
                page = await run_in_threadpool(
                    lambda: _rules_page(request, project=project, pack=failed, status_code=422)
                )
                return page
            base = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
            name = re.sub(r"[^A-Za-z0-9._-]", "_", base)[:100] or name
    finally:
        await form.close()
    return await run_in_threadpool(_pack_result, request, name, text, project)


def _check_calls(node: Any) -> list[tuple[str, str]]:
    """``(check name, parameters as JSON)`` of every named check in a condition tree."""
    out: list[tuple[str, str]] = []
    if isinstance(node, dict):
        call = node.get("check")
        if isinstance(call, dict) and isinstance(call.get("name"), str):
            params = call.get("params") or {}
            text = json.dumps(params, sort_keys=True, ensure_ascii=False) if params else ""
            out.append((call["name"], text))
        for key in sorted(node):
            if key != "check":
                out.extend(_check_calls(node[key]))
    elif isinstance(node, list):
        for item in node:
            out.extend(_check_calls(item))
    return out


def _pretty(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)


def _rule_detail(
    request: Request, rule_id: str, *, error: str | None = None, status_code: int = 200
) -> HTMLResponse:
    admin = _admin(request)
    project_id, project_name = _project_choice(request, _query(request, "project", 64))
    catalogue = admin.rule_catalogue(project_id)
    entry = catalogue.get(rule_id)
    if entry is None:
        raise StarletteHTTPException(404, f"there is no rule {rule_id}: the catalogue lists every rule")
    state = admin.rule_config(project_id) if project_id is not None else None
    row = _rule_rows(RuleCatalogue((entry,), catalogue.rules_hash, ()), state, {})[0]
    rule = entry.rule
    dump = rule.model_dump(mode="json", by_alias=True, exclude_none=True)
    checks = _check_calls(dump.get("preconditions")) + _check_calls(dump.get("conditions"))
    rules_href = "/rules" + (f"?project={quote(project_id, safe='')}" if project_id else "")
    return render_page(
        request,
        "pages/rules.html.j2",
        {
            "detail": row,
            "rule": rule,
            "checks": tuple(checks),
            "conditions": _pretty(dump.get("conditions")),
            "preconditions": _pretty(dump["preconditions"]) if "preconditions" in dump else None,
            "required_evidence": _pretty(dump["required_evidence"])
            if dump.get("required_evidence")
            else None,
            "correction_policy": _pretty(dump.get("correction_policy", {})),
            "severities": _SEVERITY_CHOICES,
            "projects": _projects(request),
            "project_id": project_id,
            "project_name": project_name,
            "rules_hash": catalogue.rules_hash,
            "rules_href": rules_href,
            "error": error,
        },
        title=f"{rule.id} {rule.name}",
        current="/rules",
        breadcrumbs=(NavItem("Rules", rules_href), NavItem(rule.id, f"/rules/{quote(rule.id, safe='')}")),
        scripts=("rules.js",),
        status_code=status_code,
        notices=_done(request),
    )


@router.get("/rules/{rule_id}", response_class=HTMLResponse)
async def rule_detail(request: Request, rule_id: str) -> Response:
    """One rule in full; with ``?project=`` also its configuration in that project."""
    return await run_in_threadpool(_rule_detail, request, rule_id)


def _problem_list(problems: Sequence[tuple[str, str]], limit: int = 5) -> str:
    """``ID: problem; ...`` for the first ``limit`` problems, with the number left out."""
    shown = "; ".join(f"{rid}: {problem}" for rid, problem in problems[:limit])
    rest = len(problems) - limit
    return f"{shown}; and {rest} more." if rest > 0 else f"{shown}."


@router.post("/projects/{project_id}/rule-config")
async def save_rule_config(request: Request, project_id: str) -> Response:
    """Save the rule configuration of a project (rule on or off, severity override). Only the
    rules listed in the form change; the stored entries of the other rules are kept."""
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        shown = [v.strip().upper() for v in form.getlist("rule") if isinstance(v, str) and v.strip()]
        submitted: dict[str, tuple[str, bool]] = {}
        for rid in shown[:_MAX_FIELDS]:
            submitted[rid] = (_text(form, f"severity-{rid}", 20), form.get(f"enabled-{rid}") == "1")
        detail = _text(form, "back", 20) == "detail" and len(submitted) == 1
    finally:
        await form.close()
    admin = _admin(request)

    def save() -> Response:
        services_of(request).registry.root(project_id)
        state = admin.rule_config(project_id)
        changes: dict[str, RuleConfigChange] = {}
        for entry in state.entries:
            severity = entry.severity.value if entry.severity is not None else None
            changes[entry.rule_id] = RuleConfigChange(entry.rule_id, severity, not entry.disabled)
        for rid, (severity, enabled) in submitted.items():
            changes[rid] = RuleConfigChange(rid, severity or None, enabled)
        try:
            admin.set_rule_config(project_id, tuple(changes.values()))
        except RuleConfigError as exc:
            if detail:
                rid, problem = exc.problems[0]
                return _rule_detail(request, rid, error=f"{rid}: {problem}.", status_code=400)
            return _rules_page(
                request,
                project=project_id,
                errors=dict(exc.problems),
                error=_problem_list(exc.problems),
                submitted=submitted,
                status_code=400,
            )
        if detail:
            rid = next(iter(submitted))
            query = urlencode({"project": project_id, "done": "rule-config"})
            return _see_other(f"/rules/{quote(rid, safe='')}?{query}")
        return _see_other(f"/rules?{urlencode({'project': project_id, 'done': 'rule-config'})}")

    return await run_in_threadpool(save)


# ============================================================================= suppressions and baseline
@dataclass(frozen=True, slots=True)
class RunChoice:
    run_id: str
    label: str


def _number(run_id: str) -> int:
    tail = run_id.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def _finished_runs(request: Request, project_id: str) -> tuple[RunChoice, ...]:
    runs = services_of(request).runs.runs(project_id)
    finished = sorted((r for r in runs if r.status == "finished"), key=lambda r: -_number(r.run_id))
    return tuple(
        RunChoice(r.run_id, f"Run {_number(r.run_id)} ({r.command}, as of {r.as_of_date})") for r in finished
    )


@dataclass(frozen=True, slots=True)
class ComparedGroup:
    state: BaselineState
    label: str
    tone: str
    issues: tuple[tuple[Issue, RecordRef | None], ...]


def _compared_groups(comparison: Comparison, loaded: LoadedRun | None) -> tuple[ComparedGroup, ...]:
    by_id = {r.record_id: r for r in loaded.report.result.records} if loaded is not None else {}

    def ref(issue: Issue) -> RecordRef | None:
        if loaded is None or issue.record_id is None:
            return None
        return _ref(by_id.get(issue.record_id), loaded.run_id)

    return tuple(
        ComparedGroup(
            s,
            _BASELINE_LABEL[s],
            _BASELINE_TONE[s],
            tuple((i, ref(i)) for i in comparison.by_state.get(s, ())),
        )
        for s in BASELINE_STATES
    )


def _suppressions_page(
    request: Request,
    project_id: str,
    *,
    error: str | None = None,
    error_lead: str = "",
    form_values: Mapping[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    services = services_of(request)
    admin = _admin(request)
    info = services.projects.project(project_id)
    values = dict(form_values or {})
    if form_values is None:
        for name in ("rule_id", "key", "identity"):
            values[name] = _query(request, name, 300)
        # the issues page links here with ?rule=&identity=
        values["rule_id"] = values["rule_id"] or _query(request, "rule", 40)
    comparison: Comparison | None = None
    compare_error: str | None = None
    compare_run = _query(request, "run", 100)
    compare_baseline = _query(request, "baseline", 100)
    groups: tuple[ComparedGroup, ...] = ()
    if compare_run:
        try:
            if services.runs.status(compare_run).project_id != project_id:
                raise UsageError("the run belongs to another project")
            comparison = admin.compare(compare_run, compare_baseline or None)
            maybe = load_run(services, compare_run)
            groups = _compared_groups(comparison, maybe if isinstance(maybe, LoadedRun) else None)
        except CiteProofError as exc:
            compare_error = _message(exc)
    latest = services.runs.latest_run(project_id)
    rule_ids: tuple[str, ...] = ()
    if latest is not None:
        rule_ids = tuple(sorted({i.rule_id for i in services.runs.report(latest).result.issues}))
    return render_page(
        request,
        "pages/suppressions.html.j2",
        {
            "project": info,
            "entries": admin.suppressions(project_id),
            "suppression_file": admin.suppression_file(project_id),
            "status_label": _STATUS_LABEL,
            "status_choices": _STATUS_CHOICES,
            "values": values,
            "error": error,
            "error_lead": error_lead,
            "overview": admin.baselines(project_id),
            "runs": _finished_runs(request, project_id),
            "comparison": comparison,
            "compare_error": compare_error,
            "compare_run": compare_run,
            "compare_baseline": compare_baseline,
            "groups": groups,
            "rule_ids": rule_ids,
            "has_latest": latest is not None,
        },
        title=f"Suppressions and baseline of {info.name}",
        current="/",
        breadcrumbs=(
            NavItem("Projects", "/"),
            NavItem(info.name, _project_href(project_id)),
            NavItem("Suppressions and baseline", f"{_project_href(project_id)}/suppressions"),
        ),
        status_code=status_code,
        notices=_done(request),
    )


@router.get("/projects/{project_id}/suppressions", response_class=HTMLResponse)
async def suppressions_page(request: Request, project_id: str) -> Response:
    """Suppressions, baselines and the comparison of a run with a baseline."""
    return await run_in_threadpool(_suppressions_page, request, project_id)


def _form_status(exc: CiteProofError) -> int:
    status = _status_of(exc)
    return 400 if status == 404 else status


@router.post("/projects/{project_id}/suppressions")
async def add_suppression(request: Request, project_id: str) -> Response:
    """Add a suppression; a justification is required."""
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        values = {
            "rule_id": _text(form, "rule_id", 40),
            "key": _text(form, "key", 300),
            "identity": _text(form, "identity", 64),
            "justification": _text(form, "justification", 4000),
            "status": _text(form, "status", 20) or "accepted",
            "author": _text(form, "author", 200),
            "expires": _text(form, "expires", 20),
        }
    finally:
        await form.close()
    admin = _admin(request)

    def add() -> Response:
        services_of(request).registry.root(project_id)
        try:
            admin.add_suppression(
                project_id,
                rule_id=values["rule_id"],
                justification=values["justification"],
                identity=values["identity"],
                key=values["key"],
                status=values["status"],
                author=values["author"],
                expires=values["expires"],
            )
        except CiteProofError as exc:
            return _suppressions_page(
                request,
                project_id,
                error=_message(exc),
                error_lead="The suppression was not added:",
                form_values=values,
                status_code=_form_status(exc),
            )
        return _see_other(f"{_project_href(project_id)}/suppressions?done=suppression-added")

    return await run_in_threadpool(add)


@router.post("/projects/{project_id}/suppressions/{sid}/remove")
async def remove_suppression(request: Request, project_id: str, sid: str) -> Response:
    """Remove a suppression from the suppression file and the project state."""
    form = await _read_form(request)
    try:
        require_csrf(request, form)
    finally:
        await form.close()
    if not _SID.fullmatch(sid):
        raise StarletteHTTPException(404, f"there is no suppression {sid}")
    await run_in_threadpool(_admin(request).remove_suppression, project_id, sid)
    return _see_other(f"{_project_href(project_id)}/suppressions?done=suppression-removed")


@router.post("/projects/{project_id}/baseline")
async def set_baseline(request: Request, project_id: str) -> Response:
    """Take the baseline from a finished run, or stop using a baseline."""
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        action = _text(form, "action", 20)
        run_id = _text(form, "run_id", 100)
    finally:
        await form.close()
    admin = _admin(request)

    def apply() -> Response:
        services_of(request).registry.root(project_id)
        try:
            if action == "clear":
                admin.set_baseline(project_id, None)
                return _see_other(f"{_project_href(project_id)}/suppressions?done=baseline-cleared")
            if not run_id:
                raise UsageError("choose the run to take the baseline from")
            admin.set_baseline(project_id, run_id)
        except CiteProofError as exc:
            return _suppressions_page(
                request,
                project_id,
                error=_message(exc),
                error_lead="The baseline was not changed:",
                status_code=_form_status(exc),
            )
        return _see_other(f"{_project_href(project_id)}/suppressions?done=baseline-set")

    return await run_in_threadpool(apply)


# ============================================================================= snapshots
def _upload_limit(request: Request) -> int:
    return int(getattr(request.app.state.settings, "max_upload_bytes", 256 * _MIB))


def _snapshots_page(request: Request, *, error: str | None = None, status_code: int = 200) -> HTMLResponse:
    admin = _admin(request)
    return render_page(
        request,
        "pages/snapshots.html.j2",
        {
            "snapshots": admin.snapshots(),
            "has_store": admin.has_user_store,
            "error": error,
            "max_upload": _upload_limit(request),
        },
        title="Snapshots",
        current="/snapshots",
        breadcrumbs=(),
        status_code=status_code,
        notices=_done(request),
    )


@router.get("/snapshots", response_class=HTMLResponse)
async def snapshots_page(request: Request) -> Response:
    """The evidence snapshots of the local store, with export and import."""
    return await run_in_threadpool(_snapshots_page, request)


@router.get("/snapshots/{snapshot_id}/export")
async def export_snapshot(request: Request, snapshot_id: str) -> Response:
    """A snapshot as a deterministic ``.cpsnap`` bundle (a download)."""
    sid, name, data = await run_in_threadpool(_admin(request).export_snapshot, snapshot_id)
    return Response(
        data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-CiteProof-Snapshot-Id": sid,
            "Cache-Control": "no-store",
        },
    )


@router.post("/snapshots/import")
async def import_snapshot(request: Request) -> Response:
    """Verify a ``.cpsnap`` bundle and add it to the local evidence store."""
    limit = _upload_limit(request)
    form = await _read_form(request, max_files=1)
    too_large = False
    data = b""
    try:
        require_csrf(request, form)
        pin = form.get("pin") == "1"
        upload = form.get("bundle")
        if isinstance(upload, UploadFile):
            chunks: list[bytes] = []
            size = 0
            while chunk := await upload.read(_CHUNK):
                size += len(chunk)
                if size > limit:
                    too_large = True
                    break
                chunks.append(chunk)
            data = b"".join(chunks)
    finally:
        await form.close()
    if too_large:
        error = f"The bundle is larger than the upload limit of {limit // _MIB} MiB."
        return await run_in_threadpool(lambda: _snapshots_page(request, error=error, status_code=413))
    admin = _admin(request)

    def run_import() -> Response:
        try:
            admin.import_snapshot(data, pin=pin)
        except CiteProofError as exc:
            return _snapshots_page(request, error=_message(exc), status_code=_status_of(exc))
        return _see_other("/snapshots?done=snapshot-imported")

    return await run_in_threadpool(run_import)


@router.post("/snapshots/{snapshot_id}/remove")
async def remove_damaged_snapshot(request: Request, snapshot_id: str) -> Response:
    """Remove a stored snapshot record that fails its integrity checks (intact ones are refused)."""
    form = await _read_form(request, max_files=0)
    try:
        require_csrf(request, form)
    finally:
        await form.close()
    admin = _admin(request)

    def run_remove() -> Response:
        try:
            admin.remove_damaged_snapshot(snapshot_id)
        except CiteProofError as exc:
            return _snapshots_page(request, error=_message(exc), status_code=_status_of(exc))
        return _see_other("/snapshots?done=snapshot-removed")

    return await run_in_threadpool(run_remove)


# ============================================================================= settings
@dataclass(frozen=True, slots=True)
class IdentifierChoice:
    value: str
    label: str
    chosen: bool
    used_by: tuple[str, ...] = ()


def _settings_page(
    request: Request,
    *,
    problems: Mapping[str, str] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    current = _admin(request).user_settings()
    chosen = set(current.identifier_types)
    return render_page(
        request,
        "pages/settings.html.j2",
        {
            "s": current,
            "identifier_choices": tuple(
                IdentifierChoice(
                    t.value,
                    _IDENTIFIER_LABEL[t],
                    t.value in chosen,
                    tuple(p.name for p in current.providers if t.value in p.lookup_id_types),
                )
                for t in IdentifierType
            ),
            "identifier_label": {t.value: _IDENTIFIER_LABEL[t] for t in IdentifierType},
            "field_label": _FIELD_LABEL,
            "problems": problems or {},
            "error": error,
            "server_offline": bool(getattr(request.app.state.settings, "offline", False)),
        },
        title="Settings",
        current="/settings",
        breadcrumbs=(),
        status_code=status_code,
        notices=_done(request),
    )


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> Response:
    """Contact email, registries, API keys, offline mode and privacy settings."""
    return await run_in_threadpool(_settings_page, request)


def _secret(form: FormData, name: str, limit: int) -> SecretStr | None:
    value = form.get(name)
    if not isinstance(value, str) or not value.strip():
        return None
    return SecretStr(value.strip()[: limit + 1])


@router.post("/settings")
async def save_settings(request: Request) -> Response:
    """Write the settings into the user configuration file."""
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        names = [v for v in form.getlist("provider") if isinstance(v, str) and _PROVIDER.fullmatch(v)]
        providers = {
            name: ProviderUpdate(
                enabled=form.get(f"enabled-{name}") == "1",
                api_key=_secret(form, f"key-{name}", 600),
                clear_key=form.get(f"clear-key-{name}") == "1",
            )
            for name in names
        }
        update = SettingsUpdate(
            offline_default=form.get("offline") == "1",
            identifier_types=tuple(v for v in form.getlist("identifier_types") if isinstance(v, str)),
            allow_search=form.get("allow_search") == "1",
            contact_email=_secret(form, "contact_email", 320),
            clear_contact_email=form.get("clear_contact_email") == "1",
            providers=providers,
        )
    finally:
        await form.close()
    admin = _admin(request)

    def save() -> Response:
        try:
            admin.save_user_settings(update)
        except SettingsError as exc:
            error = "The fields with a problem are marked below." if exc.problems else _message(exc)
            return _settings_page(request, problems=dict(exc.problems), error=error, status_code=400)
        return _see_other("/settings?done=settings-saved")

    return await run_in_threadpool(save)
