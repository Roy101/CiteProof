"""CSL rendering with pandoc (``--sandbox --citeproc``) through the sandbox runner.

This module also holds what both CSL engines share (pandoc and the citeproc-py fallback in
:mod:`citeproof.render.citeproc_py`):

* :func:`csl_json_items` converts :class:`~citeproof.model.record.BibRecord`\\ s into CSL-JSON.
  CiteProcJSON item ids are positional (``r1``, ``r2``, ... in citation order), so no
  citation key ever reaches an engine's command line or input syntax. Values are the decoded
  Unicode field values; BibTeX case protection (``{B}ayes``) becomes
  ``<span class="nocase">``, which both engines understand. Dates come from the normalized
  ``issued`` view as ``date-parts``; a year that could not be parsed is passed as a CSL
  ``literal`` date, never as a ``raw`` date (citeproc-py drops raw dates).
* :class:`SandboxedCslEngine` is the engine skeleton: it builds the input files, computes
  the :func:`~citeproof.model.snapshot.render_fingerprint`, runs the job in the sandbox (or
  answers from a recorded :class:`~citeproof.model.snapshot.RenderRun` in replay), records
  the run with its output blobs, and turns the outputs into a
  :class:`~citeproof.model.render.RenderResult` with ``RENDER`` evidence. Decoding works only
  on the recorded outputs, so a replay rebuilds the identical result without running
  anything.

pandoc specifics:

* pandoc renders with its built-in CSL locales and cannot read a locale file. To render with
  the pinned locale anyway, the pinned locale's ``style-options``, ``date`` and ``terms`` are
  added to the style as an in-style ``<locale>`` without ``xml:lang``, placed after the
  style's own locales. By the CSL locale fallback order the style's own locale overrides
  still win, and the pinned file wins over pandoc's built-in one. ``RenderRun.style_sha256``
  stays the hash of the unmodified style; the locale hash enters the options hash.
* The document cites every item once, in citation order (``[@r1] [@r2] ...``), so
  citation numbers follow the request's ``cite_keys``. Output is HTML; each
  ``<div id="ref-rN" class="csl-entry">`` becomes one
  :class:`~citeproof.model.render.RenderedEntry` (``latex`` holds the entry's HTML verbatim,
  ``label`` the ``csl-left-margin`` text of second-field-align styles, ``text`` the
  remaining plain text with whitespace collapsed).
* pandoc warnings on stderr become :class:`~citeproof.model.render.EngineFinding`\\ s with
  fixed codes; the raw lines are kept only in the VOLATILE ``engine_messages``.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Final, Protocol

from lxml import etree

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.sandbox.probe import ToolProbe, probe_pandoc
from citeproof.adapters.sandbox.runner import SandboxJob, SandboxResult, SandboxRunner, SandboxStatus
from citeproof.core.normalize.latex import brace_groups, decode_field, outer_group_span
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import EvidenceKind, Outcome, RenderStatus, StyleKind, UnavailableReason
from citeproof.model.evidence import EngineInfo, Evidence, EvidenceRef
from citeproof.model.fields import FieldValue
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from citeproof.model.render import EngineFinding, RenderedEntry, RenderResult
from citeproof.model.snapshot import RenderRun, render_fingerprint
from citeproof.render.base import (
    EngineStatus,
    RenderRequest,
    ResolvedLocale,
    check_style_kind,
    unavailable_result,
)

__all__ = [
    "ADAPTER_VERSION",
    "STATUS_OUTPUT",
    "CslRenderOutcome",
    "DecodedOutput",
    "PandocEngine",
    "PreparedJob",
    "RenderRunSink",
    "RenderRunSource",
    "SandboxedCslEngine",
    "csl_json_items",
    "csl_name",
    "inline_locale",
    "item_ids",
    "nocase_markup",
    "parse_pandoc_html",
    "parse_pandoc_warnings",
]

#: Version of the pandoc adapter (input conversion and output decoding) recorded in evidence.
ADAPTER_VERSION: Final = "pandoc-csl@1"

#: Name of the recorded output that holds the sandbox outcome (status, exit code, reason).
STATUS_OUTPUT: Final = "status.json"

_CSL_NS: Final = "http://purl.org/net/xbiblio/csl"
_Q: Final = "{" + _CSL_NS + "}"

# -- snapshot ports (structural; the snapshot package implements them) ------------------------


class RenderRunSink(Protocol):
    """Where live renders are recorded (``snapshot.recorder.SnapshotSink`` satisfies it)."""

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None: ...


class RenderRunSource(Protocol):
    """Recorded renders for replay (``snapshot.replay.SnapshotSource`` satisfies it)."""

    def render(self, fingerprint: str) -> RenderRun | None: ...

    def blob(self, sha256: str) -> bytes: ...


# -- CSL-JSON ------------------------------------------------------------------------------------

#: BibTeX / biblatex entry type -> CSL item type.
_TYPE_MAP: Final[Mapping[str, str]] = {
    "article": "article-journal",
    "artwork": "graphic",
    "audio": "song",
    "book": "book",
    "bookinbook": "chapter",
    "booklet": "pamphlet",
    "collection": "book",
    "conference": "paper-conference",
    "dataset": "dataset",
    "electronic": "webpage",
    "image": "graphic",
    "inbook": "chapter",
    "incollection": "chapter",
    "inproceedings": "paper-conference",
    "inreference": "entry-encyclopedia",
    "legislation": "legislation",
    "letter": "personal_communication",
    "manual": "book",
    "mastersthesis": "thesis",
    "misc": "document",
    "movie": "motion_picture",
    "music": "song",
    "mvbook": "book",
    "mvcollection": "book",
    "mvproceedings": "book",
    "mvreference": "book",
    "online": "webpage",
    "patent": "patent",
    "periodical": "periodical",
    "phdthesis": "thesis",
    "proceedings": "book",
    "reference": "book",
    "report": "report",
    "review": "review",
    "software": "software",
    "standard": "standard",
    "suppbook": "chapter",
    "suppcollection": "chapter",
    "techreport": "report",
    "thesis": "thesis",
    "unpublished": "manuscript",
    "video": "motion_picture",
    "www": "webpage",
}

#: Default ``genre`` of the BibTeX thesis types (the wording of the standard .bst styles).
_THESIS_GENRE: Final[Mapping[str, str]] = {"mastersthesis": "Master's thesis", "phdthesis": "PhD thesis"}

#: Types whose ``number`` field is the issue of a serial.
_ISSUE_TYPES: Final = frozenset({"article", "periodical"})

#: Fields whose BibTeX case protection becomes ``<span class="nocase">``.
_TITLE_FIELDS: Final = frozenset(
    {"title", "booktitle", "journal", "journaltitle", "series", "maintitle", "shortjournal"}
)

#: Plain CSL variables: CSL name <- first present field, in order.
_SIMPLE_VARIABLES: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("chapter-number", ("chapter",)),
    ("collection-title", ("series",)),
    ("container-title-short", ("shortjournal", "journalabbrev")),
    ("edition", ("edition",)),
    ("ISBN", ("isbn",)),
    ("ISSN", ("issn",)),
    ("note", ("note",)),
    ("publisher-place", ("address", "location")),
    ("title", ("title",)),
    ("URL", ("url",)),
    ("volume", ("volume",)),
)

_MARK_OPEN: Final = ""
_MARK_CLOSE: Final = ""
_NOCASE_OPEN: Final = '<span class="nocase">'
_NOCASE_CLOSE: Final = "</span>"
_ISO_DATE: Final = re.compile(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?$")
_DASHES: Final = re.compile("\\s*[\u2010-\u2015\\-]+\\s*")


def item_ids(cite_keys: Sequence[str]) -> dict[str, str]:
    """Positional CSL item id (``r1``, ``r2``, ...) -> citation key."""
    return {f"r{n}": key for n, key in enumerate(cite_keys, start=1)}


def nocase_markup(fv: FieldValue) -> str | None:
    """The decoded value with BibTeX case-protected groups wrapped in ``<span class="nocase">``.

    Protected groups are top-level brace groups that are neither macro arguments nor special
    characters (``{\\"o}``). The raw value is decoded once with marker characters around those
    groups; if the markers do not survive decoding exactly (the decoded text without them must
    equal ``fv.value``), the plain decoded value is returned instead. Values that use
    ``@string`` macros are returned undecorated.
    """
    value = fv.value
    if value is None or fv.raw is None or fv.macro_refs:
        return value
    raw = fv.raw
    span = outer_group_span(raw)
    if span is not None:
        inner_start, inner_end = span
    elif len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        inner_start, inner_end = 1, len(raw) - 1
    else:
        return value
    groups = [
        g
        for g in brace_groups(raw, inner_start, inner_end)
        if not g.is_argument and not g.is_special and g.inner
    ]
    if not groups or _MARK_OPEN in raw or _MARK_CLOSE in raw:
        return value
    parts: list[str] = []
    pos = inner_start
    for group in groups:
        parts.append(raw[pos : group.start])
        parts.append("{" + _MARK_OPEN + group.inner + _MARK_CLOSE + "}")
        pos = group.end
    parts.append(raw[pos:inner_end])
    decoded = decode_field(fv.name, "".join(parts)).text
    if decoded.replace(_MARK_OPEN, "").replace(_MARK_CLOSE, "") != value:
        return value
    if not _balanced_marks(decoded):
        return value
    out = decoded.replace(_MARK_OPEN, _NOCASE_OPEN).replace(_MARK_CLOSE, _NOCASE_CLOSE)
    return out.replace(_NOCASE_OPEN + _NOCASE_CLOSE, "")


def _balanced_marks(text: str) -> bool:
    depth = 0
    for ch in text:
        if ch == _MARK_OPEN:
            depth += 1
            if depth > 1:
                return False
        elif ch == _MARK_CLOSE:
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def csl_name(person: Person) -> dict[str, str] | None:
    """One CSL-JSON name; ``None`` for the BibTeX ``and others`` marker (no CSL equivalent)."""
    if person.is_others:
        return None
    if person.literal:
        return {"literal": person.literal}
    out: dict[str, str] = {}
    if person.family:
        out["family"] = person.family
    if person.given:
        out["given"] = person.given
    if person.von:
        out["non-dropping-particle"] = person.von
    if person.suffix:
        out["suffix"] = person.suffix
    return out or None


def _names(people: Sequence[Person]) -> list[dict[str, str]]:
    return [n for n in (csl_name(p) for p in people) if n is not None]


def _field_text(record: BibRecord, name: str) -> str | None:
    fv = record.fields.get(name) or record.inherited.get(name)
    if fv is None:
        return None
    text = nocase_markup(fv) if name in _TITLE_FIELDS else fv.value
    if text is None:
        return None
    text = text.strip()
    return text or None


def _first(record: BibRecord, names: Sequence[str]) -> str | None:
    for name in names:
        text = _field_text(record, name)
        if text is not None:
            return text
    return None


def _date_variable(text: str) -> dict[str, Any]:
    m = _ISO_DATE.fullmatch(text.strip())
    if m is not None:
        year, month, day = (int(g) if g is not None else None for g in m.groups())
        valid_month = month is None or 1 <= month <= 12
        valid_day = day is None or 1 <= day <= 31
        if year is not None and year >= 1 and valid_month and valid_day:
            parts = [p for p in (year, month, day) if p is not None]
            return {"date-parts": [parts]}
    return {"literal": text.strip()}


def _issued(record: BibRecord) -> dict[str, Any] | None:
    if record.issued is not None:
        d = record.issued
        parts = [p for p in (d.year, d.month, d.day) if p is not None]
        return {"date-parts": [parts]}
    for name in ("date", "year"):
        text = record.field_value(name)
        if text and text.strip():
            return {"literal": text.strip()}
    return None


def _csl_item(item_id: str, record: BibRecord) -> dict[str, Any]:
    entry_type = record.entry_type
    item: dict[str, Any] = {"id": item_id, "type": _TYPE_MAP.get(entry_type, "document")}
    for variable, names in _SIMPLE_VARIABLES:
        text = _first(record, names)
        if text is not None:
            item[variable] = text
    if entry_type in ("incollection", "inproceedings", "conference", "inbook", "inreference", "bookinbook"):
        container = _first(record, ("booktitle", "maintitle", "journal", "journaltitle"))
    else:
        container = _first(record, ("journal", "journaltitle", "booktitle"))
    if container is not None:
        item["container-title"] = container
    number = _first(record, ("number",))
    issue = _first(record, ("issue",))
    if entry_type in _ISSUE_TYPES and issue is None:
        issue, number = number, None
    if issue is not None:
        item["issue"] = issue
    if number is not None:
        item["number"] = number
    pages = _first(record, ("pages",))
    if pages is not None:
        item["page"] = _DASHES.sub("-", pages)
    publisher = _first(record, ("publisher", "school", "institution", "organization"))
    if publisher is not None:
        item["publisher"] = publisher
    genre = _first(record, ("type",)) or _THESIS_GENRE.get(entry_type)
    if genre is not None:
        item["genre"] = genre
    doi = record.identifiers.doi or _first(record, ("doi",))
    if doi is not None:
        item["DOI"] = doi
    if record.identifiers.pmid is not None:
        item["PMID"] = record.identifiers.pmid
    if record.identifiers.pmcid is not None:
        item["PMCID"] = record.identifiers.pmcid
    accessed = _first(record, ("urldate",))
    if accessed is not None:
        item["accessed"] = _date_variable(accessed)
    issued = _issued(record)
    if issued is not None:
        item["issued"] = issued
    authors = _names(record.authors)
    if authors:
        item["author"] = authors
    editors = _names(record.editors)
    if editors:
        item["editor"] = editors
    return item


def csl_json_items(records: Sequence[BibRecord], cite_keys: Sequence[str]) -> list[dict[str, Any]]:
    """CSL-JSON items for ``cite_keys`` (in that order) with positional ids ``r1``, ``r2``, ...

    The first record carrying a key is used (records are in source order).
    """
    by_key: dict[str, BibRecord] = {}
    for record in records:
        if record.key is not None and record.key not in by_key:
            by_key[record.key] = record
    return [_csl_item(item_id, by_key[key]) for item_id, key in item_ids(cite_keys).items()]


# -- locale inlining -----------------------------------------------------------------------------


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True
    )


def inline_locale(style: bytes, locale: bytes) -> bytes:
    """The style with the locale file's options, dates and terms as a trailing in-style locale.

    The added ``<locale>`` has no ``xml:lang``; it follows the style's own ``<locale>``
    elements (or ``<info>``), so the style's own overrides keep precedence.
    """
    root = etree.fromstring(style, _xml_parser())
    loc = etree.fromstring(locale, _xml_parser())
    if root.tag != f"{_Q}style" or loc.tag != f"{_Q}locale":
        raise ValueError("not a CSL style and a CSL locale")
    added = etree.Element(f"{_Q}locale", nsmap={None: _CSL_NS})
    for child in loc:
        if isinstance(child.tag, str) and child.tag != f"{_Q}info":
            added.append(child)
    anchor = None
    for child in root:
        if child.tag in (f"{_Q}info", f"{_Q}locale"):
            anchor = child
    if anchor is None:
        root.insert(0, added)
    else:
        anchor.addnext(added)
    out: bytes = etree.tostring(root, xml_declaration=True, encoding="utf-8")
    return out + b"\n"


# -- pandoc output -------------------------------------------------------------------------------


@dataclass
class _Entry:
    item_id: str
    start: int
    depth: int
    end: int = -1
    label: list[str] = field(default_factory=list)
    body: list[str] = field(default_factory=list)


class _BibliographyParser(HTMLParser):
    """Collects the ``csl-entry`` divs of pandoc's HTML output (offsets index the source)."""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._source = source
        self._line_starts = [0]
        for m in re.finditer("\n", source):
            self._line_starts.append(m.end())
        self._divs: list[str] = []  # class of each open div
        self._entry: _Entry | None = None
        self.entries: list[_Entry] = []

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._line_starts[line - 1] + col

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "div":
            return
        values = {k: v or "" for k, v in attrs}
        classes = values.get("class", "").split()
        ident = values.get("id", "")
        if self._entry is None and "csl-entry" in classes and ident.startswith("ref-"):
            start_text = self.get_starttag_text() or ""
            self._entry = _Entry(ident[4:], self._offset() + len(start_text), len(self._divs))
        self._divs.append(" ".join(classes))

    def handle_endtag(self, tag: str) -> None:
        if tag != "div" or not self._divs:
            return
        self._divs.pop()
        entry = self._entry
        if entry is not None and len(self._divs) == entry.depth:
            entry.end = self._offset()
            self.entries.append(entry)
            self._entry = None

    def handle_data(self, data: str) -> None:
        entry = self._entry
        if entry is None:
            return
        in_label = any("csl-left-margin" in c.split() for c in self._divs[entry.depth + 1 :])
        (entry.label if in_label else entry.body).append(data)


def _collapse(text: str) -> str:
    return " ".join(text.split())


def parse_pandoc_html(output: str, id_to_key: Mapping[str, str]) -> tuple[RenderedEntry, ...]:
    """Bibliography entries of pandoc's HTML output, in output order.

    Entries whose id is not one of ``id_to_key`` are ignored; each key appears once.
    """
    parser = _BibliographyParser(output)
    parser.feed(output)
    parser.close()
    out: list[RenderedEntry] = []
    seen: set[str] = set()
    for entry in parser.entries:
        key = id_to_key.get(entry.item_id)
        if key is None or key in seen or entry.end < entry.start:
            continue
        seen.add(key)
        label = _collapse("".join(entry.label)) or None
        out.append(
            RenderedEntry(
                key=key,
                label=label,
                latex=output[entry.start : entry.end].strip(),
                text=_collapse("".join(entry.body)),
            )
        )
    return tuple(out)


_PANDOC_WARNINGS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"^\[WARNING\] Citeproc: citation (\S+) not found"), "pandoc.warning.citation_not_found"),
    (re.compile(r"^\[WARNING\] .*[Ll]ocale"), "pandoc.warning.locale"),
    (re.compile(r"^\[WARNING\] "), "pandoc.warning.other"),
)


def parse_pandoc_warnings(
    stderr: str, id_to_key: Mapping[str, str]
) -> tuple[tuple[EngineFinding, ...], tuple[str, ...]]:
    """(sorted unique findings, raw message lines) from pandoc's stderr."""
    findings: set[tuple[str, str | None]] = set()
    messages: list[str] = []
    for line in stderr.splitlines():
        text = line.rstrip()
        if not text:
            continue
        messages.append(text)
        for pattern, code in _PANDOC_WARNINGS:
            m = pattern.match(text)
            if m is None:
                continue
            key = id_to_key.get(m.group(1)) if m.groups() else None
            findings.add((code, key))
            break
    ordered = sorted(findings, key=lambda f: (f[0], f[1] or ""))
    return tuple(EngineFinding(code=code, key=key) for code, key in ordered), tuple(messages)


# -- the shared engine skeleton ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CslRenderOutcome:
    """Everything one rendering produced.

    ``run`` and ``outputs`` are what the snapshot records (``None``/empty when the engine was
    unavailable); ``evidence`` is the ``RENDER`` evidence the result's ``evidence`` points at.
    ``replayed`` is true when the result was rebuilt from a recorded run.
    """

    result: RenderResult
    evidence: Evidence | None = None
    run: RenderRun | None = None
    outputs: Mapping[str, bytes] = field(default_factory=dict)
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class PreparedJob:
    """The engine invocation for one request (before the fingerprint is looked up or run)."""

    args: tuple[str, ...]
    files: tuple[tuple[str, bytes], ...]
    collect: tuple[str, ...]
    input_sha256: str
    options: Mapping[str, str]
    id_to_key: Mapping[str, str]

    @property
    def options_sha256(self) -> str:
        return sha256_hex(canonical_dumps(dict(sorted(self.options.items()))))


@dataclass(frozen=True, slots=True)
class DecodedOutput:
    entries: tuple[RenderedEntry, ...]
    findings: tuple[EngineFinding, ...]
    messages: tuple[str, ...]
    error: str | None = None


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


class SandboxedCslEngine(ABC):
    """Common behaviour of the sandboxed CSL engines (see the module docstring).

    Subclasses provide ``name``, ``adapter_version``, the tool probe, the job
    (:meth:`_prepare`), the output decoding (:meth:`_decode`) and the engine identity
    (:meth:`_engine_info`).
    """

    name: str = "csl"
    adapter_version: str = ADAPTER_VERSION
    display_name: str = "CSL engine"
    #: Set by engines whose runs need an OS sandbox (see ``SandboxJob.untrusted``).
    untrusted: str | None = None

    def __init__(
        self,
        runner: SandboxRunner | None = None,
        *,
        sink: RenderRunSink | None = None,
        source: RenderRunSource | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._runner = runner
        self.sink = sink
        self.source = source
        self.clock: Clock = clock or SystemClock()
        self._tool: ToolProbe | None = None

    # -- hooks -------------------------------------------------------------------------------

    @abstractmethod
    def _probe_tool(self) -> ToolProbe:
        """Engine-specific hook."""

    @abstractmethod
    def _prepare(self, request: RenderRequest) -> PreparedJob:
        """Engine-specific hook."""

    @abstractmethod
    def _decode(
        self, request: RenderRequest, job: PreparedJob, outputs: Mapping[str, bytes]
    ) -> DecodedOutput:
        """Engine-specific hook."""

    @abstractmethod
    def _engine_info(self, request: RenderRequest, result: SandboxResult) -> EngineInfo:
        """Engine-specific hook."""

    def _failure_reason(self, status: Mapping[str, Any]) -> str:
        reason = status.get("reason")
        return str(reason) if reason else f"{self.display_name} failed"

    def suppressed_categories(self) -> tuple[str, ...]:
        return ()

    # -- protocol ----------------------------------------------------------------------------

    @property
    def style_kind(self) -> StyleKind:
        return StyleKind.CSL

    @property
    def runner(self) -> SandboxRunner:
        if self._runner is None:
            self._runner = SandboxRunner()
        return self._runner

    @property
    def tool(self) -> ToolProbe:
        if self._tool is None:
            self._tool = self._probe_tool()
        return self._tool

    def probe(self) -> EngineStatus:
        tool = self.tool
        if not tool.available:
            return EngineStatus(
                name=self.name, available=False, reason=tool.reason or f"{self.name} not found"
            )
        mode, reason = self.runner.isolation_for(self.untrusted)
        if mode is None:
            return EngineStatus(
                name=self.name, available=False, reason=reason or "the sandbox is unavailable"
            )
        return EngineStatus(name=self.name, available=True, engine=self._probe_info(tool, mode.value))

    def _probe_info(self, tool: ToolProbe, isolation: str) -> EngineInfo:
        return tool.engine_info(isolation)

    def render(self, request: RenderRequest) -> RenderResult:
        return self.render_outcome(request).result

    def fingerprint(self, request: RenderRequest) -> str:
        """The snapshot key of ``request`` for this engine."""
        job = self._prepare(request)
        return render_fingerprint(
            self.name, request.style.render_sha256, job.input_sha256, job.options_sha256
        )

    def render_outcome(self, request: RenderRequest) -> CslRenderOutcome:
        """Render ``request`` (or replay it) and return the result with its evidence and run."""
        check_style_kind(self, request.style)
        job = self._prepare(request)
        fingerprint = render_fingerprint(
            self.name, request.style.render_sha256, job.input_sha256, job.options_sha256
        )
        if self.source is not None:
            return self._replay(request, job, fingerprint)
        status = self.probe()
        if not status.available:
            return CslRenderOutcome(unavailable_result(request.style.ref, status.reason or "unavailable"))
        started = self.clock.now()
        result = self.runner.run(
            SandboxJob(
                engine=self.tool,
                args=job.args,
                files=job.files,
                collect=job.collect,
                untrusted=self.untrusted,
            )
        )
        if result.status is SandboxStatus.UNAVAILABLE:
            return CslRenderOutcome(unavailable_result(request.style.ref, result.reason or "unavailable"))
        outputs: dict[str, bytes] = {"stdout": result.stdout, "stderr": result.stderr}
        outputs[STATUS_OUTPUT] = _status_record(result)
        for name, data in result.outputs:
            outputs[name] = data
        elapsed = None if result.elapsed_s is None else max(int(result.elapsed_s * 1000), 0)
        run = RenderRun.build(
            fingerprint=fingerprint,
            engine=self._engine_info(request, result),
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

    def _replay(self, request: RenderRequest, job: PreparedJob, fingerprint: str) -> CslRenderOutcome:
        assert self.source is not None
        run = self.source.render(fingerprint)
        if run is None:
            reason = f"no recorded {self.display_name} rendering for this style and input in the snapshot"
            return CslRenderOutcome(unavailable_result(request.style.ref, reason))
        outputs = {name: self.source.blob(sha) for name, sha in run.outputs}
        return self._finish(request, job, run, outputs, replayed=True)

    def _finish(
        self,
        request: RenderRequest,
        job: PreparedJob,
        run: RenderRun,
        outputs: Mapping[str, bytes],
        *,
        replayed: bool,
    ) -> CslRenderOutcome:
        status = _load_status(outputs.get(STATUS_OUTPUT))
        sandbox_status = status.get("status")
        entries: tuple[RenderedEntry, ...] = ()
        findings: tuple[EngineFinding, ...] = ()
        messages: tuple[str, ...] = tuple(
            line.rstrip()
            for line in outputs.get("stderr", b"").decode("utf-8", "replace").splitlines()
            if line.strip()
        )
        reason: str | None = None
        if sandbox_status == SandboxStatus.OK.value:
            decoded = self._decode(request, job, outputs)
            entries, findings, messages = decoded.entries, decoded.findings, decoded.messages
            if decoded.error is not None:
                render_status, reason, entries = RenderStatus.ERROR, decoded.error, ()
            else:
                render_status = RenderStatus.OK_WITH_WARNINGS if findings else RenderStatus.OK
        elif sandbox_status == SandboxStatus.TIMEOUT.value:
            render_status, reason = RenderStatus.TIMEOUT, self._failure_reason(status)
        elif sandbox_status == SandboxStatus.RESOURCE_LIMIT.value:
            render_status, reason = RenderStatus.RESOURCE_LIMIT, self._failure_reason(status)
        else:
            render_status, reason = RenderStatus.ERROR, self._failure_reason(status)
        suppressed = self.suppressed_categories()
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
        result = RenderResult(
            style=request.style.ref,
            status=render_status,
            engine=run.engine,
            reason=reason,
            entries=entries,
            findings=findings,
            engine_messages=messages,
            suppressed_categories=suppressed,
            evidence=EvidenceRef(evidence_id=evidence.evidence_id, provider=self.name),
        )
        return CslRenderOutcome(result, evidence, run, dict(outputs), replayed)


def _load_status(data: bytes | None) -> dict[str, Any]:
    if data is None:
        return {"status": SandboxStatus.FATAL.value, "reason": "the recorded rendering has no status"}
    try:
        loaded = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {"status": SandboxStatus.FATAL.value, "reason": "the recorded rendering status is unreadable"}
    if not isinstance(loaded, dict):
        return {"status": SandboxStatus.FATAL.value, "reason": "the recorded rendering status is unreadable"}
    return loaded


# -- pandoc --------------------------------------------------------------------------------------

_PANDOC_ARGS: Final[tuple[str, ...]] = (
    "--sandbox",
    "--citeproc",
    "--bibliography=refs.json",
    "--csl=style.csl",
    "--from=markdown",
    "--to=html5",
    "--wrap=none",
    "--output=out.html",
    "doc.md",
)


def _document(locale: ResolvedLocale, ids: Sequence[str]) -> bytes:
    lines = [
        "---",
        f"lang: {locale.tag}",
        "link-citations: false",
        "link-bibliography: false",
        "suppress-bibliography: false",
        "...",
        "",
        " ".join(f"[@{item_id}]" for item_id in ids),
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def _style_for_pandoc(style: bytes, locale: ResolvedLocale) -> tuple[bytes, str]:
    """(style bytes for pandoc, locale mode): the pinned locale inlined, or the style unchanged
    when it is not a well-formed CSL style (pandoc then reports the error itself)."""
    try:
        return inline_locale(style, locale.data), "inline"
    except (etree.XMLSyntaxError, ValueError):
        return style, "none"


class PandocEngine(SandboxedCslEngine):
    """pandoc ``--sandbox --citeproc`` in the sandbox runner (preferred CSL engine)."""

    name = "pandoc"
    adapter_version = ADAPTER_VERSION
    display_name = "pandoc"

    def __init__(
        self,
        runner: SandboxRunner | None = None,
        *,
        pandoc: ToolProbe | None = None,
        sink: RenderRunSink | None = None,
        source: RenderRunSource | None = None,
        clock: Clock | None = None,
        probe: Callable[[], ToolProbe] = probe_pandoc,
    ) -> None:
        super().__init__(runner, sink=sink, source=source, clock=clock)
        self._tool = pandoc
        self._probe_fn = probe

    def _probe_tool(self) -> ToolProbe:
        return self._probe_fn()

    def _prepare(self, request: RenderRequest) -> PreparedJob:
        style = request.style
        locale = style.locale
        assert locale is not None  # CSL styles always carry their pinned locale
        ids = item_ids(request.cite_keys)
        refs = canonical_dumps(csl_json_items(request.records, request.cite_keys))
        doc = _document(locale, tuple(ids))
        style_bytes, locale_mode = _style_for_pandoc(style.data, locale)
        options = {
            "adapter": ADAPTER_VERSION,
            "args": " ".join(_PANDOC_ARGS),
            "locale": locale.tag,
            "locale_mode": locale_mode,
            "locale_sha256": locale.sha256,
        }
        options.update({f"request.{k}": v for k, v in request.options.items()})
        input_sha = sha256_hex(canonical_dumps({"doc.md": sha256_hex(doc), "refs.json": sha256_hex(refs)}))
        return PreparedJob(
            args=_PANDOC_ARGS,
            files=(("doc.md", doc), ("refs.json", refs), ("style.csl", style_bytes)),
            collect=("out.html",),
            input_sha256=input_sha,
            options=options,
            id_to_key=ids,
        )

    def _decode(
        self, request: RenderRequest, job: PreparedJob, outputs: Mapping[str, bytes]
    ) -> DecodedOutput:
        stderr = outputs.get("stderr", b"").decode("utf-8", "replace")
        findings, messages = parse_pandoc_warnings(stderr, job.id_to_key)
        page = outputs.get("out.html")
        if page is None:
            return DecodedOutput((), findings, messages, error="pandoc produced no output")
        try:
            text = page.decode("utf-8")
        except UnicodeDecodeError:
            return DecodedOutput((), findings, messages, error="pandoc output is not valid UTF-8")
        entries = parse_pandoc_html(text, job.id_to_key)
        return DecodedOutput(entries, findings, messages)

    def _engine_info(self, request: RenderRequest, result: SandboxResult) -> EngineInfo:
        detail = dict(request.style.detail())
        assert request.style.locale is not None
        detail["locale_mode"] = _style_for_pandoc(request.style.data, request.style.locale)[1]
        detail["output_format"] = "html5"
        info = result.engine_info(detail)
        if info is None:  # pragma: no cover - the runner only returns a result for an available tool
            raise ValueError("pandoc is unavailable")
        return info

    def _failure_reason(self, status: Mapping[str, Any]) -> str:
        reason = status.get("reason")
        return str(reason) if reason else "pandoc failed"
