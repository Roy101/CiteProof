"""Text of a Word (``.docx``) or OpenDocument (``.odt``) reference list.

The zip container is opened by :mod:`citeproof.adapters.fs.office` (bounded, in memory); this
module reads the XML parts it hands over: ``word/document.xml`` (with ``word/numbering.xml``
for automatic list numbers) or ``content.xml``. One paragraph (``w:p``, ``text:p`` /
``text:h``) becomes one line of the list text, so the splitter can take paragraphs as
references (strategy S2). Italic text is reported as code-point spans of the paragraph, so the
reader can tell when a title runs into the italic journal name that follows it.

* Word: runs ``w:t`` give the text; ``w:tab`` a tab; ``w:br``/``w:cr`` (a manual line break
  inside the paragraph, which does not end the reference) a space; ``w:noBreakHyphen`` a
  hyphen; ``w:softHyphen`` nothing. Inserted text (``w:ins``, ``w:moveTo``), hyperlink text
  and content controls are read. Not read, and counted so the reader can report it:

  - tracked deletions (``w:del``, ``w:moveFrom``);
  - field-code instructions: ``w:instrText`` between a ``w:fldChar`` ``begin`` and its
    ``separate`` (Zotero, EndNote and Mendeley store their codes there), one per field, and
    the instruction of a ``w:fldSimple``. The visible result of a field is kept.

  A paragraph whose paragraph mark is a tracked deletion runs on into the next paragraph, as
  Word shows it. The compatibility fallback copy of a drawing (``mc:Fallback``) is not read
  (the same text is in the preferred copy). A paragraph inside a text box is read as a
  paragraph of its own. Footnotes and comments live in other parts and are not read.
* Word numbering: a paragraph with direct numbering (``w:numPr``) gets the number Word prints
  in front of it, from ``word/numbering.xml``: decimal levels only, counted per abstract list
  as Word counts them (a ``w:startOverride`` restarts the count), and only when the printed
  label has a form the splitter knows (``[n]``, ``(n)``, ``n.``, ``n)``). The label is followed
  by the level's separator (tab, space or nothing). Bullets, letters, roman numerals and
  multi-level labels give no label. Numbering that comes from a paragraph style is not
  resolved (the styles part is not read).
* OpenDocument: ``text:s`` gives as many spaces as ``text:c`` says (at most 100);
  ``text:tab`` a tab; ``text:line-break`` a space; nested spans and links are read;
  ``text:note`` bodies (footnotes) and ``office:annotation`` (comments) are not part of the
  paragraph text; tracked deletions (``text:tracked-changes``) are not read and are counted.
  Italic comes from the automatic styles of the part (``fo:font-style`` ``italic`` or
  ``oblique``, through parent styles) and from the character style ``Emphasis``. A numbered
  list (``text:list`` with an automatic list style whose level has ``style:num-format="1"``)
  gives each item its number with the level's prefix and suffix; ``text:start-value`` and
  ``text:continue-numbering`` / ``text:continue-list`` are honoured; a ``text:number`` stored
  with the item wins over the computed number.

Control characters inside a paragraph become a space (a byte-order mark is dropped), so a
paragraph is always exactly one line.

The XML parser never resolves entities, never loads a DTD, never touches the network and
refuses huge trees; a part with a ``DOCTYPE`` or an entity declaration is refused, in any
encoding (the byte pattern for UTF-8, the parsed document's type declaration otherwise), and so
is a part not encoded in UTF-8 (Word and OpenDocument always write UTF-8). A part with more
than :data:`MAX_XML_TAGS` tags is refused before it is parsed, and reading stops with an error
as soon as the text exceeds ``max_chars`` characters or ``max_paragraphs`` paragraphs, so a
document that would be refused for its length is never read whole. Pure: bytes in, text out.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Final, Literal

from lxml import etree

__all__ = [
    "MAX_XML_TAGS",
    "OfficeLimitError",
    "OfficeParagraph",
    "OfficeText",
    "OfficeTextError",
    "office_text",
]

_W: Final = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MC: Final = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_TEXT: Final = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
_OFFICE: Final = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_STYLE: Final = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
_FO: Final = "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
_XML: Final = "http://www.w3.org/XML/1998/namespace"
_FORBIDDEN: Final = re.compile(rb"<!DOCTYPE|<!ENTITY", re.IGNORECASE)
#: Tags (``<``) a part may hold: far more than a 200,000-character reference list needs, and
#: few enough that the parsed tree stays small.
MAX_XML_TAGS: Final = 1_000_000
_UTF8: Final = frozenset({"UTF-8", "UTF8"})
#: Printed labels the splitter recognises (``[3]``, ``(3)``, ``3.``, ``3)``).
_LABEL_RE: Final = re.compile(r"^(?:\[[0-9]{1,4}\]|\([0-9]{1,4}\)|[0-9]{1,4}[.)])$")
_LEVEL_REF_RE: Final = re.compile(r"%([1-9])")
_FALSE: Final = frozenset({"0", "false", "off"})
_MAX_SPACES: Final = 100
_MAX_STYLE_DEPTH: Final = 16
#: Characters that would end a line or are invisible: line ends become a space, a byte-order
#: mark and other control characters (except the tab) are dropped.
_CONTROL: Final[dict[int, str | None]] = {
    **{c: None for c in range(0x20) if c != 0x09},
    **{c: " " for c in (0x0A, 0x0B, 0x0C, 0x0D, 0x85, 0x2028, 0x2029)},
    0x7F: None,
    0xFEFF: None,
}


class OfficeTextError(ValueError):
    """The document part cannot be read; the message says why in plain words."""


class OfficeLimitError(OfficeTextError):
    """The document has more text or paragraphs than are checked at once."""


@dataclass(frozen=True, slots=True)
class OfficeParagraph:
    """One paragraph: its text (with the automatic list label in front, when there is one),
    the code-point spans ``[start, end)`` of the text set in italics, and the label."""

    text: str
    emphasis: tuple[tuple[int, int], ...] = ()
    label: str | None = None


@dataclass(frozen=True, slots=True)
class OfficeText:
    """The paragraphs of the document and what was not read: the number of tracked deletions
    and of field-code instructions dropped."""

    paragraphs: tuple[OfficeParagraph, ...] = ()
    deleted_runs: int = 0
    field_codes: int = 0

    @property
    def text(self) -> str:
        """The paragraphs, one per line."""
        return "\n".join(p.text for p in self.paragraphs)

    @property
    def emphasis(self) -> tuple[tuple[int, int], ...]:
        """The italic spans as code-point offsets into :attr:`text`."""
        out: list[tuple[int, int]] = []
        offset = 0
        for p in self.paragraphs:
            out.extend((offset + a, offset + b) for a, b in p.emphasis)
            offset += len(p.text) + 1
        return tuple(out)


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def _root(xml: bytes) -> etree._Element:
    if _FORBIDDEN.search(xml):
        raise OfficeTextError("it declares a document type or entities, which are not read")
    if xml.count(b"<") > MAX_XML_TAGS:
        raise OfficeTextError("its text part is too large to be read as a reference list")
    try:
        root = etree.fromstring(xml, _parser())
    except etree.XMLSyntaxError:
        raise OfficeTextError("its text part is not well-formed XML") from None
    info = root.getroottree().docinfo
    if info.doctype or info.internalDTD is not None:
        raise OfficeTextError("it declares a document type or entities, which are not read")
    if (info.encoding or "UTF-8").upper() not in _UTF8:
        raise OfficeTextError("its text part is not encoded in UTF-8, as Word and OpenDocument write it")
    return root


class _Paragraphs(list[OfficeParagraph]):
    """The paragraphs read so far; reading stops (:class:`OfficeTextError`) when they exceed
    ``max_chars`` characters or ``max_paragraphs`` paragraphs."""

    def __init__(self, max_chars: int | None, max_paragraphs: int | None) -> None:
        super().__init__()
        self.max_chars = max_chars
        self.max_paragraphs = max_paragraphs
        self.chars = 0

    def append(self, p: OfficeParagraph) -> None:
        self.chars += len(p.text) + 1
        if self.max_chars is not None and self.chars > self.max_chars + 1:
            raise OfficeLimitError(
                f"The document has more than {self.max_chars} characters of text; at most "
                f"{self.max_chars} are checked at once. Split it into parts and check each part."
            )
        if self.max_paragraphs is not None and len(self) >= self.max_paragraphs:
            raise OfficeLimitError(
                f"The document has more than {self.max_paragraphs} paragraphs, too many to be read as "
                "a reference list. Paste the reference list as text, or split it into parts."
            )
        super().append(p)


class _Line:
    """A paragraph being assembled: text pieces and italic spans."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.spans: list[list[int]] = []
        self.pos = 0
        self.label: str | None = None

    def add(self, text: str | None, italic: bool = False) -> None:
        if not text:
            return
        text = text.translate(_CONTROL)
        if not text:
            return
        end = self.pos + len(text)
        if italic:
            if self.spans and self.spans[-1][1] == self.pos:
                self.spans[-1][1] = end
            else:
                self.spans.append([self.pos, end])
        self.parts.append(text)
        self.pos = end

    @property
    def empty(self) -> bool:
        return not "".join(self.parts).strip()

    def paragraph(self, label: str | None, separator: str) -> OfficeParagraph:
        text = "".join(self.parts)
        spans = tuple((a, b) for a, b in self.spans)
        if label is None or not text.strip():
            return OfficeParagraph(text, spans)
        prefix = label + separator
        shift = len(prefix)
        return OfficeParagraph(prefix + text, tuple((a + shift, b + shift) for a, b in spans), label)


def _label(text: str) -> str | None:
    return text if _LABEL_RE.match(text) else None


# -- Word -------------------------------------------------------------------------------------------


def _w(name: str) -> str:
    return f"{{{_W}}}{name}"


def _wval(el: etree._Element | None, default: str | None = None) -> str | None:
    if el is None:
        return default
    value = el.get(_w("val"))
    return default if value is None else value


def _on(el: etree._Element | None) -> bool:
    """A Word toggle property (``<w:i/>``, ``<w:i w:val="false"/>``)."""
    return el is not None and (_wval(el, "1") or "1").casefold() not in _FALSE


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


@dataclass(slots=True)
class _Level:
    fmt: str
    text: str
    start: int
    separator: str


@dataclass(slots=True)
class _WordNumbering:
    """Word list numbering (``word/numbering.xml``) and the running counts."""

    abstract: dict[str, str] = field(default_factory=dict)  # numId -> abstractNumId
    levels: dict[tuple[str, int], _Level] = field(default_factory=dict)  # (abstractNumId, ilvl)
    overrides: dict[tuple[str, int], int] = field(default_factory=dict)  # (numId, ilvl) -> start
    counters: dict[str, dict[int, int]] = field(default_factory=dict)
    restarted: set[tuple[str, int]] = field(default_factory=set)

    @classmethod
    def read(cls, xml: bytes | None) -> _WordNumbering:
        out = cls()
        if xml is None:
            return out
        root = _root(xml)
        for an in root.iter(_w("abstractNum")):
            aid = an.get(_w("abstractNumId"))
            if aid is None:
                continue
            for lvl in an.iter(_w("lvl")):
                ilvl = _int(lvl.get(_w("ilvl")), 0)
                suff = _wval(lvl.find(_w("suff")), "tab")
                out.levels[(aid, ilvl)] = _Level(
                    fmt=_wval(lvl.find(_w("numFmt")), "decimal") or "decimal",
                    text=_wval(lvl.find(_w("lvlText")), "") or "",
                    start=_int(_wval(lvl.find(_w("start"))), 0),
                    separator={"space": " ", "nothing": ""}.get(suff or "tab", "\t"),
                )
        for num in root.iter(_w("num")):
            nid = num.get(_w("numId"))
            aid = _wval(num.find(_w("abstractNumId")))
            if nid is None or aid is None:
                continue
            out.abstract[nid] = aid
            for ov in num.iter(_w("lvlOverride")):
                start = ov.find(_w("startOverride"))
                if start is not None:
                    out.overrides[(nid, _int(ov.get(_w("ilvl")), 0))] = _int(_wval(start), 0)
        return out

    def label(self, ppr: etree._Element | None) -> tuple[str | None, str]:
        """The label of a paragraph with properties ``ppr`` (counting it), and its separator."""
        numpr = ppr.find(_w("numPr")) if ppr is not None else None
        if numpr is None:
            return None, ""
        nid = _wval(numpr.find(_w("numId")))
        ilvl = _int(_wval(numpr.find(_w("ilvl"))), 0)
        aid = self.abstract.get(nid or "")
        if nid is None or nid == "0" or aid is None or not 0 <= ilvl <= 8:
            return None, ""
        counts = self.counters.setdefault(aid, {})
        level = self.levels.get((aid, ilvl))
        if (nid, ilvl) in self.overrides and (nid, ilvl) not in self.restarted:
            self.restarted.add((nid, ilvl))
            counts[ilvl] = self.overrides[(nid, ilvl)] - 1
        start = level.start if level is not None else 0
        counts[ilvl] = counts.get(ilvl, start - 1) + 1
        for deeper in [k for k in counts if k > ilvl]:
            del counts[deeper]
        if level is None:
            return None, ""

        def number(m: re.Match[str]) -> str:
            k = int(m.group(1)) - 1
            lv = self.levels.get((aid, k))
            if lv is None or lv.fmt != "decimal":
                return "\x00"
            return str(counts.get(k, lv.start))

        if level.fmt != "decimal":
            return None, ""
        return _label(_LEVEL_REF_RE.sub(number, level.text)), level.separator


@dataclass(slots=True)
class _Field:
    instruction: bool = True
    counted: bool = False


class _WordReader:
    def __init__(self, numbering: _WordNumbering, paragraphs: _Paragraphs) -> None:
        self.numbering = numbering
        self.deleted = 0
        self.fields = 0
        self.stack: list[_Field] = []
        self.paragraphs = paragraphs

    def _instruction(self) -> bool:
        return any(f.instruction for f in self.stack)

    def _run(self, run: etree._Element, line: _Line) -> None:
        italic = _on(run.find(f"{_w('rPr')}/{_w('i')}"))
        for child in run:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            if tag == _w("fldChar"):
                kind = child.get(_w("fldCharType"))
                if kind == "begin":
                    self.stack.append(_Field())
                elif kind == "separate" and self.stack:
                    self.stack[-1].instruction = False
                elif kind == "end" and self.stack:
                    self.stack.pop()
            elif tag == _w("instrText"):
                if not self.stack:
                    self.fields += 1
                elif not self.stack[-1].counted:
                    self.stack[-1].counted = True
                    self.fields += 1
            elif tag == _w("delText"):
                self.deleted += 1
            elif self._instruction():
                continue
            elif tag == _w("t"):
                line.add(child.text, italic)
            elif tag in (_w("tab"), _w("ptab")):
                line.add("\t")
            elif tag in (_w("br"), _w("cr")):
                line.add(" ")
            elif tag == _w("noBreakHyphen"):
                line.add("-", italic)

    def _walk(self, el: etree._Element, line: _Line) -> None:
        for child in el:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            if tag in (_w("del"), _w("moveFrom")):
                self.deleted += 1
            elif tag == _w("r"):
                self._run(child, line)
            elif tag == _w("fldSimple"):
                self.fields += 1
                self._walk(child, line)
            elif tag in (_w("p"), _w("pPr"), _w("rPr"), _w("sdtPr"), f"{{{_MC}}}Fallback"):
                continue  # a nested paragraph is read on its own; properties hold no text
            else:
                self._walk(child, line)

    def read(self, root: etree._Element) -> OfficeText:
        pending: _Line | None = None
        label: tuple[str | None, str] = (None, "")
        for p in _word_paragraphs(root):
            ppr = p.find(_w("pPr"))
            this_label = self.numbering.label(ppr)
            if pending is None:
                pending, label = _Line(), this_label
            self._walk(p, pending)
            if ppr is not None and ppr.find(f"{_w('rPr')}/{_w('del')}") is not None:
                self.deleted += 1
                continue  # the paragraph mark is deleted: the text runs on into the next one
            self.paragraphs.append(pending.paragraph(*label))
            pending = None
        if pending is not None:
            self.paragraphs.append(pending.paragraph(*label))
        return OfficeText(tuple(self.paragraphs), self.deleted, self.fields)


def _word_paragraphs(root: etree._Element) -> Iterator[etree._Element]:
    fallback = f"{{{_MC}}}Fallback"
    for p in root.iter(_w("p")):
        if any(a.tag == fallback for a in p.iterancestors()):
            continue
        yield p


# -- OpenDocument -------------------------------------------------------------------------------------


def _t(name: str) -> str:
    return f"{{{_TEXT}}}{name}"


@dataclass(slots=True)
class _OdfLevel:
    numbered: bool
    prefix: str
    suffix: str
    start: int
    display: int
    separator: str


class _OdfStyles:
    """Italic text styles and list styles of the automatic styles of ``content.xml``."""

    def __init__(self, root: etree._Element) -> None:
        self.italic: dict[str, bool | None] = {}
        self.parent: dict[str, str] = {}
        self.lists: dict[str, dict[int, _OdfLevel]] = {}
        for auto in root.iter(f"{{{_OFFICE}}}automatic-styles"):
            for st in auto.iter(f"{{{_STYLE}}}style"):
                name = st.get(f"{{{_STYLE}}}name")
                if name is None:
                    continue
                props = st.find(f"{{{_STYLE}}}text-properties")
                posture = props.get(f"{{{_FO}}}font-style") if props is not None else None
                self.italic[name] = None if posture is None else posture in ("italic", "oblique")
                parent = st.get(f"{{{_STYLE}}}parent-style-name")
                if parent:
                    self.parent[name] = parent
            for ls in auto.iter(_t("list-style")):
                name = ls.get(f"{{{_STYLE}}}name")
                if name is None:
                    continue
                levels: dict[int, _OdfLevel] = {}
                for lv in ls:
                    if not isinstance(lv.tag, str):
                        continue
                    level = _int(lv.get(_t("level")), 0)
                    if level < 1:
                        continue
                    numbered = (
                        lv.tag == _t("list-level-style-number") and lv.get(f"{{{_STYLE}}}num-format") == "1"
                    )
                    follow = "listtab"
                    for lp in lv.iter(f"{{{_STYLE}}}list-level-label-alignment"):
                        follow = lp.get(_t("label-followed-by"), "listtab")
                    levels[level] = _OdfLevel(
                        numbered=numbered,
                        prefix=lv.get(f"{{{_STYLE}}}num-prefix", ""),
                        suffix=lv.get(f"{{{_STYLE}}}num-suffix", ""),
                        start=_int(lv.get(_t("start-value")), 1),
                        display=_int(lv.get(_t("display-levels")), 1),
                        separator={"space": " ", "nothing": ""}.get(follow, "\t"),
                    )
                self.lists[name] = levels

    def is_italic(self, name: str | None) -> bool | None:
        """True / False when the style sets the posture (or inherits it), None when it does not."""
        for _ in range(_MAX_STYLE_DEPTH):
            if name is None:
                return None
            if name == "Emphasis":
                return True
            value = self.italic.get(name)
            if value is not None:
                return value
            name = self.parent.get(name)
        return None


@dataclass(slots=True)
class _OdfList:
    style: str | None
    counters: dict[int, int] = field(default_factory=dict)


class _OdfReader:
    def __init__(self, root: etree._Element, paragraphs: _Paragraphs) -> None:
        self.styles = _OdfStyles(root)
        self.deleted = 0
        self.paragraphs = paragraphs
        self.by_style: dict[str, _OdfList] = {}
        self.by_id: dict[str, _OdfList] = {}

    def _inline(self, el: etree._Element, line: _Line, italic: bool, deferred: list[etree._Element]) -> None:
        line.add(el.text, italic)
        for child in el:
            tag = child.tag
            if isinstance(tag, str):
                if tag == _t("s"):
                    count = max(1, min(_int(child.get(_t("c")), 1), _MAX_SPACES))
                    line.add(" " * count, italic)
                elif tag == _t("tab"):
                    line.add("\t")
                elif tag == _t("line-break"):
                    line.add(" ")
                elif tag in (_t("note"), f"{{{_OFFICE}}}annotation"):
                    pass
                elif tag in (_t("p"), _t("h")):
                    deferred.append(child)
                elif tag.startswith(f"{{{_TEXT}}}") or tag.startswith(f"{{{_OFFICE}}}"):
                    own = self.styles.is_italic(child.get(_t("style-name")))
                    self._inline(child, line, italic if own is None else own, deferred)
                else:
                    deferred.extend(
                        d for d in child.iter(_t("p"), _t("h")) if not _inside_note(d, child)
                    )  # a frame or text box: only its paragraphs are read
            line.add(child.tail, italic)

    def _paragraph(self, p: etree._Element, label: str | None, separator: str) -> None:
        line = _Line()
        deferred: list[etree._Element] = []
        italic = bool(self.styles.is_italic(p.get(_t("style-name"))))
        self._inline(p, line, italic, deferred)
        self.paragraphs.append(line.paragraph(label, separator))
        for d in deferred:
            self._paragraph(d, None, "")

    def _list(self, el: etree._Element, style: str | None, level: int, current: _OdfList | None) -> None:
        own = el.get(_t("style-name")) or style
        if current is None:
            ref = el.get(_t("continue-list"))
            if ref is not None and ref in self.by_id:
                current = self.by_id[ref]
            elif el.get(_t("continue-numbering")) == "true" and own in self.by_style:
                current = self.by_style[own or ""]
            else:
                current = _OdfList(own)
            if own is not None:
                self.by_style[own] = current
            xid = el.get(f"{{{_XML}}}id")
            if xid is not None:
                self.by_id[xid] = current
        levels = self.styles.lists.get(own or "", {})
        spec = levels.get(level)
        for item in el:
            if item.tag == _t("list-header"):
                self._blocks(item, own, level, current, None)
                continue
            if item.tag != _t("list-item"):
                continue
            start = spec.start if spec is not None else 1
            override = item.get(_t("start-value"))
            if override is not None:
                current.counters[level] = _int(override, start) - 1
            current.counters[level] = current.counters.get(level, start - 1) + 1
            for deeper in [k for k in current.counters if k > level]:
                del current.counters[deeper]
            label: tuple[str | None, str] | None = None
            stored = item.find(_t("number"))
            if stored is not None:
                label = (_label("".join(stored.itertext()).strip()), spec.separator if spec else "\t")
            elif spec is not None and spec.numbered and spec.display == 1:
                label = (_label(f"{spec.prefix}{current.counters[level]}{spec.suffix}"), spec.separator)
            self._blocks(item, own, level, current, label)

    def _blocks(
        self,
        el: etree._Element,
        style: str | None,
        level: int,
        current: _OdfList | None,
        label: tuple[str | None, str] | None,
    ) -> None:
        """Block content of ``el``; ``label`` goes to the first paragraph."""
        for child in el:
            tag = child.tag
            if not isinstance(tag, str):
                continue
            if tag in (_t("p"), _t("h")):
                self._paragraph(child, *(label or (None, "")))
                label = None
            elif tag == _t("list"):
                self._list(child, style, level + 1, current if level else None)
            elif tag == _t("tracked-changes"):
                self.deleted += sum(1 for _ in child.iter(_t("deletion")))
            elif tag in (_t("number"), _t("note"), f"{{{_OFFICE}}}annotation"):
                continue
            elif tag.endswith("-source"):
                continue  # the template of an index or bibliography, not its text
            else:
                self._blocks(child, style, level, current, None)

    def read(self, root: etree._Element) -> OfficeText:
        body = root.find(f"{{{_OFFICE}}}body")
        self._blocks(body if body is not None else root, None, 0, None, None)
        return OfficeText(tuple(self.paragraphs), self.deleted, 0)


def _inside_note(p: etree._Element, top: etree._Element) -> bool:
    for a in p.iterancestors():
        if a is top:
            return False
        if a.tag in (_t("note"), f"{{{_OFFICE}}}annotation"):
            return True
    return False


def office_text(
    xml: bytes,
    kind: Literal["docx", "odt"],
    numbering: bytes | None = None,
    *,
    max_chars: int | None = None,
    max_paragraphs: int | None = None,
) -> OfficeText:
    """The paragraphs of a document part (module docstring); ``numbering`` is the Word
    numbering part when the document has one. Raises :class:`OfficeTextError` for a part that
    cannot be read, and as soon as the text exceeds ``max_chars`` characters or
    ``max_paragraphs`` paragraphs (``None``: no limit)."""
    root = _root(xml)
    paragraphs = _Paragraphs(max_chars, max_paragraphs)
    if kind == "docx":
        return _WordReader(_WordNumbering.read(numbering), paragraphs).read(root)
    return _OdfReader(root, paragraphs).read(root)
