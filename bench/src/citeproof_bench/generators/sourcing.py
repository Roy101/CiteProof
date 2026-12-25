"""The ``citeproof-bench source`` driver: run one pool builder and write its pool file.

A sourcing run writes, under ``bench/data/pools/``:

* ``genuine/<name>.jsonl``: the pool works, sorted by ``work_id``
* ``probes/doi-ra.jsonl`` (source ``doi-probes``): recorded doi.org/ra answers for the
  candidate DOIs a build asked about (``probe-requests.txt``); answers are merged, a request
  that failed is not recorded and is asked again by the next run
* ``logs/<name>.json``: the queries sent, the skipped candidates with reasons, the number of
  requests and failures, and the SHA-256 of every raw input that is a file (the DBLP dump)

The raw HTTP cache and downloaded dumps stay in the raw-source directory outside the
repository.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
from collections.abc import Sequence
from typing import Final

from citeproof_bench.generators.sources import dblp, domains
from citeproof_bench.generators.sources.crossref import registration_agencies
from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.generators.sources.generation import Exclusion, generation
from citeproof_bench.generators.venues import DoiProbes
from citeproof_bench.pools import PoolWork, Surname, write_jsonl

__all__ = ["SOURCES", "run_source"]

SOURCES: Final[tuple[str, ...]] = (
    "cs-dblp",
    "biomed-pmc",
    "physics-arxiv",
    "humanities",
    "datacite",
    "standards",
    "surnames",
    "doi-probes",
)


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _doi_probes(
    fetcher: Fetcher, pools_dir: pathlib.Path, requests: pathlib.Path | None
) -> dict[str, object]:
    if requests is None:
        raise ValueError("source doi-probes needs --requests PATH (probe-requests.txt written by a build)")
    path = pools_dir / "probes" / "doi-ra.jsonl"
    known = DoiProbes.load(path).answers
    wanted = sorted(
        {
            line.strip().lower()
            for line in requests.read_text(encoding="utf-8").splitlines()
            if line.strip().lower().startswith("10.")
        }
        - set(known)
    )
    answers = registration_agencies(fetcher, wanted)
    merged = {**known, **{d: a for d, a in answers.items() if d in wanted}}
    write_jsonl(path, DoiProbes.rows(merged))
    return {
        "source": "doi-probes",
        "rows": len(merged),
        "asked": len(wanted),
        "answered": len([d for d in wanted if d in answers]),
        "queries": ["https://doi.org/ra/"],
    }


def run_source(
    name: str,
    pools_dir: pathlib.Path,
    raw_dir: pathlib.Path,
    *,
    dump: pathlib.Path | None = None,
    offline: bool = False,
    requests: pathlib.Path | None = None,
    pool_generation: int = 1,
    exclude: pathlib.Path | Sequence[pathlib.Path] | None = None,
) -> dict[str, object]:
    """Run one builder; returns the log record that is also written to ``logs/<name>.json``.

    ``pool_generation`` selects the queries and rank salts
    (:mod:`citeproof_bench.generators.sources.generation`); ``exclude`` is the pool folder (or
    the pool folders) of the earlier generations whose works must not occur again (by work
    identity); from generation 4 on it may also name corpus folders, fixture folders and DOI
    lists (:meth:`Exclusion.from_paths`).
    """
    if name not in SOURCES:
        raise ValueError(f"unknown source {name!r}; expected one of {', '.join(SOURCES)}")
    gen = generation(pool_generation)
    if gen.number > 1 and exclude is None and name not in ("surnames", "doi-probes"):
        raise ValueError("a pool generation after 1 needs --exclude POOLS (the earlier generation's pools)")
    excluded = [exclude] if isinstance(exclude, pathlib.Path) else list(exclude or ())
    if gen.number > 2 and len(excluded) < gen.number - 1 and name not in ("surnames", "doi-probes"):
        raise ValueError(
            f"pool generation {gen.number} needs --exclude for every earlier generation "
            f"({gen.number - 1} pool folders)"
        )
    if gen.number > 3 and name not in ("surnames", "doi-probes"):
        pool_dirs = sum(1 for e in excluded if (e / "genuine").is_dir())
        if pool_dirs < gen.number - 1:
            raise ValueError(
                f"pool generation {gen.number} needs --exclude for every earlier pool generation "
                f"({gen.number - 1} pool folders; {pool_dirs} given)"
            )
    if gen.number > 3 and name not in ("surnames", "doi-probes"):
        exclusion: Exclusion | None = Exclusion.from_paths(*excluded)
    else:
        exclusion = Exclusion.from_pools(*(e / "genuine" for e in excluded)) if excluded else None
    fetcher = Fetcher(raw_dir / "http-cache", offline=offline)
    inputs: dict[str, str] = {}
    try:
        if name == "doi-probes":
            log: dict[str, object] = _doi_probes(fetcher, pools_dir, requests)
        elif name == "surnames":
            rows, url = domains.surnames(fetcher)
            ordered: list[Surname] = sorted(rows, key=lambda s: (s.rank, s.name))
            write_jsonl(pools_dir / "names" / "surnames.jsonl", ordered)
            log = {"source": name, "rows": len(rows), "queries": [url]}
        else:
            if name == "cs-dblp":
                if dump is None:
                    raise ValueError("source cs-dblp needs --dump PATH (dblp.xml.gz with dblp.dtd beside it)")
                dtd = dump.with_name("dblp.dtd")
                work = raw_dir / ("dblp-work" if gen.number == 1 else f"dblp-work-g{gen.number}")
                selected, extra = dblp.run_passes(dump, dtd, work, gen, exclusion)
                harvest = domains.cs_works(fetcher, selected, extra, exclusion)
                inputs = {dump.name: _sha256_file(dump), dtd.name: _sha256_file(dtd)}
            elif name == "biomed-pmc":
                harvest = domains.biomed_works(fetcher, gen=gen, exclusion=exclusion)
            elif name == "physics-arxiv":
                harvest = domains.physics_works(fetcher, gen=gen, exclusion=exclusion)
            elif name == "humanities":
                harvest = domains.humanities_works(fetcher, gen=gen, exclusion=exclusion)
            elif name == "datacite":
                harvest = domains.datacite_works(fetcher, gen=gen, exclusion=exclusion)
            else:
                harvest = domains.standards_works(fetcher, gen=gen, exclusion=exclusion)
            works: list[PoolWork] = sorted(harvest.works, key=lambda w: w.work_id)
            write_jsonl(pools_dir / "genuine" / f"{name}.jsonl", works)
            log = {
                "source": name,
                "pool_generation": gen.number,
                "works": len(works),
                "queries": harvest.queries,
                "skipped": sorted([list(s) for s in harvest.skipped]),
                "inputs_sha256": inputs,
            }
        log["requests_sent"] = fetcher.requests
        log["request_failures"] = sorted([list(f) for f in fetcher.failures])
    finally:
        fetcher.close()
    path = pools_dir / "logs" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return log
