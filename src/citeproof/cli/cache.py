"""``citeproof cache stats | prune | clear``: maintenance of the user store.

The user store (``$XDG_CACHE_HOME/citeproof/store.sqlite``, ``~/.cache/citeproof`` by default)
holds cached registry answers, the evidence of every run, snapshots and the downloaded
datasets. It is only a cache: deleting it costs time, never correctness.

* ``cache stats`` shows its size and contents.
* ``cache prune`` removes cached answers, snapshots and records older than ``--older-than``
  days (default: ``cache.ttl_days``). Pinned snapshots, and the snapshots of the current
  project's baselines, are kept with everything they reference; approval decisions are never
  removed.
* ``cache clear`` forgets the cached registry answers (all, or one registry's), so the next
  online run asks the registries again. Snapshots, evidence and datasets stay.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Final

import typer

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.adapters.storage.dataset_index import SqliteDatasetIndex
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import admin_config, admin_root, print_table, project_store, user_store
from citeproof.errors import IntegrityError, UsageError
from citeproof.pipeline.service_impl import user_store_path

__all__ = ["CACHE_HELP", "human_size", "register"]

CACHE_HELP: Final = """Show, prune or clear the local cache of registry answers and evidence.

\b
Examples:
  citeproof cache stats
  citeproof cache prune --older-than 30
  citeproof cache clear --provider crossref
"""


def human_size(n: int) -> str:
    """``1.5 MB`` style sizes (binary multiples)."""
    size = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"  # pragma: no cover - loop always returns


def _missing(c: Console) -> None:
    c.out(
        f"The cache is empty: {user_store_path()} does not exist yet (it is created by the first online run)."
    )


@command
def stats(*, g: GlobalOptions) -> None:
    """Show the size and contents of the user store."""
    c = Console.for_options(g)
    path = user_store_path()
    with user_store() as conn:
        if conn is None:
            _missing(c)
            return
        st = EvidenceStore(conn).stats()
        datasets = SqliteDatasetIndex(conn).installed()
        per_provider = conn.execute(
            "SELECT provider, count(*) FROM http_cache GROUP BY provider ORDER BY provider"
        ).fetchall()
    size = sum(p.stat().st_size for p in path.parent.glob(path.name + "*") if p.is_file())
    c.out(c.style(f"User store {path}", "heading") + c.style(f"  {human_size(size)} on disk", "muted"))
    rows = [
        ["cached answers", str(st.cache_entries)],
        ["exchanges", str(st.exchanges)],
        ["evidence records", str(st.evidence)],
        ["dataset lookups", str(st.dataset_lookups)],
        ["engine runs", str(st.render_runs)],
        ["snapshots", f"{st.snapshots} ({st.pinned_snapshots} pinned)"],
        ["blobs", f"{st.blobs} ({human_size(st.blob_bytes)}, {human_size(st.blob_stored_bytes)} compressed)"],
    ]
    print_table(c, ["WHAT", "COUNT"], rows)
    if per_provider:
        c.out("")
        print_table(c, ["REGISTRY", "CACHED ANSWERS"], [[str(p), str(n)] for p, n in per_provider], right=[1])
    c.out("")
    if datasets:
        rows = [[d.name, d.version, str(d.row_count), d.fetched_at.strftime("%Y-%m-%d")] for d in datasets]
        print_table(c, ["DATASET", "VERSION", "ROWS", "FETCHED"], rows, right=[2])
    else:
        c.out(c.style("No datasets installed ('citeproof data fetch retraction-watch' adds one).", "muted"))


@command
def prune(
    older_than: Annotated[
        int | None,
        typer.Option(
            "--older-than",
            help="Remove what was stored more than this many days ago (default: cache.ttl_days).",
            metavar="DAYS",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Remove old cached answers, unpinned snapshots and unreferenced records."""
    c = Console.for_options(g)
    if older_than is not None and older_than < 0:
        raise UsageError("--older-than must be 0 or more days")
    root = admin_root(g)
    days = older_than if older_than is not None else admin_config(g, root).config.cache.ttl_days
    clock = SystemClock()
    cutoff = clock.now() - timedelta(days=days)
    with project_store(root) as pstore:
        keep = () if pstore is None else pstore.baseline_snapshot_ids()
    with user_store() as conn:
        if conn is None:
            _missing(c)
            return
        store = EvidenceStore(conn, clock=clock)
        if g.dry_run:
            st = store.stats()
            c.out(
                f"Would remove what was stored before {cutoff:%Y-%m-%d %H:%M} UTC; "
                f"{st.snapshots - st.pinned_snapshots} unpinned snapshot(s) are candidates "
                "(--dry-run, nothing removed)."
            )
            return
        pinned_now = 0
        for sid in keep:
            try:
                if not store.is_pinned(sid):
                    store.set_pinned(sid)
                    pinned_now += 1
            except IntegrityError:
                continue  # that snapshot was already removed
        result = store.prune(cutoff)
        store.vacuum()
    if pinned_now:
        c.note(f"note: pinned {pinned_now} snapshot(s) of this project's baselines.")
    c.out(f"Removed what was stored more than {days} day{'s' if days != 1 else ''} ago:")
    rows = [
        ["cached answers", str(result.cache_entries)],
        ["snapshots", str(result.snapshots)],
        ["evidence records", str(result.evidence)],
        ["exchanges", str(result.exchanges)],
        ["dataset lookups", str(result.dataset_lookups)],
        ["engine runs", str(result.render_runs)],
        ["blobs", str(result.blobs)],
    ]
    print_table(c, ["WHAT", "REMOVED"], rows, right=[1])
    c.out(c.style("Pinned snapshots and approval decisions are always kept.", "muted"))


@command
def clear(
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Only this registry's cached answers (e.g. crossref).",
            metavar="NAME",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Forget cached registry answers so the next online run asks again."""
    c = Console.for_options(g)
    name = provider.strip().lower() if provider else None
    with user_store() as conn:
        if conn is None:
            _missing(c)
            return
        cache = CacheStore(conn)
        if g.dry_run:
            c.out(f"Would forget {cache.count(name)} cached answer(s) (--dry-run, nothing removed).")
            return
        n = cache.clear(name)
    which = f" from {name}" if name else ""
    c.out(
        f"Forgot {n} cached answer{'s' if n != 1 else ''}{which}. Snapshots, evidence and datasets are kept."
    )


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="cache",
        help=CACHE_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("stats", help="Show the size and contents of the local cache.")(stats)
    sub.command("prune", help="Remove old cached answers and unpinned snapshots (pinned ones are kept).")(
        prune
    )
    sub.command("clear", help="Forget cached registry answers (snapshots and evidence are kept).")(clear)
    app.add_typer(sub, name="cache")
