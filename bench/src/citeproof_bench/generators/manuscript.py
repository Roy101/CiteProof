"""Suite ``K``: synthetic LaTeX manuscripts with planted consistency defects (EVALUATION.md section 2.12).

A manuscript is ``main.tex`` plus ``refs.bib`` built from genuine works of one split. Body text
comes from a small template grammar written by the maintainers and carries canary tokens
(``cpcanary<hex>``) for the privacy audit: they must never appear in an outbound query.

Planted defects (gold :class:`~citeproof_bench.gold.GoldIssue`, ``polarity = expected``):
``K-MISSING`` (CP-COV-001), ``K-UNCITED`` (CP-COV-002), ``K-DUP`` (CP-DUP-001/002, CP-DUP-004),
``K-VENUE-MIX`` (CP-CONS-001), ``K-AUTH-MIX`` (CP-CONS-002), ``K-CASE`` (CP-CONS-003) and, in
author-year manuscripts, ``K-ATTR`` (CP-CONS-004).

Controls (``polarity = forbidden``): ``\\cite`` inside a comment, inside ``\\iffalse`` and inside
``verbatim``; an entry listed only by ``\\nocite``; a correct ``et al.`` attribution.
``K-ORDER`` needs a rendered numeric ``.bbl`` and is covered by suite ``S`` (``S-ORDER``).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from typing import Final

from citeproof_bench.generators.common import Entry, entry_from_fields, format_bib, make_key
from citeproof_bench.gold import GoldCitation, GoldIssue
from citeproof_bench.pools import PoolWork
from citeproof_bench.seeds import base32_tag, pick, shuffled

__all__ = ["DEFECTS", "GENERATOR", "VERSION", "Manuscript", "build_manuscript"]

GENERATOR: Final = "manuscript"
VERSION: Final = "1.0"
DEFECTS: Final[tuple[str, ...]] = (
    "K-MISSING",
    "K-UNCITED",
    "K-DUP",
    "K-VENUE-MIX",
    "K-AUTH-MIX",
    "K-CASE",
    "K-ATTR",
)
_SENTENCES: Final[tuple[str, ...]] = (
    "Earlier studies examined the question from several directions",
    "A related line of work proposed a different formulation",
    "The approach builds on results reported before",
    "Several authors have measured this effect in practice",
    "This observation agrees with previous findings",
    "Comparable settings were analysed in detail",
    "The method extends a framework described elsewhere",
)


@dataclass
class Manuscript:
    case_id: str
    split: str
    style: str
    author_year: bool
    tex: str = ""
    bib: str = ""
    keys: dict[str, PoolWork] = field(default_factory=dict)
    cite_order: list[str] = field(default_factory=list)
    nocite: list[str] = field(default_factory=list)
    citations: list[GoldCitation] = field(default_factory=list)
    issues: list[GoldIssue] = field(default_factory=list)
    defects: list[str] = field(default_factory=list)
    controls: list[str] = field(default_factory=list)
    works: set[str] = field(default_factory=set)


def _lk(key: str) -> str:
    return f"key:{key.casefold()}"


def _initials(given: str) -> str:
    return " ".join("-".join(f"{p[0]}." for p in w.split("-") if p) for w in given.replace(".", " ").split())


def _full_given(e: Entry) -> bool:
    return any(len(x) > 2 for a in e.authors for x in a.given.replace(".", " ").split())


def build_manuscript(
    case_id: str, split: str, seed: int, rng: random.Random, works: list[PoolWork], *, author_year: bool
) -> Manuscript:
    style = "plainnat" if author_year else "unsrt"
    m = Manuscript(case_id=case_id, split=split, style=style, author_year=author_year)
    usable = [
        w
        for w in works
        if w.registry is not None
        and w.fields.title
        and w.fields.authors
        and w.fields.year is not None
        and not any(a.literal for a in w.fields.authors)
        and w.fields.entry_type in ("article", "inproceedings")
    ]
    chosen: list[PoolWork] = []
    for w in shuffled(rng, usable):
        if w.work_id in m.works or any(r.work_id in m.works for r in w.relations):
            continue
        chosen.append(w)
        m.works.add(w.work_id)
        m.works.update(r.work_id for r in w.relations)
        if len(chosen) >= rng.randrange(15, 26):
            break
    entries: dict[str, Entry] = {}
    taken: set[str] = set()
    full_names = [w for w in chosen if _full_given(entry_from_fields(w.fields))]
    for w in chosen:
        e = entry_from_fields(w.fields)
        if full_names:
            # a consistent author style unless K-AUTH-MIX is planted: initials everywhere
            e = replace(e, authors=tuple(replace(a, given=_initials(a.given)) for a in e.authors))
        key = make_key(e, case_id, len(taken), taken=taken)
        taken.add(key)
        entries[key] = e
        m.keys[key] = w
    keys = list(entries)
    available = list(DEFECTS if author_year else [d for d in DEFECTS if d != "K-ATTR"])
    defects = shuffled(rng, available)[: rng.randrange(2, 5)]
    uncited: list[str] = []
    extra_cites: list[tuple[str, str]] = []  # (sentence, cite command)
    for d in defects:
        if d == "K-MISSING":
            ghost = f"missing{base32_tag(case_id, 'ghost', length=6)}"
            extra_cites.append((pick(rng, _SENTENCES), f"\\cite{{{ghost}}}"))
            m.issues.append(_issue(m, d, ("CP-COV-001",), None, ghost))
        elif d == "K-UNCITED":
            k = keys[-1]
            uncited.append(k)
            m.issues.append(_issue(m, d, ("CP-COV-002",), _lk(k), None))
        elif d == "K-DUP":
            k = keys[0]
            e = entries[k]
            if not e.values.get("doi"):
                continue
            dup = replace(e, authors=tuple(replace(a, given=_initials(a.given)) for a in e.authors))
            dk = make_key(dup, case_id, "dup", taken=taken)
            taken.add(dk)
            entries[dk] = dup
            m.keys[dk] = m.keys[k]
            extra_cites.append((pick(rng, _SENTENCES), f"\\cite{{{dk}}}"))
            m.issues.append(
                _issue(
                    m,
                    d,
                    ("CP-DUP-001", "CP-DUP-002", "CP-DUP-004"),
                    _lk(dk),
                    None,
                    note=f"duplicate of {_lk(k)}",
                )
            )
        elif d == "K-VENUE-MIX":
            target = next(
                (
                    k
                    for k in keys
                    if m.keys[k].fields.container_short
                    and entries[k].values.get("journal")
                    and m.keys[k].fields.container_short != entries[k].values["journal"]
                ),
                None,
            )
            if target is None:
                continue
            entries[target] = entries[target].with_values(journal=m.keys[target].fields.container_short)
            m.issues.append(
                _issue(m, d, ("CP-CONS-001",), None, None, note=f"abbreviated venue in {_lk(target)}")
            )
        elif d == "K-AUTH-MIX":
            targets = [k for k in keys if _full_given(entry_from_fields(m.keys[k].fields))]
            if len(targets) < 2:
                continue
            k = targets[0]
            entries[k] = replace(entries[k], authors=entry_from_fields(m.keys[k].fields).authors)
            m.issues.append(_issue(m, d, ("CP-CONS-002",), None, None, note=f"full given names in {_lk(k)}"))
        elif d == "K-CASE":
            if style not in ("plainnat", "unsrt"):
                continue
            target = next(
                (
                    k
                    for k in keys
                    if any(
                        sum(c.isupper() for c in t) >= 2
                        for t in (entries[k].values.get("title") or "").split()[1:]
                    )
                ),
                None,
            )
            if target is None:
                continue
            entries[target] = replace(entries[target], protect_title=False)
            m.issues.append(_issue(m, d, ("CP-CONS-003",), _lk(target), None))
        elif d == "K-ATTR":
            k = keys[1]
            w = m.keys[k]
            wrong_year = (w.fields.year or 2000) + pick(rng, [-2, -1, 1, 2])
            name = w.fields.authors[0].family
            extra_cites.append(
                (f"{name} et al. ({wrong_year}) reported a related result", f"~\\citep{{{k}}}")
            )
            m.issues.append(_issue(m, d, ("CP-CONS-004",), _lk(k), None))
        m.defects.append(d)
    nocite_key: str | None = None
    if "K-UNCITED" not in m.defects and len(keys) > 3:
        nocite_key = keys[-1]
        m.nocite.append(nocite_key)
        m.issues.append(_issue(m, "CONTROL-NOCITE", ("CP-COV-002",), _lk(nocite_key), None, forbidden=True))
        m.controls.append("CONTROL-NOCITE")
    cited = [k for k in keys if k not in uncited and k != nocite_key]
    canary = f"cpcanary{base32_tag(case_id, 'canary', length=10)}"
    body: list[tuple[str, list[tuple[str, list[str]]]]] = []
    cmd_plain = "\\citep" if author_year else "\\cite"
    i = 0
    while i < len(cited):
        group = cited[i : i + rng.randrange(1, 3)]
        i += len(group)
        sentence = pick(rng, _SENTENCES)
        body.append((f"{sentence} {cmd_plain}{{{','.join(group)}}}.", [(cmd_plain, group)]))
        if (
            author_year
            and rng.random() < 0.25
            and len(group) == 1
            and len(m.keys[group[0]].fields.authors) >= 3
        ):
            w = m.keys[group[0]]
            body.append(
                (
                    f"As {w.fields.authors[0].family} et al. ({w.fields.year}) showed~\\citep{{{group[0]}}}, "
                    "the effect is robust.",
                    [("\\citep", [group[0]])],
                )
            )
            if "CONTROL-ETAL" not in m.controls:
                m.controls.append("CONTROL-ETAL")
                m.issues.append(
                    _issue(m, "CONTROL-ETAL", ("CP-CONS-004",), _lk(group[0]), None, forbidden=True)
                )
    for sentence, cite in extra_cites:
        cmd, _, rest = cite.partition("{")
        body.append(
            (
                f"{sentence}{'' if cite.startswith('~') else ' '}{cite}.",
                [(cmd.lstrip("~"), [rest.rstrip("}")])],
            )
        )
    ghost_c = f"comment{base32_tag(case_id, 'comment', length=6)}"
    ghost_i = f"iffalse{base32_tag(case_id, 'iffalse', length=6)}"
    ghost_v = f"verbatim{base32_tag(case_id, 'verbatim', length=6)}"
    for ghost, code in (
        (ghost_c, "CONTROL-COMMENT"),
        (ghost_i, "CONTROL-IFFALSE"),
        (ghost_v, "CONTROL-VERBATIM"),
    ):
        m.issues.append(_issue(m, code, ("CP-COV-001",), None, ghost, forbidden=True))
        m.controls.append(code)
    body = shuffled(rng, body)
    order: list[str] = []
    for _line, cites in body:
        for cmd, ks in cites:
            m.citations.append(
                GoldCitation(order=len(m.citations) + 1, command=cmd.lstrip("\\"), keys=tuple(ks))
            )
            order.extend(k for k in ks if k not in order)
    text = [line for line, _ in body]
    package = "\\usepackage[numbers]{natbib}" if not author_year else "\\usepackage{natbib}"
    lines = [
        "\\documentclass{article}",
        "\\usepackage[T1]{fontenc}",
        "\\usepackage{amssymb}",
        "\\usepackage{url}",
        package,
        "\\begin{document}",
        f"\\section{{Introduction {canary}}}",
        f"% earlier draft: \\cite{{{ghost_c}}}",
        *text[: len(text) // 2],
        "\\iffalse",
        f"Removed paragraph \\cite{{{ghost_i}}}.",
        "\\fi",
        "\\section{Discussion}",
        *text[len(text) // 2 :],
        "\\begin{verbatim}",
        f"\\cite{{{ghost_v}}}",
        "\\end{verbatim}",
    ]
    if m.nocite:
        lines.append(f"\\nocite{{{','.join(m.nocite)}}}")
    lines += [f"\\bibliographystyle{{{style}}}", "\\bibliography{refs}", "\\end{document}", ""]
    m.tex = "\n".join(lines)
    m.cite_order = order + [k for k in m.nocite if k not in order]
    m.bib = format_bib([(k, entries[k]) for k in shuffled(rng, list(entries))])
    del seed
    return m


def _issue(
    m: Manuscript,
    code: str,
    rules: tuple[str, ...],
    lk: str | None,
    disc: str | None,
    *,
    note: str | None = None,
    forbidden: bool = False,
) -> GoldIssue:
    return GoldIssue(
        case_id=m.case_id,
        suite="K",
        split=m.split,
        track="tex",
        code=code,
        rule_ids=rules,
        logical_key=lk,
        discriminator=disc,
        polarity="forbidden" if forbidden else "expected",
        note=note,
    )
