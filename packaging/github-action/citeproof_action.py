"""The steps of the CiteProof GitHub Action (``action.yml`` at the repository root).

Usage, one call per step of the action::

    python -I citeproof_action.py install   # a virtual environment with CiteProof in it
    python -I citeproof_action.py check     # citeproof check, then outputs, job summary, annotations
    python -I citeproof_action.py finish    # exit with the status of the check

Every input of the action arrives in an environment variable named ``CPA_<INPUT>``; no input is
ever part of a script, and every program is started with an argument list, never through a
shell, so paths with spaces, quotes or backslashes need no quoting on any runner. The script
uses the standard library only and reads nothing but the two documented reports of the run
(``report.sarif``, SARIF 2.1.0, and ``report.json``), so it does not depend on CiteProof's
internals.

The exit status of ``citeproof check`` is kept as the step output ``exit-code``; the ``check``
step itself succeeds so that the SARIF upload and the report artifact still run, and ``finish``
then exits with that status.
"""

from __future__ import annotations

import datetime
import glob
import io
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, TextIO

#: The CiteProof release this action installs by default; equal to ``citeproof.__version__``
#: of the same commit and to the ``version`` default in ``action.yml`` (a unit test checks both).
ACTION_VERSION: Final = "0.2.4"

HERE: Final = Path(__file__).resolve().parent
#: Hash-pinned runtime dependencies of :data:`ACTION_VERSION` (``uv export`` of ``uv.lock``).
REQUIREMENTS: Final = HERE / "requirements.txt"

FAIL_ON: Final = ("error", "warning", "info", "off")
#: SARIF levels at or above each ``fail-on`` value.
LEVELS_AT_OR_ABOVE: Final[Mapping[str, frozenset[str]]] = {
    "error": frozenset({"error"}),
    "warning": frozenset({"error", "warning"}),
    "info": frozenset({"error", "warning", "note"}),
    "off": frozenset(),
}
DEFAULT_BASELINE: Final = ".citeproof/baseline.json"
#: Annotations GitHub shows per step and level; more are dropped without notice.
ANNOTATIONS_PER_LEVEL: Final = 10
#: Findings listed in the job summary (the HTML report has all of them).
SUMMARY_ROWS: Final = 25
SUMMARY_MESSAGE_CHARS: Final = 240

_VERSION_RE: Final = re.compile(r"\d+(?:\.\d+){0,3}(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?")
_DATE_RE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: Code scanning category: letters, digits and ``-_./`` (it names the analysis on GitHub).
_CATEGORY_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,99}")
_GLOB_CHARS: Final = frozenset("*?[")

#: What each exit status of ``citeproof check`` means (docs/site/pages/ci.md).
EXIT_MEANING: Final[Mapping[int, str]] = {
    0: "the check ran, and nothing reached the fail-on level",
    1: "a finding at or above the fail-on level, a regression against the baseline, an entry that "
    "could not be read, or (with fail-on-unchecked) a reference that could not be checked",
    2: "wrong command-line usage, or an invalid configuration or rule file",
    3: "an input cannot be processed at all",
    4: "a required style engine is unavailable",
    5: "a snapshot is damaged, or a strict replay needed an answer the snapshot does not have",
    6: "the local database failed",
    70: "an internal error in CiteProof",
}
_LEVEL_RANK: Final[Mapping[str, int]] = {"error": 0, "warning": 1, "note": 2}
_COMMAND: Final[Mapping[str, str]] = {"error": "error", "warning": "warning", "note": "notice"}
#: Verdicts counted as "needs attention" in the outputs and the summary.
ATTENTION_VERDICTS: Final = frozenset(
    {
        "METADATA_MISMATCH",
        "ID_POINTS_ELSEWHERE",
        "IDENTIFIER_CONFLICT",
        "HYBRID_SUSPECTED",
        "AMBIGUOUS",
        "UNVERIFIED",
        "LIKELY_FABRICATED",
    }
)
#: Verdicts of references whose registry check did not complete (as ``--fail-on-unchecked``).
UNCHECKED_VERDICTS: Final = frozenset({"NOT_CHECKED", "UNRESOLVED"})
#: Why a registry gave no answer (``coverage[].unavailable_reason``), as the summary says it.
UNAVAILABLE_TEXT: Final[Mapping[str, str]] = {
    "rate_limited": "rate-limited",
    "server_error": "server error",
    "timeout": "timed out",
    "network_error": "network error",
    "anti_bot": "blocked by an anti-bot page",
    "blocked": "blocked",
    "auth_required": "needs an API key",
    "budget_exhausted": "budget exhausted",
    "unexpected_response": "unexpected response",
    "disabled": "disabled in the configuration",
    "offline": "offline run",
    "not_in_snapshot": "not in the replayed snapshot",
    "run_budget_exhausted": "request budget of the run reached",
    "privacy_blocked": "not sent under the privacy settings",
}


class ActionInputError(Exception):
    """An input of the action is invalid; the message names the input."""


# ----------------------------------------------------------------------------- inputs
def text(env: Mapping[str, str], name: str, default: str = "") -> str:
    """Input ``name`` (``CPA_<NAME>``), stripped; ``default`` when it is empty."""
    value = env.get("CPA_" + name.upper().replace("-", "_"), "").strip()
    return value or default


def flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    """A yes/no input: ``true`` or ``false`` (any case); empty gives ``default``."""
    value = text(env, name).lower()
    if not value:
        return default
    if value in ("true", "false"):
        return value == "true"
    raise ActionInputError(f"input {name}: use true or false, not {value!r}")


def choice(env: Mapping[str, str], name: str, allowed: Sequence[str], default: str) -> str:
    value = text(env, name, default).lower()
    if value not in allowed:
        raise ActionInputError(f"input {name}: use {', '.join(allowed)}, not {value!r}")
    return value


def split_words(value: str) -> list[str]:
    """Paths separated by whitespace or newlines; a path in double quotes may contain spaces.

    Backslashes are kept as they are (Windows paths); there are no other escapes. An empty
    word (``""``) is an error: it would name the current folder, so the whole workspace.
    """
    words: list[str] = []
    current: list[str] = []
    quoted = False
    started = False
    for ch in value:
        if ch == '"':
            quoted = not quoted
            started = True
        elif ch.isspace() and not quoted:
            if started:
                words.append("".join(current))
            current, started = [], False
        else:
            current.append(ch)
            started = True
    if quoted:
        raise ActionInputError('input files: a double quote (") is not closed')
    if started:
        words.append("".join(current))
    if any(not w.strip() for w in words):
        raise ActionInputError('input files: an empty file name ("") would check the whole repository')
    return words


def expand_files(patterns: Iterable[str], workspace: Path) -> list[str]:
    """Each pattern as itself, or the files and folders a glob pattern matches (``**`` crosses
    folders), relative to ``workspace``; sorted, without repeats. A glob that matches nothing is
    an error: a check that silently checks nothing must never pass. A name with glob characters
    that exists as it is written (``[draft] refs.bib``) is that file, not a pattern.

    Matches are written with ``/`` on every platform, and two names count as the same file when
    they normalize to the same path (``paper/a.bib``, ``./paper/a.bib`` and, on Windows,
    ``paper\\A.bib``): the first spelling is kept."""
    out: list[str] = []
    for pattern in patterns:
        if _GLOB_CHARS & set(pattern) and not (workspace / pattern).exists():
            found = glob.glob(pattern, root_dir=workspace, recursive=True)
            matches = sorted(Path(m).as_posix() for m in found)
            if not matches:
                raise ActionInputError(f"input files: {pattern!r} matches no file")
            out.extend(matches)
        else:
            out.append(pattern)
    seen: set[str] = set()
    unique: list[str] = []
    for name in out:
        key = os.path.normcase(os.path.normpath(name))
        if key not in seen:
            seen.add(key)
            unique.append(name)
    return unique


def lines(value: str) -> list[str]:
    """One argument per non-empty line (``extra-args``); nothing is split or unquoted."""
    return [line.strip() for line in value.splitlines() if line.strip()]


@dataclass(frozen=True)
class CheckInputs:
    files: tuple[str, ...]
    project_root: Path
    out: Path
    formats: tuple[str, ...]
    fail_on: str
    fail_on_unchecked: bool
    baseline: str | None
    config: str | None
    replay: str | None
    strict: bool
    as_of: str | None
    contact_email: str
    sarif: bool
    sarif_category: str
    annotations: bool
    summary: bool
    extra_args: tuple[str, ...]


def read_check_inputs(env: Mapping[str, str], workspace: Path) -> CheckInputs:
    """Validate every input of the ``check`` step; raise :class:`ActionInputError` on the first
    invalid one."""
    files = expand_files(split_words(text(env, "files")), workspace)
    if not files:
        raise ActionInputError("input files: name at least one .bib, .tex, .aux, .bcf, .bbl or .pdf file")
    project_root = (workspace / text(env, "project-root", ".")).resolve()
    if not project_root.is_dir():
        raise ActionInputError(f"input project-root: {project_root} is not a folder")
    sarif = flag(env, "sarif", False)
    if sarif and project_root != workspace.resolve():
        raise ActionInputError(
            "input sarif: code scanning needs the paths of the report relative to the repository; "
            "keep project-root at '.' (the repository root) when uploading SARIF"
        )
    formats = ["json", "sarif"]
    for name in text(env, "formats").replace(",", " ").split():
        if name.lower() not in formats:
            formats.append(name.lower())
    baseline_value = text(env, "baseline", DEFAULT_BASELINE)
    baseline: str | None = None
    if baseline_value.lower() != "none":
        baseline_file = project_root / baseline_value
        if baseline_file.is_file():
            baseline = str(baseline_file)
        elif baseline_value != DEFAULT_BASELINE:  # the default one is used once it is committed
            raise ActionInputError(f"input baseline: {baseline_file} does not exist")
    as_of = text(env, "as-of") or None
    if as_of is not None and not _valid_date(as_of):
        raise ActionInputError(f"input as-of: use a date YYYY-MM-DD, not {as_of!r}")
    out = (workspace / text(env, "out", "citeproof-out")).resolve()
    if out == workspace.resolve() or out == project_root:
        raise ActionInputError(
            "input out: use a folder of its own for the reports (the stale reports in it are removed "
            "before the check), not the repository root or project-root"
        )
    category = text(env, "sarif-category", "citeproof")
    if not _CATEGORY_RE.fullmatch(category):
        raise ActionInputError(
            f"input sarif-category: use letters, digits and - _ . / (at most 100), not {category!r}"
        )
    replay = text(env, "replay") or None
    annotations_mode = choice(env, "annotations", ("auto", "true", "false"), "auto")
    return CheckInputs(
        files=tuple(files),
        project_root=project_root,
        out=out,
        formats=tuple(formats),
        fail_on=choice(env, "fail-on", FAIL_ON, "error"),
        fail_on_unchecked=flag(env, "fail-on-unchecked", True),
        baseline=baseline,
        config=text(env, "config") or None,
        replay=replay,
        strict=flag(env, "strict", True) and replay is not None,
        as_of=as_of,
        contact_email=text(env, "contact-email"),
        sarif=sarif,
        sarif_category=category,
        annotations=annotations_mode == "true" or (annotations_mode == "auto" and not sarif),
        summary=flag(env, "summary", True),
        extra_args=tuple(lines(env.get("CPA_EXTRA_ARGS", ""))),
    )


def _valid_date(value: str) -> bool:
    if not _DATE_RE.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def check_argv(exe: str, inputs: CheckInputs) -> list[str]:
    """The ``citeproof check`` command line of the step. The files come last, after ``--``, so
    that a file name starting with ``-`` (matched by a glob) is never read as an option."""
    argv = [exe, "check", "--project-root", str(inputs.project_root)]
    argv += ["--out", str(inputs.out), "--format", ",".join(inputs.formats), "--fail-on", inputs.fail_on]
    if inputs.fail_on_unchecked:
        argv.append("--fail-on-unchecked")
    if inputs.baseline is not None:
        argv += ["--baseline", inputs.baseline]
    if inputs.config is not None:
        argv += ["--config", inputs.config]
    if inputs.replay is not None:
        argv += ["--replay", inputs.replay]
        if inputs.strict:
            argv.append("--strict")
    if inputs.as_of is not None:
        argv += ["--as-of", inputs.as_of]
    argv.append("--no-color")
    argv += inputs.extra_args
    argv += ["--", *inputs.files]
    return argv


def child_env(env: Mapping[str, str], inputs: CheckInputs) -> dict[str, str]:
    """The environment of ``citeproof``: the step's own, UTF-8 output and no colour codes, and
    the contact email when the input gives one (it is never printed)."""
    out = {k: v for k, v in env.items() if not k.startswith("CPA_")}
    out.update({"NO_COLOR": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    if inputs.contact_email:
        out["CITEPROOF_CONTACT_EMAIL"] = inputs.contact_email
    return out


# ----------------------------------------------------------------------------- reports
@dataclass(frozen=True)
class Finding:
    level: str  # error, warning or note
    rule: str
    message: str
    path: str | None  # relative to the workspace, with forward slashes
    line: int | None
    end_line: int | None


@dataclass
class RunFacts:
    """What the outputs, the summary and the annotations say about a run."""

    exit_code: int
    findings: list[Finding] = field(default_factory=list)
    suppressed: int = 0
    verdicts: dict[str, int] = field(default_factory=dict)
    #: References that could not be read (never looked up; the check reports them as findings).
    unreadable: int = 0
    #: Why the registries gave no answer for the references not checked.
    unavailable: tuple[str, ...] = ()
    result_hash: str = ""
    snapshot_id: str = ""
    version: str = ""
    mode: str = ""

    def count(self, level: str) -> int:
        return sum(1 for f in self.findings if f.level == level)

    @property
    def references(self) -> int:
        return sum(self.verdicts.values())

    @property
    def verified(self) -> int:
        return self.verdicts.get("VERIFIED", 0)

    @property
    def verified_with_corrections(self) -> int:
        return self.verdicts.get("VERIFIED_WITH_CORRECTIONS", 0)

    @property
    def needs_attention(self) -> int:
        return sum(n for v, n in self.verdicts.items() if v in ATTENTION_VERDICTS)

    @property
    def unchecked(self) -> int:
        """References not checked against the registries, as ``--fail-on-unchecked`` counts
        them: a reference that could not be read is not among them."""
        total = sum(n for v, n in self.verdicts.items() if v in UNCHECKED_VERDICTS)
        return max(0, total - self.unreadable)


def workspace_path(uri: str, project_root: Path, workspace: Path) -> str | None:
    """A SARIF artifact URI (relative to the project root) as a path relative to the workspace,
    or None when it lies outside it."""
    if not uri or "://" in uri or uri.startswith("file:"):
        return None
    full = (project_root / uri).resolve()
    try:
        return full.relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return None


def sarif_findings(
    sarif: Mapping[str, Any], project_root: Path, workspace: Path
) -> tuple[list[Finding], int]:
    """The unsuppressed results of the first run that are not unchanged from or absent in the
    baseline, and the number of suppressed results."""
    findings: list[Finding] = []
    suppressed = 0
    runs = sarif.get("runs") or [{}]
    for result in runs[0].get("results") or []:
        if result.get("suppressions"):
            suppressed += 1
            continue
        if result.get("baselineState") in ("unchanged", "absent"):
            continue
        level = str(result.get("level") or "warning")
        if level not in _LEVEL_RANK:
            continue  # "none": informational only
        path = line = end_line = None
        locations = result.get("locations") or []
        if locations:
            physical = locations[0].get("physicalLocation") or {}
            uri = str((physical.get("artifactLocation") or {}).get("uri") or "")
            path = workspace_path(uri, project_root, workspace)
            region = physical.get("region") or {}
            line = region.get("startLine")
            end_line = region.get("endLine", line)
        message = str((result.get("message") or {}).get("text") or "")
        findings.append(Finding(level, str(result.get("ruleId") or ""), message, path, line, end_line))
    findings.sort(key=lambda f: (_LEVEL_RANK[f.level], f.path or "", f.line or 0, f.rule))
    return findings, suppressed


def report_verdicts(report: Mapping[str, Any]) -> dict[str, int]:
    """Verdicts per publication (duplicates counted once), as the command's own summary."""
    for metric in (report.get("result") or {}).get("metrics") or []:
        if metric.get("key") == "verdict_distribution" and metric.get("population") == "unique_publications":
            breakdown = metric.get("breakdown") or {}
            return {str(k): int(v) for k, v in breakdown.items()}
    return {}


def report_coverage(report: Mapping[str, Any]) -> tuple[int, tuple[str, ...]]:
    """``(references that could not be read, why registries gave no answer)`` from the
    verifications of ``report.json``."""
    unreadable = 0
    reasons: set[str] = set()
    for v in (report.get("result") or {}).get("verifications") or []:
        if v.get("verdict") not in UNCHECKED_VERDICTS:
            continue
        if v.get("read_tier") == "unreadable":
            unreadable += 1
            continue
        for row in v.get("coverage") or []:
            reason = row.get("unavailable_reason")
            if isinstance(reason, str) and reason in UNAVAILABLE_TEXT:
                reasons.add(UNAVAILABLE_TEXT[reason])
    return unreadable, tuple(sorted(reasons))


def read_facts(exit_code: int, inputs: CheckInputs, workspace: Path) -> RunFacts:
    facts = RunFacts(exit_code=exit_code)
    sarif_file = inputs.out / "report.sarif"
    json_file = inputs.out / "report.json"
    if sarif_file.is_file():
        sarif = json.loads(sarif_file.read_bytes())
        facts.findings, facts.suppressed = sarif_findings(sarif, inputs.project_root, workspace)
    if json_file.is_file():
        report = json.loads(json_file.read_bytes())
        manifest = report.get("manifest") or {}
        facts.verdicts = report_verdicts(report)
        facts.unreadable, facts.unavailable = report_coverage(report)
        facts.result_hash = str(manifest.get("result_hash") or "")
        facts.snapshot_id = str(manifest.get("snapshot_id") or "")
        facts.version = str((manifest.get("versions") or {}).get("citeproof") or "")
        facts.mode = str(manifest.get("mode") or "")
    return facts


# ----------------------------------------------------------------------------- GitHub files
def escape_data(value: str) -> str:
    """A workflow-command message (actions/toolkit ``escapeData``)."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(value: str) -> str:
    """A workflow-command property (actions/toolkit ``escapeProperty``)."""
    return escape_data(value).replace(":", "%3A").replace(",", "%2C")


def annotation_lines(findings: Sequence[Finding]) -> tuple[list[str], int]:
    """``::error``/``::warning``/``::notice`` commands for at most
    :data:`ANNOTATIONS_PER_LEVEL` findings per level, and how many were left out."""
    shown: dict[str, int] = {}
    out: list[str] = []
    left_out = 0
    for f in findings:
        if shown.get(f.level, 0) >= ANNOTATIONS_PER_LEVEL:
            left_out += 1
            continue
        shown[f.level] = shown.get(f.level, 0) + 1
        props = []
        if f.path is not None:
            props.append(f"file={escape_property(f.path)}")
            if f.line:
                props.append(f"line={int(f.line)}")
                props.append(f"endLine={int(f.end_line or f.line)}")
        if f.rule:
            props.append(f"title={escape_property(f.rule)}")
        out.append(f"::{_COMMAND[f.level]} {','.join(props)}::{escape_data(f.message)}")
    return out, left_out


def write_outputs(target: TextIO, values: Mapping[str, str]) -> None:
    """``name=value`` lines for ``$GITHUB_OUTPUT``; a value with a line break uses a delimiter
    that cannot occur in it."""
    for name, value in values.items():
        if "\n" in value or "\r" in value:
            delimiter = f"CITEPROOF_{uuid.uuid4().hex}"
            target.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")
        else:
            target.write(f"{name}={value}\n")


def md_cell(value: str, limit: int = SUMMARY_MESSAGE_CHARS) -> str:
    """Text for a Markdown table cell: one line, no HTML, and no Markdown syntax (a backslash
    first, so that an escape in the text cannot cancel the escape of a table separator)."""
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    for old, new in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;")):
        value = value.replace(old, new)
    return _MD_SPECIAL.sub(lambda m: "\\" + m.group(0), value)


#: Characters with a meaning in GitHub Markdown, escaped in summary cells.
_MD_SPECIAL: Final = re.compile(r"[\\`*_{}\[\]()#+!|~]")


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def outcome(exit_code: int) -> str:
    return "passed" if exit_code == 0 else "failed" if exit_code == 1 else "error"


def summary_markdown(facts: RunFacts, inputs: CheckInputs, artifact: str) -> str:
    """The job summary of one run."""
    word = {"passed": "passed", "failed": "failed", "error": "could not run"}[outcome(facts.exit_code)]
    meaning = EXIT_MEANING.get(facts.exit_code, "an unexpected exit status")
    out = [f"### CiteProof check {word}", "", f"Exit status {facts.exit_code}: {meaning}.", ""]
    if facts.references:
        out += [
            "| References | Verified | Verified with corrections | Need attention | Not checked |",
            "| ---: | ---: | ---: | ---: | ---: |",
            f"| {facts.references} | {facts.verified} | {facts.verified_with_corrections} "
            f"| {facts.needs_attention} | {facts.unchecked} |",
            "",
        ]
    if facts.unchecked:
        why = f" ({', '.join(facts.unavailable)})" if facts.unavailable else ""
        if not inputs.fail_on_unchecked:
            effect = "This does not fail the check; set fail-on-unchecked to make it fail."
        elif facts.exit_code == 1:
            effect = "This fails the check (fail-on-unchecked)."
        else:
            effect = ""
        out += [
            f"{plural(facts.unchecked, 'reference')} could not be checked against the registries{why}. "
            + effect,
            "",
        ]
    if facts.unreadable:
        out += [
            f"{plural(facts.unreadable, 'reference')} could not be read, so "
            + ("it was" if facts.unreadable == 1 else "they were")
            + " not looked up (see the findings).",
            "",
        ]
    if facts.exit_code in (0, 1):
        out += [
            f"Findings: {plural(facts.count('error'), 'error')}, "
            f"{plural(facts.count('warning'), 'warning')}, {plural(facts.count('note'), 'note')}"
            + (f", {facts.suppressed} suppressed" if facts.suppressed else "")
            + f". Fail-on level: {inputs.fail_on}"
            + (", compared with the baseline" if inputs.baseline else "")
            + ".",
            "",
        ]
    if facts.findings:
        out += ["| Level | Rule | Location | Finding |", "| --- | --- | --- | --- |"]
        for f in facts.findings[:SUMMARY_ROWS]:
            where = f"{f.path}:{f.line}" if f.path and f.line else (f.path or "")
            out.append(f"| {f.level} | {md_cell(f.rule)} | {md_cell(where)} | {md_cell(f.message)} |")
        if len(facts.findings) > SUMMARY_ROWS:
            out.append("")
            out.append(f"{len(facts.findings) - SUMMARY_ROWS} more findings are listed in the HTML report.")
        out.append("")
    if artifact:
        out += [f"The reports are in the workflow artifact `{md_cell(artifact)}`.", ""]
    tail = [f"CiteProof {facts.version}"] if facts.version else []
    if facts.mode:
        tail.append(f"mode {facts.mode}")
    if facts.result_hash:
        tail.append(f"result hash `{facts.result_hash[:16]}`")
    if tail:
        out += [" · ".join(tail), ""]
    return "\n".join(out)


def log_command(level: str, message: str) -> None:
    """A workflow command of the action itself (``error``, ``warning`` or ``notice``)."""
    print(f"::{level} title=CiteProof::{escape_data(message)}", flush=True)


def _append(env_name: str, env: Mapping[str, str], content: str) -> None:
    target = env.get(env_name)
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(content)


# ----------------------------------------------------------------------------- steps
def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def venv_citeproof(venv: Path) -> Path:
    return venv / ("Scripts/citeproof.exe" if os.name == "nt" else "bin/citeproof")


def run(argv: Sequence[str], env: Mapping[str, str] | None = None, cwd: Path | None = None) -> int:
    """Run a program with its output in the log. Workflow commands are switched off meanwhile
    (``::stop-commands::``), so text from a .bib file or a registry that the program prints can
    never be taken as a command by the runner."""
    token = uuid.uuid4().hex
    print(f"::stop-commands::{token}", flush=True)
    try:
        print("$ " + " ".join(argv), flush=True)  # the paths in it come from the inputs
        environ = None if env is None else dict(env)
        return subprocess.run(list(argv), env=environ, cwd=cwd, check=False).returncode  # noqa: S603
    finally:
        print(f"::{token}::", flush=True)


def install(env: Mapping[str, str]) -> int:
    """Create ``$RUNNER_TEMP/citeproof-action/venv`` and install CiteProof into it.

    The default version installs its locked dependencies with ``--require-hashes`` and then
    CiteProof itself without dependencies; another version is resolved by pip normally.
    """
    version = text(env, "version", ACTION_VERSION)
    if not _VERSION_RE.fullmatch(version):
        raise ActionInputError(f"input version: {version!r} is not a release number such as {ACTION_VERSION}")
    wheel = text(env, "wheel")
    if wheel and not (wheel.endswith(".whl") and Path(wheel).is_file()):
        raise ActionInputError(f"input wheel: {wheel} is not a .whl file")
    package = wheel or f"citeproof=={version}"
    venv = Path(env.get("RUNNER_TEMP") or ".").resolve() / "citeproof-action" / "venv"
    marker = venv / "citeproof-action-package.txt"
    # a second use in the job reuses the environment; a wheel is named by its size and time too
    stamp = ""
    if wheel:
        st = Path(wheel).stat()
        stamp = f"{st.st_size} {st.st_mtime_ns}\n"
    identity = f"{package}\n{stamp}{sys.executable}\n"
    exe = venv_citeproof(venv)
    if not (marker.is_file() and marker.read_text(encoding="utf-8") == identity and exe.is_file()):
        if run([sys.executable, "-m", "venv", "--clear", str(venv)]) != 0:
            return 1
        pip = [str(venv_python(venv)), "-m", "pip", "--disable-pip-version-check", "--no-input"]
        locked = bool(wheel) or version == ACTION_VERSION
        if locked:
            steps = [
                [*pip, "install", "--require-hashes", "--progress-bar", "off", "-r", str(REQUIREMENTS)],
                [*pip, "install", "--no-deps", "--progress-bar", "off", package],
            ]
        else:
            log_command("notice", f"installing {package}; its dependencies are not hash-pinned")
            steps = [[*pip, "install", "--progress-bar", "off", package]]
        for argv in [*steps, [*pip, "check"]]:
            if run(argv) != 0:
                log_command("error", f"could not install {package} (is it published on PyPI?)")
                return 1
        marker.write_text(identity, encoding="utf-8")
    probe = subprocess.run([str(exe), "--version"], capture_output=True, text=True, check=False)  # noqa: S603
    first = (probe.stdout.strip().splitlines() or [""])[0]  # "citeproof X.Y.Z"
    installed = first.split()[-1] if first.startswith("citeproof ") else ""
    if probe.returncode != 0 or not installed or (not wheel and installed != version):
        log_command("error", f"{exe} --version printed {first!r}, expected citeproof {version}")
        return 1
    print(first)
    _append("GITHUB_OUTPUT", env, f"citeproof={exe}\nversion={installed}\n")
    return 0


def set_sarif_category(sarif_file: Path, category: str) -> None:
    """Name the analysis of ``sarif_file`` after ``category``: code scanning takes the category
    from ``runs[].automationDetails.id`` when the file has one (its ``category`` input is then
    ignored), so each job of a matrix, or each use of the action in a job, keeps its own
    alerts."""
    data = json.loads(sarif_file.read_bytes())
    for run_ in data.get("runs") or []:
        details = run_.setdefault("automationDetails", {})
        details["id"] = category.rstrip("/") + "/"
    sarif_file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def export_snapshot(exe: str, facts: RunFacts, inputs: CheckInputs, env: Mapping[str, str]) -> Path | None:
    """Write the snapshot of an online run to ``<out>/run.cpsnap``, so that the run can be
    replayed exactly (``citeproof check ... --replay run.cpsnap --strict``). A replay records no
    new snapshot. A failed export is a warning: the check itself has finished."""
    if facts.mode != "online" or not facts.snapshot_id:
        return None
    target = inputs.out / "run.cpsnap"
    argv = [exe, "snapshot", "export", facts.snapshot_id, "--output", str(target)]
    if run(argv, env, inputs.project_root) != 0:
        log_command("warning", "the snapshot of the run could not be exported")
        return None
    return target


def check(env: Mapping[str, str]) -> int:
    """Run ``citeproof check`` and publish what it found. Succeeds unless an input is invalid."""
    workspace = Path(env.get("GITHUB_WORKSPACE") or os.getcwd()).resolve()
    inputs = read_check_inputs(env, workspace)
    exe = text(env, "citeproof")
    if not exe:
        raise ActionInputError("the install step did not report the citeproof program")
    for stale in ("report.json", "report.sarif", "report.html", "run.cpsnap"):
        (inputs.out / stale).unlink(missing_ok=True)
    sys.stdout.flush()
    code = run(check_argv(exe, inputs), child_env(env, inputs), cwd=workspace)
    facts = read_facts(code, inputs, workspace) if code in (0, 1) else RunFacts(exit_code=code)
    snapshot = export_snapshot(exe, facts, inputs, child_env(env, inputs))
    artifact = text(env, "artifact-name")
    left_out = 0
    if inputs.annotations:
        commands, left_out = annotation_lines(facts.findings)
        for line in commands:
            print(line)
    if inputs.summary:
        md = summary_markdown(facts, inputs, artifact)
        if left_out:
            md += f"\n{left_out} findings are not shown as annotations (GitHub shows ten per level).\n"
        _append("GITHUB_STEP_SUMMARY", env, md)
    report = inputs.out
    upload = inputs.sarif and (report / "report.sarif").is_file()
    if upload:
        set_sarif_category(report / "report.sarif", inputs.sarif_category)
    values = {
        "exit-code": str(code),
        "result": outcome(code),
        "references": str(facts.references),
        "verified": str(facts.verified),
        "verified-with-corrections": str(facts.verified_with_corrections),
        "needs-attention": str(facts.needs_attention),
        "unchecked": str(facts.unchecked),
        "errors": str(facts.count("error")),
        "warnings": str(facts.count("warning")),
        "notes": str(facts.count("note")),
        "result-hash": facts.result_hash,
        "snapshot-file": str(snapshot) if snapshot is not None else "",
        "report-dir": str(report),
        "sarif-file": str(report / "report.sarif") if (report / "report.sarif").is_file() else "",
        "upload-sarif": "true" if upload else "false",
        "json-file": str(report / "report.json") if (report / "report.json").is_file() else "",
        "html-file": str(report / "report.html") if (report / "report.html").is_file() else "",
    }
    target = env.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            write_outputs(fh, values)
    return 0


#: Steps of the action whose failure ``finish`` reports (``CPA_<NAME>_OUTCOME``).
UPLOAD_STEPS: Final[Mapping[str, str]] = {
    "sarif": "the upload to code scanning",
    "artifact": "the upload of the report artifact",
}


def finish(env: Mapping[str, str]) -> int:
    """Exit with the status of the check (70 when the check step reported none, 1 when the check
    passed but an upload failed). A check stopped by a signal (``-9``) exits with 128 + N."""
    failed = [what for name, what in UPLOAD_STEPS.items() if text(env, f"{name}-outcome") == "failure"]
    for what in failed:
        log_command("error", f"{what} failed (see that step); the check result is reported below")
    raw = text(env, "exit-code")
    if not re.fullmatch(r"-?[0-9]{1,3}", raw):
        log_command("error", "the check step reported no exit status")
        return 70
    code = int(raw)
    if code < 0:
        log_command("error", f"citeproof check was terminated by signal {-code}")
        return 128 - code
    if code != 0:
        meaning = EXIT_MEANING.get(code, "an unexpected exit status")
        log_command("error", f"citeproof check exited with status {code}: {meaning}")
        return code
    return 1 if failed else 0


def utf8_streams() -> None:
    """Write UTF-8 to the log on every runner. ``-I`` makes Python ignore ``PYTHONIOENCODING``,
    and on Windows a pipe would otherwise use the ANSI code page, which cannot encode every
    author name or title a finding quotes."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper) and stream.encoding.lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    utf8_streams()
    args = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if env is None else env
    steps = {"install": install, "check": check, "finish": finish}
    if len(args) != 1 or args[0] not in steps:
        print("usage: citeproof_action.py install|check|finish", file=sys.stderr)
        return 2
    try:
        return steps[args[0]](environ)
    except ActionInputError as exc:
        print(f"::error title=CiteProof action::{escape_data(str(exc))}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
