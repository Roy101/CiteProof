"""``citeproof suppress add | list | remove``: accept individual findings, with a justification.

A suppression names a rule and the content fingerprint of one finding (its *identity*, shown in
the JSON, SARIF and HTML reports). Instead of the fingerprint, the entry key can be given: the
findings of that rule for that key in the latest run of the project are then suppressed.

Suppressions are stored in the suppression file when the project has one (``--file`` or
``rules.suppressions_file`` in ``citeproof.toml``; commit it so CI sees the same set), and
otherwise in the project state (``.citeproof/project.sqlite``). Every suppression needs a
justification; an expiry date (``--expires``) is compared with the run's ``--as-of`` date
only. Suppressed findings stay in every report, marked as suppressed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Final

import typer
from pydantic import ValidationError

from citeproof.adapters.clock import SystemClock, today_utc
from citeproof.adapters.fs.outputs import OutputDir
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import admin_config, admin_root, print_table, project_store
from citeproof.errors import InputError, UsageError
from citeproof.model.enums import SuppressionStatus
from citeproof.model.issue import SuppressionRecord
from citeproof.model.manifest import Report
from citeproof.pipeline.admin import dump_suppressions, read_suppressions
from citeproof.pipeline.service_impl import NotFoundError

__all__ = ["SUPPRESS_HELP", "register"]

SUPPRESS_HELP: Final = """Accept individual findings with a justification (external suppressions).

TARGET is the identity fingerprint of a finding (from the report), or an entry key: then the
findings of RULE for that key in the latest run are meant.

\b
Examples:
  citeproof suppress add CP-SYN-004 broken2019 --justification "Preprint without a journal"
  citeproof suppress add CP-META-003 3f2a9c... --justification "Verified by hand" --expires 2027-06-30
  citeproof suppress list
  citeproof suppress remove CP-SYN-004 broken2019
"""

_IDENTITY = re.compile(r"^[0-9a-f]{32}$")
_PREFIX = re.compile(r"^[0-9a-f]{8,32}$")
_STATUS_NAMES: Final = {
    "accepted": SuppressionStatus.ACCEPTED,
    "under-review": SuppressionStatus.UNDER_REVIEW,
    "underreview": SuppressionStatus.UNDER_REVIEW,
    "rejected": SuppressionStatus.REJECTED,
}
_FILE_OPT = Annotated[
    Path | None,
    typer.Option(
        "--file",
        "-f",
        help="Suppression file to use (default: rules.suppressions_file, else the project state).",
        metavar="FILE",
        show_default=False,
    ),
]
_RULE_ARG = Annotated[str, typer.Argument(help="Rule id, e.g. CP-SYN-004.", metavar="RULE")]
_TARGET_ARG = Annotated[
    str, typer.Argument(help="Identity fingerprint of the finding, or an entry key.", metavar="TARGET")
]


@dataclass(frozen=True)
class _Target:
    """Where suppressions live for this invocation: a YAML file, or the project state."""

    root: Path
    file: Path | None

    @property
    def label(self) -> str:
        if self.file is None:
            return "the project state (.citeproof/project.sqlite)"
        try:
            return self.file.relative_to(self.root).as_posix()
        except ValueError:
            return str(self.file)


def _target(g: GlobalOptions, file: Path | None) -> _Target:
    root = admin_root(g)
    if file is not None:
        expanded = Path(os.path.expanduser(os.fspath(file)))
        return _Target(root, (expanded if expanded.is_absolute() else Path.cwd() / expanded).resolve())
    configured = admin_config(g, root).config.rules.suppressions_file
    return _Target(root, None if configured is None else (root / configured).resolve())


def _read_file(path: Path) -> tuple[SuppressionRecord, ...]:
    if not path.exists():
        return ()
    if not path.is_file():
        raise InputError(f"suppression file {path} is not a regular file")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"suppression file {path} is not UTF-8 text") from None
    return read_suppressions(text.replace("\r\n", "\n"), source=path.name)


def _write_file(path: Path, records: tuple[SuppressionRecord, ...]) -> None:
    OutputDir(path.parent).write_bytes(path.name, dump_suppressions(records).encode("utf-8"))


def _records(t: _Target) -> tuple[SuppressionRecord, ...]:
    if t.file is not None:
        return _read_file(t.file)
    with project_store(t.root) as store:
        return () if store is None else tuple(s.record for s in store.suppressions())


def _latest_report(root: Path) -> Report:
    data = None
    with project_store(root) as store:
        runs = () if store is None else store.runs()
        for rec in reversed(runs):  # the newest finished run that kept its report
            if store is not None and rec.status == "finished" and rec.report_blob_sha256 is not None:
                data = store.report(rec.run_id)
                break
    if data is None:
        raise NotFoundError(
            "no finished run in this project to look the key up in: run 'citeproof check' first, or give the "
            "identity fingerprint shown in the report"
        )
    return Report.model_validate_json(data)


def _identities_for_key(root: Path, rule_id: str, key: str) -> tuple[str, ...]:
    report = _latest_report(root)
    wanted = key.casefold()
    found = sorted(
        {
            i.fingerprints.identity
            for i in report.result.issues
            if i.rule_id == rule_id and i.key is not None and i.key.casefold() == wanted
        }
    )
    if not found:
        raise NotFoundError(
            f"the latest run has no {rule_id} finding for key {key!r}; check the rule id and key, "
            "or give the identity fingerprint shown in the report"
        )
    return tuple(found)


def _norm_rule(rule: str) -> str:
    value = rule.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9]*-[A-Z0-9]+-[0-9]{3}", value):
        raise UsageError(f"{rule!r} is not a rule id (rule ids look like CP-SYN-004)")
    return value


@command
def add(
    rule: _RULE_ARG,
    target: _TARGET_ARG,
    justification: Annotated[
        str | None,
        typer.Option(
            "--justification",
            "-j",
            help="Why the finding is acceptable (required).",
            metavar="TEXT",
            show_default=False,
        ),
    ] = None,
    expires: Annotated[
        str | None,
        typer.Option(
            "--expires",
            help="Last day the suppression applies (compared with the run's --as-of date).",
            metavar="YYYY-MM-DD",
            show_default=False,
        ),
    ] = None,
    author: Annotated[
        str | None,
        typer.Option("--author", help="Who accepted the finding.", metavar="NAME", show_default=False),
    ] = None,
    status: Annotated[
        str,
        typer.Option(
            "--status",
            help="accepted, under-review or rejected (only accepted suppresses).",
            metavar="STATUS",
        ),
    ] = "accepted",
    file: _FILE_OPT = None,
    *,
    g: GlobalOptions,
) -> None:
    """Suppress a finding (a justification is required)."""
    if justification is None or not justification.strip():
        raise UsageError('a justification is required: add --justification "why this finding is acceptable"')
    state = _STATUS_NAMES.get(status.strip().lower().replace("_", "-"))
    if state is None:
        raise UsageError(f"--status {status}: use accepted, under-review or rejected")
    if expires is not None:
        try:
            date.fromisoformat(expires)
        except ValueError:
            raise UsageError(f"--expires {expires}: give a date like 2027-06-30") from None
    rule_id = _norm_rule(rule)
    t = _target(g, file)
    ident = target.strip().lower()
    identities = (
        (ident,) if _IDENTITY.fullmatch(ident) else _identities_for_key(t.root, rule_id, target.strip())
    )
    clock = SystemClock()
    try:
        new = [
            SuppressionRecord(
                rule_id=rule_id,
                identity=i,
                justification=justification.strip(),
                status=state,
                author=author.strip() if author and author.strip() else None,
                created=clock.now(),
                expires=expires,
            )
            for i in identities
        ]
    except ValidationError as exc:
        raise UsageError("; ".join(str(e["msg"]) for e in exc.errors(include_url=False))) from None
    c = Console.for_options(g)
    if g.dry_run:
        c.out(f"Would add to {t.label} (--dry-run, nothing written):")
        c.out(dump_suppressions(new).rstrip("\n"))
        return
    if t.file is not None:
        replaced = {(n.rule_id, n.identity, None) for n in new}
        kept = [r for r in _read_file(t.file) if (r.rule_id, r.identity, r.value) not in replaced]
        _write_file(t.file, (*kept, *new))
    else:
        with project_store(t.root, create=True) as store:
            assert store is not None
            for r in new:
                store.add_suppression(r)
    for r in new:
        c.out(f"Suppressed {r.rule_id} {r.identity[:12]} in {t.label}.")
    if state is not SuppressionStatus.ACCEPTED:
        c.note(f"note: status '{state.value}' records the decision but does not suppress the finding.")
    if t.file is None:
        c.note(
            "note: stored in the project state only. To share it with CI, set rules.suppressions_file in "
            "citeproof.toml or use --file .citeproof/suppressions.yaml."
        )


@command
def list_(file: _FILE_OPT = None, *, g: GlobalOptions) -> None:
    """List the suppressions of the project."""
    t = _target(g, file)
    records = _records(t)
    c = Console.for_options(g)
    if not records:
        c.out(f"No suppressions in {t.label}.")
        return
    today = g.as_of or today_utc(SystemClock())
    rows = []
    for r in records:
        state = r.status.value
        if r.expires is not None and r.expires < today:
            state += " (expired)"
        rows.append([r.rule_id, r.identity[:12], state, r.expires or "-", r.author or "-", r.justification])
    c.out(c.style(f"Suppressions in {t.label}", "muted"))
    print_table(c, ["RULE", "IDENTITY", "STATUS", "EXPIRES", "AUTHOR", "JUSTIFICATION"], rows)


@command
def remove(rule: _RULE_ARG, target: _TARGET_ARG, file: _FILE_OPT = None, *, g: GlobalOptions) -> None:
    """Remove a suppression (by identity fingerprint, a prefix of it, or entry key)."""
    rule_id = _norm_rule(rule)
    t = _target(g, file)
    records = _records(t)
    ident = target.strip().lower()
    doomed = []
    if _PREFIX.fullmatch(ident):
        doomed = [r for r in records if r.rule_id == rule_id and r.identity.startswith(ident)]
    if not doomed and not _IDENTITY.fullmatch(ident):
        wanted = set(_identities_for_key(t.root, rule_id, target.strip()))
        doomed = [r for r in records if r.rule_id == rule_id and r.identity in wanted]
    if not doomed:
        raise NotFoundError(
            f"no suppression of {rule_id} for {target} in {t.label}; 'citeproof suppress list' shows them"
        )
    c = Console.for_options(g)
    if g.dry_run:
        for r in doomed:
            c.out(f"Would remove {r.rule_id} {r.identity[:12]} from {t.label} (--dry-run, nothing written).")
        return
    if t.file is not None:
        _write_file(t.file, tuple(r for r in records if r not in doomed))
    else:
        with project_store(t.root) as store:
            assert store is not None
            for s in store.suppressions():
                if s.record in doomed:
                    store.delete_suppression(s.id)
    for r in doomed:
        c.out(f"Removed {r.rule_id} {r.identity[:12]} from {t.label}.")


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="suppress",
        help=SUPPRESS_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("add", help="Suppress a finding; --justification is required.", no_args_is_help=True)(add)
    sub.command("list", help="List the suppressions of the project.")(list_)
    sub.command("remove", help="Remove a suppression.", no_args_is_help=True)(remove)
    app.add_typer(sub, name="suppress")
