"""crossref/xdata inheritance (bibtex and biber semantics) -> ``BibRecord.inherited``.

Inherited values carry provenance kind ``inherited`` with ``Provenance.inherited_from`` set to
the record id of the entry where the value is physically written (for a chain of biber
crossrefs, the farthest ancestor that holds it), so a correction can target that entry
(``FieldDiff.target_record_id``). Own fields always win; the writer never materializes parent
fields into children. bibtex's ``min-crossrefs`` behaviour (a parent cross-referenced often
enough is listed on its own) is reported by :func:`min_crossrefs_parents`, never applied.

Parents (:func:`parse_parents`)
    ``crossref`` and ``xref`` name one key, ``xdata`` a comma-separated list. Every reference
    becomes a :class:`ParentRef` in field order (``xdata`` keys in list order, then
    ``crossref``, then ``xref``); ``record_id`` is ``None`` when no entry has that key, and the
    child gets a ``bib.crossref_missing`` (``crossref``/``xref``) or ``bib.xdata_missing``
    diagnostic. Keys are compared case-insensitively for bibtex and exactly for biber
    (ARCHITECTURE.md section 21, ``KeyComparison``); with duplicate keys the first entry wins
    (both backends ignore later duplicates).

bibtex semantics (``backend="bibtex"``; Patashnik, *BibTeXing*, 1988, section 4)
    Only ``crossref`` inherits. A field missing in the child is taken from the parent's OWN
    field of the same name; nested cross-references are not followed and no field is renamed
    (this is why btxdoc asks for a ``booktitle`` in the ``@proceedings`` entry). ``xdata`` and
    ``xref`` are plain fields for bibtex: they are still listed in ``parents`` (a dangling key is
    a CP-SYN-007 finding) but never inherit.

biber semantics (``backend="biber"``; biblatex manual, section 3.13.6 and appendix B)
    * ``xdata``: every field of each referenced ``@xdata`` entry (resolved recursively) is
      inherited as is; the first listed container wins, own fields win.
    * ``crossref``: the parent's effective fields (own and inherited, so chains work) are
      inherited according to :data:`BIBER_INHERITANCE`: an explicit mapping for the
      (parent type, child type) pair renames a field (``title`` -> ``booktitle`` for
      ``@inproceedings`` <- ``@proceedings``) or suppresses it, the fields in
      :data:`BIBER_NO_INHERIT` are never inherited, and every other field is inherited
      unchanged (``\\DefaultInheritance{all=true, override=false}``). Explicit mappings are
      applied before the identity copies, so a mapped ``booktitle`` wins over the parent's own
      ``booktitle``. Entry type aliases are resolved first (:data:`BIBER_TYPE_ALIASES`).
    * ``xref``: a reference only; nothing is inherited.
    * Own fields win over ``xdata`` fields, which win over ``crossref`` fields.
    * Cycles: every reference edge inside a strongly connected component of the
      crossref/xdata graph is not followed, and each record on a cycle gets one
      ``bib.crossref_cycle`` diagnostic. The decision is a property of the graph, independent
      of the order in which the records are given.

All functions are pure; the transform id :data:`INHERIT` is appended to the inherited value's
``Provenance.transforms``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

from citeproof.core.diagnostics import diagnostic
from citeproof.model.base import check_deterministic_text
from citeproof.model.enums import ParentKind, ProvenanceKind, RecordSourceFormat
from citeproof.model.fields import FieldValue, Provenance
from citeproof.model.record import BibRecord, ParentRef

__all__ = [
    "BIBER_INHERITANCE",
    "BIBER_NO_INHERIT",
    "BIBER_TYPE_ALIASES",
    "BIBTEX_NO_INHERIT",
    "INHERIT",
    "INHERITANCE_DIAGNOSTIC_CODES",
    "PARENT_FIELDS",
    "TRANSFORM_IDS",
    "Backend",
    "InheritanceRule",
    "canonical_type",
    "crossref_counts",
    "default_backend",
    "field_mapping",
    "inherit_from",
    "min_crossrefs_parents",
    "parse_parents",
    "resolve_inheritance",
]

Backend = Literal["bibtex", "biber"]

#: Transform id recorded on every inherited value.
INHERIT: Final = "normalize.inherit@1"
TRANSFORM_IDS: Final[tuple[str, ...]] = (INHERIT,)

#: Diagnostic codes this module emits (re-running inheritance replaces them).
INHERITANCE_DIAGNOSTIC_CODES: Final[frozenset[str]] = frozenset(
    {"bib.crossref_cycle", "bib.crossref_missing", "bib.xdata_missing"}
)

#: Fields that name parent entries, in the order their references are listed.
PARENT_FIELDS: Final[tuple[tuple[str, ParentKind], ...]] = (
    ("xdata", ParentKind.XDATA),
    ("crossref", ParentKind.CROSSREF),
    ("xref", ParentKind.XREF),
)

#: Source formats whose entries carry crossref/xdata/xref fields.
_BIB_FORMATS: Final = frozenset({RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY})

#: bibtex never copies the parent's own ``crossref`` field.
BIBTEX_NO_INHERIT: Final[frozenset[str]] = frozenset({"crossref"})

#: biblatex appendix B, the ``* -> *`` row (``\\noinherit``): never inherited through crossref.
BIBER_NO_INHERIT: Final[frozenset[str]] = frozenset(
    {
        "crossref",
        "entryset",
        "entrysubtype",
        "execute",
        "ids",
        "label",
        "options",
        "presort",
        "related",
        "relatedoptions",
        "relatedstring",
        "relatedtype",
        "shorthand",
        "shorthandintro",
        "sortkey",
        "xdata",
        "xref",
    }
)

#: Fields of an ``@xdata`` container that are never copied (the references themselves).
_XDATA_NO_INHERIT: Final[frozenset[str]] = frozenset({"crossref", "ids", "xdata", "xref"})

#: biblatex type aliases resolved by biber before inheritance (biblatex manual 2.1.2).
BIBER_TYPE_ALIASES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "conference": "inproceedings",
        "electronic": "online",
        "mastersthesis": "thesis",
        "phdthesis": "thesis",
        "techreport": "report",
        "www": "online",
    }
)


@dataclass(frozen=True, slots=True)
class InheritanceRule:
    """One row of biblatex appendix B: for parents of a type in ``sources`` and children of a
    type in ``targets``, each ``(source field, target fields)`` pair renames (one or more
    targets) or suppresses (no target) a field."""

    sources: tuple[str, ...]
    targets: tuple[str, ...]
    fields: tuple[tuple[str, tuple[str, ...]], ...]


def _titles(prefix: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return (
        ("title", (f"{prefix}title",)),
        ("subtitle", (f"{prefix}subtitle",)),
        ("titleaddon", (f"{prefix}titleaddon",)),
        ("shorttitle", ()),
        ("sorttitle", ()),
        ("indextitle", ()),
        ("indexsorttitle", ()),
    )


#: biblatex manual appendix B ("Default Inheritance Setup"), in the manual's order.
BIBER_INHERITANCE: Final[tuple[InheritanceRule, ...]] = (
    InheritanceRule(
        ("mvbook", "book"),
        ("inbook", "bookinbook", "suppbook"),
        (("author", ("author", "bookauthor")),),
    ),
    InheritanceRule(("mvbook",), ("book", "inbook", "bookinbook", "suppbook"), _titles("main")),
    InheritanceRule(
        ("mvcollection", "mvreference"),
        ("collection", "reference", "incollection", "inreference", "suppcollection"),
        _titles("main"),
    ),
    InheritanceRule(("mvproceedings",), ("proceedings", "inproceedings"), _titles("main")),
    InheritanceRule(("book",), ("inbook", "bookinbook", "suppbook"), _titles("book")),
    InheritanceRule(
        ("collection", "reference"), ("incollection", "inreference", "suppcollection"), _titles("book")
    ),
    InheritanceRule(("proceedings",), ("inproceedings",), _titles("book")),
    InheritanceRule(
        ("periodical",),
        ("article", "suppperiodical"),
        (
            ("title", ("journaltitle",)),
            ("subtitle", ("journalsubtitle",)),
            ("shorttitle", ()),
            ("sorttitle", ()),
            ("indextitle", ()),
            ("indexsorttitle", ()),
        ),
    ),
)


def default_backend(record: BibRecord) -> Backend:
    """``biber`` for biblatex entries, else ``bibtex`` (used when no backend is detected)."""
    return "biber" if record.source_format is RecordSourceFormat.BIBLATEX_ENTRY else "bibtex"


def canonical_type(entry_type: str, backend: Backend) -> str:
    """The entry type after biber's alias resolution (``conference`` -> ``inproceedings``);
    bibtex has no aliases."""
    lowered = entry_type.lower()
    if backend == "biber":
        return BIBER_TYPE_ALIASES.get(lowered, lowered)
    return lowered


def field_mapping(parent_type: str, child_type: str, backend: Backend) -> dict[str, tuple[str, ...]]:
    """Explicit crossref field mappings for a (parent type, child type) pair: source field ->
    target fields (empty = not inherited). Fields not listed are inherited unchanged unless
    they are in the backend's no-inherit set. bibtex has no mappings."""
    if backend == "bibtex":
        return {}
    parent = canonical_type(parent_type, backend)
    child = canonical_type(child_type, backend)
    mapping: dict[str, tuple[str, ...]] = {}
    for rule in BIBER_INHERITANCE:
        if parent in rule.sources and child in rule.targets:
            for source, targets in rule.fields:
                merged = list(mapping.get(source, ()))
                merged.extend(t for t in targets if t not in merged)
                mapping[source] = tuple(merged)
    return mapping


def _inherited_copy(fv: FieldValue, target: str, origin: str) -> FieldValue:
    transforms = fv.provenance.transforms
    if INHERIT not in transforms:
        transforms = (*transforms, INHERIT)
    return FieldValue(
        name=target,
        raw_name=fv.raw_name if target == fv.name else None,
        raw=fv.raw,
        value=fv.value,
        provenance=Provenance(
            kind=ProvenanceKind.INHERITED,
            location=fv.provenance.location,
            evidence=fv.provenance.evidence,
            transforms=transforms,
            rule_ids=fv.provenance.rule_ids,
            inherited_from=origin,
        ),
        uncertainty=fv.uncertainty,
        delimiter=fv.delimiter,
        macro_refs=fv.macro_refs,
    )


def _origin(fv: FieldValue, holder_id: str) -> str:
    return fv.provenance.inherited_from if fv.provenance.inherited_from is not None else holder_id


def inherit_from(
    parent_fields: Mapping[str, FieldValue],
    parent_record_id: str,
    parent_type: str,
    child_type: str,
    *,
    taken: Iterable[str],
    backend: Backend,
    kind: ParentKind = ParentKind.CROSSREF,
) -> dict[str, FieldValue]:
    """The values a child inherits from one parent, given the field names the child already
    has (``taken``: its own fields and values inherited from earlier parents).

    ``parent_fields`` are the parent's fields to consider: its own fields for bibtex, its
    effective fields for biber. Values already inherited by the parent keep their origin in
    ``inherited_from``."""
    taken_set = set(taken)
    out: dict[str, FieldValue] = {}

    def put(target: str, fv: FieldValue) -> None:
        if target in taken_set or target in out:
            return
        out[target] = _inherited_copy(fv, target, _origin(fv, parent_record_id))

    if kind is ParentKind.XREF:
        return out
    if kind is ParentKind.XDATA:
        if backend != "biber":
            return out
        for name in sorted(parent_fields):
            if name not in _XDATA_NO_INHERIT:
                put(name, parent_fields[name])
        return out
    excluded = BIBER_NO_INHERIT if backend == "biber" else BIBTEX_NO_INHERIT
    mapping = field_mapping(parent_type, child_type, backend)
    for source in sorted(mapping):
        if source in parent_fields:
            for target in mapping[source]:
                put(target, parent_fields[source])
    for name in sorted(parent_fields):
        if name in mapping or name in excluded:
            continue
        put(name, parent_fields[name])
    return out


# -- parents -------------------------------------------------------------------------------------


def _reference_keys(field: str, value: str) -> tuple[str, ...]:
    keys = [k.strip() for k in value.split(",")] if field == "xdata" else [value.strip()]
    seen: list[str] = []
    for key in keys:
        if key and key not in seen:
            seen.append(key)
    return tuple(seen)


def _field_text(fv: FieldValue) -> str | None:
    if fv.value is not None:
        return fv.value
    return None


def parse_parents(record: BibRecord) -> tuple[ParentRef, ...]:
    """The unresolved parent references of one entry (``record_id`` is ``None``), in the order
    of :data:`PARENT_FIELDS`. A reference field whose value could not be decoded (undefined
    macro) yields no reference."""
    refs: list[ParentRef] = []
    for field, kind in PARENT_FIELDS:
        fv = record.fields.get(field)
        if fv is None:
            continue
        text = _field_text(fv)
        if text is None:
            continue
        refs.extend(ParentRef(kind=kind, key=key) for key in _reference_keys(field, text))
    return tuple(refs)


# -- resolution ----------------------------------------------------------------------------------


def _lookup_key(key: str, backend: Backend) -> str:
    return key.casefold() if backend == "bibtex" else key


_DIVISION_SLASH: Final = chr(0x2215)
_TIMES: Final = chr(0x00D7)


def _safe(value: str) -> str:
    try:
        return check_deterministic_text(value)
    except ValueError:
        return value.replace("/", _DIVISION_SLASH).replace("0x", "0" + _TIMES)


def _strongly_connected(nodes: Sequence[int], edges: Mapping[int, Sequence[int]]) -> dict[int, int]:
    """Tarjan's algorithm (iterative): node -> component id."""
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    on_stack: set[int] = set()
    stack: list[int] = []
    comp: dict[int, int] = {}
    counter = 0
    for root in nodes:
        if root in index:
            continue
        work: list[tuple[int, int]] = [(root, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            succ = edges.get(node, ())
            if i < len(succ):
                work.append((node, i + 1))
                nxt = succ[i]
                if nxt not in index:
                    work.append((nxt, 0))
                elif nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
                continue
            if low[node] == index[node]:
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    comp[member] = node
                    if member == node:
                        break
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return comp


def _cycle_path(start: int, edges: Mapping[int, Sequence[int]], members: set[int]) -> list[int]:
    """Shortest path start -> ... -> start inside one component (breadth-first, deterministic)."""
    prev: dict[int, int] = {}
    frontier = [start]
    seen = {start}
    while frontier:
        nxt_frontier: list[int] = []
        for node in frontier:
            for nxt in edges.get(node, ()):
                if nxt not in members:
                    continue
                if nxt == start:
                    path = [node]
                    while path[-1] != start:
                        path.append(prev[path[-1]])
                    path.reverse()
                    return [*path, start]
                if nxt not in seen:
                    seen.add(nxt)
                    prev[nxt] = node
                    nxt_frontier.append(nxt)
        frontier = nxt_frontier
    return [start, start]  # pragma: no cover - start is on a cycle by construction


def resolve_inheritance(
    records: Sequence[BibRecord], *, backend: Backend | None = None
) -> tuple[BibRecord, ...]:
    """Fill ``parents`` and ``inherited`` of every ``.bib`` entry in ``records``.

    ``records`` are all entries visible to one bibliography run, in database order (the order
    of ``\\bibliography{a,b}`` and the file order within each artifact): a parent key may live
    in another artifact. ``backend`` selects the semantics (module docstring); ``None`` uses
    :func:`default_backend` per record. Records of other source formats are returned unchanged.
    Own fields are never changed; ``inherited`` and the parent diagnostics are recomputed, so
    the function is idempotent."""
    n = len(records)
    backends: list[Backend] = [backend or default_backend(r) for r in records]
    first_by_key: dict[tuple[Backend, str], int] = {}
    for i, rec in enumerate(records):
        if rec.source_format in _BIB_FORMATS and rec.key is not None:
            for b in ("bibtex", "biber"):
                first_by_key.setdefault((b, _lookup_key(rec.key, b)), i)

    parents: list[list[tuple[ParentRef, int | None]]] = []
    for i, rec in enumerate(records):
        resolved: list[tuple[ParentRef, int | None]] = []
        if rec.source_format in _BIB_FORMATS:
            for ref in parse_parents(rec):
                target = first_by_key.get((backends[i], _lookup_key(ref.key, backends[i])))
                parent_id = records[target].record_id if target is not None else None
                resolved.append((ref.model_copy(update={"record_id": parent_id}), target))
        parents.append(resolved)

    # Inheritance edges child -> parent (bibtex: crossref only and never followed further).
    edges: dict[int, list[int]] = {}
    for i in range(n):
        for ref, target in parents[i]:
            if target is None or ref.kind is ParentKind.XREF:
                continue
            if backends[i] == "bibtex" and ref.kind is not ParentKind.CROSSREF:
                continue
            edges.setdefault(i, []).append(target)

    chained = [i for i in range(n) if backends[i] == "biber"]
    chain_edges = {i: edges.get(i, []) for i in chained}
    comp = _strongly_connected(chained, chain_edges)
    members_of: dict[int, set[int]] = {}
    for node, c in comp.items():
        members_of.setdefault(c, set()).add(node)
    cyclic: set[int] = set()
    for i in chained:
        members = members_of[comp[i]]
        if len(members) > 1 or i in chain_edges.get(i, []):
            cyclic.add(i)

    def follows(i: int, target: int) -> bool:
        return not (
            backends[i] == "biber" and i in cyclic and target in cyclic and comp.get(target) == comp[i]
        )

    # Topological processing (parents before children) for biber chains.
    order: list[int] = []
    state: dict[int, int] = {}
    for root in range(n):
        if root in state:
            continue
        work: list[tuple[int, int]] = [(root, 0)]
        while work:
            node, i = work.pop()
            if i == 0:
                if node in state:
                    continue
                state[node] = 1
            succ = [t for t in edges.get(node, []) if backends[node] == "biber" and follows(node, t)]
            if i < len(succ):
                work.append((node, i + 1))
                if succ[i] not in state:
                    work.append((succ[i], 0))
                continue
            state[node] = 2
            order.append(node)

    out: list[BibRecord] = list(records)
    for i in order:
        rec = records[i]
        if rec.source_format not in _BIB_FORMATS:
            continue
        b = backends[i]
        inherited: dict[str, FieldValue] = {}
        refs = parents[i]
        for ref, target in sorted(refs, key=lambda rt: 0 if rt[0].kind is ParentKind.XDATA else 1):
            if target is None or not follows(i, target):
                continue
            if b == "bibtex" and ref.kind is not ParentKind.CROSSREF:
                continue
            parent = out[target]
            source = parent.effective_fields() if b == "biber" else dict(records[target].fields)
            inherited.update(
                inherit_from(
                    source,
                    parent.record_id,
                    parent.entry_type,
                    rec.entry_type,
                    taken=(*rec.fields, *inherited),
                    backend=b,
                    kind=ref.kind,
                )
            )
        diags = [d for d in rec.diagnostics if d.code not in INHERITANCE_DIAGNOSTIC_CODES]
        key = _safe(rec.key or "")
        for ref, target in refs:
            if target is None:
                code = "bib.xdata_missing" if ref.kind is ParentKind.XDATA else "bib.crossref_missing"
                diags.append(diagnostic(code, {"key": key, "parent": _safe(ref.key)}, rec.location))
        if i in cyclic:
            members = members_of[comp[i]]
            path = _cycle_path(i, chain_edges, members)
            cycle = " -> ".join(records[p].key or "" for p in path)
            diags.append(diagnostic("bib.crossref_cycle", {"key": key, "cycle": _safe(cycle)}, rec.location))
        out[i] = rec.model_copy(
            update={
                "parents": tuple(ref for ref, _ in refs),
                "inherited": {name: inherited[name] for name in sorted(inherited)},
                "diagnostics": tuple(diags),
            }
        )
    return tuple(out)


# -- bibtex min-crossrefs (reported, never applied) -------------------------------------------


def crossref_counts(records: Iterable[BibRecord]) -> dict[str, int]:
    """Number of entries whose ``crossref`` resolves to each parent record id (sorted ids)."""
    counts: dict[str, int] = {}
    for rec in records:
        for ref in rec.parents:
            if ref.kind is ParentKind.CROSSREF and ref.record_id is not None:
                counts[ref.record_id] = counts.get(ref.record_id, 0) + 1
    return {k: counts[k] for k in sorted(counts)}


def min_crossrefs_parents(records: Iterable[BibRecord], min_crossrefs: int = 2) -> tuple[str, ...]:
    """Record ids of parents that bibtex would add to the reference list on their own because
    at least ``min_crossrefs`` entries cross-reference them (bibtex's ``-min-crossrefs``,
    default 2). Reported only; CiteProof never changes the bibliography because of it."""
    if min_crossrefs < 1:
        raise ValueError("min_crossrefs must be at least 1")
    return tuple(rid for rid, count in crossref_counts(records).items() if count >= min_crossrefs)
