"""Field-level consolidation of a duplicate group (docs/research/11 section 5.2).

The canonical member keeps its values; nothing is dropped. For every field that occurs in a
member's own fields (inherited crossref/xdata values stay with their parent):

* the canonical member has a value, its own or one it inherits through crossref/xdata ->
  ``dup.consolidate.keep_canonical@1`` (an inherited value is never shadowed by a copy on the
  child); the other members'
  differing values are listed in ``conflicts`` (compared after normalization: decoded text,
  case and whitespace folded; pages by their normalized range; DOIs in canonical form; name
  lists by their family keys, so ``Kaiming He`` and ``He, K.`` agree);
* the canonical member has no value -> the value of the first other member that has one (in
  canonical-selection order) is proposed as an ``add`` diff: ``dup.consolidate.fill_empty@1``
  for standard fields, ``dup.consolidate.carry_custom@1`` for custom fields (custom fields of
  other members are carried over, never dropped);
* ``author``: when the canonical list is truncated (``and others``) and another member has a
  longer, untruncated list whose leading family names agree with it, that list is proposed
  as a ``change`` diff (``dup.consolidate.longest_author_list@1``);
* key-reference fields (``crossref``, ``xref``, ``xdata``, ``related``, ``set``, ``ids``) are
  never copied between entries (their targets belong to the entry that names them); their
  differences are reported;
* with ``duplicates.use_biblatex_ids_alias`` and the biber backend, the canonical entry gets an
  ``ids`` field listing the other members' keys (``dup.consolidate.ids_alias@1``), so old
  ``\\cite`` keys keep working without rewriting the manuscript.

Proposed values are the source text of the other member's value without its outer delimiters
(LaTeX as written, brace protection kept); diffs have the basis ``consolidation`` and the
group's rule id.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from citeproof.core.matching.comparators import FamilyKeys, families_compatible, person_family_keys
from citeproof.core.normalize.identifiers import clean_doi
from citeproof.core.normalize.names import family_key, parse_name_list
from citeproof.core.normalize.pages import parse_pages
from citeproof.model.correction import FieldDiff
from citeproof.model.duplicates import ConsolidatedField
from citeproof.model.enums import DiffBasis, DiffOp
from citeproof.model.fields import FieldValue
from citeproof.model.person import Person
from citeproof.model.record import BibRecord

__all__ = [
    "CARRY_CUSTOM",
    "FILL_EMPTY",
    "IDS_ALIAS",
    "KEEP_CANONICAL",
    "KEY_REFERENCE_FIELDS",
    "LONGEST_AUTHORS",
    "STANDARD_FIELDS",
    "consolidate",
    "inner_raw",
]

KEEP_CANONICAL: Final = "dup.consolidate.keep_canonical@1"
FILL_EMPTY: Final = "dup.consolidate.fill_empty@1"
CARRY_CUSTOM: Final = "dup.consolidate.carry_custom@1"
LONGEST_AUTHORS: Final = "dup.consolidate.longest_author_list@1"
IDS_ALIAS: Final = "dup.consolidate.ids_alias@1"
KEY_REFERENCE: Final = "dup.consolidate.key_reference@1"

#: Fields that name other entries by key.
KEY_REFERENCE_FIELDS: Final = frozenset({"crossref", "xref", "xdata", "related", "set", "ids"})

#: Standard BibTeX and biblatex data fields; anything else is a custom field.
STANDARD_FIELDS: Final = frozenset(
    {
        "abstract",
        "address",
        "annote",
        "archiveprefix",
        "author",
        "booktitle",
        "chapter",
        "date",
        "doi",
        "edition",
        "editor",
        "eid",
        "eprint",
        "eprintclass",
        "eprinttype",
        "file",
        "howpublished",
        "institution",
        "isbn",
        "issn",
        "issue",
        "journal",
        "journaltitle",
        "keywords",
        "language",
        "location",
        "month",
        "note",
        "number",
        "organization",
        "pages",
        "primaryclass",
        "publisher",
        "school",
        "series",
        "subtitle",
        "title",
        "type",
        "url",
        "urldate",
        "volume",
        "year",
    }
)


def inner_raw(fv: FieldValue) -> str | None:
    """The source text of a value without its outer delimiters (``{X}`` / ``"X"`` -> ``X``);
    the decoded value for macro references and ``#`` concatenations; ``None`` when empty."""
    raw = fv.raw
    text: str | None
    wrapped = {"brace": ("{", "}"), "quote": ('"', '"')}.get(fv.delimiter or "")
    if raw is not None and wrapped is not None and raw.startswith(wrapped[0]) and raw.endswith(wrapped[1]):
        text = raw[1:-1]
    elif fv.macro_refs or fv.delimiter == "concat":
        text = fv.value
    else:
        text = raw if raw is not None else fv.value
    return text if text is not None and text.strip() else None


def _norm(name: str, fv: FieldValue) -> str:
    """The comparison form of a value: DOIs canonical, name lists by family keys, pages by
    their normalized range, everything else decoded with case and whitespace folded."""
    text = fv.value if fv.value is not None else (inner_raw(fv) or "")
    if name == "doi":
        doi = clean_doi(text)
        if doi is not None:
            return doi
    if name in ("author", "editor"):
        names = parse_name_list(text)
        families = [family_key(p) for p in names.persons]
        return " and ".join(families) + (" and others" if names.truncated else "")
    if name == "pages":
        parsed = parse_pages(text)
        normalized = parsed.bibtex() if parsed.kind is not None else None
        if normalized is not None:
            return normalized
    return " ".join(text.casefold().split())


def _display(record: BibRecord) -> str:
    return record.key or record.logical_key or record.record_id


def _source(record: BibRecord) -> str:
    return f"entry:{_display(record)}"


def _families(persons: Sequence[Person]) -> list[FamilyKeys]:
    """The family keys of each person, as the matching comparators build them: a given name
    read in swapped order never makes two persons one author (:func:`families_compatible`)."""
    return [person_family_keys(p) for p in persons if not p.is_others]


def _longer_author_list(canonical: BibRecord, others: Sequence[BibRecord]) -> BibRecord | None:
    if not any(p.is_others for p in canonical.authors):
        return None
    mine = _families(canonical.authors)
    best: BibRecord | None = None
    for other in others:
        if "author" not in other.fields or any(p.is_others for p in other.authors):
            continue
        theirs = _families(other.authors)
        if len(theirs) <= len(mine):
            continue
        if not all(families_compatible(mine[i], theirs[i]) for i in range(len(mine))):
            continue
        if best is None or len(theirs) > len(_families(best.authors)):
            best = other
    return best


def _diff(
    canonical: BibRecord, field: str, op: DiffOp, before: str | None, after: str, rule_id: str
) -> FieldDiff:
    return FieldDiff(
        record_id=canonical.record_id,
        logical_key=canonical.logical_key or f"key:{(canonical.key or canonical.record_id).casefold()}",
        key=canonical.key,
        field=field,
        op=op,
        before=before if op is not DiffOp.ADD else None,
        after=after,
        basis=DiffBasis.CONSOLIDATION,
        rule_id=rule_id,
    )


def consolidate(
    canonical: BibRecord,
    others: Sequence[BibRecord],
    *,
    rule_id: str,
    ids_alias: bool = False,
) -> tuple[tuple[ConsolidatedField, ...], tuple[FieldDiff, ...]]:
    """Consolidate a group: ``others`` are the non-canonical members in canonical-selection
    order. Returns the per-field consolidation and the proposed diffs on the canonical entry,
    both sorted by field name."""
    names = sorted({*canonical.fields, *(n for o in others for n in o.fields)})
    fields: list[ConsolidatedField] = []
    diffs: list[FieldDiff] = []
    for name in names:
        mine = canonical.fields.get(name)
        mine_text = inner_raw(mine) if mine is not None else None
        values = [
            (o, fv, inner_raw(fv)) for o in others if (fv := o.fields.get(name)) is not None and inner_raw(fv)
        ]
        if name == "author" and mine is not None and mine_text is not None:
            longer = _longer_author_list(canonical, others)
            if longer is not None:
                longer_text = inner_raw(longer.fields["author"])
                assert longer_text is not None
                conflicts = (
                    *(f"{_display(o)}: {t}" for o, _, t in values if o is not longer and t != longer_text),
                    f"{_display(canonical)}: {mine_text}",
                )
                fields.append(
                    ConsolidatedField(
                        field=name,
                        value=longer_text,
                        source=_source(longer),
                        rule=LONGEST_AUTHORS,
                        conflicts=conflicts,
                    )
                )
                diffs.append(
                    _diff(canonical, name, DiffOp.CHANGE, mine.raw or mine_text, longer_text, rule_id)
                )
                continue
        if mine is None and (parent_fv := canonical.inherited.get(name)) is not None and inner_raw(parent_fv):
            # Inherited through crossref/xdata: present on the canonical entry. The value stays
            # with the parent; a differing value of another member would shadow it, so it is
            # reported as a conflict and never added to the child.
            mine, mine_text = parent_fv, inner_raw(parent_fv)
        if mine is not None and mine_text is not None:
            ref = _norm(name, mine)
            conflicts = tuple(f"{_display(o)}: {t}" for o, fv, t in values if _norm(name, fv) != ref)
            rule = KEY_REFERENCE if name in KEY_REFERENCE_FIELDS else KEEP_CANONICAL
            fields.append(
                ConsolidatedField(
                    field=name, value=mine_text, source=_source(canonical), rule=rule, conflicts=conflicts
                )
            )
            continue
        if not values:
            continue
        donor, donor_fv, donor_text = values[0]
        assert donor_text is not None
        ref = _norm(name, donor_fv)
        conflicts = tuple(f"{_display(o)}: {t}" for o, fv, t in values[1:] if _norm(name, fv) != ref)
        if name in KEY_REFERENCE_FIELDS:
            fields.append(
                ConsolidatedField(
                    field=name,
                    value=None,
                    source=_source(canonical),
                    rule=KEY_REFERENCE,
                    conflicts=tuple(f"{_display(o)}: {t}" for o, _, t in values),
                )
            )
            continue
        rule = FILL_EMPTY if name in STANDARD_FIELDS else CARRY_CUSTOM
        fields.append(
            ConsolidatedField(
                field=name, value=donor_text, source=_source(donor), rule=rule, conflicts=conflicts
            )
        )
        diffs.append(_diff(canonical, name, DiffOp.ADD, None, donor_text, rule_id))

    if ids_alias and canonical.key:
        aliases = [o.key for o in others if o.key and o.key.casefold() != canonical.key.casefold()]
        existing = canonical.fields.get("ids")
        existing_text = inner_raw(existing) if existing is not None else None
        present = [k.strip() for k in (existing_text or "").split(",") if k.strip()]
        merged = present + [k for k in sorted(set(aliases)) if k not in present]
        if merged != present:
            after = ",".join(merged)
            fields = [f for f in fields if f.field != "ids"]
            fields.append(
                ConsolidatedField(field="ids", value=after, source=_source(canonical), rule=IDS_ALIAS)
            )
            if existing is not None and existing_text is not None:
                diffs.append(
                    _diff(canonical, "ids", DiffOp.CHANGE, existing.raw or existing_text, after, rule_id)
                )
            else:
                diffs.append(_diff(canonical, "ids", DiffOp.ADD, None, after, rule_id))
    return tuple(sorted(fields, key=lambda f: f.field)), tuple(sorted(diffs, key=lambda d: d.field))
