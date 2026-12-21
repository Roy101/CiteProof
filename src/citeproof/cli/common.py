"""Shared command-line plumbing: global options, run preparation, terminal output and exit codes.

* **Global options** (ARCHITECTURE.md section 20) are accepted before the command
  (``citeproof --offline check refs.bib``) and after it (``citeproof check refs.bib
  --offline``); :func:`command` adds them to a command function and hands it one
  :class:`GlobalOptions` value. A value given after the command wins.
* **Zero configuration.** ``citeproof check paper.bib`` needs no flags: a folder is expanded
  to the bibliography, LaTeX, ``.aux``/``.bcf``/``.bbl`` and PDF files in it, the project
  root defaults to the folder that holds the inputs, and the reports go to
  ``citeproof-out/`` there (JSON and HTML unless ``--format`` or the configuration says
  otherwise).
* **Reference lists.** A plain-text reference list (``.txt``) or a Word / OpenDocument file
  (``.docx``, ``.odt``) is read when it is named on the command line; a folder scan never
  picks one up (a ``notes.txt`` next to the paper is not a bibliography). ``-`` reads the list
  from standard input (:func:`stage_stdin`).
* **Run options.** :func:`prepare_run` turns the global options into the validated
  configuration (:func:`~citeproof.pipeline.service_impl.load_project_config`) and
  :class:`~citeproof.config.models.RunOptions`. ``--as-of`` defaults to today's UTC date from
  :mod:`citeproof.adapters.clock`; a replay takes the snapshot's date, and a different
  ``--as-of`` is a usage error.
* **Output.** The terminal summary leads with the findings that need attention (likely
  fabricated references, identifiers that point to another work, retracted works, cited keys
  missing from the bibliography and uncited entries), then a compact summary and the report
  paths, and ends with the closing line of :mod:`citeproof.branding` (``<3`` for the heart
  where the terminal cannot print it). ``--verbose`` lists every reference and finding,
  ``--quiet`` prints errors only.
  Colour is used only on a terminal, never when ``NO_COLOR`` is set or ``--no-color`` is
  given, and always next to a text label.
* **Exit codes** (ARCHITECTURE.md section 16): every :class:`~citeproof.errors.CiteProofError`
  is printed as ``error: <what happened>`` plus a line saying what to do next, and ends the
  process with its ``exit_code``; anything else is an internal error (exit 70).
"""

from __future__ import annotations

import atexit
import contextlib
import copy
import functools
import hashlib
import inspect
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import typing
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Final, Literal, TextIO

import typer
from pydantic import ValidationError

from citeproof import __version__
from citeproof.adapters.accounts import private_folder
from citeproof.adapters.clock import SystemClock, today_utc
from citeproof.adapters.fs.inputs import decode_text
from citeproof.adapters.fs.outputs import OutputDir
from citeproof.branding import terminal_tagline
from citeproof.config.loader import SECRET_ENV_EMAIL, LoadedConfig, default_user_config_path
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.errors import (
    LEGACY_DOCUMENT_HINT,
    CiteProofError,
    ConfigError,
    GateFailed,
    InputError,
    InternalError,
    SandboxError,
    SnapshotError,
    StorageError,
    UsageError,
)
from citeproof.model.enums import ReadTier, RunMode, Severity
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.model.record import BibRecord
from citeproof.pipeline.attention import (
    AttentionSummary,
    Finding,
    attention,
    count_items,
    publication_of,
    publications,
)
from citeproof.pipeline.folders import skipped_note, split_folder_pdfs
from citeproof.pipeline.service_impl import (
    MAX_PASTED_BYTES,
    PASTED_FILE_NAME,
    RunEnvironment,
    RunRequest,
    RunResult,
    canonical_bytes,
    execute_run,
    load_project_config,
    tex_bibliography,
    user_store_path,
)
from citeproof.plugins import PluginSet, discover
from citeproof.report.html_report import (
    VERDICT_LABEL,
    VERDICT_ORDER,
    format_location,
)
from citeproof.report.reflist_exports import DOI_ONLY_REASON

__all__ = [
    "INPUT_SUFFIXES",
    "REFLIST_SUFFIXES",
    "STDIN_INPUT",
    "Console",
    "GlobalOptions",
    "PreparedRun",
    "command",
    "command_hiding",
    "discover_plugins",
    "expand_inputs",
    "find_project_root",
    "prepare_run",
    "print_summary",
    "root_callback",
    "run_and_report",
    "stage_stdin",
]

#: File suffixes a folder given as input contributes (case-insensitive).
INPUT_SUFFIXES: Final[tuple[str, ...]] = (".aux", ".bbl", ".bcf", ".bib", ".pdf", ".tex")
#: Reference lists (plain text, Word, OpenDocument): read only when named, never by a folder scan.
REFLIST_SUFFIXES: Final[tuple[str, ...]] = (".txt", ".docx", ".odt")
#: The input name that reads a reference list from standard input.
STDIN_INPUT: Final = "-"
#: Most bytes read from standard input (the longest list the reader ever accepts).
MAX_STDIN_BYTES: Final = MAX_PASTED_BYTES
#: Inputs of a check, as named in messages.
_INPUTS_TEXT: Final = ".bib, .tex, .aux, .bcf, .bbl or .pdf files, or folders that contain them"
#: Folders never searched when a folder is given as input.
_SKIP_DIRS: Final[frozenset[str]] = frozenset({"citeproof-out", "node_modules", "__pycache__", "_minted"})
#: Upper bound on the files one folder input contributes.
MAX_FOLDER_FILES: Final = 500
#: Formats written when neither ``--format`` nor the configuration chooses any (``reflist``
#: writes files only for a run that read a plain-text reference list).
DEFAULT_CLI_FORMATS: Final[tuple[str, ...]] = ("json", "html", "reflist")
#: Findings listed in the default summary before "... and N more".
_ATTENTION_LIMIT: Final = 12
_GLOBAL_PANEL: Final = "Global options"


# ----------------------------------------------------------------------------- global options
@dataclass(frozen=True)
class GlobalOptions:
    """The global options of one invocation (ARCHITECTURE.md section 20)."""

    config: Path | None = None
    sets: tuple[str, ...] = ()
    offline: bool = False
    replay: str | None = None
    strict: bool = False
    as_of: str | None = None
    dry_run: bool = False
    no_store: bool = False
    project_root: Path | None = None
    out: Path | None = None
    formats: tuple[str, ...] = ()
    quiet: bool = False
    verbose: bool = False
    no_color: bool = False

    def merged(self, outer: GlobalOptions | None) -> GlobalOptions:
        """These options over ``outer`` (the ones given before the command)."""
        if outer is None:
            return self
        values: dict[str, Any] = {}
        for f in fields(self):
            mine = getattr(self, f.name)
            values[f.name] = mine if mine not in (None, False, ()) else getattr(outer, f.name)
        if self.sets and outer.sets:
            values["sets"] = (*outer.sets, *self.sets)
        return GlobalOptions(**values)


def _opt(*decls: str, help: str, metavar: str | None = None) -> Any:
    return typer.Option(*decls, help=help, metavar=metavar, rich_help_panel=_GLOBAL_PANEL, show_default=False)


_KW = inspect.Parameter.KEYWORD_ONLY

#: (parameter name, GlobalOptions field, typer annotation) of every global option.
_GLOBAL_PARAMS: Final[tuple[tuple[str, str, Any], ...]] = (
    (
        "g_config",
        "config",
        Annotated[
            Path | None,
            _opt(
                "--config",
                help="Project configuration file (default: citeproof.toml in the project root).",
                metavar="FILE",
            ),
        ],
    ),
    (
        "g_set",
        "sets",
        Annotated[
            list[str] | None,
            _opt(
                "--set",
                help="Override one setting, e.g. --set ci.fail_on=warning (repeatable).",
                metavar="KEY=VALUE",
            ),
        ],
    ),
    (
        "g_offline",
        "offline",
        Annotated[
            bool, _opt("--offline", help="Do not contact any registry; answer from the local cache only.")
        ],
    ),
    (
        "g_replay",
        "replay",
        Annotated[
            str | None,
            _opt(
                "--replay",
                help="Answer every lookup from a snapshot (.cpsnap file or snapshot id).",
                metavar="SNAPSHOT",
            ),
        ],
    ),
    (
        "g_strict",
        "strict",
        Annotated[bool, _opt("--strict", help="With a snapshot: fail when a lookup was not recorded in it.")],
    ),
    (
        "g_as_of",
        "as_of",
        Annotated[
            str | None,
            _opt("--as-of", help="Reference date of the run (default: today, UTC).", metavar="YYYY-MM-DD"),
        ],
    ),
    (
        "g_dry_run",
        "dry_run",
        Annotated[bool, _opt("--dry-run", help="Write no report files and no project state.")],
    ),
    (
        "g_no_store",
        "no_store",
        Annotated[bool, _opt("--no-store", help="Also keep no cache, evidence or snapshot on disk.")],
    ),
    (
        "g_project_root",
        "project_root",
        Annotated[
            Path | None,
            _opt(
                "--project-root",
                help="Project folder (default: the folder that holds the inputs).",
                metavar="DIR",
            ),
        ],
    ),
    (
        "g_out",
        "out",
        Annotated[
            Path | None,
            _opt(
                "--out",
                help="Folder for the report files (default: citeproof-out in the project).",
                metavar="DIR",
            ),
        ],
    ),
    (
        "g_format",
        "formats",
        Annotated[
            str | None,
            _opt(
                "--format",
                help="Report formats, comma-separated (default: json,html,reflist): json, csv, sarif, html, "
                "diff, suggestions, bib-corrected, bib-extracted, bib-review, migration-map, duplicates, "
                "reflist (corrected, annotated and .bib files of a pasted or .txt/.docx/.odt list); "
                "bib = the three bib-* formats, all = every format.",
                metavar="LIST",
            ),
        ],
    ),
    ("g_quiet", "quiet", Annotated[bool, _opt("--quiet", "-q", help="Print errors only.")]),
    (
        "g_verbose",
        "verbose",
        Annotated[bool, _opt("--verbose", "-v", help="List every reference and finding.")],
    ),
    (
        "g_no_color",
        "no_color",
        Annotated[bool, _opt("--no-color", help="Never use colour (NO_COLOR is honoured too).")],
    ),
)


def _global_from_kwargs(kwargs: dict[str, Any]) -> GlobalOptions:
    values: dict[str, Any] = {}
    for pname, fname, _ann in _GLOBAL_PARAMS:
        raw = kwargs.pop(pname, None)
        if fname == "sets":
            values[fname] = tuple(raw or ())
        elif fname == "formats":
            if raw is not None and not raw.strip(" ,"):
                raise UsageError("--format needs at least one format name, e.g. --format json,html")
            values[fname] = tuple(p.strip() for p in (raw or "").split(",") if p.strip())
        elif raw is not None:
            values[fname] = raw
    return GlobalOptions(**values)


def _checked_globals(kwargs: dict[str, Any], ctx: Any) -> GlobalOptions:
    """:func:`_global_from_kwargs`, with a usage error printed like every other error."""
    try:
        return _global_from_kwargs(kwargs)
    except UsageError as exc:
        name = _command_name(ctx) if _is_context(ctx) else None
        with handle_errors(Console(), command_name=name):
            raise exc from None
    raise AssertionError("unreachable")  # pragma: no cover


def _hidden(ann: Any) -> Any:
    """``ann`` with its option left out of ``--help`` (still parsed, so it can be refused)."""
    base, *extras = typing.get_args(ann)
    info = copy.copy(extras[0])
    info.hidden = True
    return Annotated[base, info]


def _global_parameters(hidden: frozenset[str] = frozenset()) -> list[inspect.Parameter]:
    out = []
    for pname, fname, ann in _GLOBAL_PARAMS:
        default: Any = (
            False
            if fname in ("offline", "strict", "dry_run", "no_store", "quiet", "verbose", "no_color")
            else None
        )
        annotation = _hidden(ann) if fname in hidden else ann
        out.append(inspect.Parameter(pname, _KW, default=default, annotation=annotation))
    return out


def root_callback(fn: Callable[..., None]) -> Callable[..., None]:
    """Give the root callback the global options (they end up in ``ctx.obj``)."""
    sig = inspect.signature(fn, eval_str=True)
    params = [*sig.parameters.values(), *_global_parameters()]

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        ctx: Any = kwargs.get("ctx")
        g = _checked_globals(kwargs, None)
        if _is_context(ctx):
            ctx.obj = g
        fn(*args, **kwargs)

    _set_signature(wrapper, sig.replace(parameters=params))
    return wrapper


def _is_context(value: object) -> bool:
    """True for the command-line context object (the parser's own class, which typer wraps)."""
    return callable(getattr(value, "find_root", None)) and hasattr(value, "info_name")


def _set_signature(wrapper: Any, sig: inspect.Signature) -> None:
    wrapper.__signature__ = sig
    wrapper.__annotations__ = {p.name: p.annotation for p in sig.parameters.values()}
    if sig.return_annotation is not inspect.Signature.empty:
        wrapper.__annotations__["return"] = sig.return_annotation
    if hasattr(wrapper, "__wrapped__"):
        del wrapper.__wrapped__


def _command_name(ctx: Any) -> str:
    """The command as typed after ``citeproof`` (``check``, ``rules show``)."""
    names: list[str] = []
    while ctx is not None and getattr(ctx, "parent", None) is not None:
        names.append(str(ctx.info_name))
        ctx = ctx.parent
    return " ".join(reversed(names))


def command_hiding[F: Callable[..., Any]](*fields: str) -> Callable[[F], F]:
    """:func:`command` for a command that does not take some global options: those named by
    their :class:`GlobalOptions` field are left out of its ``--help``."""
    unknown = sorted(set(fields) - {f for _p, f, _a in _GLOBAL_PARAMS})
    if unknown:
        raise ValueError(f"not global options: {', '.join(unknown)}")
    return functools.partial(_command, hidden=frozenset(fields))


def command[F: Callable[..., Any]](fn: F) -> F:
    """Add the global options to a command function (see :func:`_command`)."""
    return _command(fn)


def _command[F: Callable[..., Any]](fn: F, *, hidden: frozenset[str] = frozenset()) -> F:
    """Add the global options to a command function.

    The function declares a keyword parameter ``g: GlobalOptions`` (hidden from the command
    line); every other parameter is a normal typer argument or option. Errors are turned into
    messages and exit codes by :func:`handle_errors`.
    """
    sig = inspect.signature(fn, eval_str=True)
    own = [p for p in sig.parameters.values() if p.name != "g"]
    ctx_param = inspect.Parameter("cp_ctx", _KW, annotation=typer.Context)
    params = [*sorted(own, key=lambda p: p.kind), ctx_param, *_global_parameters(hidden)]

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        ctx: Any = kwargs.pop("cp_ctx", None)
        local = _checked_globals(kwargs, ctx)
        outer = None
        if _is_context(ctx):
            root = ctx.find_root()
            outer = root.obj if isinstance(root.obj, GlobalOptions) else None
        g = local.merged(outer)
        console = Console.for_options(g)
        name = _command_name(ctx) if _is_context(ctx) else None
        with handle_errors(console, verbose=g.verbose, command_name=name):
            return fn(*args, g=g, **kwargs)

    _set_signature(wrapper, sig.replace(parameters=params))
    return wrapper  # type: ignore[return-value]


# ----------------------------------------------------------------------------- console
_TONE_STYLE: Final[Mapping[str, dict[str, Any]]] = {
    "error": {"fg": "red", "bold": True},
    "warning": {"fg": "yellow"},
    "info": {"fg": "blue"},
    "verified": {"fg": "green"},
    "muted": {"dim": True},
    "heading": {"bold": True},
    "neutral": {},
}


def color_enabled(stream: TextIO, *, no_color: bool, env: Mapping[str, str] | None = None) -> bool:
    """Colour only on an interactive terminal, never with ``--no-color``, ``NO_COLOR`` or a dumb
    terminal."""
    environ = os.environ if env is None else env
    if no_color or environ.get("NO_COLOR") or environ.get("TERM") == "dumb":
        return False
    return _isatty(stream)


def _isatty(stream: TextIO) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


@dataclass
class Console:
    """Terminal output: results to stdout, messages and errors to stderr."""

    quiet: bool = False
    verbose: bool = False
    color: bool = False
    err_color: bool = False

    @classmethod
    def for_options(cls, g: GlobalOptions) -> Console:
        return cls(
            quiet=g.quiet,
            verbose=g.verbose,
            color=color_enabled(sys.stdout, no_color=g.no_color),
            err_color=color_enabled(sys.stderr, no_color=g.no_color),
        )

    def style(self, text: str, tone: str, *, err: bool = False) -> str:
        enabled = self.err_color if err else self.color
        spec = _TONE_STYLE.get(tone, {})
        return typer.style(text, **spec) if enabled and spec else text

    def out(self, text: str = "") -> None:
        if not self.quiet:
            typer.echo(text, color=self.color)

    def note(self, text: str) -> None:
        """A progress or hint line (stderr; hidden by ``--quiet``)."""
        if not self.quiet:
            typer.echo(text, err=True, color=self.err_color)

    def plain_err(self, text: str) -> None:
        """A line on stderr that is shown even with ``--quiet`` (the CI gate's verdict)."""
        typer.echo(text, err=True, color=self.err_color)

    def error(self, message: str, hint: str | None = None) -> None:
        typer.echo(f"{self.style('error:', 'error', err=True)} {message}", err=True, color=self.err_color)
        if hint:
            typer.echo(f"  {hint}", err=True, color=self.err_color)


# ----------------------------------------------------------------------------- errors
#: First words of input errors about files other than manuscripts and bibliographies.
_OTHER_FILE_ERRORS: Final[tuple[str, ...]] = (
    "baseline file",
    "configuration file",
    "dataset file",
    "key map",
    "rule file",
    "snapshot bundle",
    "style file",
    "suppression file",
)
_INPUT_HINT: Final = (
    "Check the path; inputs must lie inside the project folder (--project-root) and be "
    ".bib, .tex, .aux, .bcf, .bbl or .pdf files."
)


def error_hint(exc: CiteProofError, command_name: str | None = None) -> str | None:
    """What to do next, for each kind of error (the error's own hint when it has one)."""
    own = getattr(exc, "hint", None)
    if own:
        return str(own)
    usage = f"Run 'citeproof {command_name} --help' for usage." if command_name else "Run 'citeproof --help'."
    message = str(exc)
    if isinstance(exc, ConfigError):
        if "configuration file does not exist" in message:
            return "Check the path given with --config, or leave it out to use citeproof.toml in the project."
        return "Fix the file and key named above; 'citeproof config show' prints the effective configuration."
    if isinstance(exc, UsageError):
        return usage
    if isinstance(exc, InputError):
        if "UTF-16" in message or "UTF-32" in message:
            return "Open the file in a text editor and save it with the UTF-8 encoding."
        if message.startswith(_OTHER_FILE_ERRORS):
            return f"Check the file name and its folder. {usage}"
        return _INPUT_HINT
    if isinstance(exc, SandboxError):
        return (
            "Install TeX Live (bibtex) and bubblewrap, or run without requiring the engine "
            "(style.require_engine = false) to report the style as unavailable instead."
        )
    if isinstance(exc, SnapshotError):
        return (
            "Give a .cpsnap file made by 'citeproof snapshot export' or an id from 'citeproof snapshot "
            "list'; without --strict, unrecorded lookups are reported as unavailable."
        )
    if isinstance(exc, StorageError):
        return (
            "Check that the folder is writable and on a local disk; --dry-run skips the project "
            "state and --no-store skips the user cache."
        )
    if isinstance(exc, InternalError):
        return "This is a bug in CiteProof; please report it with the command you ran and this message."
    return None


class handle_errors:
    """Print a :class:`CiteProofError` (or an unexpected exception) and exit with its code."""

    def __init__(self, console: Console, *, verbose: bool = False, command_name: str | None = None) -> None:
        self.console = console
        self.verbose = verbose
        self.command_name = command_name

    def __enter__(self) -> handle_errors:
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> Literal[False]:
        if exc is None or isinstance(exc, (typer.Exit, typer.Abort, SystemExit)):
            return False
        if type(exc).__module__.startswith("typer.") and not isinstance(exc, CiteProofError):
            return False  # usage errors of the command-line parser keep their own handling
        name = self.command_name
        if isinstance(exc, KeyboardInterrupt):
            self.console.error("interrupted")
            raise typer.Exit(130) from None
        if isinstance(exc, GateFailed):
            raise typer.Exit(exc.exit_code) from None
        if isinstance(exc, CiteProofError):
            self.console.error(_one_line(exc), error_hint(exc, name))
            if self.verbose and isinstance(exc, InternalError):
                traceback.print_exception(exc, file=sys.stderr)
            raise typer.Exit(exc.exit_code) from None
        self.console.error(
            f"internal error: {type(exc).__name__}: {_one_line(exc)}",
            "This is a bug in CiteProof; please report it with the command you ran"
            + ("." if self.verbose else " (add --verbose for the traceback)."),
        )
        if self.verbose:
            traceback.print_exception(exc, file=sys.stderr)
        raise typer.Exit(InternalError.exit_code) from None


def _one_line(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text.replace("\r\n", "\n")


# ----------------------------------------------------------------------------- inputs
def _resolve_cli_path(raw: str | os.PathLike[str], cwd: Path) -> Path:
    p = Path(os.path.expanduser(os.fspath(raw)))
    return p if p.is_absolute() else cwd / p


def expand_inputs(
    inputs: Sequence[str], cwd: Path, *, skip: Iterable[Path] = (), notes: list[str] | None = None
) -> tuple[Path, ...]:
    """Absolute paths of the input files; a folder contributes its input files (recursively,
    skipping hidden folders, report folders and ``skip``)."""
    if not inputs:
        raise UsageError(
            "no input given: name a .bib, .tex, .bbl or .pdf file, a reference list (.txt, .docx, .odt), "
            "or a folder"
        )
    skipped = {p.resolve() for p in skip}
    out: dict[str, Path] = {}
    for raw in inputs:
        path = _resolve_cli_path(raw, cwd)
        if path.is_dir():
            found = _folder_files(path, skipped)
            if not found:
                raise InputError(f"folder {raw} contains no input files ({', '.join(INPUT_SUFFIXES)})")
            found, figures = split_folder_pdfs(path, found)
            if figures and notes is not None:
                notes.append(skipped_note(path, figures))
            for f in found:
                out.setdefault(os.path.normcase(str(f)), f)
        elif path.is_file():
            _check_suffix(path, raw)
            out.setdefault(os.path.normcase(str(path)), path)
        elif path.exists():
            raise InputError(f"input {raw} is not a regular file")
        else:
            raise InputError(f"input {raw} does not exist")
    return tuple(out[k] for k in sorted(out))


#: Suffixes of files that belong to a LaTeX project but are never inputs of a check.
_NOT_INPUT_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        ".blg", ".cfg", ".clo", ".cls", ".def", ".dtx", ".eps", ".fdb_latexmk", ".fls", ".gif", ".gz",
        ".idx", ".ind", ".ins", ".jpeg", ".jpg", ".lof", ".log", ".lot", ".out", ".png", ".ps", ".sty",
        ".svg", ".synctex", ".toc", ".xdv", ".zip",
    }
)  # fmt: skip


def _check_suffix(path: Path, raw: str) -> None:
    suffix = path.suffix.lower()
    if suffix in (".bst", ".csl"):
        raise InputError(
            f"{raw} is a citation style, not an input: give it with --style {raw}",
            hint=f"Inputs are {_INPUTS_TEXT}, or a reference list (.txt, .docx, .odt).",
        )
    if suffix in (".doc", ".rtf", ".pages"):
        raise InputError(f"{raw}: {suffix} files cannot be read", hint=LEGACY_DOCUMENT_HINT)
    if suffix in _NOT_INPUT_SUFFIXES:
        raise InputError(
            f"{raw}: {suffix} files are not supported inputs",
            hint="Give the .bib, .tex, .aux, .bcf, .bbl or .pdf files of the paper, its folder, or its "
            "reference list (.txt, .docx, .odt).",
        )


def _folder_files(folder: Path, skipped: set[Path]) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(folder):
        here = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".") and d not in _SKIP_DIRS and (here / d).resolve() not in skipped
        )
        for name in sorted(filenames):
            if name.startswith(".") or not name.lower().endswith(INPUT_SUFFIXES):
                continue
            found.append(here / name)
            if len(found) > MAX_FOLDER_FILES:
                raise InputError(
                    f"folder {folder} holds more than {MAX_FOLDER_FILES} input files: name the files to check"
                )
    return found


#: Entries that make the current folder the project folder when every input lies inside it.
PROJECT_MARKERS: Final[tuple[str, ...]] = ("citeproof.toml", ".citeproof", ".git")


def find_project_root(files: Sequence[Path], cwd: Path) -> Path:
    """The project folder: the current folder when it holds a configuration, project state or a
    git repository and every input lies inside it, else the closest folder that holds every
    input.

    Taking the repository root in CI keeps SARIF paths relative to it, which is what code
    scanning tools expect.
    """
    resolved = [f.resolve() for f in files]
    here = cwd.resolve()
    marked = any((here / name).exists() for name in PROJECT_MARKERS)
    if marked and all(f.is_relative_to(here) for f in resolved):
        return here
    try:
        return Path(os.path.commonpath([str(f.parent) for f in resolved]))
    except ValueError:  # Windows: inputs on different drives
        drives = sorted({f.drive or f.anchor for f in resolved})
        raise InputError(
            f"the inputs are on different drives ({', '.join(drives)}): they need one project folder",
            hint="Copy them into one folder, or give --project-root DIR on the drive that holds them all.",
        ) from None


def _relative_inputs(files: Sequence[Path], root: Path) -> tuple[str, ...]:
    out: list[str] = []
    for f in files:
        try:
            rel = f.resolve().relative_to(root)
        except ValueError:
            raise InputError(
                f"input {f} lies outside the project folder {root}: move it there or choose another "
                "--project-root"
            ) from None
        out.append(rel.as_posix())
    return tuple(sorted(set(out)))


def _with_bibliography(
    files: tuple[Path, ...], console: Console, cwd: Path, *, require: bool, from_folder: bool = False
) -> tuple[Path, ...]:
    """Add the bibliography named by the ``.tex`` inputs when no bibliography was given; with
    ``require``, a ``.tex`` file that cites references but whose bibliography cannot be found
    is an input error.

    The root documents (the ``.tex`` inputs no other input includes) are looked at first, and a
    file included by another input is never blamed for a missing bibliography: its root
    document names the bibliography, or is the file the error is about. ``from_folder`` (the
    inputs came from a folder) drops the hint to check the whole folder."""
    if any(f.suffix.lower() in (".bib", ".bbl", ".pdf", *REFLIST_SUFFIXES) for f in files):
        return files
    out = list(files)
    texs = [f for f in files if f.suffix.lower() == ".tex"]
    scans = {tex: tex_bibliography(tex) for tex in texs}
    included = {inc.resolve() for bib in scans.values() for inc in bib.includes}
    roots = [tex for tex in texs if tex.resolve() not in included]
    parts = [tex for tex in texs if tex.resolve() in included]
    for tex in roots + parts:
        bib = scans[tex]
        if bib.found:
            for f in bib.found:
                if f not in out:
                    out.append(f)
            names = ", ".join(_rel(f, cwd) for f in bib.found)
            console.note(
                console.style(f"Using {names}, the bibliography of {_rel(tex, cwd)}.", "muted", err=True)
            )
            continue
        if not require or not bib.cites or bib.has_bibitems or tex.resolve() in included:
            continue
        hint = f"Give the bibliography too: citeproof check {_rel(tex, cwd)} refs.bib" + (
            "." if from_folder else " (or check the whole folder)."
        )
        if bib.missing:
            listed = ", ".join(bib.missing)
            raise InputError(
                f"{_rel(tex, cwd)} uses the bibliography {listed}, but it was not found next to it",
                hint=hint,
            )
        raise InputError(
            f"{_rel(tex, cwd)} cites references but names no bibliography (\\bibliography or "
            "\\addbibresource) and has no .bbl file next to it",
            hint=hint,
        )
    return tuple(sorted(set(out), key=lambda p: os.path.normcase(str(p))))


def stage_stdin(stream: BinaryIO, env: Mapping[str, str] | None = None, *, keep: bool = True) -> Path:
    """Store a reference list read from ``stream`` (standard input) and return its file.

    The text is decoded like a text input (UTF-8, else Windows-1252 / Latin-1), put in the
    canonical form of pasted text (:func:`~citeproof.formats.reflist.canonical.canonical_bytes`:
    no byte-order mark, LF line ends, one final line end) and written as
    ``pasted-references.txt`` into ``<user cache>/pasted/<16 hex digits of its SHA-256>/``, a
    private folder that serves as the run's project folder. Nothing is written into the
    current folder, and the same list always gives the same file, artifact id and project.
    Without ``keep`` (``--no-store``) the folder is a temporary one, removed when the command
    ends.
    """
    data = stream.read(MAX_STDIN_BYTES + 1)
    if len(data) > MAX_STDIN_BYTES:
        raise InputError(
            "the reference list on standard input is longer than 1,000,000 characters",
            hint="Split it into parts and check each part.",
        )
    stored = canonical_bytes(decode_text(data).text)
    if not stored.strip():
        raise InputError(
            "standard input is empty: there is no reference list to check",
            hint="Pipe the list in (for example: pbpaste | citeproof check -), or name a .txt file.",
        )
    name = hashlib.sha256(stored).hexdigest()[:16]
    if keep:
        folder = private_folder(user_store_path(env).parent / "pasted" / name)
    else:
        temporary = Path(tempfile.mkdtemp(prefix="citeproof-pasted-"))
        atexit.register(shutil.rmtree, temporary, ignore_errors=True)
        folder = private_folder(temporary / name)
    target = folder / PASTED_FILE_NAME
    if not (target.is_file() and target.read_bytes() == stored):
        OutputDir(folder).write_bytes(PASTED_FILE_NAME, stored)
    return target


# ----------------------------------------------------------------------------- run preparation
@dataclass(frozen=True)
class PreparedRun:
    """Everything needed to run one command, plus how to talk to the user about it."""

    request: RunRequest
    loaded: LoadedConfig
    env: RunEnvironment
    console: Console
    g: GlobalOptions
    cwd: Path
    explicit_formats: tuple[str, ...] = ()

    @property
    def config(self) -> CiteProofConfig:
        return self.request.config


def discover_plugins() -> PluginSet:
    try:
        return discover()
    except Exception as exc:  # a broken third-party package must not look like a CiteProof bug
        raise ConfigError(f"a CiteProof plugin could not be loaded ({type(exc).__name__}: {exc})") from None


def _formats_configured(loaded: LoadedConfig) -> bool:
    for layer in loaded.layers:
        if layer.kind == "defaults":
            continue
        report = layer.data.get("report")
        if isinstance(report, Mapping) and "formats" in report:
            return True
    return False


def _run_mode(g: GlobalOptions, config: CiteProofConfig) -> RunMode:
    if g.offline and g.replay:
        raise UsageError("--offline and --replay cannot be combined: a replay never contacts a registry")
    if g.strict and not g.replay:
        raise UsageError("--strict applies to replays only: add --replay SNAPSHOT")
    if g.replay:
        return RunMode.REPLAY
    if g.offline:
        return RunMode.OFFLINE
    mode = config.network.mode
    if mode is RunMode.REPLAY:
        raise UsageError("network.mode = 'replay' needs a snapshot: use --replay SNAPSHOT")
    return mode


def prepare_run(
    command_name: str,
    inputs: Sequence[str],
    g: GlobalOptions,
    *,
    flag_values: Mapping[str, Any] | None = None,
    self_check: bool = False,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    plugins: PluginSet | None = None,
    run_env: RunEnvironment | None = None,
    configure: Callable[[CiteProofConfig], Mapping[str, Any]] | None = None,
    path_flags: Callable[[Path, Path], Mapping[str, Any]] | None = None,
    follow_bibliography: bool = True,
    require_bibliography: bool = False,
    stdin: BinaryIO | None = None,
) -> PreparedRun:
    """Validate the invocation and build the run request (nothing runs yet).

    A ``.tex`` input given without any bibliography brings in the bibliography it names
    (:func:`tex_bibliography`); ``follow_bibliography=False`` turns that off, and
    ``require_bibliography=True`` makes a cited but missing bibliography an input error.

    ``path_flags(project_root, cwd)`` gives flag values that depend on the project folder
    (files named on the command line become project-relative paths). ``configure`` derives
    further flag values from the loaded configuration (``verify --providers`` needs to know
    which providers are enabled).

    The input ``-`` reads a reference list from ``stdin`` (default: standard input) and checks
    it on its own (:func:`stage_stdin`); the reports then go to ``citeproof-out`` in the current
    folder unless ``--out`` says otherwise.
    """
    console = Console.for_options(g)
    here = cwd if cwd is not None else Path.cwd()
    staged: Path | None = None
    if STDIN_INPUT in inputs:
        if len(inputs) > 1:
            raise UsageError(
                "'-' (standard input) cannot be combined with other inputs",
                hint="Save the list as a .txt file next to the other files and name that file instead.",
            )
        if g.project_root is not None:
            raise UsageError("--project-root cannot be used with '-' (standard input)")
        if stdin is None and sys.stdin.isatty():
            console.note("Paste the reference list, then press Ctrl-D (on Windows Ctrl-Z, Enter).")
        staged = stage_stdin(stdin if stdin is not None else sys.stdin.buffer, env, keep=not g.no_store)
        inputs = (str(staged),)
        g = replace(g, out=g.out if g.out is not None else here / "citeproof-out")
    if g.project_root is not None:
        root_path = _resolve_cli_path(g.project_root, here)
        if not root_path.is_dir():
            raise InputError(f"project folder {g.project_root} does not exist")
        root = root_path.resolve()
    else:
        root = None
    out_dir = _resolve_cli_path(g.out, here) if g.out is not None else None
    folder_notes: list[str] = []
    files = expand_inputs(inputs, here, skip=[out_dir] if out_dir is not None else (), notes=folder_notes)
    for line in folder_notes:
        console.note(line)
    if follow_bibliography:
        from_folder = any(_resolve_cli_path(raw, here).is_dir() for raw in inputs)
        files = _with_bibliography(
            files, console, here, require=require_bibliography, from_folder=from_folder
        )
    if staged is not None:
        root = staged.parent.resolve()
    if root is None:
        root = find_project_root(files, here)
    paths = _relative_inputs(files, root)

    flags: dict[str, Any] = dict(flag_values or {})
    if path_flags is not None:
        flags.update(path_flags(root, here))
    if g.formats:
        flags["report.formats"] = list(g.formats)
    if out_dir is not None:
        flags["report.output_dir"] = str(out_dir.resolve() if out_dir.exists() else out_dir)
    plugin_set = plugins if plugins is not None else discover_plugins()
    config_file = _resolve_cli_path(g.config, here) if g.config is not None else None

    def load(extra: Mapping[str, Any]) -> LoadedConfig:
        return load_project_config(
            root,
            plugins=plugin_set,
            config_file=config_file,
            overrides=g.sets,
            flag_values={**flags, **extra},
            env=env,
        )

    loaded = load({})
    extra: dict[str, Any] = dict(configure(loaded.config)) if configure is not None else {}
    if not g.formats and not _formats_configured(loaded):
        extra["report.formats"] = list(DEFAULT_CLI_FORMATS)
    if extra:
        loaded = load(extra)
    config = loaded.config

    mode = _run_mode(g, config)
    clock = SystemClock()
    as_of = g.as_of
    if as_of is None and mode is not RunMode.REPLAY:
        as_of = today_utc(clock)
    if g.dry_run and g.no_store and self_check:
        raise UsageError("--self-check needs the run's snapshot: it cannot be combined with --no-store")
    try:
        options = RunOptions(
            command=command_name,
            mode=mode,
            snapshot=g.replay if mode is RunMode.REPLAY else None,
            strict_replay=g.strict and mode is RunMode.REPLAY,
            as_of=as_of,
            dry_run=g.dry_run,
            no_store=g.no_store,
            self_check=self_check,
        )
    except ValidationError as exc:
        raise UsageError(_options_message(exc, as_of)) from None
    environment = run_env or RunEnvironment(
        clock=clock,
        sleeper=clock,
        plugins=plugin_set,
        user_store=None if g.no_store else user_store_path(env),
    )
    request = RunRequest(project_root=root, paths=paths, config=config, options=options)
    return PreparedRun(
        request=request,
        loaded=loaded,
        env=environment,
        console=console,
        g=g,
        cwd=here,
        explicit_formats=g.formats,
    )


def _options_message(exc: ValidationError, as_of: str | None = None) -> str:
    parts = []
    for err in exc.errors(include_url=False, include_input=False):
        loc = ".".join(str(x) for x in err["loc"])
        msg = str(err["msg"]).removeprefix("Value error, ")
        if loc == "as_of":
            parts.append(f"--as-of {as_of} is not a calendar date: use YYYY-MM-DD, e.g. 2026-12-31")
        elif loc:
            parts.append(f"{loc}: {msg}")
        else:
            parts.append(msg)
    return "; ".join(parts) or "invalid options"


# ----------------------------------------------------------------------------- running
def _first_run_hint(prepared: PreparedRun, env: Mapping[str, str] | None = None) -> list[str]:
    environ = os.environ if env is None else env
    config = prepared.config
    lines = ["First run: registry lookups work without any account or key."]
    tips = []
    if config.network.contact_email is None:
        where = default_user_config_path(environ)
        tips.append(
            f"set {SECRET_ENV_EMAIL}=you@example.org (or network.contact_email in "
            f"{where if where is not None else 'the user configuration'}) for the registries' polite pools"
        )
    if not any(pc.api_key is not None for pc in config.providers.values()):
        tips.append("set CITEPROOF_SEMANTICSCHOLAR_API_KEY for faster Semantic Scholar lookups")
    if not tips:
        return []
    lines.append("Optional: " + "; ".join(tips) + ".")
    return lines


class Progress:
    """Registry lookup progress on stderr: a rewriting line on a terminal, otherwise a plain
    line every :attr:`every` references or :attr:`interval_s` seconds (CI logs, IDE consoles)."""

    every: Final = 10
    interval_s: Final = 30.0

    def __init__(self, console: Console, *, tty: bool, clock: Callable[[], float]) -> None:
        self.console = console
        self.tty = tty
        self.clock = clock
        self.last_time = clock()
        self.last_done = 0
        self.open_line = False

    def __call__(self, done: int, total: int) -> None:
        if self.console.quiet or total <= 0:
            return
        text = f"Looked up {done} of {total} reference record{'s' if total != 1 else ''}"
        if self.tty:
            typer.echo(f"\r{text}...", err=True, nl=False)
            self.open_line = True
            if done >= total:
                self.finish()
            return
        now = self.clock()
        if done >= total or done - self.last_done >= self.every or now - self.last_time >= self.interval_s:
            self.console.note(text + ("." if done >= total else "..."))
            self.last_done, self.last_time = done, now

    def finish(self) -> None:
        if self.open_line:
            typer.echo("", err=True)
            self.open_line = False


def run_and_report(prepared: PreparedRun, *, progress: str | None = None) -> RunResult:
    """Execute a prepared run, with a progress line for online runs (stderr)."""
    console = prepared.console
    options = prepared.request.options
    n = len(prepared.request.paths)
    online = options.mode is RunMode.ONLINE
    tty = _isatty(sys.stderr)
    if progress is None:
        what = {RunMode.ONLINE: "online", RunMode.OFFLINE: "offline", RunMode.REPLAY: "from the snapshot"}
        progress = f"Checking {n} input file{'s' if n != 1 else ''} {what[options.mode]}"
        if online:
            progress += "; registry lookups can take a few minutes"
        progress += "..."
    if tty or prepared.g.verbose or online:
        console.note(console.style(progress, "muted", err=True))
    store = prepared.env.user_store
    first_run = online and store is not None and not options.no_store and not store.exists()
    if first_run:
        for line in _first_run_hint(prepared):
            console.note(line)
    env = prepared.env
    tracker: Progress | None = None
    if online and not console.quiet:
        tracker = Progress(console, tty=tty, clock=time.monotonic)
        env = replace(env, on_progress=tracker)
    try:
        result = execute_run(prepared.request, env)
    finally:
        if tracker is not None:
            tracker.finish()
    return result


# ----------------------------------------------------------------------------- summary
# The summary's content is computed in citeproof.pipeline.attention (shared with the browser
# edition); the names below keep this module's own spelling.
_Finding = Finding
_Summary = AttentionSummary
_attention = attention
_publication_of = publication_of
_publications = publications
_counts = count_items
_RULE_MISSING: Final = "CP-COV-001"
_RULE_UNCITED: Final = "CP-COV-002"
_RULE_NO_CITATIONS: Final = "CP-COV-003"
#: Lines of one block of the default summary before "... and N more".
_BLOCK_LIMIT: Final = 8


def _is_suppressed(issue: Issue) -> bool:
    return any(s.status.value == "accepted" for s in issue.suppressions or ())


def _display_key(record: BibRecord | None, fallback: str) -> str:
    if record is None:
        return fallback
    return record.key or record.label or record.logical_key or record.record_id


def _rel(path: Path, cwd: Path) -> str:
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:  # another drive on Windows
        return str(path)
    return str(path) if rel.startswith(".." + os.sep + "..") else rel


_SEVERITY_TONE: Final[Mapping[Severity, str]] = {
    Severity.ERROR: "error",
    Severity.WARNING: "warning",
    Severity.INFO: "info",
    Severity.OFF: "muted",
}


_CONTROL: Final = {i: f"\\x{i:02x}" for i in (*range(0x00, 0x20), 0x7F)} | {
    0x0A: "\\n",
    0x0D: "\\r",
    0x09: " ",
}


def _printable(text: str) -> str:
    """Text for one terminal line: control characters are shown escaped."""
    return text.translate(_CONTROL)


#: A quoted BibTeX value written with its protective braces: '{CVPR}'.
_BRACED_VALUE: Final = re.compile(r"'\{([^{}']*)\}'")
#: How the rules quote a value that is missing.
_UNKNOWN_QUOTED: Final = " are '(unknown)'"


def display_message(text: str) -> str:
    """A finding message for the terminal: values without their outer BibTeX braces, and a
    missing value said in words (the reports keep the message as recorded)."""
    text = _BRACED_VALUE.sub(lambda m: f"'{m.group(1)}'", text)
    text = text.replace(_UNKNOWN_QUOTED, " are missing").replace(" is '(unknown)'", " is missing")
    return _printable(text)


def _finding_lines(c: Console, items: Sequence[_Finding], limit: int | None) -> None:
    shown = list(items) if limit is None else list(items[:limit])
    width = min(max(max((len(f.key) for f in shown), default=0), 8), 32)
    for f in shown:
        label = c.style(f.label, f.tone)
        loc = c.style(f"  ({f.where})", "muted") if f.where else ""
        c.out(f"  {_printable(f.key):<{width}}  {label}: {_printable(f.detail)}{loc}")
    hidden = len(items) - len(shown)
    if hidden:
        c.out(c.style(f"  ... and {hidden} more (use --verbose or open the report)", "muted"))


def _issue_block(
    c: Console, title: str, severity: Severity, res: Any, owner: Mapping[str, str], skip: frozenset[str]
) -> None:
    """One line per publication and rule for the findings of one severity, with an exact count."""
    active = [
        i for i in res.issues if i.severity is severity and not _is_suppressed(i) and i.rule_id not in skip
    ]
    if not active:
        return
    listed: set[tuple[str, str]] = set()
    lines: list[Issue] = []

    # the .bib entry's finding first, then .bbl and PDF ones
    def primary_first(i: Issue) -> tuple[int, tuple[Any, ...]]:
        rid = i.record_id or ""
        return (0 if owner.get(rid, rid) == rid else 1, issue_sort_key(i))

    for i in sorted(active, key=primary_first):
        if i.record_id is not None:
            mark = (owner.get(i.record_id, i.record_id), i.rule_id)
            if mark in listed:
                continue
            listed.add(mark)
        lines.append(i)
    lines.sort(key=issue_sort_key)
    limit = _ATTENTION_LIMIT if severity is Severity.ERROR else _BLOCK_LIMIT
    shown = lines[:limit]
    c.out("")
    c.out(c.style(f"{title} ({len(active)})", "heading"))
    tone = _SEVERITY_TONE[severity]
    for i in shown:
        where = format_location(i.location)
        loc = c.style(f"  ({where})", "muted") if where else ""
        c.out(f"  {c.style(i.rule_id, tone)}  {display_message(i.message)}{loc}")
    hidden = len(active) - len(shown)
    if hidden:
        repeats = len(active) - len(lines)
        if repeats == hidden:
            why = f"{hidden} more of the same kind on the references above"
        elif repeats:
            why = f"{hidden} more ({repeats} of the same kind on the references above)"
        else:
            why = f"{hidden} more"
        c.out(c.style(f"  ... and {why} (use --verbose or open the report)", "muted"))


def print_summary(
    prepared: PreparedRun,
    result: RunResult,
    *,
    gate_line: str | None = None,
    gate_failed: bool = False,
    gate_tone: str | None = None,
    extra_lines: Sequence[str] = (),
) -> None:
    """The terminal summary of a run (see the module docstring)."""
    c = prepared.console
    if c.quiet:
        return
    outcome = result.outcome
    manifest = outcome.manifest
    res = outcome.result
    n_refs = len(_publications(result))
    n_records = len(res.records)
    mode = {RunMode.ONLINE: "online", RunMode.OFFLINE: "offline", RunMode.REPLAY: "replayed"}[manifest.mode]
    c.out(
        c.style(f"CiteProof {__version__}", "heading")
        + c.style(
            f"  {manifest.command}, {n_refs} reference{'s' if n_refs != 1 else ''}"
            + (f" ({n_records} records across the input files)" if n_records != n_refs else "")
            + f", as of {manifest.as_of_date}, {mode}",
            "muted",
        )
    )

    summary = _attention(result, prepared.config)
    c.out("")
    if summary.attention:
        c.out(c.style(f"Needs attention ({summary.attention})", "heading"))
        for line in summary.incomplete:
            c.out(f"  {c.style('Incomplete', 'warning')}: {line}")
        _finding_lines(c, summary.findings, None if c.verbose else _ATTENTION_LIMIT)
        _finding_lines(c, summary.unreadable, None if c.verbose else _BLOCK_LIMIT)
        if summary.uncited:
            keys = summary.uncited if c.verbose else summary.uncited[:_BLOCK_LIMIT]
            more = len(summary.uncited) - len(keys)
            text = ", ".join(keys) + (f" and {more} more" if more else "")
            c.out(f"  {c.style('Never cited', 'warning')} ({len(summary.uncited)}): {text}")
    elif summary.closer:
        n = len(summary.closer)
        c.out(
            "Nothing flagged as fabricated, misidentified, retracted, missing or uncited; "
            f"{n} reference{'s need' if n != 1 else ' needs'} a closer look."
        )
    elif n_refs == 0:
        c.out("No references were found in the inputs.")
    else:
        c.out(
            c.style(
                "No likely fabricated, misidentified, retracted, missing or uncited references.", "verified"
            )
        )
    if summary.closer and not c.verbose:
        c.out("")
        c.out(c.style(f"Needs a closer look ({len(summary.closer)})", "heading"))
        _finding_lines(c, summary.closer, _BLOCK_LIMIT)

    owner = _publication_of(result)
    if not c.verbose:
        listed_above = frozenset({_RULE_MISSING, _RULE_UNCITED, _RULE_NO_CITATIONS})
        _issue_block(c, "Errors", Severity.ERROR, res, owner, listed_above)
        _issue_block(c, "Warnings", Severity.WARNING, res, owner, listed_above)

    # compact summary
    c.out("")
    if res.verifications:
        primaries = set(owner.values())
        counts = _counts(v.verdict.value for v in res.verifications if v.record_id in primaries)
        parts = []
        for verdict in VERDICT_ORDER:
            n = counts.get(verdict.value, 0)
            if n:
                parts.append(f"{n} {VERDICT_LABEL[verdict].lower()}")
        c.out(f"  {'References':<11} " + ", ".join(parts))
    active = [i for i in res.issues if i.severity is not Severity.OFF and not _is_suppressed(i)]
    sev = _counts(i.severity.value for i in active)
    suppressed = sum(1 for i in res.issues if _is_suppressed(i))
    issue_parts = []
    for s in (Severity.ERROR, Severity.WARNING, Severity.INFO):
        n = sev.get(s.value, 0)
        word = {Severity.ERROR: "error", Severity.WARNING: "warning", Severity.INFO: "note"}[s]
        text = f"{n} {word}{'s' if n != 1 else ''}"
        issue_parts.append(c.style(text, _SEVERITY_TONE[s]) if n else text)
    tail = f" ({suppressed} suppressed)" if suppressed else ""
    c.out(f"  {'Findings':<11} " + ", ".join(issue_parts) + tail)
    if res.corrections:
        c.out(
            f"  {'Corrections':<11} {len(res.corrections)} proposed from registry evidence "
            "(review them in the report; inputs are never changed)"
        )
    if res.duplicate_groups:
        c.out(f"  {'Duplicates':<11} {len(res.duplicate_groups)} group(s)")
    for line in extra_lines:
        c.out(f"  {line}")
    if result.written:
        shown_files = [n for n in ("report.html", "report.json", "report.sarif") if n in result.written]
        others = len(result.written) - len(shown_files)
        listing = ", ".join(_rel(result.output_dir / n, prepared.cwd) for n in shown_files)
        if not listing:
            listing = _rel(result.output_dir, prepared.cwd)
        elif others:
            listing += f" (+{others} more in {_rel(result.output_dir, prepared.cwd)})"
        c.out(f"  {'Reports':<11} {listing}")
        doi_only = any(DOI_ONLY_REASON in r.uncertainty.reasons for r in res.records)
        partly_read = any(r.read_tier is ReadTier.IDENTIFIER_ONLY for r in res.records)
        if doi_only:
            corrected_note = "(your list; checked by DOI only, so no detail is written in)"
        elif partly_read:
            corrected_note = (
                "(your list, with the details found to differ written in; "
                "partly read references are left as given: compare by hand)"
            )
        else:
            corrected_note = "(your list, with the details found to differ written in)"
        for name in sorted(n for n in result.written if n.endswith("references.corrected.txt")):
            c.out(f"  {'Corrected':<11} {_rel(result.output_dir / name, prepared.cwd)} {corrected_note}")
    elif prepared.request.options.dry_run:
        c.out(f"  {'Reports':<11} none written (--dry-run)")

    if c.verbose:
        _print_details(prepared, result)

    if gate_line:
        c.out("")
        c.out(c.style(gate_line, gate_tone or ("error" if gate_failed else "verified")))

    c.out("")
    c.out(c.style(terminal_tagline(), "muted"))


def _print_details(prepared: PreparedRun, result: RunResult) -> None:
    c = prepared.console
    res = result.outcome.result
    records = {r.record_id: r for r in res.records}
    if res.verifications:
        c.out("")
        c.out(c.style("References", "heading"))
        for v in sorted(res.verifications, key=lambda v: (VERDICT_ORDER.index(v.verdict), v.record_id)):
            rec = records.get(v.record_id)
            where = format_location(rec.location) if rec is not None else ""
            c.out(f"  {_display_key(rec, v.record_id):<32} {VERDICT_LABEL[v.verdict]:<27} {where}")
    active = sorted(
        (i for i in res.issues if i.severity is not Severity.OFF),
        key=lambda i: (-i.severity.rank, issue_sort_key(i)),
    )
    if active:
        c.out("")
        c.out(c.style("Findings", "heading"))
        for i in active:
            sev = c.style(f"{i.severity.value:<7}", _SEVERITY_TONE[i.severity])
            mark = " (suppressed)" if _is_suppressed(i) else ""
            where = format_location(i.location)
            key = i.key or ""
            c.out(f"  {sev} {i.rule_id:<12} {_printable(key):<24} {display_message(i.message)}{mark}")
            if where:
                c.out(c.style(f"  {'':<7} {'':<12} {'':<24} at {where}", "muted"))
    m = result.outcome.manifest
    c.out("")
    c.out(c.style(f"  result_hash {m.result_hash}", "muted"))
    c.out(c.style(f"  snapshot    {m.snapshot_id}", "muted"))
    c.out(c.style(f"  config_hash {m.config_hash}", "muted"))
    if result.run_id:
        c.out(c.style(f"  run         {result.run_id}", "muted"))


def updated(g: GlobalOptions, **changes: Any) -> GlobalOptions:
    """A copy of ``g`` with some options replaced."""
    return replace(g, **changes)


def configure_stdio() -> None:
    """Never fail on characters the console cannot show (Windows code pages, pipes), and end
    lines with ``\\n`` on every platform.

    Text streams on Windows turn each ``\\n`` into ``\\r\\n``, so JSON or TOML saved with
    ``citeproof ... > file`` would differ from the same output on Linux and macOS."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(errors="replace")
            with contextlib.suppress(ValueError, OSError):
                reconfigure(newline="\n")
