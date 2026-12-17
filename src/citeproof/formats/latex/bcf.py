r"""biber control files (``.bcf``): citation keys, data sources and sorting, read with lxml.

A ``.bcf`` is the XML file biblatex writes for biber (``bcf:controlfile``, format 3.x in
biblatex 3.x; TeX Live 2026 writes ``version="3.11"`` with biblatex 3.22a). This module reads

* ``bcf:section/bcf:citekey`` with ``order`` (one per citing command or per key list of a
  multicite command), ``intorder`` (position inside the key list) and ``nocite``;
  ``\nocite{*}`` appears as the key ``*``;
* ``bcf:bibdata/bcf:datasource`` (the ``\addbibresource`` files);
* the global ``bcf:options`` (for example ``sortingtemplatename``), the sorting templates
  and the data lists.

The parser never resolves entities, never loads a DTD and never touches the network. A file
with a ``DOCTYPE`` or an entity declaration is refused (``bcf.forbidden_construct``); a
malformed file gives ``bcf.malformed_xml`` and an empty result. Versions other than 3.x are
read but reported (``bcf.unsupported_version``). Pure: bytes in, values out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from lxml import etree

from citeproof.core.diagnostics import diagnostic
from citeproof.formats.latex.scanner import safe_arg
from citeproof.model.base import sha256_hex
from citeproof.model.citation import CitationOccurrence
from citeproof.model.enums import CitationVia
from citeproof.model.fields import Diagnostic
from citeproof.model.location import SourceLocation

__all__ = [
    "BCF_NAMESPACE",
    "SUPPORTED_VERSION_RE",
    "BcfCitekey",
    "BcfDataSource",
    "BcfFile",
    "read_bcf",
]

#: Namespace URI biblatex uses for every control-file element.
BCF_NAMESPACE: Final = "https://sourceforge.net/projects/biblatex"
#: Control-file format versions this reader is written against.
SUPPORTED_VERSION_RE: Final = re.compile(r"^3\.[0-9]+$")
_NS: Final = {"bcf": BCF_NAMESPACE}
_FORBIDDEN: Final = (
    (re.compile(rb"<!DOCTYPE", re.IGNORECASE), "DOCTYPE"),
    (re.compile(rb"<!ENTITY", re.IGNORECASE), "ENTITY"),
)


@dataclass(frozen=True, slots=True)
class BcfCitekey:
    """One ``bcf:citekey``; ``line`` is its 1-based line in the file."""

    section: int
    order: int
    intorder: int
    key: str
    nocite: bool
    line: int


@dataclass(frozen=True, slots=True)
class BcfDataSource:
    section: int
    name: str
    type: str
    datatype: str
    glob: bool


@dataclass(frozen=True, slots=True)
class BcfFile:
    """Everything read from one ``.bcf`` file (empty when the file was refused)."""

    artifact_id: str
    path: str | None
    version: str | None
    biblatex_version: str | None
    citekeys: tuple[BcfCitekey, ...]
    datasources: tuple[BcfDataSource, ...]
    options: tuple[tuple[str, str, tuple[str, ...]], ...]
    sorting_templates: tuple[str, ...]
    datalists: tuple[tuple[int, str, str], ...]
    diagnostics: tuple[Diagnostic, ...]

    def option(self, key: str, component: str = "biblatex") -> tuple[str, ...] | None:
        """Values of a global option of ``component`` (``biblatex`` or ``biber``)."""
        for comp, k, values in self.options:
            if comp == component and k == key:
                return values
        return None

    @property
    def sorting_template(self) -> str | None:
        """The global ``sortingtemplatename`` (for example ``nty``, ``nyt``, ``none``)."""
        values = self.option("sortingtemplatename")
        return values[0] if values else None

    def ordered_citekeys(self) -> tuple[BcfCitekey, ...]:
        """Citekeys sorted by ``(section, order, intorder)``: the citation order."""
        return tuple(sorted(self.citekeys, key=lambda c: (c.section, c.order, c.intorder, c.line)))

    def cited_keys(self) -> tuple[str, ...]:
        """Cited keys in citation order, repeats included (``*`` for ``\\nocite{*}``)."""
        return tuple(c.key for c in self.ordered_citekeys())

    def occurrences(self, first_ordinal: int = 0) -> tuple[CitationOccurrence, ...]:
        """One :class:`CitationOccurrence` per ``(section, order)`` group (``via = bcf``)."""
        groups: list[list[BcfCitekey]] = []
        for c in self.ordered_citekeys():
            if groups and (groups[-1][0].section, groups[-1][0].order) == (c.section, c.order):
                groups[-1].append(c)
            else:
                groups.append([c])
        prefix = self.artifact_id[:16]
        return tuple(
            CitationOccurrence(
                occurrence_id=f"{prefix}:c{first_ordinal + n}",
                via=CitationVia.BCF,
                command="nocite" if all(c.nocite for c in g) else None,
                keys=tuple(c.key for c in g),
                location=SourceLocation(
                    artifact_id=self.artifact_id,
                    path=self.path,
                    line=min(c.line for c in g),
                    end_line=max(c.line for c in g),
                    logical=f"section{g[0].section}.order{g[0].order}",
                ),
            )
            for n, g in enumerate(groups)
        )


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


def _int(value: str | None, default: int = 0) -> int:
    if value is None:
        return default
    value = value.strip()
    return int(value) if value.isdigit() else default


def _text(el: etree._Element) -> str:
    return "".join(el.itertext()).strip()


def _empty(artifact_id: str, path: str | None, diagnostics: list[Diagnostic]) -> BcfFile:
    return BcfFile(
        artifact_id=artifact_id,
        path=path,
        version=None,
        biblatex_version=None,
        citekeys=(),
        datasources=(),
        options=(),
        sorting_templates=(),
        datalists=(),
        diagnostics=tuple(diagnostics),
    )


def read_bcf(data: bytes, *, artifact_id: str | None = None, path: str | None = None) -> BcfFile:
    """Read one ``.bcf`` file. Never raises on malformed or hostile content."""
    aid = artifact_id or sha256_hex(data)
    file_loc = SourceLocation(artifact_id=aid, path=path)
    diagnostics: list[Diagnostic] = []
    for pattern, construct in _FORBIDDEN:
        m = pattern.search(data)
        if m is not None:
            line = data.count(b"\n", 0, m.start()) + 1
            loc = SourceLocation(artifact_id=aid, path=path, line=line)
            diagnostics.append(diagnostic("bcf.forbidden_construct", {"construct": construct}, loc))
            return _empty(aid, path, diagnostics)
    try:
        root = etree.fromstring(data, _parser())
    except etree.XMLSyntaxError as err:
        line = err.lineno if isinstance(err.lineno, int) and err.lineno > 0 else 1
        loc = SourceLocation(artifact_id=aid, path=path, line=line)
        diagnostics.append(diagnostic("bcf.malformed_xml", {"line": str(line)}, loc))
        return _empty(aid, path, diagnostics)
    except ValueError:
        diagnostics.append(diagnostic("bcf.malformed_xml", {"line": "1"}, file_loc))
        return _empty(aid, path, diagnostics)
    if root.tag != f"{{{BCF_NAMESPACE}}}controlfile":
        diagnostics.append(diagnostic("bcf.malformed_xml", {"line": str(root.sourceline or 1)}, file_loc))
        return _empty(aid, path, diagnostics)
    version = root.get("version")
    if version is None or not SUPPORTED_VERSION_RE.match(version):
        diagnostics.append(
            diagnostic(
                "bcf.unsupported_version", {"version": safe_arg(version) if version else "missing"}, file_loc
            )
        )

    citekeys: list[BcfCitekey] = []
    for section in root.iterfind("bcf:section", _NS):
        number = _int(section.get("number"))
        for ck in section.iterfind("bcf:citekey", _NS):
            key = _text(ck)
            if not key:
                continue
            citekeys.append(
                BcfCitekey(
                    section=number,
                    order=_int(ck.get("order")),
                    intorder=_int(ck.get("intorder"), 1),
                    key=key,
                    nocite=ck.get("nocite") == "1",
                    line=ck.sourceline or 1,
                )
            )

    datasources: list[BcfDataSource] = []
    for bibdata in root.iterfind("bcf:bibdata", _NS):
        number = _int(bibdata.get("section"))
        for ds in bibdata.iterfind("bcf:datasource", _NS):
            name = _text(ds)
            if name:
                datasources.append(
                    BcfDataSource(
                        section=number,
                        name=name,
                        type=ds.get("type") or "file",
                        datatype=ds.get("datatype") or "bibtex",
                        glob=ds.get("glob") == "true",
                    )
                )

    options: list[tuple[str, str, tuple[str, ...]]] = []
    for block in root.iterfind("bcf:options", _NS):
        if block.get("type") != "global":
            continue
        component = block.get("component") or ""
        for opt in block.iterfind("bcf:option", _NS):
            key_el = opt.find("bcf:key", _NS)
            if key_el is None:
                continue
            values = tuple(_text(v) for v in opt.iterfind("bcf:value", _NS))
            options.append((component, _text(key_el), values))

    templates = tuple(t.get("name") or "" for t in root.iterfind("bcf:sortingtemplate", _NS))
    datalists = tuple(
        (_int(d.get("section")), d.get("name") or "", d.get("sortingtemplatename") or "")
        for d in root.iterfind("bcf:datalist", _NS)
    )
    return BcfFile(
        artifact_id=aid,
        path=path,
        version=version,
        biblatex_version=root.get("bltxversion"),
        citekeys=tuple(citekeys),
        datasources=tuple(datasources),
        options=tuple(options),
        sorting_templates=templates,
        datalists=datalists,
        diagnostics=tuple(diagnostics),
    )
