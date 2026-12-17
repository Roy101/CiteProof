"""Suite ``C``: corrupted metadata (EVALUATION.md section 2.6).

Each item is a clean genuine work with one to three corruptions from the fixed taxonomy. The
primary code cycles through the taxonomy so every code is represented; further codes come from
other field groups. Whether a corruption is correctable is decided with the protocol's
predicate (VERIFICATION_PROTOCOL.md section 3, :mod:`citeproof_bench.generators.compare`),
which also fixes the gold class: all correctable -> ``genuine_correctable``, otherwise
``genuine_identity_error``. The ``expected`` flag of each diff follows the taxonomy table.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Final

from citeproof_bench.generators.common import Author, Entry, entry_from_fields, gold_fields, gold_work
from citeproof_bench.generators.compare import family_keys, title_correctable, title_vkey, venue_equivalent
from citeproof_bench.generators.items import Item
from citeproof_bench.generators.text import content_tokens, strip_diacritics
from citeproof_bench.gold import ADJUDICATION_PENDING, ExpectedDiff
from citeproof_bench.pools import PoolWork
from citeproof_bench.seeds import pick

__all__ = ["CODES", "GENERATOR", "VERSION", "Context", "applies", "corrupt_item", "eligible"]

GENERATOR: Final = "corrupt"
VERSION: Final = "1.0"

#: Taxonomy codes in their fixed cycle order.
CODES: Final[tuple[str, ...]] = (
    "T-CASE", "T-PUNCT", "T-SUB", "T-DEL", "T-SUBTITLE", "T-TRUNC",
    "A-INIT", "A-DIACR", "A-ETAL", "A-SPELL", "A-DROP", "A-ADD", "A-SWAP", "A-FIRST",
    "Y-PM1", "Y-FAR", "Y-FUTURE",
    "V-ABBR", "V-PROC", "V-SWAP",
    "P-LAST", "P-FIRST", "P-DROP",
    "N-VOL", "N-ISSUE",
    "D-DROP", "D-FORMAT",
    "K-MISC", "K-CONFLICT",
    "X-PUB",
)  # fmt: skip
_GROUP: Final = {c: c.split("-")[0] for c in CODES}
_CONTAINER_FIELD: Final = {"article": "journal", "inproceedings": "booktitle", "incollection": "booktitle"}


@dataclass(frozen=True)
class Context:
    """Pool-derived material for corruptions: other works per domain and the as-of year."""

    by_domain: dict[str, list[PoolWork]]
    as_of_year: int


@dataclass(frozen=True)
class Applied:
    entry: Entry
    diffs: tuple[ExpectedDiff, ...]
    correctable: bool
    rules: tuple[str, ...]


Op = Callable[[random.Random, Entry, PoolWork, Context, str], Applied | None]


def eligible(work: PoolWork) -> bool:
    f = work.fields
    return (
        work.registry is not None
        and bool(f.title)
        and bool(f.authors)
        and f.year is not None
        and not any(a.literal for a in f.authors)
        and len(f.authors) <= 15
    )


def _diff(field: str, gold: str | None, expected: str, code: str) -> ExpectedDiff:
    return ExpectedDiff(field=field, gold_value=gold, expected=expected, corruption=code)


def _title(e: Entry) -> str:
    return e.values.get("title", "")


def _set_title(e: Entry, title: str, code: str, gold: str, expected: str = "required") -> Applied | None:
    if not title or title == gold:
        return None
    c = title_correctable(title, gold)
    correctable = c is None or c
    rules: tuple[str, ...] = () if correctable else ("CP-META-001", "CP-META-002")
    return Applied(e.with_values(title=title), (_diff("title", gold, expected, code),), correctable, rules)


def _t_case(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    t = _title(e)
    words = t.split()
    if len(words) < 3:
        return None
    capitalized = sum(1 for x in words if x[:1].isupper())
    if capitalized > len(words) / 2:
        new = words[0][:1].upper() + words[0][1:].lower() + " " + " ".join(x.lower() for x in words[1:])
    else:
        new = " ".join(x[:1].upper() + x[1:] if len(x) > 3 else x for x in words)
    had_acronym = bool(re.search(r"\b[A-Za-z]*[A-Z][A-Za-z]*[A-Z]", t))
    applied = _set_title(replace(e, protect_title=False), new, code, t, "none")
    if applied is None:
        return None
    return replace(applied, correctable=True, rules=("CP-CONS-003",) if had_acronym else ())


def _t_punct(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    t = _title(e)
    new = re.sub(r"\s+", " ", re.sub(r"[:;,.!?'\"()‘’“”]", "", strip_diacritics(t))).strip()  # noqa: RUF001 - Unicode dashes and quotes are matched on purpose
    applied = _set_title(e, new, code, t)
    return replace(applied, correctable=True, rules=()) if applied else None


def _content_positions(t: str) -> list[int]:
    words = t.split()
    return [i for i, x in enumerate(words) if len(x) >= 4 and x.isalpha() and x.lower() in content_tokens(t)]


def _t_sub(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    t = _title(e)
    pos = _content_positions(t)
    if not pos:
        return None
    vocab = sorted(
        {
            tok
            for o in ctx.by_domain[w.domain]
            if o.fields.title
            for tok in content_tokens(o.fields.title)
            if len(tok) >= 5 and tok.isalpha()
        }
        - set(title_vkey(t).split())
    )
    if not vocab:
        return None
    words = t.split()
    i = pick(rng, pos)
    repl = pick(rng, vocab)
    words[i] = repl.capitalize() if words[i][:1].isupper() else repl
    return _set_title(e, " ".join(words), code, t)


def _t_del(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    t = _title(e)
    pos = _content_positions(t)
    if len(t.split()) < 4 or not pos:
        return None
    words = t.split()
    del words[pick(rng, pos)]
    return _set_title(e, " ".join(words), code, t)


def _t_subtitle(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    t = _title(e)
    if ":" not in t:
        return None
    main = t.split(":", 1)[0].strip()
    if not main or not t.split(":", 1)[1].strip():
        return None
    return _set_title(e, main, code, t)


def _t_trunc(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    t = _title(e)
    words = t.split()
    if len(words) < 5:
        return None
    keep = max(1, (len(words) * 6 + 9) // 10)
    return _set_title(e, " ".join(words[:keep]), code, t)


def _author_gold(e: Entry) -> str:
    return " and ".join(f"{a.family}, {a.given}".rstrip(", ") for a in e.authors)


def _set_authors(
    e: Entry,
    authors: Sequence[Author],
    code: str,
    expected: str,
    correctable: bool,
    truncated: bool | None = None,
) -> Applied:
    gold = _author_gold(e)
    new = replace(
        e, authors=tuple(authors), authors_truncated=e.authors_truncated if truncated is None else truncated
    )
    rules = () if correctable else ("CP-META-001", "CP-META-003")
    return Applied(new, (_diff("author", gold, expected, code),), correctable, rules)


def _initials(given: str) -> str:
    parts = []
    for word in given.replace(".", " ").split():
        parts.append("-".join(f"{p[0]}." for p in word.split("-") if p))
    return " ".join(parts)


def _a_init(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    if not any(len(x) > 2 for a in e.authors for x in a.given.replace(".", " ").split()):
        return None
    return _set_authors(e, [replace(a, given=_initials(a.given)) for a in e.authors], code, "optional", True)


def _a_diacr(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    if all((a.family + a.given).isascii() for a in e.authors):
        return None
    new = [replace(a, family=strip_diacritics(a.family), given=strip_diacritics(a.given)) for a in e.authors]
    if new == list(e.authors):
        return None
    return _set_authors(e, new, code, "required", True)


def _a_etal(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    n = len(e.authors)
    if n < 3 or e.authors_truncated:
        return None
    k = rng.randrange(1, min(3, n - 1) + 1)
    return _set_authors(e, e.authors[:k], code, "optional", True, truncated=True)


def _a_spell(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    idx = [i for i, a in enumerate(e.authors) if len(a.family) >= 4 and a.family.isalpha()]
    if not idx:
        return None
    i = pick(rng, idx)
    fam = e.authors[i].family
    j = rng.randrange(1, len(fam) - 1)
    letters = [c for c in "aeiourstnl" if c != fam[j].lower()]
    new_fam = fam[:j] + pick(rng, letters) + fam[j + 1 :]
    if family_keys(new_fam) & family_keys(fam):
        return None
    authors = list(e.authors)
    authors[i] = replace(authors[i], family=new_fam)
    return _set_authors(e, authors, code, "required", False)


def _a_drop(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    if len(e.authors) < 3 or e.authors_truncated:
        return None
    authors = list(e.authors)
    del authors[rng.randrange(0, len(authors) - 1)]
    return _set_authors(e, authors, code, "required", False)


def _other_author(rng: random.Random, e: Entry, w: PoolWork, ctx: Context) -> Author | None:
    mine = set().union(*(family_keys(a.family) for a in e.authors)) if e.authors else set()
    candidates = [
        o.fields.authors[0]
        for o in ctx.by_domain[w.domain]
        if o.work_id != w.work_id
        and o.fields.authors
        and not o.fields.authors[0].literal
        and not (family_keys(o.fields.authors[0].family) & mine)
    ]
    if not candidates:
        return None
    a = pick(rng, candidates)
    return Author(family=a.family, given=a.given)


def _a_add(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    other = _other_author(rng, e, w, ctx)
    if other is None or e.authors_truncated:
        return None
    authors = list(e.authors)
    authors.insert(rng.randrange(0, len(authors) + 1), other)
    return _set_authors(e, authors, code, "required", False)


def _a_swap(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    idx = [
        i
        for i in range(len(e.authors) - 1)
        if not (family_keys(e.authors[i].family) & family_keys(e.authors[i + 1].family))
    ]
    if not idx:
        return None
    i = pick(rng, idx)
    authors = list(e.authors)
    authors[i], authors[i + 1] = authors[i + 1], authors[i]
    return _set_authors(e, authors, code, "required", False)


def _a_first(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    other = _other_author(rng, e, w, ctx)
    if other is None:
        return None
    return _set_authors(e, [other, *e.authors[1:]], code, "required", False)


def _years(w: PoolWork) -> set[int]:
    return set(w.fields.years) | ({w.fields.year} if w.fields.year is not None else set())


def _set_year(
    e: Entry, w: PoolWork, year: int, code: str, correctable: bool, rules: tuple[str, ...]
) -> Applied:
    return Applied(
        e.with_values(year=str(year)),
        (_diff("year", str(w.fields.year), "required", code),),
        correctable,
        rules,
    )


def _y_pm1(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    assert w.fields.year is not None
    options = [
        y for y in (w.fields.year - 1, w.fields.year + 1) if y not in _years(w) and y <= ctx.as_of_year
    ]
    if not options:
        return None
    return _set_year(e, w, pick(rng, options), code, True, ("CP-META-004",))


def _y_far(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    assert w.fields.year is not None
    options = [w.fields.year + s * d for d in range(2, 6) for s in (-1, 1)]
    options = [y for y in options if y <= ctx.as_of_year and min(abs(y - x) for x in _years(w)) >= 2]
    if not options:
        return None
    return _set_year(e, w, pick(rng, options), code, False, ("CP-META-001", "CP-META-004"))


def _y_future(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    return _set_year(e, w, ctx.as_of_year + 1, code, False, ("CP-META-001", "CP-META-004", "CP-META-009"))


def _container(e: Entry) -> tuple[str, str] | None:
    cf = _CONTAINER_FIELD.get(e.entry_type)
    if cf is None or cf not in e.values:
        return None
    return cf, e.values[cf]


def _v_abbr(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    c = _container(e)
    short = w.fields.container_short
    if c is None or not short or (venue_equivalent(short, c[1]) and short.lower() == c[1].lower()):
        return None
    return Applied(
        e.with_values(**{c[0]: short}), (_diff("container", c[1], "optional", code),), True, ("CP-META-005",)
    )


def _v_proc(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    c = _container(e)
    if c is None or c[0] != "booktitle":
        return None
    old = c[1]
    m = re.match(r"^(proceedings of (the )?|proc\. (of )?(the )?)", old, re.I)
    new = old[m.end() :].strip() if m else "Proceedings of the " + old
    if not new or not venue_equivalent(new, old):
        return None
    return Applied(
        e.with_values(booktitle=new), (_diff("container", old, "optional", code),), True, ("CP-META-005",)
    )


def _v_swap(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    c = _container(e)
    if c is None:
        return None
    venues = sorted(
        {
            o.fields.container
            for o in ctx.by_domain[w.domain]
            if o.fields.container
            and o.fields.entry_type == w.fields.entry_type
            and not venue_equivalent(o.fields.container, c[1])
        }
    )
    if not venues:
        return None
    rule = "CP-META-010" if c[0] == "journal" else "CP-META-011"
    return Applied(
        e.with_values(**{c[0]: pick(rng, venues)}),
        (_diff("container", c[1], "required", code),),
        False,
        ("CP-META-001", rule),
    )


def _page_range(e: Entry) -> tuple[int, int] | None:
    m = re.fullmatch(r"(\d+)\s*-+\s*(\d+)", e.values.get("pages", ""))
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    return (a, b) if b > a else None


def _p_last(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    r = _page_range(e)
    if r is None:
        return None
    new = f"{r[0]}--{r[1] + rng.randrange(1, 10)}"
    return Applied(
        e.with_values(pages=new),
        (_diff("pages", e.values["pages"], "required", code),),
        True,
        ("CP-META-013",),
    )


def _p_first(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    r = _page_range(e)
    if r is None or r[1] - r[0] < 2:
        return None
    first = r[0] + rng.randrange(1, min(9, r[1] - r[0]))
    return Applied(
        e.with_values(pages=f"{first}--{r[1]}"),
        (_diff("pages", e.values["pages"], "required", code),),
        True,
        ("CP-META-013",),
    )


def _p_drop(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    if "pages" not in e.values:
        return None
    return Applied(
        e.with_values(pages=None),
        (_diff("pages", e.values["pages"], "required", code),),
        True,
        ("CP-META-013",),
    )


def _number(rng: random.Random, e: Entry, name: str, field: str, code: str, rule: str) -> Applied | None:
    value = e.values.get(name)
    if not value:
        return None
    if value.isdigit() and rng.randrange(2) == 0:
        new: str | None = str(int(value) + pick(rng, [-2, -1, 1, 2, 3]))
        if new is None or new == value or new.startswith("-") or new == "0":
            new = None
    else:
        new = None
    return Applied(e.with_values(**{name: new}), (_diff(field, value, "required", code),), True, (rule,))


def _n_vol(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    return _number(rng, e, "volume", "volume", code, "CP-META-006")


def _n_issue(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    return _number(rng, e, "number", "issue", code, "CP-META-012")


def _d_drop(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    doi = e.values.get("doi")
    if not doi:
        return None
    return Applied(e.with_values(doi=None), (_diff("doi", doi, "required", code),), True, ("CP-META-007",))


def _d_format(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    doi = e.values.get("doi")
    if not doi:
        return None
    variant = rng.randrange(4)
    rules: tuple[str, ...] = ()
    if variant == 0:
        new = e.with_values(doi=f"https://doi.org/{doi}")
    elif variant == 1:
        new = e.with_values(doi=doi + ".")
    elif variant == 2:
        new = e.with_values(doi=doi.upper())
    else:
        new = e.with_values(doi=None, url=f"https://doi.org/{doi}")
        rules = ("CP-INT-010",)
    return Applied(new, (_diff("doi", doi, "none", code),), True, rules)


def _k_misc(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    if e.entry_type not in ("article", "inproceedings"):
        return None
    return Applied(
        replace(e, entry_type="misc"),
        (_diff("entry_type", e.entry_type, "required", code),),
        True,
        ("CP-META-008",),
    )


def _k_conflict(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    if e.entry_type != "article":
        return None
    return Applied(
        replace(e, entry_type="book"),
        (_diff("entry_type", "article", "required", code),),
        False,
        ("CP-META-001", "CP-META-008"),
    )


def _x_pub(rng: random.Random, e: Entry, w: PoolWork, ctx: Context, code: str) -> Applied | None:
    old = e.values.get("publisher")
    if not old:
        return None
    pubs = sorted(
        {
            o.fields.publisher
            for ws in ctx.by_domain.values()
            for o in ws
            if o.fields.publisher and o.fields.publisher != old
        }
    )
    if not pubs:
        return None
    return Applied(
        e.with_values(publisher=pick(rng, pubs)), (_diff("publisher", old, "none", code),), True, ()
    )


OPS: Final[dict[str, Op]] = {
    "T-CASE": _t_case, "T-PUNCT": _t_punct, "T-SUB": _t_sub, "T-DEL": _t_del, "T-SUBTITLE": _t_subtitle,
    "T-TRUNC": _t_trunc, "A-INIT": _a_init, "A-DIACR": _a_diacr, "A-ETAL": _a_etal, "A-SPELL": _a_spell,
    "A-DROP": _a_drop, "A-ADD": _a_add, "A-SWAP": _a_swap, "A-FIRST": _a_first, "Y-PM1": _y_pm1,
    "Y-FAR": _y_far, "Y-FUTURE": _y_future, "V-ABBR": _v_abbr, "V-PROC": _v_proc, "V-SWAP": _v_swap,
    "P-LAST": _p_last, "P-FIRST": _p_first, "P-DROP": _p_drop, "N-VOL": _n_vol, "N-ISSUE": _n_issue,
    "D-DROP": _d_drop, "D-FORMAT": _d_format, "K-MISC": _k_misc, "K-CONFLICT": _k_conflict, "X-PUB": _x_pub,
}  # fmt: skip


def applies(work: PoolWork, code: str, ctx: Context) -> bool:
    """Whether ``code`` can be applied to ``work`` (probed with a fixed generator)."""
    return OPS[code](random.Random(0), entry_from_fields(work.fields), work, ctx, code) is not None  # noqa: S311


def corrupt_item(work: PoolWork, index: int, rng: random.Random, seed: int, ctx: Context) -> Item | None:
    """One ``C`` item from ``work``.

    The primary code is ``CODES[index % len(CODES)]``, or the next applicable one.
    """
    entry = entry_from_fields(work.fields)
    applied: list[tuple[str, Applied]] = []
    groups: set[str] = set()
    for step in range(len(CODES)):
        code = CODES[(index + step) % len(CODES)]
        result = OPS[code](rng, entry, work, ctx, code)
        if result is not None:
            applied.append((code, result))
            groups.add(_GROUP[code])
            entry = result.entry
            break
    if not applied:
        return None
    extra = rng.choices((0, 1, 2), weights=(6, 3, 1))[0]
    for _ in range(extra):
        options = [c for c in CODES if _GROUP[c] not in groups]
        if not options:
            break
        code = pick(rng, options)
        result = OPS[code](rng, entry, work, ctx, code)
        groups.add(_GROUP[code])
        if result is not None:
            applied.append((code, result))
            entry = result.entry
    identity = any(not a.correctable for _, a in applied)
    rules = sorted({r for _, a in applied for r in a.rules})
    return Item(
        suite="C",
        generator=f"{GENERATOR}@{VERSION}",
        seed=seed,
        anchor=work.work_id,
        domain=work.domain,
        work_kind=work.work_kind,
        entry=entry,
        gold_class="genuine_identity_error" if identity else "genuine_correctable",
        gold_work=gold_work(work),
        gold_fields=gold_fields(work.fields),
        source=work.source_id,
        licence=work.licence,
        registry=work.registry,
        source_record=work.source_record,
        verifying_url=work.verifying_url,
        adjudication=ADJUDICATION_PENDING,
        related_works=tuple(sorted(r.work_id for r in work.relations)),
        corruptions=tuple(c for c, _ in applied),
        expected_diffs=tuple(d for _, a in applied for d in a.diffs),
        expected_rule_ids=tuple(rules),
        hard_cases=work.hard_cases,
        generator_type=applied[0][0],
    )
