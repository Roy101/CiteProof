"""Citation-key migration map, identical-key renames and ``.bib``-internal key references
(research note 11 section 5.3; ARCHITECTURE.md section 23 step 6).

* :func:`group_migrations`: one :class:`KeyMigration` per non-canonical member whose key
  differs from the canonical key under the backend's :data:`KeyComparison` (bibtex compares
  keys case-insensitively, biber exactly). Members whose key equals the canonical key (the
  same key written twice) need no migration.
* :func:`ambiguous_keys`: keys carried by records of more than one group, or by a group member
  and a record outside the group. A migration from or to such a key would be ambiguous until
  the key is renamed, so it is left out of the map.
* :func:`flatten`: chains are flattened (``A -> B``, ``B -> C`` gives ``A -> C``, the group of
  the final target) and a cycle raises :class:`MigrationCycleError`.
* :func:`build_map`: the exported :class:`KeyMigrationMap`, sorted by normalized ``from`` key.
* :func:`key_renames`: identical keys on different publications. The first record keeps the
  key; every later record gets a :class:`KeyRename` to ``<key>_<n>`` with the smallest
  ``n >= 2`` not used by any other key.
* :func:`internal_references`: the ``.bib`` fields that name a migrated key (``crossref``,
  ``xref``, ``xdata``, ``related``, ``set``, ``ids``) with the rewritten value, so a writer
  keeps the file consistent when entries are merged.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.model.duplicates import (
    DuplicateGroup,
    KeyComparison,
    KeyMigration,
    KeyMigrationMap,
    KeyRename,
    normalize_key,
)
from citeproof.model.enums import DuplicateClass
from citeproof.model.evidence import EvidenceRef
from citeproof.model.record import BibRecord, record_sort_key

__all__ = [
    "REFERENCE_FIELDS",
    "InternalReference",
    "MigrationCycleError",
    "ambiguous_keys",
    "build_map",
    "flatten",
    "group_migrations",
    "internal_references",
    "key_renames",
]

#: ``.bib`` fields whose values are citation keys (comma-separated lists for ``related``,
#: ``set``, ``ids`` and ``xdata``).
REFERENCE_FIELDS: Final[tuple[str, ...]] = ("crossref", "ids", "related", "set", "xdata", "xref")
_SPLIT: Final = re.compile(r"(\s*,\s*)")


class MigrationCycleError(ValueError):
    """The migrations contain a cycle (``A -> B -> A``)."""


def group_migrations(
    group: DuplicateGroup,
    mode: KeyComparison,
    *,
    excluded: Iterable[str] = (),
    evidence: Sequence[EvidenceRef] = (),
) -> tuple[KeyMigration, ...]:
    """Migrations of one group's non-canonical members to the canonical key. Keys in
    ``excluded`` (normalized) are skipped on either side."""
    skip = set(excluded)
    canonical = next(m for m in group.members if m.record_id == group.canonical_record_id)
    if canonical.key is None or normalize_key(canonical.key, mode) in skip:
        return ()
    target = normalize_key(canonical.key, mode)
    out: list[KeyMigration] = []
    seen: set[str] = set()
    for m in group.members:
        if m.record_id == group.canonical_record_id or m.key is None:
            continue
        src = normalize_key(m.key, mode)
        if src == target or src in skip or src in seen:
            continue
        seen.add(src)
        out.append(
            KeyMigration.model_validate(
                {
                    "from": m.key,
                    "to": canonical.key,
                    "from_record_id": m.record_id,
                    "group_id": group.group_id,
                    "class": group.cls,
                    "key_comparison": mode,
                    "evidence": tuple(evidence),
                }
            )
        )
    return tuple(out)


def ambiguous_keys(
    groups: Sequence[DuplicateGroup], records: Sequence[BibRecord], mode: KeyComparison
) -> tuple[str, ...]:
    """Normalized keys held by records that are not all in one group, sorted."""
    group_of = {m.record_id: g.group_id for g in groups for m in g.members}
    owners: dict[str, set[str]] = {}
    for r in records:
        if r.key is None:
            continue
        owners.setdefault(normalize_key(r.key, mode), set()).add(
            group_of.get(r.record_id, "record:" + r.record_id)
        )
    return tuple(sorted(k for k, v in owners.items() if len(v) > 1))


def flatten(migrations: Sequence[KeyMigration]) -> tuple[KeyMigration, ...]:
    """Follow chains to their final target; raise :class:`MigrationCycleError` on a cycle and
    :class:`ValueError` when a key migrates to two different targets."""
    if not migrations:
        return ()
    mode = migrations[0].key_comparison
    by_from: dict[str, KeyMigration] = {}
    for m in migrations:
        src = normalize_key(m.from_key, mode)
        prev = by_from.get(src)
        if prev is not None and normalize_key(prev.to_key, mode) != normalize_key(m.to_key, mode):
            raise ValueError(f"key {m.from_key!r} migrates to two different keys")
        if prev is None:
            by_from[src] = m
    out: list[KeyMigration] = []
    for src in sorted(by_from):
        m = by_from[src]
        final = m
        visited = {src}
        while (nxt := by_from.get(normalize_key(final.to_key, mode))) is not None:
            if normalize_key(nxt.from_key, mode) in visited or normalize_key(nxt.to_key, mode) in visited:
                raise MigrationCycleError(f"key migration cycle through {m.from_key!r}")
            visited.add(normalize_key(nxt.from_key, mode))
            final = nxt
        if final is m:
            out.append(m)
        else:
            out.append(
                KeyMigration.model_validate(
                    {
                        "from": m.from_key,
                        "to": final.to_key,
                        "from_record_id": m.from_record_id,
                        "group_id": final.group_id,
                        "class": DuplicateClass.PROBABLE
                        if DuplicateClass.PROBABLE in (m.cls, final.cls)
                        else DuplicateClass.CONFIRMED,
                        "key_comparison": mode,
                        "evidence": tuple(sorted({*m.evidence, *final.evidence}, key=_ref_key)),
                    }
                )
            )
    return tuple(out)


def _ref_key(r: EvidenceRef) -> tuple[str, str, tuple[str, ...]]:
    return (r.evidence_id, r.provider, r.json_paths)


def build_map(
    migrations: Sequence[KeyMigration],
    *,
    tool_version: str,
    config_hash: str,
    snapshot_id: str | None,
    mode: KeyComparison,
) -> KeyMigrationMap | None:
    """The exported map (``None`` when there is nothing to migrate)."""
    flat = flatten(migrations)
    if not flat:
        return None
    ordered = tuple(sorted(flat, key=lambda m: normalize_key(m.from_key, mode)))
    return KeyMigrationMap(
        tool_version=tool_version,
        config_hash=config_hash,
        snapshot_id=snapshot_id,
        key_comparison=mode,
        migrations=ordered,
    )


def key_renames(
    records: Sequence[BibRecord],
    same_publication: Mapping[tuple[str, str], bool],
    mode: KeyComparison,
) -> tuple[KeyRename, ...]:
    """Renames for identical keys on different publications.

    ``records`` are in input order; ``same_publication[(a, b)]`` (``a < b`` by record id) says
    whether two records with the same key were found to be the same publication. A record
    keeps its key when it is the same publication as an earlier holder of the key.
    """
    used = {normalize_key(r.key, mode) for r in records if r.key}
    holders: dict[str, list[BibRecord]] = {}
    for r in records:
        if r.key:
            holders.setdefault(normalize_key(r.key, mode), []).append(r)
    renames: list[KeyRename] = []
    for norm in sorted(holders):
        group = holders[norm]
        kept: list[BibRecord] = []
        for r in group:
            same = any(same_publication.get(_pair(r.record_id, k.record_id), False) for k in kept)
            if not kept or same:
                kept.append(r)
                continue
            assert r.key is not None
            n = 2
            while normalize_key(f"{r.key}_{n}", mode) in used:
                n += 1
            new_key = f"{r.key}_{n}"
            used.add(normalize_key(new_key, mode))
            renames.append(
                KeyRename(record_id=r.record_id, from_key=r.key, to_key=new_key, key_comparison=mode)
            )
    return tuple(sorted(renames, key=lambda k: record_sort_key(k.record_id)))


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


@dataclass(frozen=True, slots=True)
class InternalReference:
    """A ``.bib`` field naming a migrated key: ``before`` and ``after`` are the field's value
    text (without delimiters) before and after rewriting the keys."""

    record_id: str
    key: str | None
    field: str
    before: str
    after: str


def internal_references(
    records: Sequence[BibRecord], migration_map: KeyMigrationMap | None
) -> tuple[InternalReference, ...]:
    """Every key-reference field that names a ``from`` key of the map, with its rewritten value
    (separators and spacing kept), sorted by record and field."""
    if migration_map is None:
        return ()
    mode = migration_map.key_comparison
    target = {normalize_key(m.from_key, mode): m.to_key for m in migration_map.migrations}
    out: list[InternalReference] = []
    for r in records:
        for name in REFERENCE_FIELDS:
            fv = r.fields.get(name)
            if fv is None or fv.value is None:
                continue
            parts = _SPLIT.split(fv.value)
            changed = False
            for i in range(0, len(parts), 2):
                token = parts[i]
                stripped = token.strip()
                new = target.get(normalize_key(stripped, mode)) if stripped else None
                if new is not None:
                    parts[i] = token.replace(stripped, new, 1)
                    changed = True
            if changed:
                out.append(InternalReference(r.record_id, r.key, name, fv.value, "".join(parts)))
    return tuple(sorted(out, key=lambda x: (record_sort_key(x.record_id), x.field)))
