"""Corpus commands: ``source``, ``build`` and ``verify`` (EVALUATION.md sections 3 and 8)."""

from __future__ import annotations

import pathlib
import sys
from typing import Annotated, Final, cast

import typer

__all__ = ["DEFAULT_DATA", "register"]

#: ``bench/data`` of the source tree.
DEFAULT_DATA: Final = pathlib.Path(__file__).resolve().parents[3] / "data"

EXIT_USAGE: Final = 2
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
        int,
        typer.Option(
            "--pool-generation",
            help="Pool generation: 1 (benchmark v1), 2, 3 or 4 (new items for benchmarks v2 to v4).",
        ),
    ] = 1,
    exclude: Annotated[
        list[pathlib.Path] | None,
        typer.Option(
            "--exclude",
            help="Pool folder of an earlier generation whose works are left out (repeat it for "
            "every earlier generation). From generation 4 on also a corpus folder, a fixture "
            "folder or a file of DOIs (one per line).",
        ),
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
        exclude=exclude or None,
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
            help="Benchmark major version: 1 (v1 pilot), 2, 3 or 4 (held-out test releases: split "
            "v2, realistic fake DOIs, donors from the item's split).",
        ),
    ] = 1,
    splits: Annotated[
        str, typer.Option("--splits", help="Benchmark v2: comma-separated splits to build (default: all).")
    ] = "",
    pools: Annotated[
        pathlib.Path | None, typer.Option("--pools", help="Pool folder (default: bench/data/pools).")
    ] = None,
    track: Annotated[
        str,
        typer.Option(
            "--track",
            help="'corpus' (the corpus from the pools) or 'paste' (the pasted reference lists of a "
            "built corpus's reference cases, EVALUATION.md 2.17).",
        ),
    ] = "corpus",
    corpus: Annotated[
        pathlib.Path | None,
        typer.Option("--corpus", help="--track paste: the built corpus (default: by --benchmark)."),
    ] = None,
    freeze: Annotated[
        pathlib.Path | None,
        typer.Option(
            "--freeze",
            help="--track paste --benchmark 2, 3 or 4: the freeze record; the build runs only when "
            "'freeze --check' against it passes (held-out guard).",
        ),
    ] = None,
    case: Annotated[
        str, typer.Option("--case", help="--track paste: comma-separated case ids (default: all).")
    ] = "",
) -> None:
    """Generate the corpus from the pools and the seed (offline, deterministic)."""
    from citeproof_bench.generators.build import (
        AS_OF_BY_MAJOR,
        CORPUS_BY_MAJOR,
        SUITE_SEED_BY_MAJOR,
        BuildOptions,
        build_corpus,
    )

    if benchmark not in CORPUS_BY_MAJOR:
        raise typer.BadParameter("--benchmark must be 1, 2, 3 or 4")
    if track == "paste":
        _build_paste(out, data, benchmark, splits, seed, corpus, freeze, case)
        return
    if track != "corpus":
        raise typer.BadParameter("--track must be corpus or paste")
    options = BuildOptions(
        data=data,
        out=out if out is not None else data / CORPUS_BY_MAJOR[benchmark],
        seed=seed if seed is not None else SUITE_SEED_BY_MAJOR[benchmark],
        suites=tuple(s.strip().upper() for s in suite.split(",") if s.strip()),
        compile_tex=compile_tex,
        deposit=deposit,
        as_of=AS_OF_BY_MAJOR[benchmark],
        version=benchmark,
        splits=tuple(s.strip() for s in splits.split(",") if s.strip()),
        pools=pools,
    )
    summary = build_corpus(options)
    for line in summary.lines():
        typer.echo(line)


def _build_paste(
    out: pathlib.Path | None,
    data: pathlib.Path,
    benchmark: int,
    splits: str,
    seed: int | None,
    corpus: pathlib.Path | None,
    freeze: pathlib.Path | None,
    case: str,
) -> None:
    from citeproof_bench.generators.build import (
        CORPUS_BY_MAJOR,
        PasteBuildOptions,
        PasteBuildRefused,
        build_paste_track,
    )

    if out is None:
        raise typer.BadParameter(
            "--track paste needs --out (a deposit folder; the built lists are not committed)"
        )
    default_splits = "dev,validation" if benchmark == 1 else "test"
    options = PasteBuildOptions(
        corpus=corpus if corpus is not None else data / CORPUS_BY_MAJOR.get(benchmark, "corpus"),
        out=out,
        benchmark=benchmark,
        splits=tuple(s.strip() for s in (splits or default_splits).split(",") if s.strip()),
        seed=seed,
        freeze=freeze,
        cases=tuple(c.strip() for c in case.split(",") if c.strip()),
    )
    try:
        summary = build_paste_track(options)
    except PasteBuildRefused as exc:
        typer.echo(f"error: {exc}", err=True)
        sys.exit(EXIT_USAGE)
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


def _real_strings(
    raw: Annotated[
        pathlib.Path,
        typer.Option("--raw", help="Directory for the HTTP cache (outside the repository)."),
    ],
    dev_out: Annotated[pathlib.Path, typer.Option("--dev-out", help="Folder of the dev half.")],
    test_out: Annotated[pathlib.Path, typer.Option("--test-out", help="Folder of the test half.")],
    data: Annotated[pathlib.Path, typer.Option("--data", help="bench/data directory.")] = DEFAULT_DATA,
    offline: Annotated[bool, typer.Option("--offline", help="Use only the HTTP cache.")] = False,
) -> None:
    """Sample real reference strings from Crossref deposits and write the two halves
    (EVALUATION.md 2.18; network, politely paced)."""
    import json

    from citeproof_bench.generators.sources import realstrings
    from citeproof_bench.generators.sources.fetch import Fetcher

    excluded = realstrings.excluded_identities(
        data,
        data.parents[1],
        ("pools", "pools-v2", "pools-v3"),
        ("corpus", "corpus-v2", "corpus-v3"),
    )
    # list queries that carry whole reference lists are heavy: ask Crossref slowly
    fetcher = Fetcher(raw / "http-cache", offline=offline, intervals={"api.crossref.org": 1.2})
    try:
        got = realstrings.harvest(fetcher, excluded)
    finally:
        fetcher.close()
    halves = realstrings.build_halves(got.refs)
    log: dict[str, object] = {
        "generator": realstrings.GENERATOR,
        "excluded_identities": len(excluded),
        "queries": got.queries,
        "skipped": sorted([list(x) for x in got.skipped]),
        "requests_sent": fetcher.requests,
        "request_failures": sorted([list(f) for f in fetcher.failures]),
    }
    for half, out, prefix, split in (
        ("dev", dev_out, "RS-dev", "dev"),
        ("test", test_out, "RS-test", "test"),
    ):
        manifest = realstrings.write_half(out, half, halves[half], case_prefix=prefix, split=split)
        log[f"{half}_counts"] = manifest["counts"]
        # The dev half is shared; its log has counts only, so the sampling of the test half
        # cannot be repeated from it.
        shown = log if half == "test" else {"generator": log["generator"], "dev_counts": manifest["counts"]}
        (out / "logs").mkdir(parents=True, exist_ok=True)
        (out / "logs" / "real-strings.json").write_text(
            json.dumps(shown, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        typer.echo(
            f"{half}: {manifest['counts']['lists']} lists, {manifest['counts']['references']} references"
        )
    typer.echo(f"{fetcher.requests} requests, {len(fetcher.failures)} failures")


def _real_strings_2(
    raw: Annotated[
        pathlib.Path,
        typer.Option("--raw", help="Directory for the HTTP cache (outside the repository)."),
    ],
    out: Annotated[pathlib.Path, typer.Option("--out", help="Folder of the held-out set.")],
    exclude: Annotated[
        list[pathlib.Path],
        typer.Option(
            "--exclude",
            help="A set whose works are left out: pool folder, corpus folder, fixture folder or "
            "file of DOIs (repeat it for every set).",
        ),
    ],
    exclude_real: Annotated[
        list[pathlib.Path] | None,
        typer.Option(
            "--exclude-real",
            help="A real-string set (with meta/references.jsonl) whose citing articles, citing "
            "journals and cited works are left out (repeat it).",
        ),
    ] = None,
    offline: Annotated[bool, typer.Option("--offline", help="Use only the HTTP cache.")] = False,
) -> None:
    """Sample one held-out set of real reference strings, version 2 (network, politely paced)."""
    import json

    from citeproof_bench.generators.sources import realstrings
    from citeproof_bench.generators.sources.fetch import Fetcher
    from citeproof_bench.generators.sources.generation import Exclusion

    sampling = realstrings.SAMPLING_V2
    excluded = set(Exclusion.from_paths(*exclude).keys)
    real_keys, journals = realstrings.excluded_real_strings(exclude_real or [])
    excluded |= real_keys
    fetcher = Fetcher(raw / "http-cache", offline=offline, intervals={"api.crossref.org": 2.0})
    try:
        got = realstrings.harvest(fetcher, excluded, sampling, journals)
    finally:
        fetcher.close()
    lists = realstrings.select_lists(got.refs, sampling)
    manifest = realstrings.write_half(
        out, "test", lists, case_prefix="RS2-test", split="test", sampling=sampling
    )
    log: dict[str, object] = {
        "generator": sampling.generator,
        "excluded_identities": len(excluded),
        "excluded_journals": len(journals),
        "queries": got.queries,
        "skipped": sorted([list(x) for x in got.skipped]),
        "requests_sent": fetcher.requests,
        "request_failures": sorted([list(f) for f in fetcher.failures]),
        "test_counts": manifest["counts"],
    }
    (out / "logs").mkdir(parents=True, exist_ok=True)
    (out / "logs" / "real-strings.json").write_text(
        json.dumps(log, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    typer.echo(f"test: {manifest['counts']['lists']} lists, {manifest['counts']['references']} references")
    typer.echo(f"{fetcher.requests} requests, {len(fetcher.failures)} failures")


def _real_strings_wide(
    raw: Annotated[
        pathlib.Path,
        typer.Option("--raw", help="Directory for the HTTP cache (outside the repository)."),
    ],
    out: Annotated[pathlib.Path, typer.Option("--out", help="Folder of the set.")],
    exclude: Annotated[
        list[pathlib.Path] | None,
        typer.Option(
            "--exclude",
            help="A corpus folder (with gold/references.jsonl) or a file of DOIs, one per line, "
            "whose works are left out (repeatable).",
        ),
    ] = None,
    data: Annotated[pathlib.Path, typer.Option("--data", help="bench/data directory.")] = DEFAULT_DATA,
    offline: Annotated[bool, typer.Option("--offline", help="Use only the HTTP cache.")] = False,
    max_queries: Annotated[
        int, typer.Option("--max-queries", min=0, help="Ask only the first N queries of the plan (0: all).")
    ] = 0,
    exclusion: Annotated[
        str,
        typer.Option(
            "--exclusion",
            help="Exclusion rule: 1.1 (default) leaves out the pools' works and their citing works; "
            "1.0 leaves out the pools' works only, as the real-dev-2 deposit was built.",
        ),
    ] = "1.1",
) -> None:
    """Sample real reference strings widely across fields, years and journals from Crossref
    deposits and write the development set (EVALUATION.md 2.18; network, politely paced)."""
    import json

    from citeproof_bench.generators.sources import realstrings, realstrings_wide
    from citeproof_bench.generators.sources.fetch import Fetcher

    if exclusion not in ("1.0", "1.1"):
        raise typer.BadParameter("--exclusion is 1.0 or 1.1")
    generator = realstrings_wide.GENERATOR if exclusion == "1.1" else realstrings_wide.GENERATOR_V1_0
    excluded = realstrings.excluded_identities(
        data,
        data.parents[1],
        ("pools", "pools-v2", "pools-v3"),
        ("corpus", "corpus-v2", "corpus-v3"),
        pool_citing_works=exclusion == "1.1",
    )
    for path in exclude or []:
        excluded |= realstrings_wide.exclusion_keys(path)
    plan = realstrings_wide.query_plan()
    if max_queries:
        plan = plan[:max_queries]
    fetcher = Fetcher(raw / "http-cache", offline=offline, intervals={"api.crossref.org": 1.0})
    try:
        got = realstrings_wide.harvest_wide(fetcher, excluded, plan)
    finally:
        fetcher.close()
    manifest = realstrings_wide.write_set(out, got.refs, generator=generator)
    log = {
        "generator": generator,
        "excluded_identities": len(excluded),
        "queries": len(got.queries),
        "queries_with_a_list": sum(1 for v in got.per_query.values() if v),
        "skipped": dict(sorted(got.skipped.items())),
        "requests_sent": fetcher.requests,
        "request_failures": sorted([list(f) for f in fetcher.failures]),
        "counts": manifest["counts"],
    }
    (out / "logs").mkdir(parents=True, exist_ok=True)
    (out / "logs" / "real-strings-wide.json").write_text(
        json.dumps(log, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    counts = manifest["counts"]
    typer.echo(
        f"{counts['lists']} lists, {counts['references']} references, {counts['containers']} containers"
    )
    typer.echo(f"{fetcher.requests} requests, {len(fetcher.failures)} failures")


def register(app: typer.Typer) -> None:
    app.command("real-strings-2")(_real_strings_2)
    app.command("real-strings")(_real_strings)
    app.command("real-strings-wide")(_real_strings_wide)
    app.command("source")(_source)
    app.command("build")(_build)
    app.command("verify")(_verify)
