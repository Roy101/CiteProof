"""The review pages of a run: issues, evidence, duplicates and corrections.

* ``/runs/{rid}/issues``: every issue in the style of a code scanning list, severity as text
  and colour, rule id, message with the expected value, reference, location, baseline state and
  suppression. Filters (plain ``GET`` parameters): text, severity, rule, category, baseline
  state and suppression.
* ``/evidence/{evidence_id}``: one evidence record: the request as it was sent ("What was
  sent"), status, outcome, hashes, the JSON paths read, and the raw response body. The body is
  shown as escaped text inside ``<pre>`` and never interpreted as HTML. ``?run=`` adds the
  run's navigation and lists what in that run relies on the evidence.
* ``/runs/{rid}/duplicates``: duplicate classes with members, pair evidence, canonical reason,
  consolidated fields, the key migration map, related publications and key renames.
* ``/runs/{rid}/corrections``: the review queue. Each correction can be approved or rejected
  on its own (``POST /corrections/{cid}/decision``); several at once only after selecting
  them explicitly (``POST /runs/{rid}/corrections/decisions``), or every safe fix at once
  ("Accept all safe fixes": ``GET /runs/{rid}/corrections/accept-safe`` shows the set and
  ``POST`` there approves exactly that set, named by its digest). Fields added from a registry
  are labelled with the registry and can be reverted one by one. Downloads of the corrected
  ``.bib``, the entries to review and the diff are linked when the run is a ``check``; they
  reflect the decisions stored now (``?decisions=current``).

All data comes from the application services (``services.runs``, ``services.approvals``) and
:mod:`citeproof.pipeline.evidence_access`; decisions persist through the approval service, so
the REST API shows them too.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException as StarletteHTTPException

from citeproof.errors import UsageError
from citeproof.model.enums import (
    ApprovalState,
    BaselineState,
    CorrectionKind,
    Outcome,
    RecordSourceFormat,
    RuleCategory,
    Severity,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.pipeline.evidence_access import evidence_detail
from citeproof.pipeline.service_impl import SafeSet
from citeproof.report.html_report import IssueRow, ReportView, ReviewRow
from citeproof.web.filters import run_url, web_href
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

__all__ = [
    "BODY_PREVIEW_BYTES",
    "SAFE_NOTICE",
    "IssueFilter",
    "finished_run",
    "local_target",
    "read_form",
    "router",
    "see_other",
    "text_field",
]

router = APIRouter(include_in_schema=False)

#: Largest part of a response body shown on the evidence page (the rest is downloadable).
BODY_PREVIEW_BYTES: Final = 512 * 1024
_EVIDENCE_ID: Final = re.compile(r"^[0-9a-f]{64}$")
_CORRECTION_ID: Final = re.compile(r"^[0-9a-f]{64}$")
_SEVERITY_ORDER: Final = (Severity.ERROR, Severity.WARNING, Severity.INFO)


# ----------------------------------------------------------------------------- shared helpers
def see_other(url: str) -> RedirectResponse:
    """A ``303`` redirect that is never cached."""
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


def finished_run(request: Request, run_id: str) -> LoadedRun | Response:
    """The finished run ``run_id``, or a redirect to its progress page while it is not finished."""
    loaded = load_run(services_of(request), run_id)
    if isinstance(loaded, LoadedRun):
        return loaded
    return see_other(f"{run_url(run_id)}/progress")


async def read_form(request: Request) -> FormData:
    """The submitted form (only form encodings are accepted)."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ("multipart/form-data", "application/x-www-form-urlencoded"):
        raise UsageError("send the form as multipart/form-data")
    require_form_cookie(request)
    return await request.form(max_files=1, max_fields=4000)


def text_field(form: FormData | Mapping[str, Any], name: str, limit: int = 200) -> str:
    """A text field of a form, stripped and cut to ``limit`` characters ("" when absent)."""
    value = form.get(name)
    return value.strip()[:limit] if isinstance(value, str) else ""


def local_target(value: str, fallback: str) -> str:
    """A same-site path to return to (never another host or scheme)."""
    if value.startswith("/") and not value.startswith("//") and "\\" not in value and "\n" not in value:
        return value
    return fallback


def _evidence_href(evidence_id: str, run_id: str | None) -> str:
    base = f"/evidence/{evidence_id}"
    return f"{base}?{urlencode({'run': run_id})}" if run_id else base


# ----------------------------------------------------------------------------- issues
@dataclass(frozen=True)
class IssueFilter:
    """The filters of the issues page (``GET`` parameters)."""

    q: str = ""
    severity: str = ""
    rule: str = ""
    category: str = ""
    baseline: str = ""
    suppressed: str = ""

    @property
    def active(self) -> bool:
        return any((self.q, self.severity, self.rule, self.category, self.baseline, self.suppressed))

    def matches(self, row: IssueRow) -> bool:
        issue = row.issue
        if self.severity and issue.severity.value != self.severity:
            return False
        if self.rule and issue.rule_id != self.rule:
            return False
        if self.category and issue.category.value != self.category:
            return False
        if self.baseline:
            state = issue.baseline_state.value if issue.baseline_state is not None else "none"
            if state != self.baseline:
                return False
        if self.suppressed == "yes" and not row.suppressed:
            return False
        if self.suppressed == "no" and row.suppressed:
            return False
        if self.q:
            hay = " ".join(
                (
                    issue.rule_id,
                    str(issue.message),
                    issue.key or "",
                    row.ref.label if row.ref else "",
                    issue.field or "",
                    row.location,
                    issue.fingerprints.identity,
                )
            ).casefold()
            if self.q.casefold() not in hay:
                return False
        return True


def _issue_filter(request: Request) -> IssueFilter:
    p = request.query_params
    severity = p.get("severity", "").strip().lower()
    category = p.get("category", "").strip().lower()
    baseline = p.get("baseline", "").strip().lower()
    suppressed = p.get("suppressed", "").strip().lower()
    return IssueFilter(
        q=p.get("q", "").strip()[:200],
        severity=severity if severity in {s.value for s in _SEVERITY_ORDER} else "",
        rule=p.get("rule", "").strip().upper()[:40],
        category=category if category in {c.value for c in RuleCategory} else "",
        baseline=baseline if baseline in {*(b.value for b in BaselineState), "none"} else "",
        suppressed=suppressed if suppressed in ("yes", "no") else "",
    )


#: Categories whose findings are about the printed list itself (rendering, citations), so they
#: stay with the record they were found on.
_PRINTED_LIST_CATEGORIES: Final = frozenset({RuleCategory.STYLE, RuleCategory.COVERAGE})


def _on_printed_copy(row: IssueRow, printed_ids: frozenset[str]) -> bool:
    issue = row.issue
    return (
        issue.record_id is not None
        and issue.record_id in printed_ids
        and issue.category not in _PRINTED_LIST_CATEGORIES
    )


@dataclass(frozen=True)
class SeverityCount:
    severity: Severity
    count: int


def _severity_counts(rows: Sequence[IssueRow]) -> tuple[SeverityCount, ...]:
    counts = {s: 0 for s in _SEVERITY_ORDER}
    for row in rows:
        if not row.suppressed and row.issue.severity in counts:
            counts[row.issue.severity] += 1
    return tuple(SeverityCount(s, counts[s]) for s in _SEVERITY_ORDER)


def _issues(request: Request, run_id: str) -> Response:
    loaded = finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    view: ReportView = loaded.view
    flt = _issue_filter(request)
    all_rows = tuple(r for r in view.issues if r.issue.severity is not Severity.OFF)
    printed_ids = printed_copy_ids(view)
    matching = tuple(r for r in all_rows if flt.matches(r))
    rows = tuple(r for r in matching if not _on_printed_copy(r, printed_ids))
    printed_rows = tuple(r for r in matching if _on_printed_copy(r, printed_ids))
    rules = tuple(sorted({r.issue.rule_id for r in all_rows}))
    categories = tuple(c for c in RuleCategory if any(r.issue.category is c for r in all_rows))
    states = tuple(b for b in BaselineState if any(r.issue.baseline_state is b for r in all_rows))
    pid = quote(loaded.project_id, safe="")
    return render_page(
        request,
        "pages/issues.html.j2",
        {
            "run": loaded,
            "view": view,
            "rows": rows,
            "printed_rows": printed_rows,
            "total": len(all_rows),
            "flt": flt,
            "rules": rules,
            "categories": categories,
            "states": states,
            "severity_counts": _severity_counts(all_rows),
            "suppressed_count": sum(1 for r in all_rows if r.suppressed),
            "rules_href": "/rules/" if has_page(request, "/rules/{}") else None,
            "suppress_href": f"/projects/{pid}/suppressions"
            if has_page(request, "/projects/{}/suppressions")
            else None,
            "evidence_page": has_page(request, "/evidence/{}"),
            "sarif_href": f"/api/v1/runs/{quote(run_id, safe='')}/exports/sarif"
            if has_page(request, "/api/v1/runs/{}/exports/{}")
            else None,
        },
        title=f"Issues of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/issues", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Issues", f"{run_url(run_id)}/issues")),
    )


@router.get("/runs/{run_id}/issues", response_class=HTMLResponse)
async def issues_page(request: Request, run_id: str) -> Response:
    """The issues of a run, filterable."""
    return await run_in_threadpool(_issues, request, run_id)


# ----------------------------------------------------------------------------- evidence
@dataclass(frozen=True)
class SentRequest:
    """What left the machine: method, address without the query, and the query parameters."""

    method: str
    address: str
    parameters: tuple[tuple[str, str], ...]
    url: str


def _sent(method: str | None, url: str | None) -> SentRequest | None:
    if not url:
        return None
    parts = urlsplit(url)
    address = f"{parts.scheme}://{parts.netloc}{parts.path}" if parts.scheme else parts.path
    return SentRequest(
        method=(method or "GET").upper(),
        address=address,
        parameters=tuple(parse_qsl(parts.query, keep_blank_values=True)),
        url=url,
    )


@dataclass(frozen=True)
class BodyView:
    """The response body as text for display (escaped by the template), and a formatted
    version when it is JSON."""

    text: str
    shown_bytes: int
    total_bytes: int
    formatted: str | None

    @property
    def truncated(self) -> bool:
        return self.shown_bytes < self.total_bytes


def _body_view(body: bytes, media_type: str | None) -> BodyView:
    shown = body[:BODY_PREVIEW_BYTES]
    text = shown.decode("utf-8", errors="replace")
    formatted: str | None = None
    looks_json = (media_type or "").split(";")[0].strip().lower().endswith("json") or text.lstrip()[:1] in (
        "{",
        "[",
    )
    if looks_json and len(shown) == len(body):
        try:
            formatted = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except ValueError:
            formatted = None
    return BodyView(text=text, shown_bytes=len(shown), total_bytes=len(body), formatted=formatted)


@dataclass(frozen=True)
class EvidenceUse:
    """Something in a run that relies on the evidence."""

    what: str
    label: str
    href: str | None
    mono: bool = True


def _uses(loaded: LoadedRun, evidence_id: str) -> tuple[EvidenceUse, ...]:
    def cites(refs: Sequence[EvidenceRef]) -> bool:
        return any(r.evidence_id == evidence_id for r in refs)

    view = loaded.view
    found: list[EvidenceUse] = []
    for row in view.records:
        href = f"{run_url(loaded.run_id)}/references/{quote(row.record.record_id, safe=':')}"
        v = row.verification
        if v is not None and (
            any(cites(s.evidence) for s in v.signals)
            or any(n.evidence.evidence_id == evidence_id for n in v.retraction.notices)
        ):
            found.append(EvidenceUse("Verification of", row.ref.label, href, row.ref.mono))
        for c in row.corrections:
            if any(cites(d.evidence) for d in c.diffs):
                found.append(EvidenceUse("Correction of", row.ref.label, href, row.ref.mono))
                break
    for ir in view.issues:
        if cites(ir.issue.evidence):
            label = ir.ref.label if ir.ref else (ir.issue.key or "the document")
            mono = ir.ref.mono if ir.ref else ir.issue.key is not None
            found.append(
                EvidenceUse(f"Issue {ir.issue.rule_id} on", label, web_href(ir.ref, loaded.run_id), mono)
            )
    unique: dict[tuple[str, str], EvidenceUse] = {}
    for use in found:
        unique.setdefault((use.what, use.label), use)
    return tuple(unique.values())


_OUTCOME_TONE: Final[Mapping[Outcome, str]] = {
    Outcome.FOUND: "verified",
    Outcome.NOT_FOUND: "warning",
    Outcome.UNAVAILABLE: "neutral",
}
_OUTCOME_LABEL: Final[Mapping[Outcome, str]] = {
    Outcome.FOUND: "Found",
    Outcome.NOT_FOUND: "Not found",
    Outcome.UNAVAILABLE: "Unavailable",
}


def _evidence(request: Request, evidence_id: str) -> Response:
    services = services_of(request)
    if not _EVIDENCE_ID.fullmatch(evidence_id):
        raise StarletteHTTPException(404, "Evidence ids are 64 hexadecimal digits.")
    detail = evidence_detail(services, evidence_id)
    ev = detail.evidence
    run_param = request.query_params.get("run", "").strip()[:200]
    loaded: LoadedRun | None = None
    if run_param:
        candidate = load_run(services, run_param)
        loaded = candidate if isinstance(candidate, LoadedRun) else None
    exchange = detail.exchange
    sent = _sent(ev.method or (exchange.method if exchange else None), ev.sanitized_url)
    body = _body_view(detail.body, ev.response_media_type) if detail.body is not None else None
    title = f"Evidence from {ev.provider}"
    crumbs: tuple[NavItem, ...]
    if loaded is not None:
        crumbs = loaded.breadcrumbs(
            NavItem(f"Evidence {evidence_id[:12]}", _evidence_href(evidence_id, run_param))
        )
        run_items = run_nav(request, loaded.run_id, "/references", loaded.counts())
    else:
        crumbs = (
            NavItem("Checks", "/"),
            NavItem(f"Evidence {evidence_id[:12]}", _evidence_href(evidence_id, None)),
        )
        run_items = ()
    return render_page(
        request,
        "pages/evidence.html.j2",
        {
            "ev": ev,
            "exchange": exchange,
            "sent": sent,
            "body": body,
            "body_missing": detail.body_missing,
            "outcome_tone": _OUTCOME_TONE[ev.outcome],
            "outcome_label": _OUTCOME_LABEL[ev.outcome],
            "run": loaded,
            "uses": _uses(loaded, ev.evidence_id) if loaded is not None else (),
            "body_href": f"/api/v1/evidence/{ev.evidence_id}/body"
            if has_page(request, "/api/v1/evidence/{}/body") and detail.body is not None
            else None,
            "json_href": f"/api/v1/evidence/{ev.evidence_id}"
            if has_page(request, "/api/v1/evidence/{}")
            else None,
            "preview_limit": BODY_PREVIEW_BYTES,
        },
        title=title,
        current="/",
        run_items=run_items,
        breadcrumbs=crumbs,
    )


@router.get("/evidence/{evidence_id}", response_class=HTMLResponse)
async def evidence_page(request: Request, evidence_id: str) -> Response:
    """One evidence record with the request sent and the escaped response body."""
    return await run_in_threadpool(_evidence, request, evidence_id.strip().lower())


# ----------------------------------------------------------------------------- duplicates
def _duplicates(request: Request, run_id: str) -> Response:
    loaded = finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    view = loaded.view
    classes = [g.group.cls.value for g in view.groups]
    summary = (
        ("confirmed duplicate groups", classes.count("confirmed")),
        ("probable duplicate groups", classes.count("probable")),
        ("related publication links", len(view.related)),
        ("identical keys on different publications", len(view.renames)),
    )
    return render_page(
        request,
        "pages/duplicates.html.j2",
        {
            "run": loaded,
            "view": view,
            "result": loaded.report.result,
            "summary": summary,
            "evidence_page": has_page(request, "/evidence/{}"),
        },
        title=f"Duplicates of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/duplicates", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Duplicates", f"{run_url(run_id)}/duplicates")),
    )


@router.get("/runs/{run_id}/duplicates", response_class=HTMLResponse)
async def duplicates_page(request: Request, run_id: str) -> Response:
    """Duplicate groups, pair evidence, consolidation and the key migration map of a run."""
    return await run_in_threadpool(_duplicates, request, run_id)


# ----------------------------------------------------------------------------- corrections
#: Downloads of the corrections page: ``(export format, label)`` (``check`` runs only).
CORRECTION_EXPORTS: Final[tuple[tuple[str, str], ...]] = (
    ("bib-corrected", "Corrected .bib"),
    ("bib-review", "Entries to review (.bib)"),
    ("diff", "Changes (diff)"),
)
_BIB_FORMATS: Final = frozenset({RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY})
_STATE_FILTERS: Final[tuple[tuple[str, str], ...]] = (
    ("", "Any"),
    ("proposed", "Waiting for a decision"),
    ("approved", "Approved"),
    ("rejected", "Rejected"),
)
#: The "Kind" filter: corrections of values, fields added from a registry, safe fixes.
_KIND_FILTERS: Final[tuple[tuple[str, str], ...]] = (
    ("", "Any"),
    ("fix", "Correction"),
    ("fill", "Added field"),
    ("safe", "Safe fix"),
)
#: Notice after "Accept all safe fixes" (``?safe=<n>``; ``?safe=0``: nothing new was accepted).
SAFE_NOTICE: Final = "{n} accepted. The corrected .bib download includes them."
SAFE_NOTICE_NONE: Final = "Nothing new to accept: the safe fixes were already approved."


def _export_href(base: str, fmt: str) -> str:
    """The download link of an export: the .bib exports reflect the decisions stored now."""
    return f"{base}{fmt}?decisions=current"


@dataclass(frozen=True)
class SafePanel:
    """What the corrections page and the confirmation page show about the safe set."""

    run_id: str
    safe: SafeSet
    latest: bool

    @property
    def count(self) -> int:
        return self.safe.count

    @property
    def fixes(self) -> int:
        return self.safe.by_kind[CorrectionKind.FIX.value]

    @property
    def fills(self) -> int:
        return self.safe.by_kind[CorrectionKind.FILL.value]

    @property
    def href(self) -> str:
        return f"{run_url(self.run_id)}/corrections/accept-safe"


def safe_panel(request: Request, run_id: str) -> SafePanel:
    """The safe set of a finished run under the decisions stored in its project."""
    view = services_of(request).approvals.safe_set(run_id)
    return SafePanel(run_id=run_id, safe=view.safe, latest=view.latest)


@dataclass(frozen=True)
class QueueItem:
    """One correction of the review queue with the decision stored for it."""

    row: Any
    state: ApprovalState
    note: str | None
    decided: bool

    @property
    def cid(self) -> str:
        return str(self.row.correction.correction_id)


def _queue(
    loaded: LoadedRun, decisions: Mapping[str, tuple[ApprovalState, str | None]]
) -> tuple[QueueItem, ...]:
    items: list[QueueItem] = []
    for row in loaded.view.corrections:
        c = row.correction
        stored = decisions.get(c.correction_id)
        state, note = stored if stored is not None else (c.state, None)
        items.append(QueueItem(row=row, state=state, note=note, decided=stored is not None))
    return tuple(items)


#: The pending reasons of a correction that waits for a decision.
_PENDING: Final = frozenset({"correction:pending", "fill:pending"})


def _list_review_rows(view: ReportView, editable_ids: set[str]) -> tuple[ReviewRow, ...]:
    """The review rows of the corrections page. A reference of a pasted or .txt list has no
    decision to take: its "proposed correction" is either written into the corrected list (a
    change to look at) or not (a difference to compare by hand), so its pending reason says
    which."""
    applied = {i.record.record_id for rl in view.reference_lists for i in rl.items if i.applied}
    listed = {i.record.record_id for rl in view.reference_lists for i in rl.items}
    hidden = printed_copy_ids(view)
    out: list[ReviewRow] = []
    for row in view.review:
        if row.record_id in hidden:
            continue
        if row.record_id in listed and row.record_id not in editable_ids:
            pending = "correction:in_list" if row.record_id in applied else "correction:by_hand"
            row = ReviewRow(
                row.ref,
                tuple(dict.fromkeys(pending if r in _PENDING else r for r in row.reasons)),
                row.record_id,
            )
        out.append(row)
    return tuple(out)


def _corrections_page(
    request: Request,
    run_id: str,
    *,
    error: str | None = None,
    selected: Sequence[str] = (),
    status_code: int = 200,
) -> Response:
    loaded = finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    services = services_of(request)
    decisions = services.approvals.decisions(loaded.project_id) if loaded.view.corrections else {}
    everything = _queue(loaded, decisions)
    # Only corrections of .bib entries change a file; the ones of .bbl items and PDF
    # references show what the registries record and are listed apart, without decisions.
    editable_ids = {r.record.record_id for r in loaded.view.records if r.record.source_format in _BIB_FORMATS}
    queue = tuple(i for i in everything if i.row.correction.record_id in editable_ids)
    printed = tuple(i for i in everything if i.row.correction.record_id not in editable_ids)
    p = request.query_params
    state = p.get("state", "").strip().lower()
    state = state if state in {s for s, _ in _STATE_FILTERS} else ""
    mode = p.get("mode", "").strip().lower()
    modes = tuple(sorted({i.row.correction.mode.value for i in queue}))
    mode = mode if mode in modes else ""
    kind = p.get("kind", "").strip().lower()
    kind = kind if kind in {k for k, _ in _KIND_FILTERS} else ""
    q = p.get("q", "").strip()[:200]
    shown = tuple(
        i
        for i in queue
        if (not state or i.state.value == state)
        and (not mode or i.row.correction.mode.value == mode)
        and (not kind or (kind == "safe" and i.row.correction.safe) or i.row.correction.kind.value == kind)
        and (
            not q
            or q.casefold()
            in " ".join((i.row.ref.label, *(d.field for d in i.row.correction.diffs))).casefold()
        )
    )
    exports: tuple[tuple[str, str], ...] = ()
    has_bib = any(r.record.source_format in _BIB_FORMATS for r in loaded.view.records)
    if (
        has_bib
        and loaded.report.manifest.command == "check"
        and has_page(request, "/api/v1/runs/{}/exports/{}")
    ):
        base = f"/api/v1/runs/{quote(run_id, safe='')}/exports/"
        exports = tuple((_export_href(base, fmt), label) for fmt, label in CORRECTION_EXPORTS)
    panel = safe_panel(request, run_id) if queue and loaded.report.manifest.command == "check" else None
    self_href = f"{run_url(run_id)}/corrections"
    query = request.url.query
    counts = {s.value: sum(1 for i in queue if i.state is s) for s in ApprovalState}
    return render_page(
        request,
        "pages/corrections.html.j2",
        {
            "run": loaded,
            "view": loaded.view,
            "queue": queue,
            "printed": printed,
            "review_rows": _list_review_rows(loaded.view, editable_ids),
            # list references whose differences are written into the corrected list
            "in_list": frozenset(
                i.record.record_id for rl in loaded.view.reference_lists for i in rl.items if i.applied
            ),
            "shown": shown,
            "state": state,
            "mode": mode,
            "modes": modes,
            "q": q,
            "state_filters": _STATE_FILTERS,
            "kind": kind,
            "kind_filters": _KIND_FILTERS,
            "kinds": frozenset(i.row.correction.kind.value for i in queue)
            | ({"safe"} if any(i.row.correction.safe for i in queue) else set()),
            "panel": panel,
            "filtered": bool(state or mode or kind or q),
            "counts": counts,
            "exports": exports,
            "error": error,
            "selected": frozenset(selected),
            "self_href": self_href + (f"?{query}" if query else ""),
            "bulk_action": f"{self_href}/decisions",
            "evidence_page": has_page(request, "/evidence/{}"),
            "sources": {r.record.record_id: r.source for r in loaded.view.records},
        },
        title=f"Corrections of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/corrections", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Corrections", self_href)),
        scripts=("diff.js",),
        status_code=status_code,
        notices=_bulk_notice(request),
    )


@router.get("/runs/{run_id}/corrections", response_class=HTMLResponse)
async def corrections_page(request: Request, run_id: str) -> Response:
    """The review queue of a run's corrections."""
    return await run_in_threadpool(_corrections_page, request, run_id)


#: Notices after a decision on several corrections: ``state -> (tone, text with {n})``.
_BULK_NOTICE: Final[Mapping[str, tuple[str, str]]] = {
    "approved": ("verified", "{n} approved. The corrected .bib download includes them."),
    "rejected": ("neutral", "{n} rejected. They will not be applied."),
    "proposed": ("neutral", "Decisions withdrawn for {n}. They are proposed again."),
}
_NOTHING_SELECTED: Final = (
    "Select the corrections to decide on first: nothing is approved or rejected without an "
    "explicit selection."
)


def _bulk_notice(request: Request) -> tuple[tuple[str, str], ...]:
    accepted = request.query_params.get("safe", "")
    if accepted.isdigit() and 0 <= int(accepted) < 100000:
        n = int(accepted)
        if n == 0:
            return (("info", SAFE_NOTICE_NONE),)
        return (("verified", SAFE_NOTICE.format(n=f"{n} safe fix" + ("" if n == 1 else "es"))),)
    state = request.query_params.get("bulk", "")
    count = request.query_params.get("count", "")
    if state not in _BULK_NOTICE or not count.isdigit() or not 0 < int(count) < 100000:
        return ()
    n = int(count)
    tone, text = _BULK_NOTICE[state]
    return ((tone, text.format(n=f"{n} correction" + ("" if n == 1 else "s"))),)


def _bulk_decide(request: Request, run_id: str, wanted: Sequence[str], state: str, note: str) -> int:
    services = services_of(request)
    loaded = load_run(services, run_id)
    if not isinstance(loaded, LoadedRun):
        raise UsageError("the run has not finished: wait for it before deciding on its corrections")
    known = {c.correction_id for c in loaded.report.result.corrections}
    unknown = [cid for cid in wanted if cid not in known]
    if unknown:
        raise UsageError(f"correction {unknown[0][:16]} is not a correction of this run")
    for cid in wanted:
        services.approvals.decide(cid, state, note, project_id=loaded.project_id)
    return len(wanted)


@router.post("/runs/{run_id}/corrections/decisions")
async def bulk_decision(request: Request, run_id: str) -> Response:
    """Approve or reject the selected corrections of a run (an explicit selection is required)."""
    form = await read_form(request)
    try:
        require_csrf(request, form)
        state = text_field(form, "state", 20).lower()
        note = text_field(form, "note", 2000)
        back = local_target(text_field(form, "next", 2000), f"{run_url(run_id)}/corrections")
        chosen = [v.strip().lower() for v in form.getlist("correction") if isinstance(v, str)]
    finally:
        await form.close()
    wanted = sorted({c for c in chosen if _CORRECTION_ID.fullmatch(c)})
    if state not in _BULK_NOTICE:
        raise UsageError("choose approve or reject")
    if not wanted:
        return await run_in_threadpool(
            partial(_corrections_page, request, run_id, error=_NOTHING_SELECTED, status_code=400)
        )
    count = await run_in_threadpool(_bulk_decide, request, run_id, wanted, state, note)
    sep = "&" if "?" in back else "?"
    return see_other(f"{back}{sep}{urlencode({'bulk': state, 'count': count})}")


# ----------------------------------------------------------------------------- accept all safe fixes
def _accept_safe_page(
    request: Request, run_id: str, *, error: str | None = None, status_code: int = 200
) -> Response:
    loaded = finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    panel = safe_panel(request, run_id)
    records = {r.record.record_id: r for r in loaded.view.records}
    back = f"{run_url(run_id)}/corrections"
    self_href = f"{back}/accept-safe"
    return render_page(
        request,
        "pages/accept_safe.html.j2",
        {
            "run": loaded,
            "panel": panel,
            "items": tuple(
                (c, records[c.record_id].ref if c.record_id in records else None) for c in panel.safe.pending
            ),
            "error": error,
            "action": self_href,
            "back": back,
        },
        title=f"Accept all safe fixes of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/corrections", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(
            NavItem("Corrections", back), NavItem("Accept all safe fixes", self_href)
        ),
        status_code=status_code,
    )


@router.get("/runs/{run_id}/corrections/accept-safe", response_class=HTMLResponse)
async def accept_safe_page(request: Request, run_id: str) -> Response:
    """The confirmation page of "Accept all safe fixes": the set, counted per kind and field."""
    return await run_in_threadpool(_accept_safe_page, request, run_id)


_STALE_SET: Final = (
    "The safe fixes changed since this page was shown (a decision was taken or a newer run "
    "finished). Check the list below and accept it again."
)


@router.post("/runs/{run_id}/corrections/accept-safe")
async def accept_safe(request: Request, run_id: str) -> Response:
    """Approve exactly the safe set shown on the confirmation page (named by its digest)."""
    form = await read_form(request)
    try:
        require_csrf(request, form)
        digest = text_field(form, "digest", 64).lower()
        note = text_field(form, "note", 2000)
        back = local_target(text_field(form, "next", 2000), f"{run_url(run_id)}/corrections")
    finally:
        await form.close()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UsageError("the form does not name a set of safe fixes: reload the page")
    services = services_of(request)
    try:
        done = await run_in_threadpool(services.approvals.accept_safe, run_id, digest, note)
    except UsageError as exc:
        if exc.code != "stale_selection":
            raise
        return await run_in_threadpool(
            partial(_accept_safe_page, request, run_id, error=_STALE_SET, status_code=409)
        )
    sep = "&" if "?" in back else "?"
    return see_other(f"{back}{sep}{urlencode({'safe': len(done.approved)})}")
