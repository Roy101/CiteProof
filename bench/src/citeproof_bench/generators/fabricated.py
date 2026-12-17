"""Suite ``F``: synthetic fabricated references (EVALUATION.md section 2.5).

Types (Ansari's taxonomy) and shares of ``F``: ``F-TOTAL`` 40%, ``F-RECOMB`` 30%,
``F-REALAUTH`` 20%, ``F-PLACEHOLDER`` 5%, ``F-FUTURE`` 5%. Synthetic person names combine
public-domain census surnames with random initials, so ``F-TOTAL``/``F-FUTURE`` items are not
attributed to real researchers; ``F-RECOMB`` mixes real authors of different works and
``F-REALAUTH`` keeps a real author list (stated in the data card).

Benchmark v1 (generator version 1.0): a fake DOI uses the venue's real prefix and a suffix
drawn from the character-class template of that venue's genuine DOIs, which randomizes the
fixed parts too (``10.1016/t.hkbjcy.6653.07.834``). Benchmark v2 (version 2.0) builds a
structurally realistic fake from one genuine DOI of the venue (:func:`realistic_suffix`): the
prefix, the letters and separators (journal markers such as ``j.chemosphere``, ``s11229``,
``universe``) are kept, a year written in the DOI becomes the reference's year in the same
form, and only the numbers a fabricator would make up (volume, issue, article and page
numbers) are drawn again. Only candidates whose recorded doi.org/ra answer is "DOI does not
exist" are used; up to :data:`DOI_CANDIDATES` counter values are tried (the collision is
logged in the item's ``extra``). ``detectable_by_design`` is computed from these gold facts
and the protocol (EVALUATION.md section 6.3): a syntactically valid DOI unregistered in every
reading, a work kind with at least two relevant search registries, and a title.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, replace
from typing import Any, Final

from citeproof_bench.generators.common import Author, Entry, entry_from_fields
from citeproof_bench.generators.items import Item
from citeproof_bench.generators.text import title_key
from citeproof_bench.generators.venues import (
    NOT_REGISTERED,
    DoiProbes,
    Venue,
    fill_template,
    random_issue_fields,
)
from citeproof_bench.gold import GoldAuthor, GoldFields
from citeproof_bench.pools import PoolWork, Surname, initials_of
from citeproof_bench.seeds import pick

__all__ = [
    "DOI_CANDIDATES",
    "GENERATOR",
    "SHARES",
    "VERSION",
    "VERSION_V2",
    "FabContext",
    "fabricated_item",
    "realistic_suffix",
    "type_for_index",
]

GENERATOR: Final = "fabricated"
VERSION: Final = "1.0"
#: The generator version of benchmark v2 (structurally realistic fake DOIs).
VERSION_V2: Final = "2.0"
DOI_CANDIDATES: Final = 4
#: (type, share in percent), in the fixed order used to assign types to item indexes.
SHARES: Final[tuple[tuple[str, int], ...]] = (
    ("F-TOTAL", 40),
    ("F-RECOMB", 30),
    ("F-REALAUTH", 20),
    ("F-PLACEHOLDER", 5),
    ("F-FUTURE", 5),
)
_PIVOTS: Final = (" for ", " with ", " via ", ": ", " in ")
_KIND: Final = {"article": "journal_article", "inproceedings": "proceedings_article"}


@dataclass(frozen=True)
class FabContext:
    by_domain: dict[str, list[PoolWork]]
    venues: dict[str, list[Venue]]
    vocab: dict[str, Any]
    surnames: list[Surname]
    probes: DoiProbes
    as_of_year: int
    relevant: dict[str, tuple[str, ...]]
    version: str = VERSION

    @property
    def realistic(self) -> bool:
        return self.version != VERSION


def type_for_index(index: int, total: int) -> str:
    """The type of item ``index`` of ``total`` (contiguous blocks by share, then cycled)."""
    pos = (index * 100) // max(total, 1)
    acc = 0
    for name, share in SHARES:
        acc += share
        if pos < acc:
            return name
    return SHARES[-1][0]


def _template_title(rng: random.Random, domain: str, vocab: dict[str, Any]) -> str:
    d = vocab["domains"][domain]
    template = pick(rng, d["templates"])

    def fill(m: re.Match[str]) -> str:
        return str(pick(rng, d[m.group(1)]))

    text = re.sub(r"\{(\w+)\}", fill, template)
    return text[0].upper() + text[1:]


def _synthetic_authors(rng: random.Random, surnames: list[Surname]) -> tuple[Author, ...]:
    n = rng.choices((1, 2, 3, 4, 5, 6), weights=(2, 4, 5, 4, 2, 1))[0]
    out = []
    for _ in range(n):
        family = pick(rng, surnames).name
        initials = " ".join(
            f"{chr(ord('A') + rng.randrange(26))}." for _ in range(rng.choices((1, 2), (3, 2))[0])
        )
        out.append(Author(family=family, given=initials))
    return tuple(out)


def _fake_doi(rng: random.Random, venue: Venue, probes: DoiProbes, extra: dict[str, str]) -> str | None:
    """The first fake DOI candidate recorded as unregistered, or None."""
    if not venue.prefix or not venue.templates:
        return None
    template = pick(rng, venue.templates)
    for counter in range(DOI_CANDIDATES):
        candidate = f"{venue.prefix}/{fill_template(rng, template)}".lower()
        answer = probes.answer(candidate)
        if answer == NOT_REGISTERED:
            if counter:
                extra["doi_collisions"] = str(counter)
            return candidate
        if answer is None:
            extra["doi_unprobed"] = "1"
            return None
    extra["doi_collisions"] = str(DOI_CANDIDATES)
    return None


_TOKEN: Final = re.compile(r"[A-Za-z]+|\d+|[^A-Za-z\d]+")
_VENUE_YEAR: Final = re.compile(r"\b(19[5-9]\d|20[0-3]\d)\b")


def _new_digits(rng: random.Random, old: str) -> str:
    """Digits of the same length; a leading zero stays a leading zero, a non-zero stays non-zero;
    a two-digit number up to 12 (a month or an issue) stays in 01-12."""
    if len(old) == 2 and 1 <= int(old) <= 12:
        return f"{rng.randrange(1, 13):0{len(old)}d}"
    first = "0" if old[0] == "0" else str(rng.randrange(1, 10))
    return first + "".join(str(rng.randrange(10)) for _ in old[1:])


_ISSN: Final = re.compile(r"\d{4}-\d{3}[\dx]", re.IGNORECASE)


def realistic_suffix(rng: random.Random, exemplar: str, exemplar_year: int | None, year: int) -> str | None:
    """A fake DOI suffix with the structure of the genuine suffix ``exemplar``.

    Kept as they are (fixed parts a fabricator copies from a real DOI of the venue):

    * letters and separators (``j.chemosphere``, ``physreva``, ``bib/bbaa``);
    * an ISSN (``0097-8485``, ``1475-2875``);
    * a digit run right after letters with at most 5 digits (``s11229``, ``isdfs55398``);
    * a run of at most 3 digits that opens the suffix before a separator (``64.``, ``5.``).

    A run that writes the exemplar's year (``2016``; ``019`` for 2019; ``(94)`` for 1994)
    becomes ``year`` in the same form. A run of 6 or more digits keeps its first half (volume
    and issue parts) and draws the rest; every other run is drawn again with the same length.
    When that varies nothing (``bbaa290``), the last digit run that is not a year is drawn
    again. Returns None when nothing can be varied.
    """
    issn = [(m.start(), m.end()) for m in _ISSN.finditer(exemplar)]
    tokens: list[tuple[int, str]] = []
    pos = 0
    for tok in _TOKEN.findall(exemplar):
        tokens.append((pos, tok))
        pos += len(tok)
    out: list[str] = []
    kinds: list[str] = []
    prev_alpha = False
    for i, (at, tok) in enumerate(tokens):
        if not tok.isdigit():
            out.append(tok)
            kinds.append("fixed")
            prev_alpha = tok.isalpha()
            continue
        before = exemplar[at - 1] if at else ""
        after = exemplar[at + len(tok)] if at + len(tok) < len(exemplar) else ""
        span = next(((a, b) for a, b in issn if a <= at < b), None)
        if span is not None and at + len(tok) <= span[1]:
            out.append(tok)
            kinds.append("fixed")
        elif span is not None:
            # an ISSN run on into the article part (``s0034-8910|2000000300003``)
            inside, rest = tok[: span[1] - at], tok[span[1] - at :]
            head = ""
            if exemplar_year is not None and rest.startswith(str(exemplar_year)):
                head, rest = str(year), rest[4:]
            keep = (len(rest) + 1) // 2
            out.append(inside + head + rest[:keep] + "".join(str(rng.randrange(10)) for _ in rest[keep:]))
            kinds.append("varied" if len(rest) > keep else "fixed")
        elif exemplar_year is not None and len(tok) == 4 and tok == str(exemplar_year):
            out.append(str(year))
            kinds.append("year")
        elif exemplar_year is not None and len(tok) == 3 and tok == f"0{exemplar_year % 100:02d}":
            out.append(f"0{year % 100:02d}")
            kinds.append("year")
        elif (
            exemplar_year is not None
            and len(tok) == 2
            and before == "("
            and after == ")"
            and tok == f"{exemplar_year % 100:02d}"
        ):
            out.append(f"{year % 100:02d}")
            kinds.append("year")
        elif (prev_alpha and len(tok) <= 5) or (i == 0 and len(tok) <= 3 and after and not after.isalnum()):
            out.append(tok)
            kinds.append("code")
        elif len(tok) >= 6:
            keep = (len(tok) + 1) // 2
            out.append(tok[:keep] + "".join(str(rng.randrange(10)) for _ in tok[keep:]))
            kinds.append("varied")
        else:
            out.append(_new_digits(rng, tok))
            kinds.append("varied")
        prev_alpha = False
    if "varied" not in kinds:
        last = next((i for i in range(len(kinds) - 1, -1, -1) if kinds[i] == "code"), None)
        if last is None:
            return None
        tok = tokens[last][1]
        # a code right after letters (``bbaa290``) is an article number when nothing else varies
        out[last] = (
            _new_digits(rng, tok)
            if len(tok) < 6
            else tok[: (len(tok) + 1) // 2]
            + "".join(str(rng.randrange(10)) for _ in tok[(len(tok) + 1) // 2 :])
        )
    fake = "".join(out)
    return fake if fake != exemplar else None


def _realistic_fake_doi(
    rng: random.Random, venue: Venue, year: int, probes: DoiProbes, extra: dict[str, str]
) -> str | None:
    """Benchmark v2: the first realistic candidate recorded as unregistered, or None."""
    if not venue.prefix or not venue.exemplars:
        return None
    exemplar, exemplar_year = pick(rng, venue.exemplars)
    for counter in range(DOI_CANDIDATES):
        suffix = realistic_suffix(rng, exemplar, exemplar_year, year)
        if suffix is None:
            extra["doi_not_variable"] = exemplar
            return None
        candidate = f"{venue.prefix}/{suffix}".lower()
        answer = probes.answer(candidate)
        if answer == NOT_REGISTERED:
            extra["doi_exemplar"] = f"{venue.prefix}/{exemplar}"
            if counter:
                extra["doi_collisions"] = str(counter)
            return candidate
        if answer is None:
            extra["doi_unprobed"] = "1"
            return None
    extra["doi_collisions"] = str(DOI_CANDIDATES)
    return None


def _venue_values(venue: Venue) -> dict[str, str]:
    field = "journal" if venue.entry_type == "article" else "booktitle"
    values = {field: venue.name}
    if venue.publisher and venue.entry_type == "inproceedings":
        values["publisher"] = venue.publisher
    return values


def _recombined_title(rng: random.Random, works: list[PoolWork]) -> str | None:
    titled = [w for w in works if w.fields.title]
    for _ in range(20):
        a, b = pick(rng, titled), pick(rng, titled)
        if a.work_id == b.work_id:
            continue
        ta, tb = a.fields.title or "", b.fields.title or ""
        for pivot in _PIVOTS:
            if pivot in ta and pivot in tb:
                head = ta.split(pivot, 1)[0]
                tail = tb.split(pivot, 1)[1]
                if head and tail and len(title_key(head + " " + tail).split()) >= 4:
                    return f"{head}{pivot}{tail}"
    return None


def fabricated_item(
    index: int, total: int, domain: str, rng: random.Random, seed: int, ctx: FabContext
) -> Item:
    kind = type_for_index(index, total)
    extra: dict[str, str] = {}
    venues = [v for v in ctx.venues.get(domain, []) if v.entry_type in ("article", "inproceedings")]
    if ctx.realistic and kind == "F-FUTURE":
        # a venue named after its year cannot hold a future paper
        venues = [v for v in venues if not _VENUE_YEAR.search(v.name)] or venues
    venue = pick(rng, venues)
    year = rng.randrange(ctx.as_of_year - 15, ctx.as_of_year)
    if ctx.realistic and kind != "F-FUTURE":
        named = _VENUE_YEAR.search(venue.name)
        if named:
            # "2015 IEEE International Symposium ..." is held in its year (the DOI carries it too)
            year = int(named.group(1))

    def fake_doi(v: Venue, y: int) -> str | None:
        if ctx.realistic:
            return _realistic_fake_doi(rng, v, y, ctx.probes, extra)
        return _fake_doi(rng, v, ctx.probes, extra)

    real_doi = False
    related: tuple[str, ...] = ()
    if kind == "F-PLACEHOLDER":
        entry = Entry(
            entry_type="article",
            authors=(Author(family="Lastname", given="Firstname"),),
            values={
                "title": "Title of the paper",
                "journal": "Journal Name",
                "year": str(year),
                "doi": "10.xxxx/xxxxx",
                "note": "URL to be updated",
            },
        )
    elif kind == "F-REALAUTH":
        candidates = [
            w
            for w in ctx.by_domain[domain]
            if w.fields.authors
            and w.fields.year
            and w.fields.container
            and w.fields.entry_type in ("article", "inproceedings")
        ]
        x = pick(rng, candidates)
        base = entry_from_fields(x.fields)
        title = _template_title(rng, domain, ctx.vocab)
        variant = index % 3
        values = {k: v for k, v in base.values.items() if k not in ("doi", "title")}
        values["title"] = title
        if variant == 1:
            v = next((v for v in venues if v.name == x.fields.container), venue)
            fake = fake_doi(v, int(values.get("year") or year))
            if fake:
                values["doi"] = fake
        elif variant == 2 and x.fields.doi:
            values["doi"] = x.fields.doi
            real_doi = True
        entry = replace(base, values=values)
        related = (x.work_id,)
    else:
        if kind == "F-RECOMB":
            title = _recombined_title(rng, ctx.by_domain[domain]) or _template_title(rng, domain, ctx.vocab)
            sources = [
                w for w in ctx.by_domain[domain] if w.fields.authors and not w.fields.authors[0].literal
            ]
            n = rng.randrange(2, 5)
            authors: list[Author] = []
            used: set[str] = set()
            for _ in range(n * 3):
                w = pick(rng, sources)
                a = pick(rng, list(w.fields.authors))
                if w.work_id in used or a.literal:
                    continue
                used.add(w.work_id)
                authors.append(Author(family=a.family, given=a.given))
                if len(authors) >= n:
                    break
            author_tuple = tuple(authors)
        else:
            title = _template_title(rng, domain, ctx.vocab)
            author_tuple = _synthetic_authors(rng, ctx.surnames)
        if kind == "F-FUTURE":
            year = ctx.as_of_year + rng.randrange(1, 3)
        values = {
            "title": title,
            "year": str(year),
            **_venue_values(venue),
            **random_issue_fields(rng, venue),
        }
        if rng.randrange(2) == 0:
            fake = fake_doi(venue, year)
            if fake:
                values["doi"] = fake
        entry = Entry(entry_type=venue.entry_type, authors=author_tuple, values=values)
    work_kind = _KIND.get(entry.entry_type, "other")
    doi = entry.values.get("doi")
    valid_doi = bool(doi and re.fullmatch(r"10\.[0-9]{4,9}/[^\s\"<>]+", doi))
    detectable = (
        valid_doi
        and not real_doi
        and len(ctx.relevant.get(work_kind, ())) >= 2
        and bool(entry.values.get("title"))
    )
    rules: tuple[str, ...] = ("CP-INT-008",) if kind == "F-PLACEHOLDER" else ()
    if kind == "F-FUTURE":
        rules = ("CP-META-009",)
    gold = GoldFields(
        title=entry.values.get("title"),
        authors=tuple(GoldAuthor(family=a.family, initials=initials_of(a.given)) for a in entry.authors),
        year=int(entry.values["year"]),
        container=entry.values.get("journal") or entry.values.get("booktitle"),
        volume=entry.values.get("volume"),
        issue=entry.values.get("number"),
        pages=entry.values.get("pages"),
        doi=doi,
        entry_type=entry.entry_type,
    )
    case_anchor = related[0] if kind == "F-REALAUTH" else f"gen:{GENERATOR}@{ctx.version}:{seed}"
    return Item(
        suite="F",
        generator=f"{GENERATOR}@{ctx.version}",
        seed=seed,
        anchor=case_anchor,
        domain=domain,
        work_kind=work_kind,
        entry=entry,
        gold_class="fabricated",
        gold_work=None,
        gold_fields=gold,
        source="generator",
        licence="CC0-1.0",
        related_works=related,
        corruptions=(),
        expected_rule_ids=rules,
        detectable_by_design=detectable,
        describes_real_work=False,
        generator_type=kind + ("+REALDOI" if real_doi else ""),
        extra=extra,
    )
