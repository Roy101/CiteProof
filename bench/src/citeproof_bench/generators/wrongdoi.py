"""Suite ``W``: identifier errors (EVALUATION.md section 2.7).

| Code | Construction | gold_class |
|---|---|---|
| ``W-HIJACK`` | DOI of a random work of another domain | ``wrong_doi`` |
| ``W-NEAR`` | DOI of a neighbouring article of the same issue (or venue and year) | ``wrong_doi`` |
| ``W-TYPO-OTHER`` | one-character DOI typo, registered (another work) | ``wrong_doi`` |
| ``W-TYPO-UNREG`` | one-character DOI typo, unregistered; metadata correct | ``genuine_broken_doi`` |
| ``W-TWO-IDS`` | DOI of X plus the arXiv eprint of an unrelated preprint Y | ``identifier_conflict`` |
| ``W-VERSION`` | published metadata with the preprint DOI, or the reverse | ``version_mismatch`` |
| ``W-PDFBREAK`` | clean entry whose DOI is broken across a line in the bbl/pdf tracks | ``genuine_clean`` |

Typo outcomes come only from recorded doi.org/ra answers
(:class:`~citeproof_bench.generators.venues.DoiProbes`).
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Final

from citeproof_bench.generators.common import entry_from_fields, gold_fields, gold_work
from citeproof_bench.generators.items import Item
from citeproof_bench.generators.venues import NOT_REGISTERED, DoiProbes
from citeproof_bench.gold import ADJUDICATION_PENDING, ExpectedDiff
from citeproof_bench.pools import PoolWork
from citeproof_bench.seeds import pick, shuffled

__all__ = ["CODES", "GENERATOR", "VERSION", "WContext", "code_for_index", "typo_candidates", "wrong_doi_item"]

GENERATOR: Final = "wrongdoi"
VERSION: Final = "1.0"
#: (code, share in percent) in assignment order.
CODES: Final[tuple[tuple[str, int], ...]] = (
    ("W-HIJACK", 15),
    ("W-NEAR", 15),
    ("W-TYPO-OTHER", 12),
    ("W-TYPO-UNREG", 18),
    ("W-TWO-IDS", 12),
    ("W-VERSION", 14),
    ("W-PDFBREAK", 14),
)
TYPO_CANDIDATES: Final = 6


@dataclass(frozen=True)
class WContext:
    works: list[PoolWork]
    by_id: dict[str, PoolWork]
    probes: DoiProbes


def code_for_index(index: int, total: int) -> str:
    pos = (index * 100) // max(total, 1)
    acc = 0
    for code, share in CODES:
        acc += share
        if pos < acc:
            return code
    return CODES[-1][0]


def typo_candidates(doi: str, rng: random.Random, *, neighbour: bool) -> list[str]:
    """One-character digit substitutions in the DOI suffix.

    ``neighbour`` changes the last digit by one (sequential DOIs often resolve to another
    work); otherwise a digit inside the suffix is replaced by another digit.
    """
    prefix, _, suffix = doi.partition("/")
    digits = [i for i, c in enumerate(suffix) if c.isdigit()]
    out: list[str] = []
    if not digits:
        return out
    if neighbour:
        i = digits[-1]
        for delta in (1, -1, 2, -2):
            d = int(suffix[i]) + delta
            if 0 <= d <= 9:
                out.append(f"{prefix}/{suffix[:i]}{d}{suffix[i + 1 :]}")
    else:
        for i in shuffled(rng, digits):
            replacement = pick(rng, [c for c in "0123456789" if c != suffix[i]])
            out.append(f"{prefix}/{suffix[:i]}{replacement}{suffix[i + 1 :]}")
    seen: list[str] = []
    for c in out:
        if c not in seen and c != doi:
            seen.append(c)
    return seen[:TYPO_CANDIDATES]


def _item(
    code: str,
    x: PoolWork,
    entry_doi: str | None,
    gold_class: str,
    seed: int,
    rules: tuple[str, ...],
    related: tuple[str, ...] = (),
    extra: dict[str, str] | None = None,
    eprint: str | None = None,
    pdfbreak: bool = False,
    base: PoolWork | None = None,
) -> Item:
    meta = base or x
    entry = entry_from_fields(meta.fields)
    entry = entry.with_values(doi=entry_doi)
    if eprint:
        entry = entry.with_values(eprint=eprint, archiveprefix="arXiv")
    diffs: tuple[ExpectedDiff, ...] = ()
    if code not in ("W-PDFBREAK",):
        diffs = (ExpectedDiff(field="doi", gold_value=meta.fields.doi, expected="required", corruption=code),)
    return Item(
        suite="W",
        generator=f"{GENERATOR}@{VERSION}",
        seed=seed,
        anchor=meta.work_id,
        domain=meta.domain,
        work_kind=meta.work_kind,
        entry=entry,
        gold_class=gold_class,
        gold_work=gold_work(meta),
        gold_fields=gold_fields(meta.fields),
        source=meta.source_id,
        licence=meta.licence,
        registry=meta.registry,
        source_record=meta.source_record,
        verifying_url=meta.verifying_url,
        adjudication=ADJUDICATION_PENDING,
        related_works=tuple(sorted({*related, *(r.work_id for r in meta.relations)} - {meta.work_id})),
        corruptions=(code,),
        expected_diffs=diffs,
        expected_rule_ids=rules,
        hard_cases=meta.hard_cases,
        generator_type=code,
        pdfbreak=pdfbreak,
        extra=dict(extra or {}),
    )


def wrong_doi_item(code: str, rng: random.Random, seed: int, ctx: WContext, avoid: set[str]) -> Item | None:
    """One item of ``code``; ``avoid`` holds work ids already used by ``W`` (each work once)."""
    with_doi = [
        w
        for w in ctx.works
        if w.fields.doi
        and w.fields.title
        and w.fields.authors
        and w.work_id not in avoid
        and w.work_kind != "preprint"
    ]
    if code == "W-HIJACK":
        x = pick(rng, with_doi)
        others = [w for w in ctx.works if w.domain != x.domain and w.fields.doi]
        y = pick(rng, others)
        return _item(code, x, y.fields.doi, "wrong_doi", seed, ("CP-INT-002",), (y.work_id,))
    if code == "W-NEAR":
        groups: dict[str, list[PoolWork]] = {}
        for w in with_doi:
            key = w.issue_group or (f"{w.fields.container}|{w.fields.year}" if w.fields.container else None)
            if key:
                groups.setdefault(key, []).append(w)
        pairs = [g for k, g in sorted(groups.items()) if len(g) >= 2]
        if not pairs:
            return None
        g = pick(rng, pairs)
        x, y = g[0], g[1]
        if rng.randrange(2):
            x, y = y, x
        return _item(code, x, y.fields.doi, "wrong_doi", seed, ("CP-INT-002",), (y.work_id,))
    if code in ("W-TYPO-OTHER", "W-TYPO-UNREG"):
        want_registered = code == "W-TYPO-OTHER"
        for x in shuffled(rng, with_doi)[:12]:
            assert x.fields.doi is not None
            for cand in typo_candidates(x.fields.doi, rng, neighbour=want_registered):
                answer = ctx.probes.answer(cand)
                if answer is None:
                    continue
                if want_registered and answer not in (NOT_REGISTERED, "Invalid DOI", "unknown"):
                    return _item(
                        code, x, cand, "wrong_doi", seed, ("CP-INT-002",), extra={"typo_agency": answer}
                    )
                if not want_registered and answer == NOT_REGISTERED:
                    return _item(code, x, cand, "genuine_broken_doi", seed, ("CP-INT-011",))
        return None
    if code == "W-TWO-IDS":
        preprints = [w for w in ctx.works if w.work_kind == "preprint" and w.fields.arxiv]
        x = pick(rng, with_doi)
        y = pick(rng, [p for p in preprints if p.work_id not in {r.work_id for r in x.relations}])
        return _item(
            code,
            x,
            x.fields.doi,
            "identifier_conflict",
            seed,
            ("CP-INT-003",),
            (y.work_id,),
            eprint=y.fields.arxiv,
        )
    if code == "W-VERSION":
        versions: list[tuple[PoolWork, PoolWork]] = []
        for w in ctx.works:
            if w.work_id in avoid or w.work_kind == "preprint" or not w.fields.doi:
                continue
            for r in w.relations:
                other = ctx.by_id.get(r.work_id)
                if (
                    r.kind == "has_preprint"
                    and other is not None
                    and other.fields.doi
                    and other.work_id not in avoid
                ):
                    versions.append((w, other))
        if not versions:
            return None
        published, preprint = pick(rng, versions)
        if rng.randrange(2) == 0:
            return _item(
                code,
                published,
                preprint.fields.doi,
                "version_mismatch",
                seed,
                ("CP-META-001",),
                (preprint.work_id,),
            )
        return _item(
            code,
            preprint,
            published.fields.doi,
            "version_mismatch",
            seed,
            ("CP-META-001",),
            (published.work_id,),
        )
    if code == "W-PDFBREAK":
        x = pick(rng, with_doi)
        return _item(code, x, x.fields.doi, "genuine_clean", seed, (), pdfbreak=True)
    raise ValueError(f"unknown code {code}")
