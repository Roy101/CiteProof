"""Official ``.bst`` rendering with the real ``bibtex`` program in the sandbox runner.

Inputs are always written by CiteProof under fixed names, so no user-controlled string ever
reaches the command line, ``\\bibstyle`` or ``\\bibdata``:

* ``job.aux``: ``\\relax``, one ``\\citation{key}`` per cited key in citation order, then
  ``\\bibstyle{style}`` and ``\\bibdata{refs}``. Keys must match ``[^{}\\\\,%\\s#~]+``; a record
  whose key does not is left out and reported as ``bibtex.input.unsafe_key``.
* ``refs.bib``: the ``@string`` definitions handed in by the caller (file order) and one entry
  per keyed record, written from the raw field values (braces, macros and LaTeX markup kept).
  BibTeX 0.99 is byte-oriented and mangles UTF-8 in names (``text.prefix$`` can cut a
  character in half), so every non-ASCII character is escaped to LaTeX with pylatexenc's
  ``UnicodeToLatexEncoder`` (``non_ascii_only``, ``braces-all``) first. Verbatim fields
  (``url``, ``doi``, ``eprint``, ``file``) are written unchanged. A character pylatexenc
  cannot express is kept and reported as ``bibtex.input.unescaped_character``. The escaping
  scheme and the pylatexenc version enter the options hash and the engine detail.
* ``style.bst``: the exact bytes of the resolved style.

bibtex runs as ``bibtex -terse job`` with ``error_exit_codes=(2,)``: exit 0 is a clean run
(warnings included), exit 2 means error messages were printed but the ``.bbl`` is usable (the
result is ``error`` and keeps its entries), any other exit status is fatal (``error``, no
entries). Timeouts and resource limits discard all output. The ``.blg`` is parsed into
:class:`~citeproof.model.render.EngineFinding`\\ s with fixed codes (see :func:`parse_blg`);
line numbers in ``refs.bib`` are mapped back to the entry written there. The raw terse
messages are kept only in the VOLATILE ``RenderResult.engine_messages``.

The ``.bbl`` is decoded with :func:`citeproof.formats.bbl.thebibliography.read_bbl`; each
``\\bibitem`` becomes a :class:`~citeproof.model.render.RenderedEntry` (``latex`` is the item
body verbatim, ``label`` the printed label, ``text`` the decoded Unicode).

Every live run is recorded as a :class:`~citeproof.model.snapshot.RenderRun` whose outputs
(``job.bbl``, ``job.blg``, ``stdout``, ``stderr``, ``status.json``) are blobs. Decoding uses
only those blobs, so a replay rebuilds the identical result and evidence without starting
any process. A run with an official style (source ``kpsewhich``) also records the style file
itself as the output ``style.bst``, so a replay can use the exact recorded style on a computer
without TeX or with a different copy of it (see ``StyleResolver(recorded_bst=...)``). On
replay the recorded engine is compared with the local one (name and version, as
``snapshot.replay.compare_engine`` does): a difference raises
:class:`ReplayEngineDiffers` (exit 5) in strict mode and otherwise yields an
``engine.replay_differs`` stage finding (CP-ENG-004) next to the recorded result.

An engine that is unavailable during a live run is an input of the result as well: the run
records a :class:`~citeproof.model.snapshot.RenderRun` whose only output is ``status.json``
with status ``unavailable`` and the reason (engine version ``unavailable``), and an official
style that could not be found records one under the engine name ``kpsewhich``
(:func:`style_lookup_fingerprint`). A replay reuses those recorded outcomes, so a snapshot made
without TeX (for example in the browser edition) replays to the same result on a computer
with TeX, also under ``--strict``.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib import metadata
from typing import Any, Final, Literal

from pylatexenc.latexencode import UnicodeToLatexEncoder

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.sandbox.probe import ToolProbe, probe_bibtex
from citeproof.adapters.sandbox.runner import SandboxJob, SandboxResult, SandboxRunner, SandboxStatus
from citeproof.config.models import SandboxConfig
from citeproof.core.diagnostics import diagnostic
from citeproof.errors import SnapshotError, SnapshotMissError
from citeproof.formats.bbl.thebibliography import read_bbl
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import EvidenceKind, Outcome, RenderStatus, StyleKind, UnavailableReason
from citeproof.model.evidence import EngineInfo, Evidence, EvidenceRef
from citeproof.model.fields import Diagnostic, FieldValue
from citeproof.model.record import BibRecord
from citeproof.model.render import EngineFinding, RenderedEntry, RenderResult
from citeproof.model.rules_context import SubFinding
from citeproof.model.snapshot import RenderRun, render_fingerprint
from citeproof.render.base import (
    EngineStatus,
    RenderRequest,
    ResolvedStyle,
    StyleUnavailable,
    check_style_kind,
    unavailable_result,
)
from citeproof.render.pandoc import RenderRunSink, RenderRunSource

__all__ = [
    "ADAPTER_VERSION",
    "AUX_NAME",
    "BBL_NAME",
    "BIB_NAME",
    "BLG_NAME",
    "ESCAPE_SCHEME",
    "KEY_PATTERN",
    "OFFICIAL_BST_SOURCE",
    "STATUS_OUTPUT",
    "STYLE_LOOKUP_ENGINE",
    "STYLE_NAME",
    "UNAVAILABLE_VERSION",
    "UNTRUSTED_BST",
    "VERBATIM_FIELDS",
    "BibSource",
    "BibtexEngine",
    "BibtexRenderOutcome",
    "ReplayEngineDiffers",
    "bib_source",
    "compare_engines",
    "decode_bbl",
    "decode_bbl_checked",
    "job_aux",
    "latex_escape",
    "parse_blg",
    "recorded_unavailable_reason",
    "style_lookup_fingerprint",
    "unavailable_run",
    "untrusted_style",
]

#: Version of this adapter (input writing, .blg parsing, .bbl decoding) recorded in evidence.
ADAPTER_VERSION: Final = "bibtex-bst@1"

#: Fixed file names inside the sandbox work directory.
AUX_NAME: Final = "job.aux"
BIB_NAME: Final = "refs.bib"
STYLE_NAME: Final = "style.bst"
BBL_NAME: Final = "job.bbl"
BLG_NAME: Final = "job.blg"

#: Name of the recorded output that holds the sandbox outcome (status, exit code, reason).
STATUS_OUTPUT: Final = "status.json"

#: Engine version recorded for a run whose engine was unavailable (no process was started).
UNAVAILABLE_VERSION: Final = "unavailable"

#: Engine name of a recorded official style lookup that found no style.
STYLE_LOOKUP_ENGINE: Final = "kpsewhich"

#: Citation keys that can be written to ``job.aux`` and ``refs.bib`` safely.
KEY_PATTERN: Final = re.compile(r"[^{}\\,%\s#~]+")

#: Fields written byte for byte (no LaTeX escaping): identifiers and locators.
VERBATIM_FIELDS: Final = frozenset({"doi", "eprint", "file", "url"})

_BIBTEX_ARGS: Final[tuple[str, ...]] = ("-terse", "job")
_MACRO_NAME: Final = re.compile(r"^[a-z0-9_:.+/\-]+$")
_NON_ASCII: Final = re.compile(r"[^\x00-\x7f]")


def _pylatexenc_version() -> str:
    try:
        return metadata.version("pylatexenc")
    except metadata.PackageNotFoundError:  # pragma: no cover - a declared dependency
        return "unknown"


#: The escaping applied to ``refs.bib`` (recorded in the options hash and engine detail).
ESCAPE_SCHEME: Final = f"pylatexenc {_pylatexenc_version()} UnicodeToLatexEncoder(non_ascii_only, braces-all)"


# -- input files ---------------------------------------------------------------------------------


@cache
def _encoder() -> UnicodeToLatexEncoder:
    return UnicodeToLatexEncoder(
        non_ascii_only=True,
        replacement_latex_protection="braces-all",
        unknown_char_policy="keep",
        unknown_char_warning=False,
    )


def latex_escape(text: str) -> str:
    """``text`` with every non-ASCII character LaTeX-escaped (characters without a LaTeX form kept)."""
    if not _NON_ASCII.search(text):
        return text
    out: str = _encoder().unicode_to_latex(text)
    return out


def _balanced(raw: str) -> bool:
    depth = 0
    for c in raw:
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _field_raw(fv: FieldValue) -> str | None:
    """The BibTeX value to write for ``fv`` (delimiters included) before escaping."""
    if fv.raw is not None and fv.raw.strip():
        return fv.raw.strip()
    if fv.value is not None and fv.value.strip() and _balanced(fv.value):
        return "{" + fv.value.strip() + "}"
    return None


@dataclass(frozen=True, slots=True)
class BibSource:
    """``refs.bib`` as written, plus what the ``.blg`` parser needs to map messages back.

    ``lines`` maps each written entry to its ``(first, last)`` line in ``refs.bib``;
    ``excluded`` lists the keys left out because they are not safe to write; ``unescaped``
    lists ``(key, field)`` pairs whose value kept a character without a LaTeX form.
    """

    data: bytes
    keys: tuple[str, ...]
    lines: tuple[tuple[str, int, int], ...]
    excluded: tuple[str, ...]
    unescaped: tuple[tuple[str, str], ...]

    def key_at(self, line: int) -> str | None:
        for key, first, last in self.lines:
            if first <= line <= last:
                return key
        return None


def bib_source(records: Sequence[BibRecord], macros: Sequence[tuple[str, str]] = ()) -> BibSource:
    """Write ``refs.bib`` for ``records`` (first record per key wins, source order kept).

    ``macros`` are ``(name, raw value)`` @string definitions in file order (for example
    ``BibFile.macro_history``); malformed ones are skipped. Records without a key are not
    written.
    """
    lines: list[str] = []
    spans: list[tuple[str, int, int]] = []
    excluded: list[str] = []
    unescaped: list[tuple[str, str]] = []
    written: list[str] = []
    for macro_name, macro_raw in macros:
        definition = macro_raw.strip()
        if not _MACRO_NAME.match(macro_name) or not definition or not _balanced(definition):
            continue
        lines.append(f"@string{{{macro_name} = {latex_escape(definition)}}}")
    if lines:
        lines.append("")
    seen: set[str] = set()
    for record in records:
        key = record.key
        if key is None or key in seen:
            continue
        seen.add(key)
        if not KEY_PATTERN.fullmatch(key):
            excluded.append(key)
            continue
        first = len(lines) + 1
        lines.append(f"@{record.entry_type}{{{key},")
        for fv in record.fields.values():
            raw_value = _field_raw(fv)
            if raw_value is None:
                continue
            value = raw_value if fv.name in VERBATIM_FIELDS else latex_escape(raw_value)
            if fv.name not in VERBATIM_FIELDS and _NON_ASCII.search(value):
                unescaped.append((key, fv.name))
            lines.append(f"  {fv.name} = {value},")
        lines.append("}")
        spans.append((key, first, len(lines)))
        written.append(key)
        lines.append("")
    text = "\n".join(lines) + ("\n" if lines else "")
    return BibSource(
        data=text.encode("utf-8"),
        keys=tuple(written),
        lines=tuple(spans),
        excluded=tuple(sorted(set(excluded))),
        unescaped=tuple(sorted(set(unescaped))),
    )


def job_aux(cite_keys: Sequence[str]) -> bytes:
    """The ``.aux`` file: the citations in order, the fixed style and database names."""
    for key in cite_keys:
        if not KEY_PATTERN.fullmatch(key):
            raise ValueError(f"unsafe citation key {key!r}")
    cites = "".join(f"\\citation{{{key}}}\n" for key in cite_keys)
    return f"\\relax\n{cites}\\bibstyle{{style}}\n\\bibdata{{refs}}\n".encode("ascii")


# -- .blg parsing ----------------------------------------------------------------------------------

_LINE_REF: Final = re.compile(r"---?line (\d+) of file (\S+)$")
_MISSING_ENTRY: Final = re.compile(r"^Warning--I didn't find a database entry for \"(.*)\"$")
_EMPTY_FIELD: Final = re.compile(r"^Warning--(?:[Ee]mpty|[Nn]o) ([A-Za-z][A-Za-z0-9_\-]*) in (\S+)$")
_UNDEFINED_STRING: Final = re.compile(r"^Warning--string name \"(.*)\" is undefined$")
_WARNING_IN: Final = re.compile(r" in (\S+)$")
_MISSING_FIELD: Final = re.compile(
    r"^`([A-Za-z][A-Za-z0-9_\-]*)' is a missing field, not a string, for entry (\S+)$"
)
_FOR_ENTRY: Final = re.compile(r"for entry (\S+)$")
_FATAL_PREFIXES: Final = ("I couldn't open", "I found no", "Sorry---", "I was expecting a ")
_IGNORED_PREFIXES: Final = (" : ", "I'm skipping whatever remains", "(There w", "You've used")


def _bib_line_code(message: str) -> str:
    if message.startswith("Repeated entry"):
        return "bibtex.error.repeated_entry"
    return "bibtex.error.database_syntax"


def parse_blg(blg: str, source: BibSource | None = None) -> tuple[EngineFinding, ...]:
    """Sorted, unique findings from a ``.blg`` log.

    Codes: ``bibtex.warning.missing_entry`` (cited key not in ``refs.bib``),
    ``bibtex.warning.empty_field`` (style reported an empty or missing field),
    ``bibtex.warning.undefined_string`` (an undefined @string macro),
    ``bibtex.warning.other`` (any other style warning), ``bibtex.error.missing_field``
    (a style accessed a missing field as a string), ``bibtex.error.style`` (another style
    runtime error), ``bibtex.error.style_syntax`` (an error in the style file itself),
    ``bibtex.error.repeated_entry`` and ``bibtex.error.database_syntax`` (errors in
    ``refs.bib``, mapped back to the entry), ``bibtex.error.aux`` and ``bibtex.error.fatal``.
    """
    found: set[tuple[str, str, str, int]] = set()

    def add(code: str, key: str | None = None, fld: str | None = None, line: int | None = None) -> None:
        found.add((code, key or "", fld or "", line or 0))

    lines = [ln.rstrip("\r") for ln in blg.splitlines()]
    for i, text in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not text or text.startswith(_IGNORED_PREFIXES):
            continue
        if text.startswith("Warning--"):
            m = _MISSING_ENTRY.match(text)
            if m is not None:
                add("bibtex.warning.missing_entry", m.group(1))
                continue
            m = _UNDEFINED_STRING.match(text)
            if m is not None:
                ref = _LINE_REF.search(nxt)
                line = int(ref.group(1)) if ref is not None and ref.group(2) == BIB_NAME else None
                key = source.key_at(line) if source is not None and line is not None else None
                add("bibtex.warning.undefined_string", key, None, line)
                continue
            m = _EMPTY_FIELD.match(text)
            if m is not None:
                add("bibtex.warning.empty_field", m.group(2), m.group(1).lower())
                continue
            m = _WARNING_IN.search(text)
            add("bibtex.warning.other", m.group(1) if m is not None else None)
            continue
        if text.startswith("--line "):
            continue  # the location line of an undefined-string warning
        ref = _LINE_REF.search(text)
        if ref is not None and not text.startswith("while executing"):
            line, file_name = int(ref.group(1)), ref.group(2)
            if file_name == BIB_NAME:
                key = source.key_at(line) if source is not None else None
                add(_bib_line_code(text), key, None, line)
            elif file_name == STYLE_NAME:
                add("bibtex.error.style_syntax", None, None, line)
            else:
                add("bibtex.error.aux" if file_name == AUX_NAME else "bibtex.error.fatal", None, None, line)
            continue
        if nxt.startswith("while executing---"):
            nref = _LINE_REF.search(nxt)
            line = int(nref.group(1)) if nref is not None else None
            mf = _MISSING_FIELD.match(text)
            if mf is not None:
                add("bibtex.error.missing_field", mf.group(2), mf.group(1).lower(), line)
            else:
                fe = _FOR_ENTRY.search(text)
                add("bibtex.error.style", fe.group(1) if fe is not None else None, None, line)
            continue
        if text.startswith(_FATAL_PREFIXES):
            add("bibtex.error.fatal")
    ordered = sorted(found)
    return tuple(
        EngineFinding(code=code, key=key or None, field=fld or None, line=line or None)
        for code, key, fld, line in ordered
    )


# -- .bbl decoding ---------------------------------------------------------------------------------


_BIBITEM_BYTES = re.compile(rb"\\bibitem\b")


def _invalid_utf8_spans(data: bytes) -> list[tuple[int, int]]:
    """Byte spans ``[start, end)`` of ``\\bibitem`` blocks that are not valid UTF-8."""
    starts = [m.start() for m in _BIBITEM_BYTES.finditer(data)]
    bounds = [0, *starts, len(data)]
    spans: list[tuple[int, int]] = []
    for a, b in itertools.pairwise(bounds):
        try:
            data[a:b].decode("utf-8")
        except UnicodeDecodeError:
            spans.append((a, b))
    return spans


def decode_bbl_checked(data: bytes) -> tuple[tuple[RenderedEntry, ...], tuple[str, ...]]:
    """The rendered entries of a bibtex ``.bbl`` and the keys whose output is not valid UTF-8.

    BibTeX works on bytes: a style that abbreviates a raw multi-byte character (``text.prefix$``)
    can cut it in half. Such a block is decoded with replacement characters and its entry gets
    no ``text`` (it cannot be compared); every other entry still decodes as UTF-8, instead of the
    whole file falling back to a single-byte codec.
    """
    spans = _invalid_utf8_spans(data)
    if spans:
        data = data.decode("utf-8", errors="replace").encode("utf-8")
    result = read_bbl(data, path=BBL_NAME)
    bad_keys: set[str] = set()
    if spans:
        # Only the broken blocks gained replacement characters.
        for item in result.items:
            if "\ufffd" in item.latex:
                bad_keys.add(item.key)
    out: list[RenderedEntry] = []
    seen: set[str] = set()
    for item in result.items:
        if item.key in seen:
            continue
        seen.add(item.key)
        bad = item.key in bad_keys
        out.append(
            RenderedEntry(
                key=item.key,
                label=item.printed_label or None,
                latex=item.latex.strip(),
                text=None if bad else item.text,
                unknown_macros=tuple(sorted(set(item.unknown_macros))),
            )
        )
    return tuple(out), tuple(sorted(bad_keys))


def decode_bbl(data: bytes) -> tuple[RenderedEntry, ...]:
    """The ``\\bibitem``\\ s of a bibtex ``.bbl`` as rendered entries (output order, first per key)."""
    return decode_bbl_checked(data)[0]


# -- replay comparison -----------------------------------------------------------------------------


def compare_engines(
    recorded: EngineInfo, local: EngineInfo | None
) -> Literal["same", "different", "missing"]:
    """Recorded vs local engine identity (name and version; the executable hash is not compared).

    The same comparison as ``snapshot.replay.compare_engine``, which this layer cannot import.
    The executable hash differs between processor architectures and builds of the same
    release (``0.99e (TeX Live 2026)`` on x86_64 and on arm64), so it is recorded but not
    compared.
    """
    if local is None:
        return "missing"
    same = (recorded.name, recorded.version) == (local.name, local.version)
    return "same" if same else "different"


def _identity(info: EngineInfo) -> str:
    sha = info.executable_sha256[:12] if info.executable_sha256 else "no hash"
    return f"{info.name} {info.version}, {sha}"


class ReplayEngineDiffers(SnapshotError):
    """Strict replay: the recorded bibtex differs from the local one (exit code 5)."""

    code = "replay_engine_differs"


# -- the engine ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BibtexRenderOutcome:
    """Everything one rendering produced.

    ``run`` and ``outputs`` are what the snapshot records (``None``/empty when the engine was
    unavailable); ``evidence`` is the ``RENDER`` evidence the result points at; ``replayed``
    is true when the result was rebuilt from a recorded run. ``engine_comparison`` is the
    replay comparison (``None`` for live runs); when it is ``"different"``,
    ``stage_findings`` holds the ``engine.replay_differs`` finding (CP-ENG-004) and
    ``diagnostics`` its message.
    """

    result: RenderResult
    evidence: Evidence | None = None
    run: RenderRun | None = None
    outputs: Mapping[str, bytes] = field(default_factory=dict)
    replayed: bool = False
    engine_comparison: Literal["same", "different", "missing"] | None = None
    stage_findings: Mapping[str, tuple[SubFinding, ...]] = field(default_factory=dict)
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True, slots=True)
class _Prepared:
    files: tuple[tuple[str, bytes], ...]
    source: BibSource
    cite_keys: tuple[str, ...]
    input_sha256: str
    options: Mapping[str, str]

    @property
    def options_sha256(self) -> str:
        return sha256_hex(canonical_dumps(dict(sorted(self.options.items()))))


def _status_record(result: SandboxResult) -> bytes:
    return canonical_dumps(
        {
            "exit_code": result.exit_code,
            "limit": result.limit,
            "reason": result.reason,
            "signal": result.signal,
            "status": result.status.value,
        }
    )


def unavailable_run(
    *,
    engine: str,
    fingerprint: str,
    style_sha256: str,
    input_sha256: str,
    options_sha256: str,
    reason: str,
    detail: Mapping[str, str],
    at: Any,
    extra_outputs: Mapping[str, bytes] | None = None,
) -> tuple[RenderRun, dict[str, bytes]]:
    """The recorded run of an engine that was unavailable and its outputs: ``status.json``, plus
    ``extra_outputs`` (the official style file ``style.bst``)."""
    outputs = dict(extra_outputs or {})
    outputs |= {
        STATUS_OUTPUT: canonical_dumps(
            {
                "exit_code": None,
                "limit": None,
                "reason": reason,
                "signal": None,
                "status": SandboxStatus.UNAVAILABLE.value,
            }
        )
    }
    run = RenderRun.build(
        fingerprint=fingerprint,
        engine=EngineInfo(name=engine, version=UNAVAILABLE_VERSION, detail=dict(sorted(detail.items()))),
        style_sha256=style_sha256,
        input_sha256=input_sha256,
        options_sha256=options_sha256,
        exit_status=None,
        outputs=tuple(sorted((name, sha256_hex(data)) for name, data in outputs.items())),
        retrieved_at=at,
        elapsed_ms=None,
    )
    return run, outputs


def recorded_unavailable_reason(run: RenderRun, source: RenderRunSource) -> str | None:
    """The reason of a recorded ``unavailable`` run, ``None`` for a run that rendered."""
    if run.engine.version != UNAVAILABLE_VERSION or run.exit_status is not None:
        return None
    sha = dict(run.outputs).get(STATUS_OUTPUT)
    if sha is None:
        return None
    status = _load_status(source.blob(sha))
    reason = status.get("reason")
    if status.get("status") != SandboxStatus.UNAVAILABLE.value or not isinstance(reason, str) or not reason:
        return None
    return reason


def _lookup_hashes(name: str) -> tuple[str, str, str]:
    style = sha256_hex(canonical_dumps({"kind": StyleKind.BST.value, "name": name, "source": "kpsewhich"}))
    return style, sha256_hex(b""), sha256_hex(canonical_dumps({"lookup": "bst"}))


def style_lookup_fingerprint(name: str) -> str:
    """Snapshot key of the recorded lookup of the official style ``name`` that found nothing."""
    return render_fingerprint(STYLE_LOOKUP_ENGINE, *_lookup_hashes(name))


def _load_status(data: bytes | None) -> dict[str, Any]:
    if data is None:
        return {"status": SandboxStatus.FATAL.value, "reason": "the recorded rendering has no status"}
    try:
        loaded = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        loaded = None
    if not isinstance(loaded, dict):
        return {"status": SandboxStatus.FATAL.value, "reason": "the recorded rendering status is unreadable"}
    return loaded


#: ``StyleRef.source`` of the official styles of the TeX installation.
OFFICIAL_BST_SOURCE: Final = "kpsewhich"
#: What a non-official ``.bst`` is called in a refusal reason.
UNTRUSTED_BST: Final = "a user-supplied .bst style"


def untrusted_style(style: ResolvedStyle) -> str | None:
    """None for an official ``.bst`` found by ``kpsewhich``; otherwise why it is untrusted.

    A ``.bst`` is a program: one from a project file or a plugin runs only inside an OS
    sandbox unless the user allows unsandboxed styles.
    """
    return None if style.ref.source == OFFICIAL_BST_SOURCE else UNTRUSTED_BST


def _messages(data: bytes) -> tuple[str, ...]:
    return tuple(ln.rstrip() for ln in data.decode("utf-8", "replace").splitlines() if ln.strip())


class BibtexEngine:
    """bibtex with an official or user ``.bst`` in the sandbox runner.

    ``bibtex`` is a pre-computed tool probe (probe once per run and reuse it); without one
    the engine probes lazily. ``config`` is the sandbox configuration used when no
    ``runner`` is given (replay needs no runner). ``sink`` records live runs; ``source``
    switches the engine to replay, where no process is started for rendering. ``strict`` turns a replay miss
    into :class:`~citeproof.errors.SnapshotMissError` and a differing recorded engine into
    :class:`ReplayEngineDiffers` (both exit 5).
    """

    name = "bibtex"
    adapter_version = ADAPTER_VERSION

    def __init__(
        self,
        runner: SandboxRunner | None = None,
        *,
        bibtex: ToolProbe | None = None,
        sink: RenderRunSink | None = None,
        source: RenderRunSource | None = None,
        clock: Clock | None = None,
        strict: bool = False,
        config: SandboxConfig | None = None,
        probe: Callable[[], ToolProbe] = probe_bibtex,
    ) -> None:
        self._runner = runner
        self._config = config
        self._tool = bibtex
        self._probe_fn = probe
        self.sink = sink
        self.source = source
        self.clock: Clock = clock or SystemClock()
        self.strict = strict

    # -- protocol --------------------------------------------------------------------------------

    @property
    def style_kind(self) -> StyleKind:
        return StyleKind.BST

    @property
    def runner(self) -> SandboxRunner:
        if self._runner is None:
            self._runner = SandboxRunner(self._config)
        return self._runner

    def _max_print_line(self) -> int:
        """``max_print_line`` of the run (from the runner, else the configuration; no probing)."""
        if self._runner is not None:
            return self._runner.config.max_print_line
        return (self._config or SandboxConfig()).max_print_line

    @property
    def tool(self) -> ToolProbe:
        if self._tool is None:
            self._tool = self._probe_fn()
        return self._tool

    def suppressed_categories(self) -> tuple[str, ...]:
        return ()

    def probe(self) -> EngineStatus:
        tool = self.tool
        if not tool.available:
            return EngineStatus(name=self.name, available=False, reason=tool.reason or "bibtex not found")
        mode, reason = self.runner.isolation_for(None)
        if mode is None:
            return EngineStatus(
                name=self.name, available=False, reason=reason or "the sandbox is unavailable"
            )
        return EngineStatus(name=self.name, available=True, engine=tool.engine_info(mode.value))

    def render(self, request: RenderRequest) -> RenderResult:
        return self.render_outcome(request).result

    # -- preparation -----------------------------------------------------------------------------

    def _prepare(self, request: RenderRequest, macros: Sequence[tuple[str, str]]) -> _Prepared:
        source = bib_source(request.records, macros)
        written = set(source.keys)
        cite_keys = tuple(k for k in request.cite_keys if k in written)
        aux = job_aux(cite_keys)
        options = {
            "adapter": ADAPTER_VERSION,
            "args": " ".join(_BIBTEX_ARGS),
            "escape": ESCAPE_SCHEME,
            "max_print_line": str(self._max_print_line()),
        }
        options.update({f"request.{k}": v for k, v in request.options.items()})
        input_sha = sha256_hex(
            canonical_dumps({AUX_NAME: sha256_hex(aux), BIB_NAME: sha256_hex(source.data)})
        )
        return _Prepared(
            files=((AUX_NAME, aux), (BIB_NAME, source.data), (STYLE_NAME, request.style.data)),
            source=source,
            cite_keys=cite_keys,
            input_sha256=input_sha,
            options=options,
        )

    def fingerprint(self, request: RenderRequest, macros: Sequence[tuple[str, str]] = ()) -> str:
        """The snapshot key of ``request`` for this engine."""
        job = self._prepare(request, macros)
        return render_fingerprint(
            self.name, request.style.render_sha256, job.input_sha256, job.options_sha256
        )

    def input_files(
        self, request: RenderRequest, macros: Sequence[tuple[str, str]] = ()
    ) -> tuple[tuple[str, bytes], ...]:
        """The files written into the work directory (``job.aux``, ``refs.bib``, ``style.bst``)."""
        return self._prepare(request, macros).files

    # -- rendering -------------------------------------------------------------------------------

    def render_outcome(
        self, request: RenderRequest, *, macros: Sequence[tuple[str, str]] = ()
    ) -> BibtexRenderOutcome:
        """Render ``request`` (or replay it) and return the result with its evidence and run.

        ``macros`` are the @string definitions of the bibliography in file order.
        """
        check_style_kind(self, request.style)
        job = self._prepare(request, macros)
        fingerprint = render_fingerprint(
            self.name, request.style.render_sha256, job.input_sha256, job.options_sha256
        )
        if self.source is not None:
            return self._replay(request, job, fingerprint)
        status = self.probe()
        if not status.available:
            return self._unavailable(request, job, fingerprint, status.reason or "unavailable")
        started = self.clock.now()
        result = self.runner.run(
            SandboxJob(
                engine=self.tool,
                args=_BIBTEX_ARGS,
                files=job.files,
                collect=(BBL_NAME, BLG_NAME),
                error_exit_codes=(2,),
                untrusted=untrusted_style(request.style),
            )
        )
        if result.status is SandboxStatus.UNAVAILABLE:
            return self._unavailable(request, job, fingerprint, result.reason or "unavailable")
        outputs: dict[str, bytes] = {"stdout": result.stdout, "stderr": result.stderr}
        outputs[STATUS_OUTPUT] = _status_record(result)
        for name, data in result.outputs:
            outputs[name] = data
        if untrusted_style(request.style) is None:
            outputs[STYLE_NAME] = request.style.data
        detail = dict(request.style.detail())
        detail["input_escape"] = ESCAPE_SCHEME
        info = result.engine_info(detail)
        if info is None:  # pragma: no cover - the runner only returns a result for an available tool
            return BibtexRenderOutcome(unavailable_result(request.style.ref, "bibtex is unavailable"))
        elapsed = None if result.elapsed_s is None else max(int(result.elapsed_s * 1000), 0)
        run = RenderRun.build(
            fingerprint=fingerprint,
            engine=info,
            style_sha256=request.style.render_sha256,
            input_sha256=job.input_sha256,
            options_sha256=job.options_sha256,
            exit_status=result.exit_code,
            outputs=tuple(sorted((name, sha256_hex(data)) for name, data in outputs.items())),
            retrieved_at=started,
            elapsed_ms=elapsed,
        )
        if self.sink is not None:
            self.sink.record_render(run, outputs)
        return self._finish(request, job, run, outputs, replayed=False)

    def _unavailable(
        self, request: RenderRequest, job: _Prepared, fingerprint: str, reason: str
    ) -> BibtexRenderOutcome:
        """The unavailable result of a live run, recorded so that a replay gives the same one."""
        if self.sink is not None:
            run, outputs = unavailable_run(
                engine=self.name,
                fingerprint=fingerprint,
                style_sha256=request.style.render_sha256,
                input_sha256=job.input_sha256,
                options_sha256=job.options_sha256,
                reason=reason,
                detail=request.style.detail(),
                at=self.clock.now(),
                # the official style travels with the record, so that a replay with another copy
                # of it (or none) finds this record by the same fingerprint
                extra_outputs={STYLE_NAME: request.style.data}
                if untrusted_style(request.style) is None
                else {},
            )
            self.sink.record_render(run, outputs)
        return BibtexRenderOutcome(unavailable_result(request.style.ref, reason))

    def record_style_unavailable(self, style: StyleUnavailable) -> None:
        """Record that the official style of ``style`` could not be found (live runs only)."""
        if self.sink is None or self.source is not None:
            return
        if style.ref.kind is not StyleKind.BST or style.ref.source != OFFICIAL_BST_SOURCE:
            return
        name = style.ref.name
        run, outputs = unavailable_run(
            engine=STYLE_LOOKUP_ENGINE,
            fingerprint=style_lookup_fingerprint(name),
            style_sha256=_lookup_hashes(name)[0],
            input_sha256=_lookup_hashes(name)[1],
            options_sha256=_lookup_hashes(name)[2],
            reason=style.reason,
            detail={"style": name, "style_kind": StyleKind.BST.value},
            at=self.clock.now(),
        )
        self.sink.record_render(run, outputs)

    def _local_engine(self, recorded: EngineInfo) -> EngineInfo | None:
        tool = self.tool
        if not tool.available or tool.version is None:
            return None
        return tool.engine_info(recorded.isolation)

    def _replay(self, request: RenderRequest, job: _Prepared, fingerprint: str) -> BibtexRenderOutcome:
        assert self.source is not None
        run = self.source.render(fingerprint)
        if run is None:
            if self.strict:
                raise SnapshotMissError(
                    "no recorded bibtex rendering for this style and input in the snapshot"
                )
            reason = "no recorded bibtex rendering for this style and input in the snapshot"
            return BibtexRenderOutcome(unavailable_result(request.style.ref, reason))
        recorded_reason = recorded_unavailable_reason(run, self.source)
        if recorded_reason is not None:
            # bibtex was unavailable when the snapshot was recorded: the same result again
            return BibtexRenderOutcome(unavailable_result(request.style.ref, recorded_reason), replayed=True)
        comparison = compare_engines(run.engine, self._local_engine(run.engine))
        findings: dict[str, tuple[SubFinding, ...]] = {}
        diagnostics: tuple[Diagnostic, ...] = ()
        if comparison == "different":
            local = self._local_engine(run.engine)
            assert local is not None
            recorded_id, local_id = _identity(run.engine), _identity(local)
            if self.strict:
                raise ReplayEngineDiffers(
                    f"the recorded bibtex ({recorded_id}) differs from the local one ({local_id})"
                )
            findings["engine.replay_differs"] = (
                SubFinding(
                    discriminator=self.name,
                    message_args={"detail": f"recorded {recorded_id}; local {local_id}"},
                ),
            )
            diagnostics = (
                diagnostic(
                    "engine.replay_differs", {"engine": self.name, "local": local_id, "recorded": recorded_id}
                ),
            )
        outputs = {name: self.source.blob(sha) for name, sha in run.outputs}
        out = self._finish(request, job, run, outputs, replayed=True)
        return BibtexRenderOutcome(
            out.result,
            out.evidence,
            out.run,
            out.outputs,
            True,
            comparison,
            findings,
            diagnostics,
        )

    def _input_findings(self, request: RenderRequest, job: _Prepared) -> list[EngineFinding]:
        cited = set(request.cite_keys)
        out = [
            EngineFinding(code="bibtex.input.unsafe_key", key=k) for k in job.source.excluded if k in cited
        ]
        out.extend(
            EngineFinding(code="bibtex.input.unescaped_character", key=k, field=f)
            for k, f in job.source.unescaped
            if k in cited
        )
        return out

    def _finish(
        self,
        request: RenderRequest,
        job: _Prepared,
        run: RenderRun,
        outputs: Mapping[str, bytes],
        *,
        replayed: bool,
    ) -> BibtexRenderOutcome:
        status = _load_status(outputs.get(STATUS_OUTPUT))
        sandbox_status = status.get("status")
        messages = _messages(outputs.get("stdout", b"")) + _messages(outputs.get("stderr", b""))
        findings = self._input_findings(request, job)
        entries: tuple[RenderedEntry, ...] = ()
        reason: str | None = None
        if sandbox_status in (SandboxStatus.OK.value, SandboxStatus.ERROR.value):
            blg = outputs.get(BLG_NAME, b"").decode("utf-8", "replace")
            findings.extend(parse_blg(blg, job.source))
            bbl = outputs.get(BBL_NAME)
            if bbl is not None:
                entries, invalid = decode_bbl_checked(bbl)
                findings.extend(EngineFinding(code="bibtex.output.invalid_utf8", key=k) for k in invalid)
            if sandbox_status == SandboxStatus.OK.value and bbl is None:
                render_status, reason = RenderStatus.ERROR, "bibtex produced no .bbl file"
            elif sandbox_status == SandboxStatus.ERROR.value:
                render_status = RenderStatus.ERROR
                reason = str(status.get("reason") or "bibtex reported errors")
            else:
                render_status = RenderStatus.OK_WITH_WARNINGS if findings else RenderStatus.OK
        elif sandbox_status == SandboxStatus.TIMEOUT.value:
            render_status, reason = RenderStatus.TIMEOUT, str(status.get("reason") or "bibtex timed out")
        elif sandbox_status == SandboxStatus.RESOURCE_LIMIT.value:
            render_status = RenderStatus.RESOURCE_LIMIT
            reason = str(status.get("reason") or "bibtex hit a resource limit")
        else:
            render_status, reason = RenderStatus.ERROR, str(status.get("reason") or "bibtex failed")
            blg = outputs.get(BLG_NAME, b"").decode("utf-8", "replace")
            findings.extend(parse_blg(blg, job.source))
        if render_status in (RenderStatus.OK, RenderStatus.OK_WITH_WARNINGS):
            outcome, why = Outcome.FOUND, None
        elif render_status is RenderStatus.TIMEOUT:
            outcome, why = Outcome.UNAVAILABLE, UnavailableReason.TIMEOUT
        else:
            outcome, why = Outcome.UNAVAILABLE, UnavailableReason.UNEXPECTED_RESPONSE
        evidence = Evidence.build(
            kind=EvidenceKind.RENDER,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=run.fingerprint,
            render_run_id=run.run_id,
            engine=run.engine,
            outcome=outcome,
            unavailable_reason=why,
            retrieved_at=run.retrieved_at,
            elapsed_ms=run.elapsed_ms,
            from_cache=replayed,
        )
        unique = sorted(
            {(f.code, f.key or "", f.field or "", f.line or 0): f for f in findings}.items(),
            key=lambda kv: kv[0],
        )
        result = RenderResult(
            style=request.style.ref,
            status=render_status,
            engine=run.engine,
            reason=reason,
            entries=entries,
            findings=tuple(f for _, f in unique),
            engine_messages=messages,
            suppressed_categories=self.suppressed_categories(),
            evidence=EvidenceRef(evidence_id=evidence.evidence_id, provider=self.name),
        )
        return BibtexRenderOutcome(result, evidence, run, dict(outputs), replayed)
