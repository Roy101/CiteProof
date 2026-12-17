"""Corpus commands: ``source``, ``build`` and ``verify`` (EVALUATION.md sections 3 and 8)."""

from __future__ import annotations

import pathlib
import sys
from typing import Annotated, Final, cast

import typer

__all__ = ["DEFAULT_DATA", "register"]

#: ``bench/data`` of the source tree.
DEFAULT_DATA: Final = pathlib.Path(__file__).resolve().parents[3] / "data"

EXIT_INTEGRITY: Final = 3
EXIT_DETERMINISM: Final = 70


def _source(
    name: Annotated[
        str,
        typer.Argument(
            help="Pool to source: cs-dblp, biomed-pmc, physics-arxiv, humanities, "
            "datacite, standards, surnames or doi-probes."
        ),
    ],
    raw: Annotated[
        pathlib.Path,
        typer.Option(
            "--raw", help="Directory for raw downloads and the HTTP cache (outside the repository)."
        ),
    ],
    dump: Annotated[pathlib.Path | None, typer.Option("--dump", help="dblp.xml.gz for cs-dblp.")] = None,
    data: Annotated[pathlib.Path, typer.Option("--data", help="bench/data directory.")] = DEFAULT_DATA,
    offline: Annotated[bool, typer.Option("--offline", help="Use only the HTTP cache.")] = False,
    requests: Annotated[
        pathlib.Path | None, typer.Option("--requests", help="probe-requests.txt for doi-probes.")
    ] = None,
    pools: Annotated[
        pathlib.Path | None,
        typer.Option("--pools", help="Pool folder to write (default: bench/data/pools)."),
    ] = None,
    pool_generation: Annotated[
        int, typer.Option("--pool-generation", help="Pool generation: 1 (benchmark v1) or 2 (new items).")
    ] = 1,
    exclude: Annotated[
        pathlib.Path | None,
        typer.Option("--exclude", help="Pool folder of an earlier generation whose works are left out."),
    ] = None,
) -> None:
    """Create one genuine pool from its open-licensed source (network; politely paced)."""
    from citeproof_bench.generators.sourcing import run_source

    log = run_source(
        name,
        pools if pools is not None else data / "pools",
        raw,
        dump=dump,
        offline=offline,
        requests=requests,
        pool_generation=pool_generation,
        exclude=exclude,
    )
    count = log.get("works", log.get("rows"))
    failures = len(cast(list[object], log["request_failures"]))
    typer.echo(f"{name}: {count} rows, {log['requests_sent']} requests, {failures} failures")


def _build(
    out: Annotated[
        pathlib.Path | None,
        typer.Option("--out", help="Output corpus directory (default: bench/data/corpus)."),
    ] = None,
    data: Annotated[pathlib.Path, typer.Option("--data", help="bench/data directory.")] = DEFAULT_DATA,
    seed: Annotated[int | None, typer.Option("--seed", help="Suite seed (default: the v1 seed).")] = None,
    suite: Annotated[
        str, typer.Option("--suite", help="Comma-separated suites to build (default: all).")
    ] = "",
    compile_tex: Annotated[
        bool, typer.Option("--compile/--no-compile", help="Render the bbl track and compile PDFs with TeX.")
    ] = True,
    deposit: Annotated[
        pathlib.Path | None,
        typer.Option("--deposit", help="Directory for compiled PDFs (release deposit; never committed)."),
    ] = None,
    benchmark: Annotated[
        int,
        typer.Option(
            "--benchmark",
            help="Benchmark major version: 1 (v1 pilot) or 2 (held-out test release: split v2, "
            "realistic fake DOIs, donors from the item's split).",
        ),
    ] = 1,
    splits: Annotated[
        str, typer.Option("--splits", help="Benchmark v2: comma-separated splits to build (default: all).")
    ] = "",
    pools: Annotated[
        pathlib.Path | None, typer.Option("--pools", help="Pool folder (default: bench/data/pools).")
    ] = None,
) -> None:
    """Generate the corpus from the pools and the seed (offline, deterministic)."""
    from citeproof_bench.generators.build import (
        AS_OF_DEFAULT,
        AS_OF_V2,
        SUITE_SEED_V2,
        BuildOptions,
        build_corpus,
    )
    from citeproof_bench.seeds import SUITE_SEED_V1

    if benchmark not in (1, 2):
        raise typer.BadParameter("--benchmark must be 1 or 2")
    default_seed = SUITE_SEED_V1 if benchmark == 1 else SUITE_SEED_V2
    options = BuildOptions(
        data=data,
        out=out if out is not None else data / ("corpus" if benchmark == 1 else "corpus-v2"),
        seed=seed if seed is not None else default_seed,
        suites=tuple(s.strip().upper() for s in suite.split(",") if s.strip()),
        compile_tex=compile_tex,
        deposit=deposit,
        as_of=AS_OF_DEFAULT if benchmark == 1 else AS_OF_V2,
        version=benchmark,
        splits=tuple(s.strip() for s in splits.split(",") if s.strip()),
        pools=pools,
    )
    summary = build_corpus(options)
    for line in summary.lines():
        typer.echo(line)


def _verify(
    corpus: Annotated[
        pathlib.Path | None, typer.Option("--corpus", help="Corpus directory (default: bench/data/corpus).")
    ] = None,
    data: Annotated[pathlib.Path, typer.Option("--data", help="bench/data directory.")] = DEFAULT_DATA,
    rebuild: Annotated[
        bool,
        typer.Option("--rebuild/--no-rebuild", help="Rebuild into a temporary directory and compare bytes."),
    ] = True,
) -> None:
    """Check corpus integrity: manifest hashes, gold schema, splits, licences and a byte-identical rebuild."""
    from citeproof_bench.generators.verify import verify_corpus

    report = verify_corpus(data, corpus if corpus is not None else data / "corpus", rebuild=rebuild)
    for line in report.lines():
        typer.echo(line)
    if report.determinism_errors:
        sys.exit(EXIT_DETERMINISM)
    if report.errors:
        sys.exit(EXIT_INTEGRITY)


def register(app: typer.Typer) -> None:
    app.command("source")(_source)
    app.command("build")(_build)
    app.command("verify")(_verify)
