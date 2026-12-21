"""What a run's summary lists under "Needs attention", and the pass/fail line of its gate.

The terminal summary of ``citeproof check`` and the browser edition's summary use these
functions, so both say the same thing in the same words: unreadable inputs and bibliography
entries ("Could not read"), an incomplete registry check ("Incomplete"), likely fabricated,
misidentified or retracted references, keys missing from the bibliography, entries never
cited, and the final "Passed:" or "Failed: ... (exit status 1)." line with its exit status.
Everything here is computed from the finished :class:`~citeproof.pipeline.service_impl.RunResult`
(no I/O).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final

from citeproof.config.models import CiteProofConfig
from citeproof.model.enums import (
    ReadTier,
    RecordSourceFormat,
    RetractionStatus,
    RunMode,
    Severity,
    UnavailableReason,
    Verdict,
)
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.model.record import BibRecord
from citeproof.pipeline.service_impl import RunResult, diagnostic_message, evaluate_run_gate
from citeproof.report.html_report import (
    UNREADABLE_CODES,
    VERDICT_LABEL,
    VERDICT_ORDER,
    format_location,
    group_publications,
)

__all__ = [
    "LOST_ENTRY_CODES",
    "AttentionSummary",
    "Coverage",
    "Finding",
    "GateLine",
    "attention",
    "count_items",
    "gate_line",
    "lost_entries",
    "publication_of",
    "publications",
    "registry_coverage",
    "unreadable_count",
]


@dataclass(frozen=True)
class Finding:
    tone: str
    label: str
    key: str
    detail: str
    where: str


def publication_of(result: RunResult) -> dict[str, str]:
    """Record id -> id of the publication it belongs to (its .bib entry when aligned).

    The same work read from the .bib file, the .bbl file and the PDF is one publication, so a
    finding about it is listed once in the terminal summary (the reports keep every record).
    """
    res = result.outcome.result
    owner: dict[str, str] = {}
    for primary, members in group_publications(res.records, res.record_links):
        for member in members:
            owner.setdefault(member, primary)
    return owner


#: Retraction statuses listed among the findings that need attention.
_RETRACTED: Final[frozenset[RetractionStatus]] = frozenset(
    {
        RetractionStatus.RETRACTED,
        RetractionStatus.PARTIALLY_RETRACTED,
        RetractionStatus.WITHDRAWN,
        RetractionStatus.REMOVED,
    }
)
_RETRACTION_LABEL: Final[Mapping[RetractionStatus, str]] = {
    RetractionStatus.RETRACTED: "Retracted",
    RetractionStatus.PARTIALLY_RETRACTED: "Partially retracted",
    RetractionStatus.WITHDRAWN: "Withdrawn",
    RetractionStatus.REMOVED: "Removed",
}
_ATTENTION_VERDICTS: Final[tuple[Verdict, ...]] = (Verdict.LIKELY_FABRICATED, Verdict.ID_POINTS_ELSEWHERE)
#: Verdicts listed under "Needs a closer look", with what they mean in one phrase.
_CLOSER_LOOK: Final[Mapping[Verdict, str]] = {
    Verdict.HYBRID_SUSPECTED: "its fields seem to mix two different works",
    Verdict.IDENTIFIER_CONFLICT: "its identifiers point to different works",
    Verdict.METADATA_MISMATCH: "the registry record differs in key fields",
    Verdict.AMBIGUOUS: "several registry records match; the entry does not say which one",
    Verdict.UNVERIFIED: "no registry confirms this work",
}
#: Verdicts of references whose registry check did not complete.
_UNCHECKED: Final[frozenset[Verdict]] = frozenset({Verdict.NOT_CHECKED, Verdict.UNRESOLVED})
#: Reasons that say a registry could not be reached or did not answer (not a configuration choice).
_UNREACHABLE: Final[frozenset[UnavailableReason]] = frozenset(
    {
        UnavailableReason.RATE_LIMITED,
        UnavailableReason.SERVER_ERROR,
        UnavailableReason.TIMEOUT,
        UnavailableReason.NETWORK_ERROR,
        UnavailableReason.ANTI_BOT,
        UnavailableReason.BLOCKED,
        UnavailableReason.AUTH_REQUIRED,
        UnavailableReason.BUDGET_EXHAUSTED,
        UnavailableReason.UNEXPECTED_RESPONSE,
        UnavailableReason.OFFLINE,
        UnavailableReason.NOT_IN_SNAPSHOT,
        UnavailableReason.RUN_BUDGET_EXHAUSTED,
    }
)
#: Coverage rules: a cited key missing from the bibliography, an uncited entry, and a
#: manuscript in which no citation could be detected.
_RULE_MISSING: Final = "CP-COV-001"
_RULE_UNCITED: Final = "CP-COV-002"
_RULE_NO_CITATIONS: Final = "CP-COV-003"
#: A requested citation style could not be rendered.
_RULE_STYLE_UNAVAILABLE: Final = "CP-STYLE-004"
#: Input diagnostics that mean part of an input could not be read.
_UNREADABLE_CODES: Final[frozenset[str]] = UNREADABLE_CODES
#: Lines of one block of the default summary before "... and N more".
_BLOCK_LIMIT: Final = 8


def _display_key(record: BibRecord | None, fallback: str) -> str:
    if record is None:
        return fallback
    if record.source_format is RecordSourceFormat.TEXT_REFERENCE:
        # a reference of a pasted or .txt/.docx list: its first author and year, and its number
        family = record.authors[0].family if record.authors and record.authors[0].family else None
        year = record.issued.year if record.issued is not None else None
        name = " ".join(str(p) for p in (family, year) if p)
        number = (record.label or "").strip()
        if name:
            return f"{name} ({number})" if number else name
    return record.key or record.label or record.logical_key or record.record_id


def _is_suppressed(issue: Issue) -> bool:
    return any(s.status.value == "accepted" for s in issue.suppressions or ())


def _missing_key(issue: Issue) -> str:
    """The cited key that a CP-COV-001 finding is about.

    The finding is attached to the whole citation command, so ``issue.key`` is the command's
    first key; the unresolved key is the part of the discriminator after the citing context
    (``<context>#<n>/<key>``).
    """
    _context, sep, key = issue.discriminator.partition("/")
    return key if sep and key else (issue.key or "?")


@dataclass(frozen=True)
class Coverage:
    """How many references could be checked against the registries."""

    checked: int
    total: int
    providers: tuple[str, ...]
    reasons: tuple[str, ...]

    @property
    def unchecked(self) -> int:
        return self.total - self.checked


def registry_coverage(result: RunResult) -> Coverage:
    """References (one per publication) whose registry check did not complete, and why. A
    plain-text reference that could not be read is not counted: it is never looked up, and
    CP-EXT-004 reports it."""
    res = result.outcome.result
    owner = publication_of(result)
    primaries = set(owner.values())
    verifications = [
        v for v in res.verifications if v.record_id in primaries and v.read_tier is not ReadTier.UNREADABLE
    ]
    unchecked = [v for v in verifications if v.verdict in _UNCHECKED]
    providers: set[str] = set()
    reasons: set[str] = set()
    for v in unchecked:
        for row in v.coverage:
            if row.unavailable_reason is not None and row.unavailable_reason in _UNREACHABLE:
                providers.add(row.provider)
                reasons.add(row.unavailable_reason.value.replace("_", " "))
    return Coverage(
        checked=len(verifications) - len(unchecked),
        total=len(verifications),
        providers=tuple(sorted(providers)),
        reasons=tuple(sorted(reasons)),
    )


def coverage_line(cov: Coverage, mode: RunMode) -> str:
    why = f" ({', '.join(cov.providers)} unavailable: {', '.join(cov.reasons)})" if cov.providers else ""
    line = (
        f"{cov.unchecked} of {cov.total} reference{'s' if cov.total != 1 else ''} could not be checked "
        f"against the registries{why}; the results are incomplete."
    )
    if mode is RunMode.OFFLINE:
        line += " Run without --offline to look them up."
    elif mode is RunMode.ONLINE and cov.providers:
        line += " Check the network connection (or proxy) and run again."
    return line


@dataclass
class AttentionSummary:
    findings: list[Finding] = field(default_factory=list)
    unreadable: list[Finding] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)
    closer: list[Finding] = field(default_factory=list)
    uncited: list[str] = field(default_factory=list)

    @property
    def attention(self) -> int:
        return len(self.findings) + len(self.unreadable) + len(self.incomplete) + len(self.uncited)


def attention(result: RunResult, config: CiteProofConfig | None = None) -> AttentionSummary:
    res = result.outcome.result
    records = {r.record_id: r for r in res.records}
    owner = publication_of(result)
    summary = AttentionSummary()
    seen: set[tuple[str, str]] = set()

    def first(record_id: str, label: str) -> bool:
        """True for the first finding of this kind about a publication (primary record first)."""
        mark = (owner.get(record_id, record_id), label)
        if mark in seen:
            return False
        seen.add(mark)
        return True

    def by_publication(record_id: str) -> tuple[int, str]:
        pub = owner.get(record_id, record_id)
        return (0 if pub == record_id else 1, record_id)

    for v in sorted(
        res.verifications,
        key=lambda v: (VERDICT_ORDER.index(v.verdict), *by_publication(v.record_id)),
    ):
        if v.verdict not in _ATTENTION_VERDICTS and v.verdict not in _CLOSER_LOOK:
            continue
        if not first(v.record_id, v.verdict.value):
            continue
        rec = records.get(v.record_id)
        key = _display_key(rec, v.record_id)
        where = format_location(rec.location) if rec is not None else ""
        if v.verdict in _ATTENTION_VERDICTS:
            detail = {
                Verdict.LIKELY_FABRICATED: "no registry knows this work",
                Verdict.ID_POINTS_ELSEWHERE: "its identifier resolves to a different work",
            }[v.verdict]
            summary.findings.append(Finding("error", VERDICT_LABEL[v.verdict], key, detail, where))
        elif owner.get(v.record_id, v.record_id) == v.record_id:
            summary.closer.append(
                Finding("warning", VERDICT_LABEL[v.verdict], key, _CLOSER_LOOK[v.verdict], where)
            )
    for v in sorted(res.verifications, key=lambda v: by_publication(v.record_id)):
        if v.retraction.status in _RETRACTED and first(v.record_id, "retraction"):
            rec = records.get(v.record_id)
            summary.findings.append(
                Finding(
                    "error",
                    _RETRACTION_LABEL[v.retraction.status],
                    _display_key(rec, v.record_id),
                    "the registries list a retraction notice for this work",
                    format_location(rec.location) if rec is not None else "",
                )
            )
    missing: dict[str, list[Issue]] = {}
    style_problem: Issue | None = None
    for issue in sorted(res.issues, key=issue_sort_key):
        if _is_suppressed(issue) or issue.severity is Severity.OFF:
            continue
        if issue.rule_id == _RULE_MISSING:
            missing.setdefault(_missing_key(issue), []).append(issue)
        elif issue.rule_id == _RULE_UNCITED:
            rec = records.get(issue.record_id or "")
            summary.uncited.append(issue.key or _display_key(rec, issue.record_id or "?"))
        elif issue.rule_id == _RULE_NO_CITATIONS:
            where = issue.location.path if issue.location is not None and issue.location.path else ""
            summary.unreadable.append(
                Finding("warning", "No citations found", where or "manuscript", issue.message, "")
            )
        elif issue.rule_id == _RULE_STYLE_UNAVAILABLE and style_problem is None:
            style_problem = issue
    for key in sorted(missing):
        issues = missing[key]
        times = f" ({len(issues)} times)" if len(issues) > 1 else ""
        summary.findings.append(
            Finding(
                issues[0].severity.value,
                "Missing from the bibliography",
                key,
                f"cited in the manuscript{times} but not in any bibliography",
                format_location(issues[0].location),
            )
        )
    failed_blocks = {
        format_location(d.location) for d in res.diagnostics if d.code == "bib.block_failed" and d.location
    }
    for d in res.diagnostics:
        if d.code not in _UNREADABLE_CODES:
            continue
        where = format_location(d.location) if d.location is not None else ""
        if d.code == "bib.unbalanced_braces" and where in failed_blocks:
            continue  # the failed block at the same place says it already
        path = d.location.path if d.location is not None and d.location.path else _input_of(result, d.code)
        summary.unreadable.append(Finding("error", "Could not read", path, diagnostic_message(d), where))
    if any(f.label == "Could not read" and f.detail.startswith("The PDF") for f in summary.unreadable):
        # the unreadable PDF explains why no citation was found in it
        summary.unreadable = [f for f in summary.unreadable if f.label != "No citations found"]
    if res.citations and not res.records:
        summary.incomplete.append(
            "No bibliography was read: the manuscript cites "
            f"{len({k for c in res.citations for k in c.keys}) or len(res.citations)} key(s), but no .bib, "
            ".bbl or reference list was found. Give it too, e.g. 'citeproof check paper.tex refs.bib'."
        )
    cov = registry_coverage(result)
    if cov.unchecked:
        summary.incomplete.append(coverage_line(cov, result.outcome.manifest.mode))
    if style_problem is not None and config is not None and (config.style.style or config.style.file):
        requested = config.style.file or config.style.style
        reason = style_problem.message.removeprefix("No style comparison was made: ")
        summary.incomplete.append(
            f"Style '{requested}' was not checked: {reason} "
            "'citeproof engines' lists the style engines and their status."
        )
    return summary


def _input_of(result: RunResult, code: str) -> str:
    """The input a diagnostic without a location is about, when only one input can be meant."""
    prefix = code.split(".", 1)[0]
    formats = {"bib": ("bibtex", "biblatex"), "tex": ("latex",)}.get(prefix, (prefix,))
    paths = [a.path for a in result.outcome.manifest.inputs if a.format.value in formats]
    return paths[0] if len(paths) == 1 else "input"


#: Diagnostics that mean a bibliography entry was not read at all.
LOST_ENTRY_CODES: Final[frozenset[str]] = frozenset(
    {"bbl.unparsed_item", "bib.block_failed", "bib.entry_limit", "bib.size_limit"}
)


def lost_entries(result: RunResult) -> int:
    """How many places of the inputs lost a bibliography entry (it could not be parsed)."""
    return sum(1 for d in result.outcome.result.diagnostics if d.code in LOST_ENTRY_CODES)


def unreadable_count(result: RunResult) -> int:
    """How many problems the "Could not read" block lists."""
    return len([f for f in attention(result).unreadable if f.label == "Could not read"])


def publications(result: RunResult) -> set[str]:
    return set(publication_of(result).values())


def count_items(items: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        out[item] = out.get(item, 0) + 1
    return out


@dataclass(frozen=True)
class GateLine:
    """The last line of a gated run (``check``) and whether the run failed (exit status 1).

    ``text`` is empty when nothing could be read at all (the run then ends with an input
    error instead); ``tone`` is ``error``, ``warning`` (passed, but incomplete) or ``verified``.
    """

    text: str
    failed: bool
    tone: str


def gate_line(
    result: RunResult,
    config: CiteProofConfig,
    *,
    wrote_baseline: bool = False,
    fail_on_unchecked: bool = False,
) -> GateLine:
    """The "Passed: ..." or "Failed: ... (exit status 1)." line of ``citeproof check``.

    Writing a baseline accepts the run's findings, so that run passes the severity gate.
    With ``fail_on_unchecked`` a run in which some reference could not be checked against the
    registries fails too. Unreadable bibliography entries fail the run unless the gate is off.
    """
    decision = evaluate_run_gate(result.outcome, config)
    threshold = config.ci.fail_on
    coverage = registry_coverage(result)
    unchecked_text = (
        f"{coverage.unchecked} of {coverage.total} reference{'s' if coverage.total != 1 else ''} "
        "not checked against the registries"
    )
    reasons: list[str] = []
    if decision.failed and not wrote_baseline:
        if decision.failing:
            n = len(decision.failing)
            reasons.append(f"{n} new finding{'s' if n != 1 else ''} at or above '{threshold.value}'")
        if decision.regressions:
            n = len(decision.regressions)
            reasons.append(f"{n} finding{'s' if n != 1 else ''} more severe than in the baseline")
    if fail_on_unchecked and coverage.unchecked:
        reasons.append(f"{unchecked_text} (--fail-on-unchecked)")
    lost = lost_entries(result)
    if lost and threshold is not Severity.OFF:
        reasons.append(
            f"{lost} bibliography entr{'ies' if lost != 1 else 'y'} could not be read (see 'Could not read')"
        )
    failed = bool(reasons)
    tone = "error" if failed else "verified"
    if failed:
        line = "Failed: " + " and ".join(reasons) + " (exit status 1)."
    elif wrote_baseline:
        n = len(decision.failing) + len(decision.regressions)
        line = "Passed: the baseline now accepts this run's findings" + (
            f" ({n} at or above '{threshold.value}')." if n else "."
        )
    elif threshold is Severity.OFF:
        line = "Passed (the severity gate is off)."
    else:
        line = f"Passed: no new finding at or above '{threshold.value}'."
    if not failed and coverage.unchecked:
        line = line.rstrip(".") + f", but the check is incomplete: {unchecked_text}."
        tone = "warning"
    if not result.outcome.result.records and unreadable_count(result) > 0:
        line = ""
    return GateLine(text=line, failed=failed, tone=tone)
