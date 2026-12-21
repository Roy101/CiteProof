# ruff: noqa: RUF001
"""Unseen-shapes stress set: reference strings in hand-written style rules that no development
step of the list reader was tuned on, with made-up names, titles and journal abbreviations.

``python -m citeproof_bench.devtools.unseen --out DIR [--per-style N]`` (no network, reader only)

The set measures whether the reader's reading caps generalise beyond the renderings it was
developed on (EVALUATION.md section 2.18). It differs from the CSL stress set on purpose:

* **style rules** written here by hand, not CSL files: AMA, Nature, Science, ACS, APS (no article
  title), RSC (no article title), Chicago author-date and notes-bibliography, MLA 9, Harvard
  (Cite Them Right), CSE name-year, APA 6, DIN 1505, IEEE (full names), Elsevier numbered,
  Cell, MHRA, ASA, LNCS and dotted Vancouver;
* **made-up vocabulary**: family and given names are built from syllables, journal names from
  made-up words, and the journal abbreviations cut those words (``Qorvel. Brandit. Lett.``), so
  no rule can rest on a list of known names or abbreviations;
* **layouts**: one reference per line (noise ``line``), a blank line between references
  (``blank``) and a hanging indent with wrapped lines (``indent``). The same lists are read in
  every layout, so a reading that changes with the layout shows a missing content check.

Every reference is a journal article with a year, volume, pages and (in half of them) a DOI
under the test prefix ``10.9999``. Reading and scoring are those of :mod:`citeproof_bench.stress`
(``core_wrong``: read ``readable`` with title, authors, year or DOI asserted and wrong;
``unreadable_all``). Output: ``cells.json`` (one cell per style and layout, part
``unseen-shapes``, the format of the stress set's cells) and ``findings.jsonl``.

The set is held to T-P4 (``core_wrong`` <= 0.1% of the references read ``readable``, in every
style and layout) and to the merged and silent-DOI counts. Its unreadable counts are reported
but not held to T-P7: no layout is named ``clean`` because four of its styles are outside the
reader's grammars by design (APS and RSC print no article title, DIN 1505 and MHRA are not
among the list grammars), and for them ``unreadable`` is the right outcome.

Rules: these renderings are never used to tune a rule one string at a time; a regression test
for a fix is written from the general rule with its own made-up strings. Deterministic (seeded).
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

__all__ = ["STYLES", "UWork", "build", "main", "make_works"]

_ONSETS: Final = (
    "b",
    "br",
    "c",
    "d",
    "dr",
    "f",
    "g",
    "gr",
    "h",
    "k",
    "l",
    "m",
    "n",
    "p",
    "r",
    "s",
    "t",
    "v",
    "z",
)
_VOWELS: Final = ("a", "e", "i", "o", "u", "ai", "ei", "ou")
_CODAS: Final = ("", "", "n", "r", "l", "s", "m", "nd", "rt", "sk")
_PARTICLES: Final = ("van", "de", "von", "da", "Le", "Mac")
_TITLE_WORDS: Final = (
    "analysis",
    "patterns",
    "dynamics",
    "effects",
    "variation",
    "response",
    "transport",
    "growth",
    "structure",
    "stability",
    "models",
    "evidence",
    "change",
    "networks",
    "regulation",
    "exposure",
    "signals",
    "estimation",
    "coastal",
    "urban",
    "thermal",
    "early",
    "seasonal",
    "long-term",
    "regional",
    "adaptive",
    "spatial",
    "molecular",
    "social",
    "rural",
    "local",
    "global",
    "repeated",
    "mixed",
)
_LINKS: Final = ("of", "in", "and", "for", "under", "across", "during", "with")
_JOURNAL_FORMS: Final = (
    "Journal of {a} {b}",
    "{a} {b} Letters",
    "Annals of {a} {b}",
    "{a} {b} Review",
    "{a} {b}",
)


def _word(rng: random.Random, syllables: int) -> str:
    return "".join(rng.choice(_ONSETS) + rng.choice(_VOWELS) + rng.choice(_CODAS) for _ in range(syllables))


def _cap(word: str) -> str:
    return word[:1].upper() + word[1:]


@dataclass(frozen=True)
class UWork:
    """One made-up journal article."""

    key: str
    persons: tuple[tuple[str, str], ...]  # (family, given)
    title: str
    journal: str
    abbrev: str
    year: int
    volume: str
    issue: str
    first: int
    last: int
    doi: str | None


def make_works(n: int, seed: str) -> list[UWork]:
    rng = random.Random(seed)  # noqa: S311 (a seeded generator of test strings)
    out: list[UWork] = []
    for i in range(n):
        persons: list[tuple[str, str]] = []
        for _ in range(rng.choice((1, 2, 2, 3, 3, 4, 6))):
            family = _cap(_word(rng, rng.choice((1, 2, 2, 3))))
            if rng.random() < 0.08:
                family = (
                    f"{rng.choice(_PARTICLES)} {family}"
                    if rng.random() < 0.5
                    else f"{family}-{_cap(_word(rng, 1))}"
                )
            given = _cap(_word(rng, rng.choice((1, 2))))
            if rng.random() < 0.3:
                given += " " + _cap(_word(rng, 1))
            persons.append((family, given))
        words = [rng.choice(_TITLE_WORDS) for _ in range(rng.randint(3, 6))]
        words.insert(rng.randint(1, len(words) - 1), rng.choice(_LINKS))
        words.insert(rng.randint(1, len(words)), _word(rng, 2))
        title = _cap(" ".join(words))
        if rng.random() < 0.25:
            title += ": " + " ".join(rng.choice(_TITLE_WORDS) for _ in range(rng.randint(2, 4)))
        if rng.random() < 0.1:
            title += "?"
        a, b = _cap(_word(rng, 3)), _cap(_word(rng, 2))
        form = rng.choice(_JOURNAL_FORMS)
        journal = form.format(a=a, b=b)
        abbrev = " ".join(
            (
                "J."
                if w == "Journal"
                else "Ann."
                if w == "Annals"
                else "Lett."
                if w == "Letters"
                else "Rev."
                if w == "Review"
                else w[: rng.randint(3, 6)] + "."
            )
            for w in journal.split()
            if w != "of"
        )
        year = rng.randint(1975, 2024)
        first = rng.randint(1, 2400)
        out.append(
            UWork(
                key=f"u{i:04d}",
                persons=tuple(persons),
                title=title,
                journal=journal,
                abbrev=abbrev,
                year=year,
                volume=str(rng.randint(1, 140)),
                issue=str(rng.randint(1, 12)),
                first=first,
                last=first + rng.randint(3, 30),
                doi=f"10.9999/unseen.{year}.{i:04d}" if i % 2 == 0 else None,
            )
        )
    return out


def _initials(given: str, dots: bool = True, space: bool = True) -> str:
    parts = [g[0] + ("." if dots else "") for g in given.replace("-", " ").split()]
    return (" " if space and dots else "").join(parts)


def _inv(p: tuple[str, str], dots: bool = True, comma: bool = True, space: bool = True) -> str:
    return f"{p[0]}{',' if comma else ''} {_initials(p[1], dots, space)}"


def _fwd(p: tuple[str, str]) -> str:
    return f"{_initials(p[1])} {p[0]}"


def _join(names: Sequence[str], last: str, sep: str = ", ", oxford: bool = True) -> str:
    if len(names) == 1:
        return names[0]
    head = sep.join(names[:-1])
    return f"{head}{',' if oxford and len(names) > 2 else ''} {last} {names[-1]}"


def _doi(w: UWork, form: str = "https://doi.org/{}") -> str:
    return form.format(w.doi) if w.doi else ""


def _pp(w: UWork, dash: str = "–") -> str:
    return f"{w.first}{dash}{w.last}"


def _tail(s: str, w: UWork, form: str = " https://doi.org/{}", end: str = "") -> str:
    return s + (form.format(w.doi) + end if w.doi else "")


def _ama(w: UWork) -> str:
    names = ", ".join(_inv(p, dots=False, comma=False, space=False) for p in w.persons[:6])
    s = f"{names}. {w.title}. {w.abbrev.replace('.', '')}. {w.year};{w.volume}({w.issue}):{_pp(w, '-')}."
    return _tail(s, w, " doi:{}")


def _nature(w: UWork) -> str:
    names = [_inv(p) for p in w.persons]
    au = names[0] + " et al." if len(names) > 5 else _join(names, "&", oxford=False)
    return _tail(f"{au} {w.title}. {w.abbrev} {w.volume}, {_pp(w)} ({w.year}).", w)


def _science(w: UWork) -> str:
    au = ", ".join(_fwd(p) for p in w.persons)
    return _tail(f"{au}, {w.title}. {w.abbrev} {w.volume}, {w.first} ({w.year}).", w, " doi:{}")


def _acs(w: UWork) -> str:
    au = "; ".join(_inv(p) for p in w.persons)
    return _tail(f"{au} {w.title}. {w.abbrev} {w.year}, {w.volume} ({w.issue}), {_pp(w)}.", w, " DOI: {}")


def _aps(w: UWork) -> str:
    au = _join([_fwd(p) for p in w.persons], "and")
    return f"{au}, {w.abbrev} {w.volume}, {w.first} ({w.year})."


def _rsc(w: UWork) -> str:
    au = _join([_fwd(p) for p in w.persons], "and", oxford=False)
    return f"{au}, {w.abbrev}, {w.year}, {w.volume}, {_pp(w)}."


def _chicago_ad(w: UWork) -> str:
    first = f"{w.persons[0][0]}, {w.persons[0][1]}"
    rest = [f"{g} {f}" for f, g in w.persons[1:]]
    au = _join([first, *rest], "and")
    return _tail(
        f"{au}. {w.year}. “{w.title}.” {w.journal} {w.volume} ({w.issue}): {_pp(w)}.",
        w,
        " https://doi.org/{}",
        ".",
    )


def _chicago_nb(w: UWork) -> str:
    first = f"{w.persons[0][0]}, {w.persons[0][1]}"
    rest = [f"{g} {f}" for f, g in w.persons[1:]]
    au = _join([first, *rest], "and")
    return _tail(
        f"{au}. “{w.title}.” {w.journal} {w.volume}, no. {w.issue} ({w.year}): {_pp(w)}.",
        w,
        " https://doi.org/{}",
        ".",
    )


def _mla(w: UWork) -> str:
    f, g = w.persons[0]
    au = (
        f"{f}, {g}"
        if len(w.persons) == 1
        else f"{f}, {g}, and {w.persons[1][1]} {w.persons[1][0]}"
        if len(w.persons) == 2
        else f"{f}, {g}, et al"
    )
    return _tail(
        f"{au}. “{w.title}.” {w.journal}, vol. {w.volume}, no. {w.issue}, {w.year}, pp. {_pp(w)}.",
        w,
        " https://doi.org/{}",
        ".",
    )


def _harvard(w: UWork) -> str:
    au = _join([_inv(p, space=False) for p in w.persons], "and", oxford=False)
    s = f"{au} ({w.year}) ‘{w.title}’, {w.journal}, {w.volume}({w.issue}), pp. {_pp(w)}."
    return _tail(s, w, " Available at: https://doi.org/{}", ".")


def _cse(w: UWork) -> str:
    au = ", ".join(_inv(p, dots=False, comma=False, space=False) for p in w.persons)
    return _tail(
        f"{au}. {w.year}. {w.title}. {w.abbrev.replace('.', '')}. {w.volume}({w.issue}):{_pp(w, '-')}.",
        w,
        " doi:{}.",
    )


def _apa6(w: UWork) -> str:
    au = _join([_inv(p) for p in w.persons], "&")
    return _tail(f"{au} ({w.year}). {w.title}. {w.journal}, {w.volume}({w.issue}), {_pp(w)}.", w, " doi:{}")


def _din(w: UWork) -> str:
    au = " ; ".join(f"{f.upper()}, {g}" for f, g in w.persons[:3]) + (
        " ; u. a." if len(w.persons) > 3 else ""
    )
    return f"{au}: {w.title}. In: {w.journal} {w.volume} ({w.year}), Nr. {w.issue}, S. {_pp(w)}"


def _ieee_full(w: UWork) -> str:
    au = _join([f"{g} {f}" for f, g in w.persons], "and")
    return _tail(
        f"{au}, “{w.title},” {w.journal}, vol. {w.volume}, no. {w.issue}, pp. {_pp(w)}, {w.year}.",
        w,
        " doi: {}.",
    )


def _elsevier_num(w: UWork) -> str:
    au = ", ".join(_fwd(p) for p in w.persons)
    return _tail(f"{au}, {w.title}, {w.abbrev} {w.volume} ({w.year}) {_pp(w)}.", w, " https://doi.org/{}.")


def _cell(w: UWork) -> str:
    au = _join([_inv(p, space=False) for p in w.persons], "and", oxford=False)
    return _tail(f"{au} ({w.year}). {w.title}. {w.journal} {w.volume}, {_pp(w)}.", w, " https://doi.org/{}.")


def _mhra(w: UWork) -> str:
    first = f"{w.persons[0][0]}, {w.persons[0][1]}"
    rest = [f"{g} {f}" for f, g in w.persons[1:3]]
    au = _join([first, *rest], "and")
    return f"{au}, ‘{w.title}’, {w.journal}, {w.volume} ({w.year}), {_pp(w)}"


def _asa(w: UWork) -> str:
    first = f"{w.persons[0][0]}, {w.persons[0][1]}"
    rest = [f"{g} {f}" for f, g in w.persons[1:]]
    au = _join([first, *rest], "and")
    return f"{au}. {w.year}. “{w.title}.” {w.journal} {w.volume}({w.issue}):{_pp(w)}."


def _lncs(w: UWork) -> str:
    au = ", ".join(_inv(p) for p in w.persons)
    return _tail(
        f"{au}: {w.title}. {w.abbrev} {w.volume}({w.issue}), {_pp(w)} ({w.year}).", w, " https://doi.org/{}"
    )


def _vancouver_dotted(w: UWork) -> str:
    au = ", ".join(_inv(p, dots=False, comma=False, space=False) for p in w.persons[:6])
    return _tail(f"{au}. {w.title}. {w.abbrev} {w.year};{w.volume}({w.issue}):{_pp(w, '-')}.", w, " doi:{}")


#: style id -> (renderer, numbered label form or None)
STYLES: Final[dict[str, tuple[Callable[[UWork], str], str | None]]] = {
    "ama": (_ama, "{}."),
    "nature": (_nature, "{}."),
    "science": (_science, "{}."),
    "acs": (_acs, "({})"),
    "aps": (_aps, "[{}]"),
    "rsc": (_rsc, "{}"),
    "chicago_ad": (_chicago_ad, None),
    "chicago_nb": (_chicago_nb, None),
    "mla9": (_mla, None),
    "harvard_ctr": (_harvard, None),
    "cse_ny": (_cse, None),
    "apa6": (_apa6, None),
    "din": (_din, "[{}]"),
    "ieee_full": (_ieee_full, "[{}]"),
    "elsevier_num": (_elsevier_num, "[{}]"),
    "cell": (_cell, None),
    "mhra": (_mhra, None),
    "asa": (_asa, None),
    "lncs": (_lncs, "{}."),
    "vancouver_dotted": (_vancouver_dotted, "{}."),
}
LAYOUTS: Final = ("line", "blank", "indent")
LIST_SIZE: Final = 15


def _wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in text.split(" "):
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    if cur:
        lines.append(cur)
    return lines


def _assemble(style: str, works: Sequence[UWork], layout: str) -> tuple[str, list[tuple[UWork, int, int]]]:
    render, label = STYLES[style]
    parts: list[str] = []
    spans: list[tuple[UWork, int, int]] = []
    pos = 0
    for i, w in enumerate(works, 1):
        body = render(w)
        if label is not None:
            body = f"{label.format(i)} {body}"
        if layout == "indent":
            body = "\n   ".join(_wrap(body, 78))
        sep = "" if i == 1 else ("\n\n" if layout == "blank" else "\n")
        pos += len(sep)
        parts.append(sep + body)
        spans.append((w, pos, pos + len(body)))
        pos += len(body)
    return "".join(parts) + "\n", spans


def _gold(
    text: str, spans: Sequence[tuple[UWork, int, int]], style: str, layout: str
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for order, (w, start, end) in enumerate(spans, 1):
        line = text.count("\n", 0, start) + 1
        out.append(
            {
                "order": order,
                "key": w.key,
                "start": start,
                "end": end,
                "line": line,
                "end_line": line + text.count("\n", start, end),
                "style": style,
                "noise": layout,
                "damaged": False,
                "doi_input": w.doi is not None,
                "fields": {
                    "title": w.title,
                    "authors": [
                        {"family": f, "initials": _initials(g), "literal": False} for f, g in w.persons
                    ],
                    "authors_truncated": False,
                    "year": w.year,
                    "container": w.journal,
                    "volume": w.volume,
                    "issue": w.issue,
                    "pages": f"{w.first}-{w.last}",
                    "doi": w.doi,
                    "entry_type": "article",
                },
            }
        )
    return out


def build(
    per_style: int = 60, seed: str = "unseen-shapes@1"
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(cells, findings) of the whole set."""
    from citeproof_bench.stress import read_list, score_list

    cells: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    for style in STYLES:
        works = make_works(per_style, f"{seed}:{style}")
        lists = [works[i : i + LIST_SIZE] for i in range(0, len(works), LIST_SIZE)]
        for layout in LAYOUTS:
            total: Counter[str] = Counter()
            for n, chunk in enumerate(lists):
                text, spans = _assemble(style, chunk, layout)
                _, records = read_list(text)
                counts, found = score_list(_gold(text, spans, style, layout), records)
                total.update({k: v for k, v in counts.items() if isinstance(v, int)})
                for f in found:
                    findings.append({"style": style, "noise": layout, "list": n, **f})
            cells.append(
                {"part": "unseen-shapes", "style": style, "noise": layout, "lists": len(lists), **total}
            )
    return cells, findings


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-style", type=int, default=60)
    a = ap.parse_args(argv)
    cells, findings = build(a.per_style)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "cells.json").write_text(json.dumps(cells, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    with (a.out / "findings.jsonl").open("w", encoding="utf-8") as fh:
        for f in findings:
            fh.write(json.dumps(f, ensure_ascii=False, sort_keys=True, default=list) + "\n")
    readable = sum(c.get("readable", 0) for c in cells)
    wrong = sum(c.get("core_wrong", 0) for c in cells)
    entries = sum(c.get("entries", 0) for c in cells)
    unread = sum(c.get("unreadable_all", 0) for c in cells)
    print(
        f"unseen-shapes: {entries} references, {readable} readable, {wrong} core-wrong, {unread} unreadable"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
