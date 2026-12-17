# Typographic dashes appear in the description of the comparison.
# ruff: noqa: RUF002
"""Stage 'render': Render the style (sandboxed bibtex / pandoc / citeproc-py, or replay of a recorded
RenderRun) and compare expected vs extracted per RecordLink.

**Style.** The run's style is ``style.file``, else ``style.style``, else a style file given as
an input (``.bst`` / ``.csl``), else the detected ``\\bibliographystyle``
(:meth:`~citeproof.render.styles.StyleResolver.resolve_config`). Without any of them no style
check runs and the stage produces nothing. A style that cannot be resolved, and an engine that
is unavailable, give a ``RenderStatus.UNAVAILABLE`` result with its reason and the stage
finding ``render.unavailable`` (rule CP-STYLE-004); nothing is rendered by another style or by
an engine of the other kind. With ``style.require_engine`` the run stops instead
(:class:`~citeproof.errors.EngineUnavailableError`, exit 4). An engine that ran and failed
(``error``, ``timeout``, ``resource_limit``) gives the stage finding ``render.error`` (rule
CP-STYLE-011) and no comparison, because its output is partial or absent.

**What is rendered.** The ``.bib`` entries (``bibtex_entry`` / ``biblatex_entry``), one record
per key, exactly as written: rendered-style validation is separate from metadata validation,
so no corrected value enters the rendering. When the citations are known (a manuscript or
``.aux`` was given), the cited entries are rendered in order of first citation, followed by
the uncited entries that are linked to a printed reference, in printed order; this reproduces
the numbering of citation-order styles and leaves the labels of alphabetical styles undisturbed
by entries the manuscript never printed. Without citations, the entries linked to a printed
reference are rendered in printed order, or, when there is none, every entry in file order.

**Comparison.** One :class:`~citeproof.model.render.StyleComparison` per
:class:`~citeproof.model.links.RecordLink` whose left side is a rendered ``.bib`` entry and
whose right side is printed text: a PDF reference, a ``.bbl`` item or a hand-written
``thebibliography`` item. The expected text is the engine's rendering, the actual text the
printed reference (for a PDF the extracted text without its leading label; for a ``.bbl`` item
its decoded text). Both are prepared by :func:`comparison_text` and compared token by token
(:func:`citeproof.core.compare.tokendiff.token_diff` without further folding), so case,
diacritics, dashes (``1-5`` against ``1–5``), quotes, punctuation and word order count. The
preparation removes only what the printed form cannot carry:

* Unicode NFKC, invisible and control characters, whitespace runs;
* TeX's quote ligatures (`````, ``''``, ````` and ``'`` become typographic quotes) on text
  decoded from LaTeX;
* the case of the TeX logos (``LaTeX``, ``TeX``, ``BibTeX``), which the PDF draws with raised
  and lowered letters;
* Greek letters that LaTeX draws with Latin glyphs (capital Alpha as ``A``, omicron as ``o``,
  lunate epsilon);
* for ``.bst`` styles, the written form of a DOI (``doi:X`` against ``https://doi.org/X``):
  the ``\\doi`` macro of the document class decides it, not the style.

Two kinds of token differences are tolerated: a difference in whitespace only (a DOI or URL
broken across lines in the PDF), and, on the PDF side, an accent drawn as a separate glyph
(``Thi.`` for ``Thị``). Printed labels are compared when both sides have a numeric or short
alphabetic label (``[3]`` = ``3.``); author-year labels are not printed with the entry.

``token_ratio`` is ``2M / (n + m)`` over the ``n`` expected and ``m`` actual tokens with ``M``
matched (tolerated tokens count as matched), and ``ops`` lists the remaining differences.
For citeproc-py renderings, a difference explained entirely by the engine's documented gaps
(:func:`citeproof.render.citeproc_py.explained_by_gaps`) is not a comparison: it is reported
as the diagnostic ``engine.message`` ("not checked") and never raises a style finding.

**Style facts.** :class:`StyleFacts` feed ``ctx.*`` of the rules: the citation-label class and
the order of the reference list from a table of well-known styles, from the ``.bst`` source
(``SORT`` command, ``"t" change.case$`` on titles, the ``ENTRY`` field list) or from the CSL
``<category citation-format>`` and ``<bibliography><sort>``; the label class of an unknown
``.bst`` is read from the labels it rendered.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from citeproof.config.models import StyleConfig
from citeproof.core.compare.textnorm import canonicalize_dois
from citeproof.core.compare.tokendiff import TokenDiff, token_diff, tokens
from citeproof.core.normalize.text import (
    collapse_whitespace,
    nfkc,
    remove_control,
    scrub_surrogates,
    strip_diacritics,
)
from citeproof.errors import EngineUnavailableError
from citeproof.formats.bbl.thebibliography import parse_thebibliography
from citeproof.model.document import Document, StyleRef
from citeproof.model.enums import InputFormat, InputRole, RecordSourceFormat, RenderStatus, StyleKind
from citeproof.model.evidence import EngineInfo, Evidence
from citeproof.model.fields import Diagnostic
from citeproof.model.links import RecordLink
from citeproof.model.record import BibRecord
from citeproof.model.render import RenderedEntry, RenderResult, StyleComparison, TokenOp
from citeproof.model.rules_context import SubFinding
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.engines import RenderEngines
from citeproof.render.base import RenderRequest, ResolvedStyle, StyleUnavailable
from citeproof.render.bibtex import BibtexEngine
from citeproof.render.citeproc_py import explained_by_gaps
from citeproof.render.styles import format_style_name

__all__ = [
    "ERROR_CODE",
    "PRINTED_FORMATS",
    "SOURCE_FORMATS",
    "UNAVAILABLE_CODE",
    "RenderIn",
    "RenderOut",
    "StyleFacts",
    "cite_order",
    "compare_texts",
    "comparison_text",
    "parse_bst_traits",
    "parse_csl_traits",
    "run",
    "style_facts",
]

UNAVAILABLE_CODE: Final = "render.unavailable"
ERROR_CODE: Final = "render.error"

#: Records that are rendered (the structured side of a comparison).
SOURCE_FORMATS: Final = (RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY)
#: Records whose text is a printed reference (the actual side of a comparison).
PRINTED_FORMATS: Final = (
    RecordSourceFormat.PDF_REFERENCE,
    RecordSourceFormat.BBL_BIBITEM,
    RecordSourceFormat.LATEX_THEBIBLIOGRAPHY,
)
_FAILED: Final = (RenderStatus.ERROR, RenderStatus.TIMEOUT, RenderStatus.RESOURCE_LIMIT)

Backend = Literal["bibtex", "biber", "unknown"]
StyleClass = Literal["numeric", "author-year", "alphabetic", "note", "unknown"]
ReferenceOrder = Literal["citation", "alphabetical", "unknown"]
TitleCase = Literal["sentence", "title", "as-is", "unknown"]


# ----------------------------------------------------------------------------- stage types
@dataclass(frozen=True, slots=True)
class RenderIn:
    """``engines`` are built by the orchestrator (:func:`citeproof.pipeline.engines.build_engines`);
    without them nothing is rendered. ``style_inputs`` maps the artifact id of every style file
    given as an input to its project-relative path and bytes; ``project_root`` anchors
    ``style.file``."""

    document: Document
    links: tuple[RecordLink, ...]
    engines: RenderEngines | None = None
    style_inputs: Mapping[str, tuple[str, bytes]] = field(default_factory=dict)
    project_root: str = "."


@dataclass(frozen=True, slots=True)
class StyleFacts:
    """The style facts of ``ctx.*`` (keyword arguments of :func:`citeproof.core.rules.context.ctx_facts`)."""

    style: str
    backend: Backend = "unknown"
    style_class: StyleClass = "unknown"
    reference_order: ReferenceOrder = "unknown"
    title_case_transform: TitleCase = "unknown"
    style_fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RenderOut:
    """``findings`` are stage findings by code (``render.unavailable``, ``render.error`` and,
    on a replay with a different engine, ``engine.replay_differs``); ``evidence`` the
    ``RENDER`` evidence of every rendering; ``style`` the resolved style (with its sha256) or
    ``None``; ``style_facts`` the facts for ``ctx.*`` when a style was selected."""

    renders: tuple[RenderResult, ...]
    comparisons: tuple[StyleComparison, ...]
    findings: Mapping[str, tuple[SubFinding, ...]] = field(default_factory=dict)
    evidence: tuple[Evidence, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    style: StyleRef | None = None
    style_facts: StyleFacts | None = None

    @property
    def engines(self) -> tuple[EngineInfo, ...]:
        """The engines that produced the renderings (for ``SoftwareVersions.engines``)."""
        found = {e.engine.stable_json(): e.engine for e in self.renders if e.engine is not None}
        return tuple(found[k] for k in sorted(found))


# ----------------------------------------------------------------------------- text preparation
_TEX_QUOTES: Final = (("``", "\u201c"), ("''", "\u201d"), ("`", "\u2018"), ("'", "\u2019"))
_TEX_LOGO: Final = re.compile(r"(?i)(?<![^\W\d_])(bibtex|latex|tex)(?![^\W\d_])")
_TEX_LOGO_FORMS: Final = {"bibtex": "BibTeX", "latex": "LaTeX", "tex": "TeX"}
#: Greek letters that LaTeX (through the escapes of the bibtex input) draws with Latin glyphs,
#: and the lunate epsilon of ``\\epsilon``; both sides are folded the same way.
_GLYPH_FOLD: Final = str.maketrans(
    {
        "\u0391": "A",
        "\u0392": "B",
        "\u0395": "E",
        "\u0396": "Z",
        "\u0397": "H",
        "\u0399": "I",
        "\u039a": "K",
        "\u039c": "M",
        "\u039d": "N",
        "\u039f": "O",
        "\u03a1": "P",
        "\u03a4": "T",
        "\u03a5": "Y",
        "\u03a7": "X",
        "\u03bf": "o",
        "\u03f5": "\u03b5",
    }
)
#: Glyphs a PDF draws for an accent placed separately from its letter.
_SPACING_ACCENTS: Final = frozenset(".\u00b4`\u00a8^~\u00b8\u02db\u02c7\u02d8\u00af\u02d9\u02da'\u2019\u02dd")


def comparison_text(text: str, *, tex: bool, doi_forms: bool) -> str:
    """``text`` prepared for the style comparison (see the module docstring).

    ``tex``: the text was decoded from LaTeX (apply TeX's quote ligatures). ``doi_forms``:
    write every DOI as ``doi:X`` (``.bst`` styles, whose ``\\doi`` macro the class defines).
    """
    out = remove_control(nfkc(scrub_surrogates(text)))
    if tex:
        for src, dst in _TEX_QUOTES:
            out = out.replace(src, dst)
    out = _TEX_LOGO.sub(lambda m: _TEX_LOGO_FORMS[m.group(1).casefold()], out)
    out = unicodedata.normalize("NFC", unicodedata.normalize("NFD", out).translate(_GLYPH_FOLD))
    if doi_forms:
        out = canonicalize_dois(out)
    return collapse_whitespace(out)


def _has_marks(text: str) -> bool:
    return strip_diacritics(text) != text


def _tolerated(op_expected: str, op_actual: str, *, pdf: bool) -> bool:
    expected = op_expected.replace(" ", "")
    actual = op_actual.replace(" ", "")
    if expected == actual:
        return True
    if not pdf or not _has_marks(expected):
        return False
    bare = "".join(ch for ch in actual if ch not in _SPACING_ACCENTS)
    removed = len(actual) - len(bare)
    marks = sum(1 for ch in unicodedata.normalize("NFD", expected) if unicodedata.combining(ch))
    return 0 < removed <= marks and strip_diacritics(expected) == bare


def compare_texts(expected: str, actual: str, *, pdf: bool) -> tuple[float, tuple[TokenOp, ...]]:
    """Token comparison of two prepared texts: ``(token_ratio, differences)``.

    Ops that differ only in whitespace, and (``pdf``) accents drawn as separate glyphs, are
    tolerated: their tokens count as matched and they are not listed.
    """
    diff: TokenDiff = token_diff(expected, actual, level=None)
    total = len(diff.expected_tokens) + len(diff.actual_tokens)
    matched2 = 2 * diff.matched
    ops: list[TokenOp] = []
    for op in diff.changes:
        if _tolerated(op.expected, op.actual, pdf=pdf):
            matched2 += len(tokens(op.expected)) + len(tokens(op.actual))
            continue
        ops.append(TokenOp(op=op.tag, expected=op.expected, actual=op.actual))
    ratio = 1.0 if total == 0 or not ops else round(min(matched2, total - 1) / total, 6)
    return ratio, tuple(ops)


_LABEL_CORE: Final = re.compile(r"^[\[(]?\s*([0-9A-Za-z+\-]{1,12})\s*[\])]?\.?$")


def _label_core(label: str | None) -> str | None:
    if label is None:
        return None
    m = _LABEL_CORE.match(label.strip())
    return m.group(1) if m else None


def _strip_label(text: str, label: str | None) -> str:
    body = text.lstrip()
    if label and body.startswith(label):
        return body[len(label) :].lstrip()
    return body


@dataclass(frozen=True, slots=True)
class _Printed:
    text: str
    label: str | None
    tex: bool
    pdf: bool


def _printed(record: BibRecord) -> _Printed | None:
    """The printed text of a PDF reference or ``thebibliography`` item."""
    if record.source_format is RecordSourceFormat.PDF_REFERENCE:
        return _Printed(_strip_label(record.raw_text, record.label), record.label, tex=False, pdf=True)
    items = parse_thebibliography(record.raw_text).items
    if not items:
        return None
    # The record carries the label printed in the whole list (an item parsed alone counts from 1).
    return _Printed(items[0].text, record.label, tex=True, pdf=False)


# ----------------------------------------------------------------------------- style facts
_KNOWN_CLASS: Final[Mapping[str, StyleClass]] = {
    # numeric labels
    "plain": "numeric",
    "unsrt": "numeric",
    "abbrv": "numeric",
    "acm": "numeric",
    "ieeetr": "numeric",
    "siam": "numeric",
    "ieeetran": "numeric",
    "ieeetrans": "numeric",
    "ieeetranN": "numeric",
    "splncs04": "numeric",
    "splncs03": "numeric",
    "elsarticle-num": "numeric",
    "elsarticle-num-names": "numeric",
    "acm-reference-format": "numeric",
    "vancouver": "numeric",
    # alphabetic labels
    "alpha": "alphabetic",
    "amsalpha": "alphabetic",
    # author-year labels (natbib, harvard, apacite)
    "plainnat": "author-year",
    "abbrvnat": "author-year",
    "unsrtnat": "author-year",
    "apalike": "author-year",
    "chicago": "author-year",
    "agsm": "author-year",
    "dcu": "author-year",
    "kluwer": "author-year",
    "apacite": "author-year",
    "elsarticle-harv": "author-year",
    "spbasic": "author-year",
}

_BST_COMMENT: Final = re.compile(r"%[^\n]*")
_BST_ENTRY: Final = re.compile(r"\bENTRY\s*\{([^{}]*)\}")
_BST_SORT: Final = re.compile(r"(?m)^\s*SORT\b")
_BST_FUNCTION: Final = re.compile(r"\bFUNCTION\s*\{\s*([^{}\s]+)\s*\}\s*\{")
_BST_TITLE_CASE: Final = re.compile(r'\btitle\s+"t"\s+change\.case\$')
_T_CHANGE_CASE: Final = re.compile(r'"t"\s+change\.case\$')
_BST_FIELD: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_.:\-]*$")


@dataclass(frozen=True, slots=True)
class BstTraits:
    """What a ``.bst`` source says about the style."""

    fields: tuple[str, ...]
    sorted_list: bool
    sentence_case_titles: bool


def _function_bodies(source: str) -> Iterable[tuple[str, str]]:
    for m in _BST_FUNCTION.finditer(source):
        depth, i = 1, m.end()
        while i < len(source) and depth:
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
            i += 1
        yield m.group(1), source[m.end() : i - 1]


def parse_bst_traits(data: bytes) -> BstTraits:
    """The ``ENTRY`` fields (plus the implicit ``crossref``), whether the style sorts its list
    (a ``SORT`` command) and whether it lower-cases titles (``"t" change.case$`` on a title)."""
    source = _BST_COMMENT.sub("", data.decode("latin-1"))
    fields: set[str] = set()
    m = _BST_ENTRY.search(source)
    if m is not None:
        fields = {f.casefold() for f in m.group(1).split() if _BST_FIELD.match(f)}
        fields.add("crossref")
    sentence = bool(_BST_TITLE_CASE.search(source)) or any(
        "title" in name.casefold() and "booktitle" not in name.casefold() and _T_CHANGE_CASE.search(body)
        for name, body in _function_bodies(source)
    )
    return BstTraits(
        fields=tuple(sorted(fields)),
        sorted_list=bool(_BST_SORT.search(source)),
        sentence_case_titles=sentence,
    )


_CSL_FORMAT: Final = re.compile(r'citation-format\s*=\s*"([a-z\-]+)"')
_CSL_BIBLIOGRAPHY: Final = re.compile(r"<bibliography\b.*?</bibliography>", re.DOTALL)
_CSL_SORT_KEY: Final = re.compile(r"<sort>(.*?)</sort>", re.DOTALL)
_CSL_TEXT_CASE: Final = re.compile(r'text-case\s*=\s*"(title|sentence)"')
_CSL_CLASS: Final[Mapping[str, StyleClass]] = {
    "numeric": "numeric",
    "author-date": "author-year",
    "author": "author-year",
    "note": "note",
    "label": "alphabetic",
}


@dataclass(frozen=True, slots=True)
class CslTraits:
    style_class: StyleClass
    reference_order: ReferenceOrder
    title_case_transform: TitleCase


def parse_csl_traits(data: bytes) -> CslTraits:
    """Label class (``<category citation-format>``), list order (a bibliography ``<sort>`` that
    is not by citation number means alphabetical) and title case (``text-case``)."""
    text = data.decode("utf-8", errors="replace")
    fm = _CSL_FORMAT.search(text)
    style_class = _CSL_CLASS.get(fm.group(1), "unknown") if fm else "unknown"
    order: ReferenceOrder = "citation"
    bib = _CSL_BIBLIOGRAPHY.search(text)
    if bib is None:
        order = "unknown"
    else:
        sort = _CSL_SORT_KEY.search(bib.group(0))
        if sort is not None and "citation-number" not in sort.group(1):
            order = "alphabetical"
    cases = {m.group(1) for m in _CSL_TEXT_CASE.finditer(text)}
    title: TitleCase = "title" if "title" in cases else "sentence" if "sentence" in cases else "as-is"
    return CslTraits(style_class=style_class, reference_order=order, title_case_transform=title)


_YEAR_IN_LABEL: Final = re.compile(r"\b(?:1[5-9]|20)\d\d[a-z]?\b")


def _class_from_labels(entries: Sequence[RenderedEntry]) -> StyleClass:
    if not entries:
        return "unknown"
    labels = [e.label for e in entries if e.label]
    cores = [_label_core(lb) for lb in labels]
    if all(c is not None and c.isdigit() for c in cores):
        return "numeric"
    if all(_YEAR_IN_LABEL.search(lb) for lb in labels):
        return "author-year"
    if all(c is not None for c in cores):
        return "alphabetic"
    return "unknown"


def style_facts(style: ResolvedStyle | StyleUnavailable, entries: Sequence[RenderedEntry] = ()) -> StyleFacts:
    """The ``ctx`` style facts of the run's style (known table, style source, rendered labels)."""
    ref = style.ref
    name = format_style_name(ref.kind, ref.name)
    known = _KNOWN_CLASS.get(ref.name.casefold())
    if ref.kind is StyleKind.CSL:
        if isinstance(style, ResolvedStyle):
            traits = parse_csl_traits(style.data)
            return StyleFacts(
                style=name,
                style_class=traits.style_class,
                reference_order=traits.reference_order,
                title_case_transform=traits.title_case_transform,
            )
        return StyleFacts(style=name)
    if not isinstance(style, ResolvedStyle):
        return StyleFacts(style=name, backend="bibtex", style_class=known or "unknown")
    bst = parse_bst_traits(style.data)
    return StyleFacts(
        style=name,
        backend="bibtex",
        style_class=known or _class_from_labels(entries),
        reference_order="alphabetical" if bst.sorted_list else "citation",
        title_case_transform="sentence" if bst.sentence_case_titles else "as-is",
        style_fields=bst.fields,
    )


# ----------------------------------------------------------------------------- what to render
def _sources(document: Document) -> dict[str, BibRecord]:
    """The first ``.bib`` record of every key, in record order."""
    out: dict[str, BibRecord] = {}
    for r in document.records:
        if r.source_format in SOURCE_FORMATS and r.key is not None:
            out.setdefault(r.key, r)
    return out


def cite_order(document: Document, links: Sequence[RecordLink]) -> tuple[str, ...]:
    """The keys to render, in rendering order (see the module docstring)."""
    sources = _sources(document)
    by_id = {r.record_id: r for r in document.records}
    by_fold: dict[str, str] = {}
    for key in sources:
        by_fold.setdefault(key.casefold(), key)
    source_ids = {r.record_id: k for k, r in sources.items()}

    printed: list[tuple[str, int, str]] = []
    for link in links:
        left, right = by_id.get(link.left_record_id), by_id.get(link.right_record_id)
        if left is None or right is None or link.left_record_id not in source_ids:
            continue
        if right.source_format in PRINTED_FORMATS:
            printed.append((right.artifact_id, right.ordinal, source_ids[link.left_record_id]))
    printed_keys = list(dict.fromkeys(k for _a, _o, k in sorted(printed)))
    position = {k: i for i, k in enumerate(printed_keys)}

    order: list[str] = []
    if document.citations:
        for occ in document.citations:
            named = [k if k in sources else by_fold.get(k.casefold()) for k in occ.keys]
            resolved = [k for k in (source_ids.get(rid) for rid in occ.resolved_record_ids) if k is not None]
            # Records a citation resolves to (a PDF citation such as [5, 6]) are taken in the
            # order they are printed; written keys keep the order of the citation command.
            resolved.sort(key=lambda k: position.get(k, len(position)))
            for cited in (*named, *resolved):
                if cited is not None and cited not in order:
                    order.append(cited)
        order.extend(k for k in printed_keys if k not in order)
        return tuple(order)
    if printed_keys:
        return tuple(printed_keys)
    return tuple(sources)


# ----------------------------------------------------------------------------- the stage
def _finding(code: str, discriminator: str, detail: str) -> dict[str, tuple[SubFinding, ...]]:
    return {code: (SubFinding(discriminator=discriminator, message_args={"detail": detail}),)}


def _merge(
    a: Mapping[str, tuple[SubFinding, ...]], b: Mapping[str, tuple[SubFinding, ...]]
) -> dict[str, tuple[SubFinding, ...]]:
    out = dict(a)
    for code, items in b.items():
        out[code] = tuple(sorted((*out.get(code, ()), *items), key=lambda s: s.discriminator))
    return out


def _style_inputs(document: Document, given: Mapping[str, tuple[str, bytes]]) -> StyleRef | None:
    """The style given as an input file, when exactly one was given."""
    styles = [a for a in document.artifacts if a.role is InputRole.STYLE and a.artifact_id in given]
    if len(styles) != 1:
        return None
    art = styles[0]
    kind = StyleKind.CSL if art.format is InputFormat.CSL else StyleKind.BST
    stem = art.path.rsplit("/", 1)[-1].rsplit(".", 1)[0] or "style"
    name = re.sub(r"[^A-Za-z0-9_.\-]", "_", stem)
    return StyleRef(kind=kind, name=name, artifact_id=art.artifact_id, source="user")


def _resolve(
    config: StyleConfig, inp: RenderIn, engines: RenderEngines
) -> ResolvedStyle | StyleUnavailable | None:
    detected = inp.document.detected_style
    if config.file is None and config.style is None:
        detected = _style_inputs(inp.document, inp.style_inputs) or detected
    return engines.resolver.resolve_config(
        config, project_root=inp.project_root, detected=detected, style_inputs=inp.style_inputs
    )


def _unavailable(config: StyleConfig, result: RenderResult) -> dict[str, tuple[SubFinding, ...]]:
    reason = result.reason or "the style engine is unavailable"
    name = format_style_name(result.style.kind, result.style.name)
    if config.require_engine:
        raise EngineUnavailableError(f"style {name} cannot be rendered: {reason}")
    return _finding(UNAVAILABLE_CODE, name, f"the style {name} could not be rendered ({reason})")


def _failed(result: RenderResult) -> dict[str, tuple[SubFinding, ...]]:
    engine = result.engine.name if result.engine is not None else "the style engine"
    name = format_style_name(result.style.kind, result.style.name)
    detail = f"{engine} ended with status '{result.status.value}' for style {name}"
    if result.reason:
        detail += f" ({result.reason})"
    return _finding(ERROR_CODE, f"{name}:{result.status.value}", detail)


def _comparisons(
    document: Document,
    links: Sequence[RecordLink],
    result: RenderResult,
    style: ResolvedStyle,
) -> tuple[tuple[StyleComparison, ...], tuple[Diagnostic, ...]]:
    by_id = {r.record_id: r for r in document.records}
    rendered = {e.key: e for e in result.entries}
    tex = style.kind is StyleKind.BST
    gaps = tuple(result.suppressed_categories)
    engine = result.engine.name if result.engine is not None else "the style engine"
    out: dict[tuple[str, str], StyleComparison] = {}
    notes: list[Diagnostic] = []
    for link in links:
        left, right = by_id.get(link.left_record_id), by_id.get(link.right_record_id)
        if left is None or right is None or left.source_format not in SOURCE_FORMATS:
            continue
        if right.source_format not in PRINTED_FORMATS or left.key is None:
            continue
        entry = rendered.get(left.key)
        if entry is None or entry.text is None:
            continue
        printed = _printed(right)
        if printed is None:
            continue
        expected = comparison_text(entry.text, tex=tex, doi_forms=tex)
        actual = comparison_text(printed.text, tex=printed.tex, doi_forms=tex)
        e_label, a_label = _label_core(entry.label), _label_core(printed.label)
        if e_label is not None and a_label is not None:
            expected, actual = f"[{e_label}] {expected}", f"[{a_label}] {actual}"
        ratio, ops = compare_texts(expected, actual, pdf=printed.pdf)
        if ops and gaps:
            explained = explained_by_gaps(expected, actual, gaps, (left,))
            if explained is not None:
                notes.append(
                    Diagnostic(
                        code="engine.message",
                        args={
                            "engine": engine,
                            "text": (
                                f"reference '{left.key}' was not checked against the style: the "
                                "difference lies in known engine limitations ("
                                + (", ".join(explained) or "quotes and spacing")
                                + ")"
                            ),
                        },
                        location=right.location,
                    )
                )
                continue
        comp = StyleComparison(
            expected_record_id=left.record_id,
            actual_record_id=right.record_id,
            key=left.key,
            link_method=link.method.value,
            style=style.ref,
            level="strict",
            expected=expected,
            actual=actual,
            token_ratio=ratio,
            ops=ops,
        )
        out.setdefault((left.record_id, right.record_id), comp)
    comps = tuple(out[k] for k in sorted(out))
    return comps, tuple(notes)


def run(ctx: RunContext, inp: RenderIn) -> RenderOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    engines = inp.engines
    if engines is None:
        return RenderOut(renders=(), comparisons=())
    config = ctx.config.style
    resolved = _resolve(config, inp, engines)
    if resolved is None:
        return RenderOut(renders=(), comparisons=())
    if isinstance(resolved, StyleUnavailable):
        # a missing TeX installation or style is an input of the result: record it for replays
        engines.bibtex.record_style_unavailable(resolved)
        result = resolved.to_result()
        return RenderOut(
            renders=(result,),
            comparisons=(),
            findings=_unavailable(config, result),
            style_facts=style_facts(resolved),
        )

    keys = cite_order(inp.document, inp.links)
    if not keys:
        return RenderOut(renders=(), comparisons=(), style=resolved.ref, style_facts=style_facts(resolved))
    sources = _sources(inp.document)
    request = RenderRequest(records=tuple(sources[k] for k in keys), style=resolved, cite_keys=keys)
    engine = engines.for_kind(resolved.kind)
    findings: dict[str, tuple[SubFinding, ...]] = {}
    diagnostics: tuple[Diagnostic, ...] = ()
    evidence: Evidence | None
    if isinstance(engine, BibtexEngine):
        macros = tuple((m.name, m.raw) for bf in inp.document.bib_files for m in bf.macro_history)
        bst_outcome = engine.render_outcome(request, macros=macros)
        result, evidence = bst_outcome.result, bst_outcome.evidence
        findings = _merge(findings, bst_outcome.stage_findings)
        diagnostics = tuple(bst_outcome.diagnostics)
    else:
        csl_outcome = engine.render_outcome(request)
        result, evidence = csl_outcome.result, csl_outcome.evidence

    facts = style_facts(resolved, result.entries)
    comparisons: tuple[StyleComparison, ...] = ()
    if result.status is RenderStatus.UNAVAILABLE:
        findings = _merge(findings, _unavailable(config, result))
    elif result.status in _FAILED:
        findings = _merge(findings, _failed(result))
    else:
        comparisons, notes = _comparisons(inp.document, inp.links, result, resolved)
        diagnostics = (*diagnostics, *notes)
    return RenderOut(
        renders=(result,),
        comparisons=comparisons,
        findings=findings,
        evidence=(evidence,) if evidence is not None else (),
        diagnostics=diagnostics,
        style=resolved.ref,
        style_facts=facts,
    )
