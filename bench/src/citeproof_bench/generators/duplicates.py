"""Suite ``D``: duplicate files (EVALUATION.md section 2.9).

Each ``.bib`` file holds 40-80 entries drawn from the genuine works of one split, with injected
positive groups, related pairs and hard negatives. Gold is a :class:`~citeproof_bench.gold.GoldDuplicateFile`:
groups with their class and canonical key, related links, cannot-link pairs and the key
migration map, all in logical keys (``key:<casefold(key)>``, the first repeat of a key adds
``#1``; ARCHITECTURE.md section 5.1).

The canonical key follows the documented order (ARCHITECTURE.md section 23, step 4), applied
to gold facts: most-cited key (files with a manuscript), DOI present (the registry DOI of the
work), published version, completeness (number of fields), file order.

Half of the files come with a ``main.tex`` that cites the group members with known counts.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field, replace
from typing import Final

from citeproof_bench.generators.common import Entry, entry_from_fields, format_bib, make_key
from citeproof_bench.generators.text import strip_diacritics
from citeproof_bench.gold import GoldDuplicateFile, GoldDuplicateGroup, GoldRelatedLink
from citeproof_bench.pools import PoolWork
from citeproof_bench.seeds import shuffled

__all__ = ["GENERATOR", "POSITIVE_TYPES", "VERSION", "DupFile", "build_file", "logical"]

GENERATOR: Final = "duplicates"
VERSION: Final = "1.0"

POSITIVE_TYPES: Final[tuple[str, ...]] = (
    "same_key",
    "same_doi",
    "same_arxiv",
    "title_cosmetic",
    "title_minor",
    "author_abbrev",
    "venue_abbrev",
    "incomplete",
)
_CLASS: Final = {"same_key": "key_collision", "same_doi": "confirmed", "same_arxiv": "confirmed"}


def logical(key: str, repeat: int = 0) -> str:
    folded = key.casefold()
    return f"key:{folded}" if repeat == 0 else f"key:{folded}#{repeat}"


@dataclass
class DupFile:
    case_id: str
    split: str
    seed: int
    entries: list[tuple[str, Entry]] = field(default_factory=list)
    gold: GoldDuplicateFile | None = None
    tex: str | None = None
    works: set[str] = field(default_factory=set)

    @property
    def bib(self) -> str:
        return format_bib(self.entries)


def _initials(given: str) -> str:
    return " ".join("-".join(f"{p[0]}." for p in w.split("-") if p) for w in given.replace(".", " ").split())


def _variant(kind: str, e: Entry, w: PoolWork, rng: random.Random) -> Entry | None:
    base = e.with_values(doi=None, url=None)
    title = e.values.get("title", "")
    if kind == "same_doi":
        return replace(e, authors=tuple(replace(a, given=_initials(a.given)) for a in e.authors))
    if kind == "same_arxiv":
        return replace(
            e.with_values(doi=None), authors=tuple(replace(a, given=_initials(a.given)) for a in e.authors)
        )
    if kind == "title_cosmetic":
        new = strip_diacritics(re.sub(r"[:;,.!?]", "", title)).lower()
        new = new[:1].upper() + new[1:]
        return replace(base.with_values(title=new), protect_title=False) if new and new != title else None
    if kind == "title_minor":
        if ":" in title and title.split(":", 1)[0].strip():
            return base.with_values(title=title.split(":", 1)[0].strip())
        words = title.split()
        if len(words) < 5:
            return None
        i = rng.randrange(1, len(words))
        return base.with_values(title=" ".join(words[:i] + words[i + 1 :]))
    if kind == "author_abbrev":
        if not any(len(x) > 2 for a in e.authors for x in a.given.replace(".", " ").split()):
            return None
        return replace(base, authors=tuple(replace(a, given=_initials(a.given)) for a in e.authors))
    if kind == "venue_abbrev":
        cf = "journal" if "journal" in e.values else ("booktitle" if "booktitle" in e.values else None)
        short = w.fields.container_short
        if cf is None:
            return None
        if short and short.lower() != e.values[cf].lower():
            return base.with_values(**{cf: short})
        if cf == "booktitle" and not e.values[cf].lower().startswith("proceedings"):
            return base.with_values(booktitle="Proceedings of the " + e.values[cf])
        return None
    if kind == "incomplete":
        if "year" in e.values and rng.randrange(2) == 0:
            return base.with_values(year=None)
        cf = "journal" if "journal" in e.values else ("booktitle" if "booktitle" in e.values else None)
        return base.with_values(**{cf: None}) if cf else base.with_values(year=None)
    raise ValueError(kind)


def _completeness(e: Entry) -> int:
    return len(e.values) + (1 if e.authors else 0)


def _canonical(members: list[tuple[str, str, Entry, PoolWork, int]], cites: dict[str, int]) -> str:
    """members: (logical key, key, entry, work, file position)."""

    def order(m: tuple[str, str, Entry, PoolWork, int]) -> tuple[int, int, int, int, int, str]:
        _lk, key, e, w, pos = m
        return (
            -cites.get(key, 0),
            0 if e.values.get("doi") else 1,
            0 if w.work_kind != "preprint" else 1,
            -_completeness(e),
            pos,
            key,
        )

    return min(members, key=order)[0]


def build_file(
    case_id: str,
    split: str,
    seed: int,
    rng: random.Random,
    works: list[PoolWork],
    by_id: dict[str, PoolWork],
    *,
    with_tex: bool,
    groups: int = 11,
) -> DupFile:
    """One duplicate file from the genuine ``works`` of ``split``."""
    df = DupFile(case_id=case_id, split=split, seed=seed)
    taken: set[str] = set()
    usable = [
        w
        for w in works
        if w.registry is not None and w.fields.title and w.fields.authors and w.fields.year is not None
    ]
    pool = shuffled(rng, usable)
    planned: list[tuple[str, list[tuple[str, Entry, PoolWork]]]] = []  # (pair type, [(key, entry, work)])

    def take(pred: object = None) -> PoolWork | None:
        for i, w in enumerate(pool):
            if w.work_id in df.works or any(r.work_id in df.works for r in w.relations):
                continue
            if pred is not None and not pred(w):  # type: ignore[operator]
                continue
            pool.pop(i)
            df.works.add(w.work_id)
            df.works.update(r.work_id for r in w.relations)
            return w
        return None

    def new_key(e: Entry, n: int) -> str:
        key = make_key(e, case_id, len(taken), n, taken=taken)
        taken.add(key)
        return key

    positives: list[GoldDuplicateGroup] = []
    pending_groups: list[tuple[str, list[tuple[str, int]]]] = []  # (pair type, [(key, repeat)])
    type_cycle = [POSITIVE_TYPES[(seed + i) % len(POSITIVE_TYPES)] for i in range(groups)]
    for kind in type_cycle:
        for _attempt in range(8):
            if kind == "same_arxiv":
                w = take(lambda x: x.work_kind == "preprint" and x.fields.arxiv)
            elif kind == "same_doi":
                w = take(lambda x: x.fields.doi)
            else:
                w = take(lambda x: x.fields.doi or x.registry is not None)
            if w is None:
                break
            e = entry_from_fields(w.fields)
            v = e if kind == "same_key" else _variant(kind, e, w, rng)
            if v is None:
                continue
            k1 = new_key(e, 0)
            k2 = k1 if kind == "same_key" else new_key(v, 1)
            planned.append((kind, [(k1, e, w), (k2, v, w)]))
            pending_groups.append((kind, [(k1, 0), (k2, 1 if kind == "same_key" else 0)]))
            break
    related: list[GoldRelatedLink] = []
    cannot: list[tuple[str, str]] = []
    unscored: list[str] = []
    # related pairs: preprint/published and conference/journal
    for rel_kind, link in (("has_preprint", "preprint_of"), ("extended_version", "extended_version")):
        w = take(lambda x, rk=rel_kind: any(r.kind == rk and r.work_id in by_id for r in x.relations))
        if w is None:
            continue
        other = next(by_id[r.work_id] for r in w.relations if r.kind == rel_kind and r.work_id in by_id)
        df.works.add(other.work_id)
        e1, e2 = entry_from_fields(w.fields), entry_from_fields(other.fields)
        k1, k2 = new_key(e1, 0), new_key(e2, 0)
        planned.append((link, [(k1, e1, w), (k2, e2, other)]))
        a, b = (logical(k2), logical(k1)) if link == "preprint_of" else (logical(k1), logical(k2))
        related.append(GoldRelatedLink(a=a, b=b, kind=link, pair_type=link))
    # hard negatives
    w = take(lambda x: x.fields.doi)
    z = take(lambda x: x.fields.doi)
    if w is not None and z is not None:
        e1 = entry_from_fields(w.fields)
        e2 = e1.with_values(doi=z.fields.doi)
        k1, k2 = new_key(e1, 0), new_key(e2, 1)
        planned.append(("conflicting_dois", [(k1, e1, w), (k2, e2, w)]))
        cannot.append((logical(k1), logical(k2)))
    w = take(lambda x: x.fields.doi)
    z = take(lambda x: x.fields.doi)
    if w is not None and z is not None:
        ea = entry_from_fields(w.fields)
        eb = ea.with_values(doi=None)
        ec = ea.with_values(doi=z.fields.doi)
        ka, kb, kc = new_key(ea, 0), new_key(eb, 1), new_key(ec, 2)
        planned.append(("transitivity_trap", [(ka, ea, w), (kb, eb, w), (kc, ec, w)]))
        cannot.append((logical(ka), logical(kc)))
        unscored.append(logical(kb))
    generic = [x for x in pool if "generic_title" in x.hard_cases or "common_title" in x.hard_cases]
    if len(generic) >= 2:
        g1 = take(lambda x: "generic_title" in x.hard_cases or "common_title" in x.hard_cases)
        g1_title = (g1.fields.title or "").lower() if g1 else ""
        g2 = take(lambda x: (x.fields.title or "").lower() == g1_title) if g1 else None
        if g1 is not None and g2 is not None:
            e1, e2 = entry_from_fields(g1.fields), entry_from_fields(g2.fields)
            k1, k2 = new_key(e1, 0), new_key(e2, 0)
            planned.append(("generic_title", [(k1, e1, g1), (k2, e2, g2)]))
            related.append(
                GoldRelatedLink(a=logical(k1), b=logical(k2), kind="unrelated", pair_type="generic_title")
            )
    # filler entries up to 40-80
    target = rng.randrange(40, 81)
    current = sum(len(m) for _, m in planned)
    while current < target:
        w = take()
        if w is None:
            break
        e = entry_from_fields(w.fields)
        planned.append(("filler", [(new_key(e, 0), e, w)]))
        current += 1
    # file order and citations
    flat = [(kind, key, e, w) for kind, members in planned for key, e, w in members]
    order = shuffled(rng, list(range(len(flat))))
    # identical keys: the first occurrence in file order is the plain logical key
    entries = [flat[i] for i in order]
    df.entries = [(key, e) for _, key, e, _ in entries]
    seen_keys: dict[str, int] = {}
    positions: dict[tuple[str, int], int] = {}
    for pos, (_, key, _e, _w) in enumerate(entries):
        n = seen_keys.get(key, 0)
        seen_keys[key] = n + 1
        positions[(key, n)] = pos
    cites: dict[str, int] = {}
    if with_tex:
        for _kind, key, _e, _w in flat:
            cites.setdefault(key, rng.randrange(0, 4))
    for (kind, members), (_, refs) in zip(
        [(k, m) for k, m in planned if k in POSITIVE_TYPES], pending_groups, strict=True
    ):
        mem: list[tuple[str, str, Entry, PoolWork, int]] = []
        for (key, e, w), (_k, rep) in zip(members, refs, strict=True):
            mem.append((logical(key, rep), key, e, w, positions.get((key, rep), 0)))
        if kind == "same_key":
            lks = (logical(members[0][0]), logical(members[0][0], 1))
            positives.append(
                GoldDuplicateGroup(
                    keys=lks, duplicate_class="key_collision", canonical_key=lks[0], pair_type=kind
                )
            )
            continue
        canonical = _canonical(mem, cites)
        positives.append(
            GoldDuplicateGroup(
                keys=tuple(sorted(m[0] for m in mem)),
                duplicate_class=_CLASS.get(kind, "probable"),
                canonical_key=canonical,
                pair_type=kind,
            )
        )
    migration: dict[str, str] = {}
    for g in positives:
        if g.duplicate_class == "key_collision":
            continue
        for k in g.keys:
            if k != g.canonical_key:
                migration[k] = g.canonical_key
    if with_tex:
        df.tex = _manuscript(case_id, [(key, n) for key, n in sorted(cites.items()) if n > 0], rng)
    df.gold = GoldDuplicateFile(
        case_id=case_id,
        split=split,
        file="refs.bib",
        entries=len(df.entries),
        groups=tuple(sorted(positives, key=lambda g: g.keys)),
        related=tuple(sorted(related, key=lambda r: (r.a, r.b))),
        cannot_link=tuple(sorted(tuple(sorted(p)) for p in cannot)),
        unscored=tuple(sorted(unscored)),
        migration_map=dict(sorted(migration.items())),
        citation_counts={logical(k): n for k, n in sorted(cites.items()) if n > 0},
        generator=f"{GENERATOR}@{VERSION}",
        seed=seed,
    )
    return df


def _manuscript(case_id: str, cites: list[tuple[str, int]], rng: random.Random) -> str:
    """A minimal manuscript citing each key ``n`` times in deterministic, shuffled order."""
    calls = [key for key, n in cites for _ in range(n)]
    calls = shuffled(rng, calls)
    lines = [
        r"\documentclass{article}",
        r"\begin{document}",
        r"\section{Introduction}",
    ]
    for i, key in enumerate(calls, 1):
        lines.append(f"Statement {i} builds on earlier work \\cite{{{key}}}.")
    lines += [r"\bibliographystyle{plain}", r"\bibliography{refs}", r"\end{document}", ""]
    return "\n".join(lines)
