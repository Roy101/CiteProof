"""Pool-derived venue table and DOI probes used by the synthetic generators.

* :func:`venue_table` derives, per domain, the real venues of the genuine pool with their DOI
  prefix, the character-class templates of their genuine DOI suffixes and their volume, issue
  and page ranges (EVALUATION.md section 3, "venues with DOI-suffix templates and
  volume/page ranges"). It is a pure function of the pool and is written to
  ``corpus/pools-derived/venues.jsonl`` for inspection.
* :class:`DoiProbes` holds the doi.org/ra answers recorded for candidate DOIs (fake DOIs of
  ``F`` and one-character typos of ``W``). Generators only use a candidate whose answer is known;
  the build lists the candidates it still needs (``probe-requests.txt``) and
  ``citeproof-bench source doi-probes`` asks doi.org/ra for them.
"""

from __future__ import annotations

import json
import pathlib
import random
import re
from dataclasses import dataclass
from typing import Final

from citeproof_bench.pools import PoolWork, load_jsonl
from citeproof_bench.seeds import pick

__all__ = ["NOT_REGISTERED", "DoiProbes", "Venue", "fill_template", "suffix_template", "venue_table"]

NOT_REGISTERED: Final = "DOI does not exist"


def suffix_template(suffix: str) -> str:
    """Character classes of a DOI suffix: digit -> 9, lower -> a, upper -> A, others kept."""
    out = []
    for c in suffix:
        if c.isdigit():
            out.append("9")
        elif c.isalpha() and c.isascii():
            out.append("a" if c.islower() else "A")
        else:
            out.append(c)
    return "".join(out)


def fill_template(rng: random.Random, template: str) -> str:
    out = []
    for c in template:
        if c == "9":
            out.append(str(rng.randrange(10)))
        elif c == "a":
            out.append(chr(ord("a") + rng.randrange(26)))
        elif c == "A":
            out.append(chr(ord("A") + rng.randrange(26)))
        else:
            out.append(c)
    return "".join(out)


@dataclass(frozen=True)
class Venue:
    domain: str
    name: str
    entry_type: str
    prefix: str | None
    templates: tuple[str, ...]
    volumes: tuple[int, int] | None
    pages: tuple[int, int] | None
    publisher: str | None
    #: Genuine DOI suffixes of the venue with their work's year (benchmark v2 fake DOIs).
    exemplars: tuple[tuple[str, int | None], ...] = ()

    def to_json(self) -> dict[str, object]:
        out: dict[str, object] = {
            "domain": self.domain, "name": self.name, "entry_type": self.entry_type, "prefix": self.prefix,
            "templates": list(self.templates), "volumes": list(self.volumes) if self.volumes else None,
            "pages": list(self.pages) if self.pages else None, "publisher": self.publisher,
        }  # fmt: skip
        if self.exemplars:
            out["exemplars"] = [[sfx, year] for sfx, year in self.exemplars]
        return out


def venue_table(works: list[PoolWork], *, exemplars: bool = False) -> dict[str, list[Venue]]:
    """Venues per domain; ``exemplars`` keeps the genuine DOI suffixes (benchmark v2)."""
    groups: dict[tuple[str, str, str], list[PoolWork]] = {}
    for w in works:
        f = w.fields
        if f.container and f.entry_type in ("article", "inproceedings") and w.registry is not None:
            groups.setdefault((w.domain, f.container, f.entry_type), []).append(w)
    out: dict[str, list[Venue]] = {}
    for (domain, name, entry_type), ws in sorted(groups.items()):
        prefixes = sorted({w.fields.doi.split("/", 1)[0] for w in ws if w.fields.doi})
        prefix = prefixes[0] if len(prefixes) == 1 else (prefixes[0] if prefixes else None)
        templates = tuple(
            sorted(
                {
                    suffix_template(w.fields.doi.split("/", 1)[1])
                    for w in ws
                    if w.fields.doi and w.fields.doi.startswith(f"{prefix}/")
                }
            )
        )
        vols = [int(w.fields.volume) for w in ws if w.fields.volume and w.fields.volume.isdigit()]
        pages: list[int] = []
        for w in ws:
            m = re.match(r"(\d+)", w.fields.pages or "")
            if m:
                pages.append(int(m.group(1)))
        publisher = sorted({w.fields.publisher for w in ws if w.fields.publisher})
        kept: tuple[tuple[str, int | None], ...] = ()
        if exemplars:
            kept = tuple(
                sorted(
                    {
                        (w.fields.doi.split("/", 1)[1], w.fields.year)
                        for w in ws
                        if w.fields.doi and w.fields.doi.startswith(f"{prefix}/")
                    },
                    key=lambda t: (t[0], t[1] or 0),
                )
            )
        out.setdefault(domain, []).append(
            Venue(
                domain=domain,
                name=name,
                entry_type=entry_type,
                prefix=prefix,
                templates=templates,
                volumes=(min(vols), max(vols)) if vols else None,
                pages=(min(pages), max(pages)) if pages else None,
                publisher=publisher[0] if publisher else None,
                exemplars=kept,
            )
        )
    return out


def random_issue_fields(rng: random.Random, v: Venue) -> dict[str, str]:
    """Volume, issue and pages drawn from the venue's ranges."""
    values: dict[str, str] = {}
    if v.volumes:
        values["volume"] = str(rng.randrange(v.volumes[0], v.volumes[1] + 1))
        values["number"] = str(rng.randrange(1, 13))
    if v.pages:
        first = rng.randrange(max(1, v.pages[0]), max(v.pages[0], v.pages[1]) + 2)
        values["pages"] = f"{first}--{first + rng.randrange(5, 25)}"
    return values


class DoiProbes:
    """Recorded doi.org/ra answers (lower-case DOI -> agency or ``DOI does not exist``)."""

    def __init__(self, answers: dict[str, str] | None = None) -> None:
        self.answers = dict(answers or {})
        self.requested: set[str] = set()

    @classmethod
    def load(cls, path: pathlib.Path) -> DoiProbes:
        if not path.exists():
            return cls()
        return cls({str(r["doi"]): str(r["answer"]) for r in load_jsonl(path)})

    def answer(self, doi: str) -> str | None:
        doi = doi.lower()
        found = self.answers.get(doi)
        if found is None:
            self.requested.add(doi)
        return found

    def dump_requests(self) -> str:
        return "".join(f"{d}\n" for d in sorted(self.requested))

    @staticmethod
    def rows(answers: dict[str, str]) -> list[dict[str, object]]:
        return [{"doi": d, "answer": a} for d, a in sorted(answers.items())]


def choose(rng: random.Random, items: list[Venue]) -> Venue:
    return pick(rng, items)


def write_venues(path: pathlib.Path, table: dict[str, list[Venue]]) -> bytes:
    rows = [v.to_json() for d in sorted(table) for v in table[d]]
    data = "".join(
        json.dumps(r, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows
    )
    return data.encode("utf-8")
