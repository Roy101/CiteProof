"""CSL rendering with citeproc-py (the fallback when pandoc is missing), and CSL engine choice.

* :class:`CiteprocPyEngine` runs citeproc-py in a subprocess through the same sandbox runner
  as bibtex and pandoc (bubblewrap, rlimits, wall timeout, no network): the running Python
  interpreter executes the fixed worker program :data:`WORKER_SOURCE` with ``-I`` in the
  sandbox work directory. Nothing renders in-process. The worker receives the style bytes
  under a fixed name, the pinned locale files (the requested locale, its primary dialect and
  ``en-US``, which citeproc-py's locale fallback reads) and the CSL-JSON items built by
  :func:`citeproof.render.pandoc.csl_json_items`; it prints the plain and HTML bibliography
  as JSON. The run is recorded and replayed exactly like a pandoc run.
* **Post-fixes** applied to citeproc-py's plain text: the citation-number label of a
  ``second-field-align`` style is split off into ``RenderedEntry.label`` (citeproc-py glues
  it to the text: ``[1]A. Vaswani``), and a space is put back between a year and a month name
  of the pinned locale (``2020Mar`` -> ``2020 Mar``). ``RenderedEntry.latex`` keeps the
  engine's HTML verbatim.
* **Known gaps** (``data/csl_known_gaps.yaml``): punctuation-in-quote, label separators,
  ``initialize="false"``, NLM month spacing, raw dates and citation-number collapsing. Every
  citeproc-py result lists them in ``RenderResult.suppressed_categories``; engine findings in
  these categories are dropped, and :func:`explained_by_gaps` tells the style comparison
  whether a difference between a rendering and the manuscript is explained by them alone (in
  which case no style issue may be raised).
* :class:`CslRenderer` chooses the engine: the first available engine of
  ``style.csl_engine_order`` (pandoc, then citeproc-py). The engine actually used is recorded
  in the result's ``EngineInfo`` and evidence. An engine that is available but fails is
  reported as such; it is never silently replaced by the next one. With no engine available
  the result is ``unavailable`` with the reasons of every engine. In replay the first engine
  with a recorded run for the request answers.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any, Final

from lxml import etree
from ruamel.yaml import YAML

from citeproof.adapters import data as packaged
from citeproof.adapters.clock import Clock
from citeproof.adapters.sandbox.levels import level_detail
from citeproof.adapters.sandbox.probe import ToolProbe, probe_python
from citeproof.adapters.sandbox.runner import SandboxResult, SandboxRunner
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import StyleKind
from citeproof.model.evidence import EngineInfo
from citeproof.model.record import BibRecord
from citeproof.model.render import EngineFinding, RenderedEntry, RenderResult
from citeproof.render.base import (
    EngineStatus,
    RenderRequest,
    ResolvedLocale,
    check_style_kind,
    unavailable_result,
)
from citeproof.render.pandoc import (
    CslRenderOutcome,
    DecodedOutput,
    PandocEngine,
    PreparedJob,
    RenderRunSink,
    RenderRunSource,
    SandboxedCslEngine,
    csl_json_items,
    item_ids,
)
from citeproof.render.styles import CslSnapshot, default_snapshot

__all__ = [
    "ADAPTER_VERSION",
    "CITEPROC_MISSING",
    "GAP_FINDING_PREFIX",
    "KNOWN_GAPS_FILE",
    "WORKER_SOURCE",
    "CiteprocPyEngine",
    "CslRenderer",
    "KnownGap",
    "explained_by_gaps",
    "gap_canonical",
    "known_gap_ids",
    "known_gaps",
    "month_terms",
    "post_fix_entry",
    "suppress_gap_findings",
    "word_nocase",
]

#: Version of the citeproc-py adapter (worker, post-fixes, decoding) recorded in evidence.
ADAPTER_VERSION: Final = "citeproc-py-csl@1"

#: Packaged data file listing the citeproc-py gap categories.
KNOWN_GAPS_FILE: Final = "csl_known_gaps.yaml"

#: Engine findings whose code starts with this prefix belong to the gap category that follows it.
GAP_FINDING_PREFIX: Final = "citeproc_py.gap."

_CSL_NS: Final = "http://purl.org/net/xbiblio/csl"
_Q: Final = "{" + _CSL_NS + "}"

#: The program run in the sandbox. It reads ``job.json``, renders with citeproc-py using only
#: the files of the work directory, and prints ASCII JSON on stdout.
WORKER_SOURCE: Final = """\
import json
import os
import sys
import warnings


def main():
    with open("job.json", encoding="utf-8") as fh:
        job = json.load(fh)
    import citeproc
    import citeproc.frontend
    import citeproc.model
    from citeproc import Citation, CitationItem, CitationStylesBibliography, CitationStylesStyle
    from citeproc import formatter
    from citeproc.source.json import CiteProcJSON

    citeproc.frontend.LOCALES_PATH = os.getcwd()
    citeproc.model.PRIMARY_DIALECTS.clear()
    citeproc.model.PRIMARY_DIALECTS.update(job["primary_dialects"])
    for tag in job["locale_files"]:
        citeproc.model.LANGUAGE_NAMES.setdefault(tag, [tag])
    out = {"missing": [], "versions": {"citeproc-py": citeproc.__version__}}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        style = CitationStylesStyle("style.csl", locale=job["locale"], validate=False)
        missing = set()
        for name, fmt in (("plain", formatter.plain), ("html", formatter.html)):
            bib = CitationStylesBibliography(style, CiteProcJSON(job["items"]), fmt)
            cites = [Citation([CitationItem(item_id)]) for item_id in job["ids"]]
            for cite in cites:
                bib.register(cite)
            for cite in cites:
                bib.cite(cite, lambda item: missing.add(str(item.key)))
            bib.sort()
            out[name] = [[str(key), str(entry)] for key, entry in zip(bib.keys, bib.bibliography())]
        out["missing"] = sorted(missing)
    out["warnings"] = sorted({type(w.message).__name__ + ": " + str(w.message) for w in caught})
    sys.stdout.write(json.dumps(out, sort_keys=True, ensure_ascii=True))
    sys.stdout.write("\\n")


main()
"""

_WORKER_ARGS: Final[tuple[str, ...]] = ("-I", "-B", "-c", WORKER_SOURCE)


# -- known gaps ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KnownGap:
    """One documented citeproc-py gap category (``data/csl_known_gaps.yaml``)."""

    id: str
    summary: str
    canonical: str
    post_fix: str
    example: tuple[tuple[str, str], ...]


_GAP_ID: Final = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")


def _load_gaps(text: str) -> tuple[KnownGap, ...]:
    loaded: Any = YAML(typ="safe", pure=True).load(text)
    if not isinstance(loaded, dict) or loaded.get("schema") != 1:
        raise ValueError(f"{KNOWN_GAPS_FILE}: expected a mapping with 'schema: 1'")
    raw = loaded.get("categories")
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{KNOWN_GAPS_FILE}: 'categories' must be a non-empty list")
    gaps: list[KnownGap] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError(f"{KNOWN_GAPS_FILE}: every category is a mapping")
        gap_id = item.get("id")
        if not isinstance(gap_id, str) or not _GAP_ID.fullmatch(gap_id):
            raise ValueError(f"{KNOWN_GAPS_FILE}: invalid category id {gap_id!r}")
        texts = {k: item.get(k) for k in ("summary", "canonical", "post_fix")}
        if not all(isinstance(v, str) and v.strip() for v in texts.values()):
            raise ValueError(f"{KNOWN_GAPS_FILE}: category {gap_id!r} needs summary, canonical and post_fix")
        example = item.get("example")
        if not isinstance(example, dict) or not all(isinstance(v, str) for v in example.values()):
            raise ValueError(f"{KNOWN_GAPS_FILE}: category {gap_id!r} needs a string example mapping")
        gaps.append(
            KnownGap(
                id=gap_id,
                summary=" ".join(str(texts["summary"]).split()),
                canonical=str(texts["canonical"]),
                post_fix=str(texts["post_fix"]),
                example=tuple(sorted((str(k), str(v)) for k, v in example.items())),
            )
        )
    ids = [g.id for g in gaps]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{KNOWN_GAPS_FILE}: duplicate category id")
    unknown = sorted(set(ids) - set(_CANONICALIZERS))
    if unknown:
        raise ValueError(f"{KNOWN_GAPS_FILE}: no normalization implemented for {', '.join(unknown)}")
    return tuple(sorted(gaps, key=lambda g: g.id))


@cache
def known_gaps() -> tuple[KnownGap, ...]:
    """The documented citeproc-py gap categories, sorted by id."""
    return _load_gaps(packaged.read_text(KNOWN_GAPS_FILE))


def known_gap_ids() -> tuple[str, ...]:
    """Sorted ids of :func:`known_gaps`."""
    return tuple(g.id for g in known_gaps())


def suppress_gap_findings(
    findings: Iterable[EngineFinding], categories: Iterable[str]
) -> tuple[EngineFinding, ...]:
    """``findings`` without those in a suppressed gap category (code ``citeproc_py.gap.<id>``)."""
    suppressed = {GAP_FINDING_PREFIX + c.replace("-", "_") for c in categories}
    return tuple(
        f for f in findings if not any(f.code == s or f.code.startswith(s + ".") for s in suppressed)
    )


# -- gap normalizations (pure) -------------------------------------------------------------------

_QUOTE_FOLD: Final = str.maketrans(
    {chr(0x2018): "'", chr(0x2019): "'", chr(0x201C): '"', chr(0x201D): '"', chr(0xAB): '"'}
)
_PUNCT_AFTER_QUOTE: Final = re.compile("(['\"\u00bb])([.,])")
_LEADING_LABEL: Final = re.compile(r"^\s*(?:\[\d+\]|\(\d+\)|\d+\.)\s*")
_YEAR_MONTH: Final = re.compile(r"(\d{4}) (?=[A-Z][a-z])")
_BRACKET_RANGE: Final = re.compile("\\[(\\d+)\\]\\s*[\u2013\u2014-]+\\s*\\[(\\d+)\\]")
_INNER_RANGE: Final = re.compile("\\[(\\d+)\\s*[\u2013\u2014-]+\\s*(\\d+)\\]")
_NUMBER_LIST: Final = re.compile(r"\[(\d+(?:\s*,\s*\d+)+)\]")
_NUMBER_SEP: Final = re.compile(r"\]\s*,\s*\[")
_MAX_RANGE: Final = 200


def _base(text: str) -> str:
    return " ".join(text.translate(_QUOTE_FOLD).split())


def _punctuation_in_quote(text: str, records: Sequence[BibRecord]) -> str:
    return _PUNCT_AFTER_QUOTE.sub(r"\2\1", text)


def _label_separator(text: str, records: Sequence[BibRecord]) -> str:
    return _LEADING_LABEL.sub("", text, count=1)


def _initials(given: str) -> str:
    parts = [p for p in re.split(r"[\s.]+", given) if p]
    out: list[str] = []
    for part in parts:
        pieces = part.split("-")
        out.append("-".join(p[0] + "." for p in pieces if p))
    return " ".join(out)


def _initialize_false(text: str, records: Sequence[BibRecord]) -> str:
    names: set[str] = set()
    for record in records:
        for person in (*record.authors, *record.editors):
            if person.given and any(len(p.strip(".")) > 1 for p in re.split(r"[\s-]+", person.given)):
                names.add(person.given)
    for given in sorted(names, key=lambda g: (-len(g), g)):
        text = re.sub(r"(?<!\w)" + re.escape(given) + r"(?!\w)", _initials(given), text)
    # initials with or without a space between them compare equal ("D. E." / "D.E." / "DE")
    return re.sub(r"\b([A-ZÀ-ɏ])\.\s?(?=[A-ZÀ-ɏ]\.)", r"\1.", text)


def _nlm_month_spacing(text: str, records: Sequence[BibRecord]) -> str:
    return _YEAR_MONTH.sub(r"\1", text)


def _raw_date(text: str, records: Sequence[BibRecord]) -> str:
    for record in records:
        if record.issued is not None:
            continue
        for name in ("date", "year"):
            value = record.field_value(name)
            if value and value.strip():
                pattern = r"[(\[]?\s*" + re.escape(value.strip()) + r"\s*[)\]]?[.,;:]?"
                text = re.sub(pattern, "", text)
    return text


def _expand(a: str, b: str) -> str:
    lo, hi = int(a), int(b)
    if hi < lo or hi - lo > _MAX_RANGE:
        return f"[{a}],[{b}]"
    return ",".join(f"[{n}]" for n in range(lo, hi + 1))


def _citation_number_collapsing(text: str, records: Sequence[BibRecord]) -> str:
    text = _BRACKET_RANGE.sub(lambda m: _expand(m.group(1), m.group(2)), text)
    text = _INNER_RANGE.sub(lambda m: _expand(m.group(1), m.group(2)), text)
    text = _NUMBER_LIST.sub(lambda m: ",".join(f"[{n.strip()}]" for n in m.group(1).split(",")), text)
    return _NUMBER_SEP.sub("],[", text)


_CANONICALIZERS: Final[Mapping[str, Callable[[str, Sequence[BibRecord]], str]]] = {
    "citation-number-collapsing": _citation_number_collapsing,
    "initialize-false": _initialize_false,
    "label-separator": _label_separator,
    "nlm-month-spacing": _nlm_month_spacing,
    "punctuation-in-quote": _punctuation_in_quote,
    "raw-date": _raw_date,
}


#: Application order of the normalizations (removals before the initials, which join tokens).
_APPLY_ORDER: Final[tuple[str, ...]] = (
    "raw-date",
    "citation-number-collapsing",
    "label-separator",
    "punctuation-in-quote",
    "nlm-month-spacing",
    "initialize-false",
)


def gap_canonical(text: str, categories: Iterable[str], records: Sequence[BibRecord] = ()) -> str:
    """``text`` normalized for the given gap categories (quotes folded, whitespace collapsed).

    Unknown category names raise ``ValueError``. Normalizations are applied in a fixed order:
    removals first (unparsed dates, labels), then reorderings, then the name initials.
    """
    wanted = set(categories)
    unknown = sorted(wanted - set(_CANONICALIZERS))
    if unknown:
        raise ValueError(f"unknown CSL gap category {unknown[0]!r}")
    out = _base(text)
    for category in _APPLY_ORDER:
        if category in wanted:
            out = " ".join(_CANONICALIZERS[category](out, records).split())
    return out


def explained_by_gaps(
    expected: str,
    actual: str,
    categories: Iterable[str],
    records: Sequence[BibRecord] = (),
) -> tuple[str, ...] | None:
    """Whether the difference between ``expected`` and ``actual`` lies only in gap categories.

    Returns ``()`` when the two texts are equal up to quote style and whitespace, the sorted
    categories whose normalization is needed (an irreducible set) when the normalizations make
    them equal, and
    ``None`` when a difference remains (a real style finding). ``records`` are the records
    behind the texts (given names for ``initialize-false``, unparsed dates for ``raw-date``).
    """
    wanted = tuple(sorted(set(categories)))
    if _base(expected) == _base(actual):
        return ()
    if gap_canonical(expected, wanted, records) != gap_canonical(actual, wanted, records):
        return None
    # an irreducible set: drop every category the equality does not depend on (sorted order)
    needed = list(wanted)
    for category in wanted:
        rest = [c for c in needed if c != category]
        if gap_canonical(expected, rest, records) == gap_canonical(actual, rest, records):
            needed = rest
    return tuple(needed)


# -- post-fixes ----------------------------------------------------------------------------------


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True
    )


def _second_field_align(style: bytes) -> bool:
    try:
        root = etree.fromstring(style, _xml_parser())
    except etree.XMLSyntaxError:
        return False
    bib = root.find(f"{_Q}bibliography")
    return bib is not None and bool(bib.get("second-field-align"))


def month_terms(locale: bytes) -> tuple[str, ...]:
    """Every form of the ``month-01`` ... ``month-12`` terms of a CSL locale (also without
    periods), longest first."""
    root = etree.fromstring(locale, _xml_parser())
    terms: set[str] = set()
    for term in root.iter(f"{_Q}term"):
        name = term.get("name") or ""
        if re.fullmatch(r"month-(0[1-9]|1[0-2])", name) and term.text and term.text.strip():
            text = term.text.strip()
            terms.add(text)
            stripped = text.replace(".", "")  # styles may print terms with strip-periods="true"
            if stripped:
                terms.add(stripped)
    return tuple(sorted(terms, key=lambda t: (-len(t), t)))


_LABEL: Final = re.compile(r"^([\[(]?\d+[\])]?\.?)\s*(?=\S)")


def post_fix_entry(text: str, *, split_label: bool, months: Sequence[str]) -> tuple[str | None, str]:
    """(label, text) of one citeproc-py plain entry after the documented post-fixes."""
    out = " ".join(text.split())
    label: str | None = None
    if split_label:
        m = _LABEL.match(out)
        if m is not None:
            label, out = m.group(1), out[m.end() :]
    if months:
        alternatives = "|".join(re.escape(t) for t in months)
        out = re.sub(r"(?<=\d{4})(?=(?:" + alternatives + r")(?![^\W\d_]))", " ", out)
    return label, out


_NOCASE_SPAN: Final = re.compile(r'<span class="nocase">(.*?)</span>', re.DOTALL)


def word_nocase(text: str) -> str:
    """``text`` with only the nocase spans that start and end at word boundaries kept.

    citeproc-py splits a word at a nocase span and title-cases the rest as a new word
    (``{B}ayesian`` would print ``B Ayesian``), so spans inside a word are unwrapped.
    """

    def keep(m: re.Match[str]) -> str:
        before = text[m.start() - 1] if m.start() > 0 else " "
        after = text[m.end()] if m.end() < len(text) else " "
        inner = m.group(1)
        inside_word = (before.isalnum() and inner[:1].isalnum()) or (after.isalnum() and inner[-1:].isalnum())
        return inner if inside_word else m.group(0)

    return _NOCASE_SPAN.sub(keep, text)


def _citeproc_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        fixed = dict(item)
        for name, value in item.items():
            if isinstance(value, str) and "nocase" in value:
                fixed[name] = word_nocase(value)
        out.append(fixed)
    return out


# -- the engine ----------------------------------------------------------------------------------

_WARNING_CODES: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"are unsupported"), "citeproc_py.warning.unsupported_variable"),
    (re.compile(r"schema validation"), "citeproc_py.warning.style_invalid"),
    (re.compile(r"."), "citeproc_py.warning.other"),
)


def _citeproc_version() -> str | None:
    if importlib.util.find_spec("citeproc") is None or importlib.util.find_spec("lxml") is None:
        return None
    try:
        return importlib.metadata.version("citeproc-py")
    except importlib.metadata.PackageNotFoundError:
        return None


def _lxml_version() -> str:
    try:
        return importlib.metadata.version("lxml")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover - lxml is a dependency
        return "unknown"


#: Reason of an unavailable citeproc-py (the package is missing from the environment).
CITEPROC_MISSING: Final = "citeproc-py not installed"


class CiteprocPyEngine(SandboxedCslEngine):
    """citeproc-py in a sandboxed Python subprocess (the CSL fallback engine)."""

    name = "citeproc_py"
    adapter_version = ADAPTER_VERSION
    display_name = "citeproc-py"
    #: A full Python interpreter parses the style: it runs only inside an OS sandbox unless the
    #: user allows unsandboxed styles.
    untrusted = "the citeproc-py fallback renderer"

    def __init__(
        self,
        runner: SandboxRunner | None = None,
        *,
        python: ToolProbe | None = None,
        citeproc_version: str | None = None,
        snapshot: CslSnapshot | None = None,
        sink: RenderRunSink | None = None,
        source: RenderRunSource | None = None,
        clock: Clock | None = None,
    ) -> None:
        super().__init__(runner, sink=sink, source=source, clock=clock)
        self._python = python
        self._version = citeproc_version
        self._snapshot = snapshot

    @property
    def snapshot(self) -> CslSnapshot:
        if self._snapshot is None:
            self._snapshot = default_snapshot()
        return self._snapshot

    def suppressed_categories(self) -> tuple[str, ...]:
        return known_gap_ids()

    @property
    def citeproc_version(self) -> str | None:
        if self._version is None:
            self._version = _citeproc_version()
        return self._version

    def _probe_tool(self) -> ToolProbe:
        python = self._python if self._python is not None else probe_python()
        if not python.available:
            return python
        if self.citeproc_version is None:
            return ToolProbe.unavailable(self.name, CITEPROC_MISSING, python.executable)
        return python

    def _identity(self, tool: ToolProbe, isolation: str | None) -> EngineInfo:
        version = self.citeproc_version
        if version is None or not tool.available or tool.version is None:  # pragma: no cover - guarded
            raise ValueError("citeproc-py is unavailable")
        return EngineInfo(
            name=self.name,
            version=version,
            executable_sha256=tool.executable_sha256,
            isolation=isolation,
            detail={
                "lxml": _lxml_version(),
                "python": tool.version,
                "worker_sha256": sha256_hex(WORKER_SOURCE.encode("utf-8")),
                **level_detail(isolation),
            },
        )

    def _probe_info(self, tool: ToolProbe, isolation: str) -> EngineInfo:
        return self._identity(tool, isolation)

    def _locales(self, locale: ResolvedLocale) -> tuple[ResolvedLocale, ...]:
        """The pinned locale plus the files citeproc-py's fallback reads (primary dialect, en-US)."""
        out: dict[str, ResolvedLocale] = {locale.tag: locale}
        language = locale.tag.split("-")[0]
        for wanted in (self.snapshot.primary_dialects().get(language), "en-US"):
            if wanted is None or wanted in out:
                continue
            extra = self.snapshot.locale(wanted)
            if extra is not None:
                out[extra.tag] = extra
        return tuple(out[tag] for tag in sorted(out))

    def _prepare(self, request: RenderRequest) -> PreparedJob:
        style = request.style
        locale = style.locale
        assert locale is not None  # CSL styles always carry their pinned locale
        ids = item_ids(request.cite_keys)
        locales = self._locales(locale)
        job = {
            "ids": list(ids),
            "items": _citeproc_items(csl_json_items(request.records, request.cite_keys)),
            "locale": locale.tag,
            "locale_files": [loc.tag for loc in locales],
            "primary_dialects": dict(sorted(self.snapshot.primary_dialects().items())),
        }
        job_bytes = canonical_dumps(job)
        options = {
            "adapter": ADAPTER_VERSION,
            "locale": locale.tag,
            "locale_files": ",".join(f"{loc.tag}:{loc.sha256}" for loc in locales),
            "worker_sha256": sha256_hex(WORKER_SOURCE.encode("utf-8")),
        }
        options.update({f"request.{k}": v for k, v in request.options.items()})
        files = [("job.json", job_bytes), ("style.csl", style.data)]
        files.extend((loc.file_name, loc.data) for loc in locales)
        return PreparedJob(
            args=_WORKER_ARGS,
            files=tuple(files),
            collect=(),
            input_sha256=sha256_hex(job_bytes),
            options=options,
            id_to_key=ids,
        )

    def _engine_info(self, request: RenderRequest, result: SandboxResult) -> EngineInfo:
        info = self._identity(self.tool, result.isolation.value if result.isolation else None)
        detail = dict(info.detail)
        detail.update(request.style.detail())
        return info.model_copy(update={"detail": dict(sorted(detail.items()))})

    def _failure_reason(self, status: Mapping[str, Any]) -> str:
        state = status.get("status")
        if state == "timeout":
            reason = status.get("reason")
            return str(reason).replace("python", "citeproc-py", 1) if reason else "citeproc-py timed out"
        if state == "resource_limit":
            limit = status.get("limit")
            return (
                f"citeproc-py hit the {limit} resource limit" if limit else "citeproc-py hit a resource limit"
            )
        if status.get("signal") is not None:
            return f"citeproc-py was terminated by signal {status.get('signal')}"
        if status.get("exit_code") is not None:
            return f"citeproc-py could not render the style (exit status {status.get('exit_code')})"
        reason = status.get("reason")
        return str(reason).replace("python", "citeproc-py", 1) if reason else "citeproc-py failed"

    def _decode(
        self, request: RenderRequest, job: PreparedJob, outputs: Mapping[str, bytes]
    ) -> DecodedOutput:
        messages = tuple(
            line.rstrip()
            for line in outputs.get("stderr", b"").decode("utf-8", "replace").splitlines()
            if line.strip()
        )
        try:
            data = json.loads(outputs.get("stdout", b"").decode("utf-8"))
            plain = [(str(i), str(t)) for i, t in data["plain"]]
            markup = {str(i): str(t) for i, t in data["html"]}
            missing = [str(m) for m in data["missing"]]
            warnings = [str(w) for w in data["warnings"]]
        except (UnicodeDecodeError, ValueError, KeyError, TypeError):
            return DecodedOutput((), (), messages, error="citeproc-py output is unreadable")
        style = request.style
        assert style.locale is not None
        split = _second_field_align(style.data)
        months = month_terms(style.locale.data)
        entries: list[RenderedEntry] = []
        seen: set[str] = set()
        for item_id, text in plain:
            key = job.id_to_key.get(item_id)
            if key is None or key in seen:
                continue
            seen.add(key)
            label, body = post_fix_entry(text, split_label=split, months=months)
            entries.append(RenderedEntry(key=key, label=label, latex=markup.get(item_id), text=body))
        found: set[tuple[str, str | None]] = set()
        for item_id in missing:
            found.add(("citeproc_py.warning.citation_not_found", job.id_to_key.get(item_id)))
        for warning in warnings:
            for pattern, code in _WARNING_CODES:
                if pattern.search(warning):
                    found.add((code, None))
                    break
        findings = tuple(
            EngineFinding(code=code, key=key) for code, key in sorted(found, key=lambda f: (f[0], f[1] or ""))
        )
        findings = suppress_gap_findings(findings, self.suppressed_categories())
        return DecodedOutput(tuple(entries), findings, (*messages, *warnings))


# -- engine choice -------------------------------------------------------------------------------

_ENGINE_ORDER: Final[tuple[str, ...]] = ("pandoc", "citeproc_py")


class CslRenderer:
    """The CSL renderer: the first available engine of ``order`` renders (see module docstring)."""

    name = "csl"

    def __init__(
        self,
        engines: Sequence[SandboxedCslEngine] | None = None,
        *,
        order: Sequence[str] = _ENGINE_ORDER,
        runner: SandboxRunner | None = None,
        sink: RenderRunSink | None = None,
        source: RenderRunSource | None = None,
        clock: Clock | None = None,
    ) -> None:
        if engines is None:
            shared = runner if runner is not None else (None if source is not None else SandboxRunner())
            built: dict[str, SandboxedCslEngine] = {
                "pandoc": PandocEngine(shared, sink=sink, source=source, clock=clock),
                "citeproc_py": CiteprocPyEngine(shared, sink=sink, source=source, clock=clock),
            }
            unknown = sorted(set(order) - set(built))
            if unknown:
                raise ValueError(f"unknown CSL engine(s): {', '.join(unknown)}")
            engines = [built[name] for name in dict.fromkeys(order)]
        if not engines:
            raise ValueError("a CSL renderer needs at least one engine")
        self.engines: tuple[SandboxedCslEngine, ...] = tuple(engines)
        self.source = source
        self._chosen: SandboxedCslEngine | None = None
        self._statuses: tuple[EngineStatus, ...] | None = None

    @property
    def style_kind(self) -> StyleKind:
        return StyleKind.CSL

    def statuses(self) -> tuple[EngineStatus, ...]:
        """The probe of every engine, in preference order (probed once)."""
        if self._statuses is None:
            self._statuses = tuple(engine.probe() for engine in self.engines)
        return self._statuses

    def select(self) -> SandboxedCslEngine | None:
        """The first available engine, or ``None``."""
        for engine, status in zip(self.engines, self.statuses(), strict=True):
            if status.available:
                return engine
        return None

    def _unavailable_reason(self) -> str:
        parts = [f"{s.name}: {s.reason}" for s in self.statuses() if not s.available]
        return "no CSL engine is available (" + "; ".join(parts) + ")"

    def probe(self) -> EngineStatus:
        engine = self.select()
        if engine is None:
            return EngineStatus(name=self.name, available=False, reason=self._unavailable_reason())
        status = self.statuses()[self.engines.index(engine)]
        return EngineStatus(name=self.name, available=True, engine=status.engine)

    def suppressed_categories(self) -> tuple[str, ...]:
        engine = self._chosen or self.select()
        return engine.suppressed_categories() if engine is not None else ()

    def render(self, request: RenderRequest) -> RenderResult:
        return self.render_outcome(request).result

    def render_outcome(self, request: RenderRequest) -> CslRenderOutcome:
        """Render with the preferred available engine (or replay the first recorded one)."""
        check_style_kind(self, request.style)
        if self.source is not None:
            return self._replay(request)
        engine = self.select()
        if engine is None:
            return CslRenderOutcome(unavailable_result(request.style.ref, self._unavailable_reason()))
        self._chosen = engine
        return engine.render_outcome(request)

    def _replay(self, request: RenderRequest) -> CslRenderOutcome:
        assert self.source is not None
        for engine in self.engines:
            if self.source.render(engine.fingerprint(request)) is not None:
                self._chosen = engine
                return engine.render_outcome(request)
        names = ", ".join(engine.name for engine in self.engines)
        reason = f"no recorded CSL rendering for this style and input in the snapshot (engines: {names})"
        return CslRenderOutcome(unavailable_result(request.style.ref, reason))
