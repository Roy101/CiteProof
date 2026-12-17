r"""biblatex ``.bbl`` reader (biber output, "biblatex bbl format version 3.x") -> BibRecords.

biber writes the processed database, not typeset text (research note 09 section 3.1)::

    % $ biblatex bbl format version 3.3 $
    \refsection{0}
      \datalist[entry]{nty/global//global/global/global}
        \entry{goedel2020}{inproceedings}{}{}
          \name{author}{3}{}{%
            {{hash=...}{%
               family={Gödel},
               familyi={G\bibinitperiod},
               given={Kurt},
               giveni={K\bibinitperiod}}}%
            ...}
          \list{publisher}{1}{%
            {Springer}%
          }
          \field{title}{On {B}ayesian Inference ...}
          \field{pages}{101\bibrangedash 115}
          \verb{doi}
          \verb 10.1007/978-3-030-00000-0_7
          \endverb
        \endentry
      \enddatalist
    \endrefsection

So the fields of a biblatex manuscript can be read exactly, with no TeX run. This module

* checks the format version (:data:`SUPPORTED_FORMAT_VERSIONS`); any other version, or a
  file without the version line, gives ``bbl.biblatex_version_unsupported`` and no records
  (the layout of other versions is not known, so nothing is guessed);
* reads ``\entry``/``\endentry`` blocks with a brace-aware scanner: ``\field``, ``\name``
  (family, given, prefix, suffix parts), ``\list``, ``\verb``/``\endverb``,
  ``\lverb``/``\endlverb``, ``\range``, ``\strng``, ``\true``/``\false`` flags, ``\keyw``;
  ``\missing{key}`` lines are collected as missing keys;
* keeps one record per (refsection, key): biber repeats an entry in every data list (one per
  sorting scheme) of a refsection;
* builds records with biblatex field names. Values are decoded with the ``field`` profile of
  ``.bib`` values plus the biber delimiter macros (``\bibrangedash`` -> an en dash,
  ``\bibnamedelima`` -> space), so a value equals the decoded value of the same field in the
  source ``.bib``. Verbatim fields (``doi``, ``url``, ``eprint``, ...) are kept verbatim.
  Name lists are written in BibTeX form (``von Last, Jr, First and ... and others``; a
  ``\true{moreauthor}`` flag is the ``and others`` marker); lists are joined with ``and``.
  biber's internal fields (hashes, sort and label helpers, ``*era`` markers, ``urlraw``) are
  not bibliographic data and are left out.

biber has already applied inheritance (``crossref``, ``xdata``), so the record fields are the
effective ones. Provenance is ``input`` (the values are read, not inferred). Never raises on
malformed input: an entry that cannot be read gives ``bbl.unparsed_item``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final

from citeproof.core.diagnostics import diagnostic
from citeproof.core.normalize.latex import VERBATIM, VERBATIM_FIELDS
from citeproof.core.normalize.text import nfc
from citeproof.formats.bbl.macros import (
    BblReadResult,
    BblSource,
    decode_biblatex_value,
    read_group,
    source_directives,
    strip_comments,
)
from citeproof.model.base import check_deterministic_text
from citeproof.model.enums import Confidence, ProvenanceKind, RecordSourceFormat
from citeproof.model.fields import Diagnostic, FieldValue, Provenance, Uncertainty
from citeproof.model.person import Person
from citeproof.model.record import BibRecord

__all__ = [
    "INTERNAL_FIELDS",
    "SUPPORTED_FORMAT_VERSIONS",
    "BiblatexBbl",
    "BiblatexEntry",
    "BiblatexName",
    "parse_biblatex_bbl",
    "read_biblatex_bbl",
]

#: biblatex bbl format versions with the layout read here (biblatex 3.x / biber 2.x).
SUPPORTED_FORMAT_VERSIONS: Final[tuple[str, ...]] = ("3.0", "3.1", "3.2", "3.3")

#: Fields biber computes for biblatex's own use; they are not bibliographic data.
INTERNAL_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "datelabelsource",
        "extraalpha",
        "extradate",
        "extradatescope",
        "extraname",
        "extratitle",
        "extratitleyear",
        "labelalpha",
        "labeldatesource",
        "labelday",
        "labelendday",
        "labelendmonth",
        "labelendyear",
        "labelmonth",
        "labelnamesource",
        "labelprefix",
        "labeltitlesource",
        "labelyear",
        "singletitle",
        "sortinit",
        "sortinithash",
        "uniqueprimaryauthor",
        "uniquetitle",
        "uniquework",
        "urlraw",
    }
)

_VERSION: Final = re.compile(r"biblatex bbl format version\s+([0-9][0-9.]*)")
_TOP: Final = re.compile(r"\\(refsection|entry|missing)(?![A-Za-z@])")
_COMMAND: Final = re.compile(r"\\([A-Za-z@]+)")
_PART: Final = re.compile(r"([A-Za-z]+)\s*=\s*\{")
_FIELD_NAME_OK: Final = re.compile(r"^[a-z][a-z0-9_\-]*$")
_TYPE_OK: Final = re.compile(r"^[a-z]+$")
_NAME_PARTS: Final = ("family", "given", "prefix", "suffix")
_ERA_SUFFIX: Final = "era"


@dataclass(frozen=True, slots=True)
class BiblatexName:
    """One name of a ``\\name`` list: raw LaTeX parts (``family``, ``given``, ``prefix``,
    ``suffix``; initials parts are dropped) and the raw meta group (``hash=...``)."""

    parts: tuple[tuple[str, str], ...]
    meta: str

    def part(self, name: str) -> str | None:
        return dict(self.parts).get(name)


@dataclass(frozen=True, slots=True)
class BiblatexEntry:
    """One ``\\entry`` block, values as raw LaTeX (decoding happens when records are built).

    ``start``/``end`` are code-point offsets of ``\\entry`` and of the end of
    ``\\endentry``."""

    refsection: str
    key: str
    entry_type: str
    options: str
    fields: tuple[tuple[str, str], ...]
    names: tuple[tuple[str, tuple[BiblatexName, ...]], ...]
    lists: tuple[tuple[str, tuple[str, ...]], ...]
    verbs: tuple[tuple[str, str], ...]
    flags: tuple[str, ...]
    keywords: tuple[str, ...]
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class BiblatexBbl:
    """Result of :func:`parse_biblatex_bbl`. ``problems`` are (code, args, offset)."""

    format_version: str | None
    supported: bool
    entries: tuple[BiblatexEntry, ...]
    missing_keys: tuple[str, ...]
    problems: tuple[tuple[str, tuple[tuple[str, str], ...], int], ...] = field(default=())


def _skip_blank(text: str, i: int, stop: int) -> int:
    """Skip white space and ``%`` comments."""
    while i < stop:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
        elif ch == "%":
            nl = text.find("\n", i, stop)
            i = stop if nl < 0 else nl + 1
        else:
            break
    return i


def _groups_in(blob: str) -> list[str]:
    """The consecutive top-level ``{...}`` groups of ``blob`` (blanks and comments between)."""
    out: list[str] = []
    i = _skip_blank(blob, 0, len(blob))
    while i < len(blob) and blob[i] == "{":
        group = read_group(blob, i)
        if group is None:
            break
        out.append(group[0])
        i = _skip_blank(blob, group[1], len(blob))
    return out


def _parse_parts(blob: str) -> tuple[tuple[str, str], ...]:
    parts: list[tuple[str, str]] = []
    i = 0
    while (m := _PART.search(blob, i)) is not None:
        group = read_group(blob, m.end() - 1)
        if group is None:
            break
        if m.group(1) in _NAME_PARTS:
            parts.append((m.group(1), group[0]))
        i = group[1]
    return tuple(parts)


def _parse_names(blob: str) -> tuple[BiblatexName, ...]:
    names: list[BiblatexName] = []
    for one in _groups_in(blob):
        inner = _groups_in(one)
        if len(inner) >= 2:
            names.append(BiblatexName(parts=_parse_parts(inner[1]), meta=inner[0]))
        elif len(inner) == 1:
            names.append(BiblatexName(parts=_parse_parts(inner[0]), meta=""))
    return tuple(names)


def _verbatim_lines(text: str, i: int, stop: int, command: str) -> tuple[list[str], int] | None:
    """Read ``\\<command> value`` lines up to ``\\end<command>``; returns the values and the
    index after the end marker."""
    values: list[str] = []
    prefix = "\\" + command
    end_marker = "\\end" + command
    while True:
        i = _skip_blank(text, i, stop)
        if text.startswith(end_marker, i):
            return values, i + len(end_marker)
        if not text.startswith(prefix, i) or text[i + len(prefix) : i + len(prefix) + 1] not in (
            " ",
            "\n",
            "",
        ):
            return None
        nl = text.find("\n", i, stop)
        line_end = stop if nl < 0 else nl
        values.append(text[i + len(prefix) : line_end].strip())
        i = line_end


class _EntryParser:
    def __init__(self, text: str, refsection: str, start: int) -> None:
        self.text = text
        self.refsection = refsection
        self.start = start
        self.fields: list[tuple[str, str]] = []
        self.names: list[tuple[str, tuple[BiblatexName, ...]]] = []
        self.lists: list[tuple[str, tuple[str, ...]]] = []
        self.verbs: list[tuple[str, str]] = []
        self.flags: list[str] = []
        self.keywords: list[str] = []

    def _groups(self, i: int, count: int) -> tuple[list[str], int] | None:
        out: list[str] = []
        for _ in range(count):
            group = read_group(self.text, i, comments=True)
            if group is None:
                return None
            out.append(group[0])
            i = group[1]
        return out, i

    def parse(self) -> tuple[BiblatexEntry | None, int, str | None]:
        """Returns (entry, index after the block, problem reason)."""
        text = self.text
        head = self._groups(self.start + len("\\entry"), 3)
        if head is None:
            return None, self.start + len("\\entry"), "malformed \\entry header"
        (key, entry_type, options), i = head
        rest = i
        while rest < len(text) and text[rest] in " \t":
            rest += 1
        if rest < len(text) and text[rest] == "{":
            extra = read_group(text, rest)
            if extra is not None:
                i = extra[1]
        while True:
            i = _skip_blank(text, i, len(text))
            m = _COMMAND.match(text, i)
            if m is None:
                return None, i, "unexpected text inside an entry"
            command = m.group(1)
            i = m.end()
            if command == "endentry":
                return self._entry(key, entry_type, options, i), i, None
            if command in ("entry", "endrefsection", "enddatalist", "refsection"):
                return None, m.start(), "missing \\endentry"
            step = self._command(command, i)
            if step is None:
                return None, i, f"malformed \\{command}"
            i = step

    def _command(self, command: str, i: int) -> int | None:
        text = self.text
        if command == "field":
            got = self._groups(i, 2)
            if got is None:
                return None
            self.fields.append((got[0][0].strip(), got[0][1]))
            return got[1]
        if command == "name":
            got = self._groups(i, 4)
            if got is None:
                return None
            role, _count, _opts, blob = got[0]
            self.names.append((role.strip(), _parse_names(strip_comments(blob))))
            return got[1]
        if command == "list":
            got = self._groups(i, 3)
            if got is None:
                return None
            name, _count, blob = got[0]
            self.lists.append((name.strip(), tuple(_groups_in(strip_comments(blob)))))
            return got[1]
        if command in ("verb", "lverb"):
            got = self._groups(i, 1)
            if got is None:
                return None
            name = got[0][0].strip()
            j = got[1]
            if command == "lverb":
                count = read_group(text, j)
                if count is not None and text[j : count[1]].strip().startswith("{"):
                    j = count[1]
            lines = _verbatim_lines(text, j, len(text), command)
            if lines is None:
                return None
            values, end = lines
            if command == "verb":
                self.verbs.append((name, "\n".join(values)))
            else:
                self.lists.append((name, tuple(values)))
            return end
        if command in ("true", "false"):
            got = self._groups(i, 1)
            if got is None:
                return None
            if command == "true":
                self.flags.append(got[0][0].strip())
            return got[1]
        if command == "keyw":
            got = self._groups(i, 1)
            if got is None:
                return None
            self.keywords.extend(k.strip() for k in got[0][0].split(",") if k.strip())
            return got[1]
        if command in ("strng", "range"):
            got = self._groups(i, 2)
            return None if got is None else got[1]
        # Other per-entry commands (\warn, \annotation, \inset, \xref, \set, ...) are not
        # bibliographic data; biber writes each on its own line.
        nl = text.find("\n", i)
        return len(text) if nl < 0 else nl + 1

    def _entry(self, key: str, entry_type: str, options: str, end: int) -> BiblatexEntry:
        return BiblatexEntry(
            refsection=self.refsection,
            key=key.strip(),
            entry_type=entry_type.strip(),
            options=options,
            fields=tuple(self.fields),
            names=tuple(self.names),
            lists=tuple(self.lists),
            verbs=tuple(self.verbs),
            flags=tuple(self.flags),
            keywords=tuple(self.keywords),
            start=self.start,
            end=end,
        )


def _in_comment(text: str, pos: int) -> bool:
    """Whether ``pos`` lies after an unescaped ``%`` on its line."""
    i = text.rfind("\n", 0, pos) + 1
    while i < pos:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            return True
        i += 1
    return False


def parse_biblatex_bbl(text: str) -> BiblatexBbl:
    """Parse biber output into raw entries (see the module docstring)."""
    version_m = _VERSION.search(text)
    version = version_m.group(1).rstrip(".") if version_m else None
    if version not in SUPPORTED_FORMAT_VERSIONS:
        return BiblatexBbl(format_version=version, supported=False, entries=(), missing_keys=())
    entries: list[BiblatexEntry] = []
    seen: set[tuple[str, str]] = set()
    missing: list[str] = []
    problems: list[tuple[str, tuple[tuple[str, str], ...], int]] = []
    refsection = "0"
    pos = 0
    while (m := _TOP.search(text, pos)) is not None:
        if _in_comment(text, m.start()):
            pos = m.end()
            continue
        kind = m.group(1)
        if kind == "refsection":
            group = read_group(text, m.end(), comments=True)
            if group is not None:
                refsection = group[0].strip()
                pos = group[1]
            else:
                pos = m.end()
            continue
        if kind == "missing":
            group = read_group(text, m.end(), comments=True)
            if group is not None and group[0].strip() and group[0].strip() not in missing:
                missing.append(group[0].strip())
            pos = m.end() if group is None else group[1]
            continue
        entry, after, reason = _EntryParser(text, refsection, m.start()).parse()
        pos = max(after, m.end())
        if entry is None:
            index = len(entries) + sum(1 for p in problems if p[0] == "bbl.unparsed_item") + 1
            problems.append(
                (
                    "bbl.unparsed_item",
                    (("index", str(index)), ("reason", reason or "malformed entry")),
                    m.start(),
                )
            )
            continue
        ident = (entry.refsection, entry.key)
        if ident in seen:
            continue
        seen.add(ident)
        entries.append(entry)
    return BiblatexBbl(
        format_version=version,
        supported=True,
        entries=tuple(entries),
        missing_keys=tuple(missing),
        problems=tuple(problems),
    )


# -- records ----------------------------------------------------------------------------------------


def _safe(value: str) -> str:
    try:
        return check_deterministic_text(value)
    except ValueError:
        return value.replace("/", "\u2215").replace("0x", "0\u00d7")


def _is_literal(family: str) -> bool:
    """``family={{World Health Organization}}``: a corporate name kept whole."""
    stripped = family.strip()
    group = read_group(stripped, 0) if stripped.startswith("{") else None
    return group is not None and group[1] == len(stripped)


@dataclass
class _Decoded:
    unknown: set[str] = field(default_factory=set)
    transforms: list[str] = field(default_factory=list)

    def text(self, latex: str) -> str:
        result = decode_biblatex_value(latex)
        self.unknown.update(result.unknown_macros)
        for t in result.transforms:
            if t not in self.transforms:
                self.transforms.append(t)
        return result.text


def _name_strings(name: BiblatexName, dec: _Decoded) -> tuple[str, str, Person] | None:
    """(raw BibTeX name, decoded BibTeX name, Person) for one biber name."""
    family = name.part("family")
    given = name.part("given")
    prefix = name.part("prefix")
    suffix = name.part("suffix")
    if family is None and given is None:
        return None
    if family is not None and given is None and prefix is None and suffix is None and _is_literal(family):
        raw = family.strip()
        literal = dec.text(raw)
        return raw, "{" + literal + "}", Person(raw=raw, literal=literal)
    family_t = dec.text(family) if family is not None else None
    given_t = dec.text(given) if given is not None else None
    prefix_t = dec.text(prefix) if prefix is not None else None
    suffix_t = dec.text(suffix) if suffix is not None else None

    def bibtex(fam: str | None, giv: str | None, pre: str | None, suf: str | None) -> str:
        last = " ".join(p for p in (pre, fam) if p)
        pieces = [last]
        if suf:
            pieces.append(suf)
        if giv:
            pieces.append(giv)
        return ", ".join(pieces)

    raw = bibtex(family, given, prefix, suffix)
    person = Person(
        raw=raw,
        given=given_t or None,
        von=prefix_t or None,
        family=family_t or None,
        suffix=suffix_t or None,
    )
    if person.family is None:
        # A name with only a given part (rare in biber output): keep it whole.
        literal = given_t or ""
        if not literal:
            return None
        person = Person(raw=raw, literal=literal)
    return raw, bibtex(family_t, given_t, prefix_t, suffix_t), person


def _record(entry: BiblatexEntry, ordinal: int, source: BblSource) -> BibRecord:
    location = source.location(entry.start, entry.end, logical=entry.key)
    fields: dict[str, FieldValue] = {}
    unknown_all: set[str] = set()
    persons: dict[str, tuple[Person, ...]] = {}

    def add(name: str, raw: str, value: str, dec: _Decoded | None) -> None:
        name = name.lower()
        if not _FIELD_NAME_OK.match(name) or name in fields:
            return
        unknown = sorted(dec.unknown) if dec is not None else []
        unknown_all.update(unknown)
        transforms = tuple(dec.transforms) if dec is not None else (VERBATIM,)
        uncertainty = (
            Uncertainty(confidence=Confidence.MEDIUM, reasons=("unknown_macro_dropped",))
            if unknown
            else Uncertainty()
        )
        fields[name] = FieldValue(
            name=name,
            raw_name=name,
            raw=raw,
            value=value,
            provenance=Provenance(kind=ProvenanceKind.INPUT, location=location, transforms=transforms),
            uncertainty=uncertainty,
        )

    flags = set(entry.flags)
    for role, names in entry.names:
        dec = _Decoded()
        raws: list[str] = []
        values: list[str] = []
        people: list[Person] = []
        for person_name in names:
            got = _name_strings(person_name, dec)
            if got is None:
                continue
            raws.append(got[0])
            values.append(got[1])
            people.append(got[2])
        if f"more{role.lower()}" in flags:
            raws.append("others")
            values.append("others")
            people.append(Person(raw="others", is_others=True))
        if values:
            add(role, " and ".join(raws), " and ".join(values), dec)
            persons[role.lower()] = tuple(people)
    for name, raw in entry.fields:
        lowered = name.lower()
        if lowered in INTERNAL_FIELDS or (lowered.endswith(_ERA_SUFFIX) and lowered != _ERA_SUFFIX):
            continue
        if lowered in VERBATIM_FIELDS:
            add(lowered, raw, nfc(raw).strip(), None)
            continue
        dec = _Decoded()
        add(lowered, raw, dec.text(raw), dec)
    for name, items in entry.lists:
        lowered = name.lower()
        if lowered in VERBATIM_FIELDS:
            add(lowered, " and ".join(items), " and ".join(nfc(i).strip() for i in items), None)
            continue
        dec = _Decoded()
        add(lowered, " and ".join(items), " and ".join(dec.text(i) for i in items), dec)
    for name, value in entry.verbs:
        lowered = name.lower()
        if lowered in INTERNAL_FIELDS:
            continue
        add(lowered, value, nfc(value).strip(), None)
    if entry.keywords:
        joined = ", ".join(entry.keywords)
        dec = _Decoded()
        add("keywords", ",".join(entry.keywords), dec.text(joined), dec)

    diagnostics: list[Diagnostic] = [
        diagnostic("bbl.unknown_macro", {"macro": _safe("\\" + m), "key": _safe(entry.key)}, location)
        for m in sorted(unknown_all)
    ]
    entry_type = entry.entry_type.lower()
    if not _TYPE_OK.match(entry_type):
        entry_type = "misc"
    record_uncertainty = (
        Uncertainty(confidence=Confidence.MEDIUM, reasons=("unknown_macro_dropped",))
        if unknown_all
        else Uncertainty()
    )
    return BibRecord(
        record_id=f"{source.artifact_id[:16]}:{ordinal}",
        artifact_id=source.artifact_id,
        ordinal=ordinal,
        source_format=RecordSourceFormat.BIBLATEX_BBL_ENTRY,
        key=entry.key,
        entry_type=entry_type,
        original_entry_type=entry.entry_type,
        fields={name: fields[name] for name in sorted(fields)},
        authors=persons.get("author", ()),
        editors=persons.get("editor", ()),
        raw_text=source.text[entry.start : entry.end],
        location=location,
        uncertainty=record_uncertainty,
        diagnostics=tuple(diagnostics),
    )


def read_biblatex_bbl(
    data: bytes, *, artifact_id: str | None = None, path: str | None = None
) -> BblReadResult:
    """Read a biber-generated ``.bbl`` file into records (see the module docstring)."""
    source = BblSource(data, artifact_id=artifact_id, path=path)
    parsed = parse_biblatex_bbl(source.text)
    diagnostics = list(source.diagnostics)
    if not parsed.supported:
        diagnostics.append(
            diagnostic(
                "bbl.biblatex_version_unsupported",
                {
                    "version": _safe(parsed.format_version or "(missing)"),
                    "supported": ", ".join(SUPPORTED_FORMAT_VERSIONS),
                },
                source.file_location(),
            )
        )
    for code, args, offset in parsed.problems:
        diagnostics.append(diagnostic(code, dict(args), source.location(offset, offset)))
    records = tuple(_record(entry, n, source) for n, entry in enumerate(parsed.entries))
    directives = source_directives(
        source, [(entry.start, rec.record_id) for entry, rec in zip(parsed.entries, records, strict=True)]
    )
    return BblReadResult(
        backend="biber",
        records=records,
        diagnostics=tuple(diagnostics),
        directives=directives,
        encoding=source.encoding,
        text=source.text,
        format_version=parsed.format_version,
        missing_keys=parsed.missing_keys,
    )
