"""Composition root: transport stacks per run mode, providers, stores, the snapshot sink and
source, the clock, and the packaged data a run needs.

One transport stack is built per provider and run (ARCHITECTURE.md section 9); providers run
sequentially::

    online : Memo(PrivacyGuard(Recording(RunBudget(Caching(Retrying([DailyBudget(]RateLimited(network)))))))
    offline: Memo(PrivacyGuard(Recording(Caching(OfflineTerminal))))
    replay : Memo(PrivacyGuard(Replay(snapshot)))

``network`` is :class:`~citeproof.adapters.http.httpx_transport.HttpxTransport` unless the
caller injects another transport (tests pass a
:class:`~citeproof.providers.transport.FixtureTransport`). ``RunBudget`` sits under the recorder
and above the cache, so the request count does not depend on the cache state and every refused
request is still recorded. ``Caching`` is left out when there is no user store (``--no-store``).
``DailyBudget`` is present only for a provider whose rate-limit policy declares a
``daily_request_budget``; it counts network requests per UTC day in the user store (in memory
for the run without one). For doi.org/ra the cache also stores per-DOI slices of every batch
answer, and the resolver gets the stack's :class:`~citeproof.providers.base.ResponseProbe`
(the cache, or the replayed snapshot) to ask only for DOIs without a stored answer (FR-042).

Every run records into an in-memory :class:`~citeproof.snapshot.recorder.SnapshotBuilder`
(the run's snapshot, also the source of ``--self-check``); with a user store the same entries
are written to the :class:`~citeproof.adapters.storage.evidence_store.EvidenceStore` as well.

Providers learn only non-secret facts (:class:`~citeproof.providers.base.ProviderContext`):
whether an API key or a contact email is *configured*. They are taken from the configuration,
not from the network transport, so an online run and its replay build identical requests.

Local datasets: online and offline runs read the installed Retraction Watch index (recording
every answered lookup into the snapshot); a replay answers from the recorded lookups
(:class:`ReplayDatasetIndex`). Without a user store the dataset is not installed, which the
provider reports as ``UNAVAILABLE(disabled)``.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import platform
import sqlite3
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from ruamel.yaml import YAML

from citeproof import __version__
from citeproof.adapters import data as packaged
from citeproof.adapters.clock import Clock, Sleeper
from citeproof.adapters.http.cache import CachingTransport, OfflineTerminal
from citeproof.adapters.http.ratelimit import (
    DailyBudgetTransport,
    DailyUsage,
    GateState,
    MemoryDailyUsage,
    RateLimitedTransport,
    RunBudgetTransport,
    effective_policy,
)
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.adapters.storage.dataset_index import SqliteDatasetIndex
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.usage_store import DailyUsageStore
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.matching.queries import SEARCH_ORDER, PlanSettings
from citeproof.core.normalize.venues import VenueIndex, parse_sources_manifest
from citeproof.errors import ConfigError, IntegrityError, SnapshotMissError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import ProviderRole, RunMode
from citeproof.model.evidence import Evidence
from citeproof.model.manifest import SoftwareVersions
from citeproof.model.snapshot import DatasetLookup, Exchange, RenderRun, SnapshotManifest, dataset_fingerprint
from citeproof.model.verdict import ProviderRelevanceTable
from citeproof.plugins import PluginSet
from citeproof.providers.base import (
    DatasetAnswer,
    DatasetIndex,
    DatasetProvider,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    RegistrationAgencyResolver,
    ResponseProbe,
)
from citeproof.providers.doi_ra import DoiRaResolver, batch_slices
from citeproof.providers.registry import BUILTIN_PROVIDERS
from citeproof.providers.transport import HttpRequest, MemoTransport, PrivacyGuardTransport, Transport
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from citeproof.snapshot.replay import ReplayTransport, SnapshotSource

__all__ = [
    "OUTPUT_AFFECTING_PACKAGES",
    "NullDatasetIndex",
    "ProviderSet",
    "ReplayDatasetIndex",
    "ReplayInput",
    "RunWiring",
    "SnapshotProbe",
    "TeeSink",
    "build_wiring",
    "load_relevance_table",
    "load_venue_index",
    "provider_classes",
    "provider_context",
    "software_versions",
]

#: Installed distributions whose versions are recorded in ``SoftwareVersions.packages``: the
#: exact-pinned output-affecting dependencies plus the transitive ones that shape results.
OUTPUT_AFFECTING_PACKAGES: tuple[str, ...] = (
    "anyascii",
    "bibtexparser",
    "charset-normalizer",
    "citeproc-py",
    "google-re2",
    "latexcodec",
    "lxml",
    "pdfminer.six",
    "pdfplumber",
    "pybtex",
    "pydantic",
    "pydantic-core",
    "pylatexenc",
    "pypdfium2",
    "rapidfuzz",
    "ruamel.yaml",
)


_NO_PLUGINS = PluginSet()


# ----------------------------------------------------------------------------- packaged data
@lru_cache(maxsize=1)
def load_relevance_table() -> ProviderRelevanceTable:
    """The packaged provider relevance table (VERIFICATION_PROTOCOL.md section 5)."""
    raw = YAML(typ="safe").load(packaged.read_text("verification/provider_relevance.yaml"))
    return ProviderRelevanceTable.model_validate(raw)


@lru_cache(maxsize=1)
def load_venue_index() -> VenueIndex:
    """The packaged venue abbreviation index (built once per process; about 63k rows)."""
    manifest = parse_sources_manifest(packaged.read_text("venues/SOURCES.toml"))
    files = {f.path: packaged.read_text(f"venues/{f.path}") for f in manifest}
    return VenueIndex.from_files(manifest, files)


def software_versions(
    plugins: PluginSet, *, engines: tuple[Any, ...] = (), datasets: Mapping[str, str] | None = None
) -> SoftwareVersions:
    """Everything of the software that determines results (ARCHITECTURE.md section 11)."""
    packages: dict[str, str] = {}
    for name in OUTPUT_AFFECTING_PACKAGES:
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return SoftwareVersions(
        citeproof=__version__,
        python=platform.python_version(),
        unicodedata=unicodedata.unidata_version,
        packages=packages,
        engines=engines,
        plugins=dict(sorted(plugins.versions().items())),
        data=packaged.data_hashes(),
        datasets=dict(sorted((datasets or {}).items())),
    )


# ----------------------------------------------------------------------------- snapshot plumbing
class TeeSink:
    """Records into the run's in-memory snapshot and, when given, the user evidence store."""

    def __init__(self, builder: SnapshotBuilder, store: EvidenceStore | None) -> None:
        self.builder = builder
        self.store = store

    def record_exchange(self, exchange: Exchange, body: bytes | None) -> None:
        self.builder.record_exchange(exchange, body)
        if self.store is not None:
            self.store.record_exchange(exchange, body)

    def record_dataset(self, lookup: DatasetLookup, rows_blob: bytes) -> None:
        self.builder.record_dataset(lookup, rows_blob)
        if self.store is not None:
            self.store.record_dataset(lookup, rows_blob)

    def record_render(self, run: RenderRun, outputs: Mapping[str, bytes]) -> None:
        self.builder.record_render(run, outputs)
        if self.store is not None:
            self.store.record_render(run, outputs)


class NullDatasetIndex:
    """No dataset is installed (no user store): every lookup is ``None`` (UNAVAILABLE(disabled))."""

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        return None


class ReplayDatasetIndex:
    """Answers dataset lookups from a snapshot's recorded :class:`DatasetLookup`s.

    ``versions`` is the snapshot's ``datasets`` map (name -> ``version@sha256``). A dataset
    the snapshot does not list was not installed when the snapshot was made, so the lookup is
    ``None`` again. A key the snapshot did not record is a miss: ``None`` in lenient mode (the
    provider reports UNAVAILABLE), :class:`SnapshotMissError` under ``--strict``.
    """

    def __init__(self, source: SnapshotSource, versions: Mapping[str, str], *, strict: bool = False) -> None:
        self._source = source
        self._versions = dict(versions)
        self._strict = strict

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        recorded = self._versions.get(dataset)
        if recorded is None:
            return None
        version = recorded.rsplit("@", 1)[0]
        lookup = self._source.dataset(dataset_fingerprint(dataset, version, key))
        if lookup is None:
            if self._strict:
                raise SnapshotMissError(f"no recorded {dataset} lookup for {key}")
            return None
        rows_blob = self._source.blob(lookup.rows_sha256)
        if sha256_hex(rows_blob) != lookup.rows_sha256:
            raise IntegrityError(f"{dataset} rows blob {lookup.rows_sha256} does not match its hash")
        raw = json.loads(rows_blob.decode("utf-8"))
        rows = tuple(tuple((str(c), str(v)) for c, v in row) for row in raw)
        if canonical_dumps([[list(p) for p in r] for r in rows]) != rows_blob:
            raise IntegrityError(f"{dataset} rows blob {lookup.rows_sha256} is not canonical")
        return DatasetAnswer(lookup=lookup, rows=rows)


class SnapshotProbe:
    """The stored answers of a replayed snapshot (a :class:`~citeproof.providers.base.
    ResponseProbe`): a request has an answer iff the snapshot recorded its exchange."""

    def __init__(self, source: SnapshotSource) -> None:
        self._source = source

    def has_response(self, request: HttpRequest) -> bool:
        return self._source.exchange(request.fingerprint()) is not None


@dataclass(frozen=True, slots=True)
class ReplayInput:
    """The snapshot a replay answers from: its manifest and a source for its contents."""

    manifest: SnapshotManifest
    source: SnapshotSource


# ----------------------------------------------------------------------------- providers
def provider_classes(plugins: PluginSet = _NO_PLUGINS) -> dict[str, type]:
    """Provider name -> class for every built-in module and every plugin provider class."""
    out: dict[str, type] = {}
    for entry in BUILTIN_PROVIDERS:
        module = importlib.import_module(entry.module)
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, (Provider, DatasetProvider, RegistrationAgencyResolver))
                and obj.__module__ == module.__name__
                and getattr(obj, "name", None) == entry.name
            ):
                out[entry.name] = obj
    for plugin in plugins.group("citeproof.providers"):
        obj = plugin.obj
        if isinstance(obj, type) and issubclass(obj, (Provider, DatasetProvider)):
            out.setdefault(str(obj.name), obj)
    return dict(sorted(out.items()))


def provider_context(
    config: CiteProofConfig, name: str, *, tool_version: str = __version__
) -> ProviderContext:
    """Non-secret facts for one provider, from the configuration (identical live and on replay).

    ``tool_version`` is the version that sends the requests: this one, or on replay the version
    that recorded the snapshot (its manifest), so that a request that names the version (DBLP's
    ``app=CiteProof_<major.minor>``) is the one that was recorded."""
    pc = config.providers.get(name)
    return ProviderContext(
        has_api_key=pc is not None and pc.api_key is not None,
        has_contact_email=config.network.contact_email is not None,
        tool_version=tool_version,
        timeout_s=pc.timeout_s if pc is not None else 20.0,
        search_rows=pc.search_rows if pc is not None else None,
        max_pages=pc.max_pages if pc is not None else None,
    )


@dataclass(frozen=True, slots=True)
class ProviderSet:
    """The run's provider instances (only enabled ones) and their static descriptions."""

    ra: RegistrationAgencyResolver | None
    http: Mapping[str, Provider]
    datasets: Mapping[str, DatasetProvider]
    capabilities: Mapping[str, ProviderCapabilities]
    settings: PlanSettings

    @property
    def roles(self) -> dict[str, ProviderRole]:
        return {name: caps.role for name, caps in sorted(self.capabilities.items())}

    def max_batch(self, name: str, default: int = 1) -> int:
        caps = self.capabilities.get(name)
        return caps.max_batch if caps is not None else default


@dataclass
class RunWiring:
    """Everything a run needs from the outside world, built by :func:`build_wiring`."""

    mode: RunMode
    providers: ProviderSet
    builder: SnapshotBuilder
    sink: TeeSink
    evidence_store: EvidenceStore | None
    dataset_versions: dict[str, str]
    clock: Clock
    replay: ReplayInput | None = None
    relevance: ProviderRelevanceTable = field(default_factory=load_relevance_table)
    _closers: list[Any] = field(default_factory=list)

    def record_evidence(self, evidence: Evidence) -> None:
        """Keep provider evidence for explainability (user store only; never in hashes)."""
        if self.evidence_store is not None:
            self.evidence_store.put_evidence(evidence)

    def snapshot_manifest(self, as_of_date: str) -> SnapshotManifest:
        """The run's snapshot: the replayed one in replay mode, else what this run recorded."""
        if self.replay is not None:
            return self.replay.manifest
        return self.builder.manifest(
            as_of_date,
            tool_version=__version__,
            created_at=self.clock.now(),
            datasets=self.dataset_versions,
        )

    def close(self) -> None:
        for c in reversed(self._closers):
            c.close()
        self._closers.clear()


def _stack(
    name: str,
    *,
    config: CiteProofConfig,
    mode: RunMode,
    caps: ProviderCapabilities,
    network: Transport | None,
    cache: CacheStore | None,
    sink: TeeSink,
    replay: ReplayInput | None,
    strict: bool,
    clock: Clock,
    sleeper: Sleeper,
    usage: DailyUsage,
) -> tuple[Transport, ResponseProbe | None]:
    """The provider's transport stack and the probe of its stored answers (cache or replayed
    snapshot; ``None`` without either)."""
    inner: Transport
    slicer = batch_slices if name == DoiRaResolver.name else None
    probe: ResponseProbe | None = None
    if mode is RunMode.REPLAY:
        assert replay is not None
        inner = ReplayTransport(replay.source, strict=strict)
        return MemoTransport(PrivacyGuardTransport(inner, config.privacy)), SnapshotProbe(replay.source)
    if mode is RunMode.OFFLINE:
        inner = OfflineTerminal(clock=clock)
        if cache is not None:
            inner = probe = CachingTransport(inner, cache, config.cache, offline=True, slicer=slicer)
    else:
        assert network is not None
        policy = effective_policy(caps.rate_limit, config.providers.get(name))
        gate = GateState(name, policy)
        inner = RateLimitedTransport(network, gate, clock=clock, sleeper=sleeper, ledger=usage)
        if policy.daily_request_budget is not None:
            inner = DailyBudgetTransport(inner, name, policy.daily_request_budget, usage, clock=clock)
        inner = RetryingTransport(inner, gate, clock=clock, sleeper=sleeper)
        if cache is not None:
            inner = probe = CachingTransport(inner, cache, config.cache, offline=False, slicer=slicer)
        pc = config.providers.get(name)
        inner = RunBudgetTransport(inner, pc.max_requests_per_run if pc is not None else None, clock=clock)
    inner = RecordingTransport(inner, sink)
    return MemoTransport(PrivacyGuardTransport(inner, config.privacy)), probe


def build_wiring(
    config: CiteProofConfig,
    options: RunOptions,
    *,
    clock: Clock,
    sleeper: Sleeper,
    plugins: PluginSet = _NO_PLUGINS,
    user_conn: sqlite3.Connection | None = None,
    network: Transport | None = None,
    replay: ReplayInput | None = None,
    dataset_conn: sqlite3.Connection | None = None,
) -> RunWiring:
    """Build the providers and transport stacks of one run.

    ``user_conn`` is the user store (cache, evidence, datasets); ``None`` or ``--no-store``
    keeps everything in memory. ``dataset_conn`` (read-only) replaces the user store as the
    source of the installed datasets, used only when a user store is in use. ``network``
    replaces the real HTTP client (online mode only).
    ``replay`` is required in replay mode and forbidden otherwise.
    """
    mode = options.mode
    if (mode is RunMode.REPLAY) != (replay is not None):
        raise ConfigError("a replay snapshot is given iff the run mode is 'replay'")
    use_store = user_conn is not None and not options.no_store and mode is not RunMode.REPLAY
    evidence_store = EvidenceStore(user_conn, clock=clock) if use_store and user_conn is not None else None
    cache = (
        CacheStore(user_conn, clock=clock, evidence=evidence_store)
        if evidence_store is not None and user_conn is not None
        else None
    )
    builder = SnapshotBuilder()
    sink = TeeSink(builder, evidence_store)
    closers: list[Any] = []
    if mode is RunMode.ONLINE and network is None:
        # Imported here: httpx is not available everywhere (the browser edition injects its
        # own network transport), and offline runs and replays never need it.
        from citeproof.adapters.http.httpx_transport import HttpxTransport

        httpx_net = HttpxTransport.from_config(config, clock=clock)
        closers.append(httpx_net)
        network = httpx_net

    # Datasets: the installed index (recording into the sink), or the replayed lookups.
    dataset_index: DatasetIndex
    dataset_versions: dict[str, str] = {}
    if replay is not None:
        dataset_index = ReplayDatasetIndex(
            replay.source, replay.manifest.datasets, strict=options.strict_replay
        )
        dataset_versions = dict(replay.manifest.datasets)
    elif user_conn is not None and not options.no_store:
        source = dataset_conn if dataset_conn is not None else user_conn
        sql_index = SqliteDatasetIndex(source, clock=clock, sink=sink)
        dataset_index = sql_index
        dataset_versions = sql_index.versions()
    else:
        dataset_index = NullDatasetIndex()

    # Daily request budgets count across runs in the user store, else within this run.
    usage: DailyUsage = (
        DailyUsageStore(user_conn) if use_store and user_conn is not None else MemoryDailyUsage()
    )
    classes = provider_classes(plugins)
    enabled = sorted(name for name, pc in config.providers.items() if pc.enabled)
    unknown = [n for n in enabled if n not in classes]
    if unknown:
        raise ConfigError(f"no provider implementation for enabled provider(s): {', '.join(unknown)}")

    ra: RegistrationAgencyResolver | None = None
    http: dict[str, Provider] = {}
    datasets: dict[str, DatasetProvider] = {}
    capabilities: dict[str, ProviderCapabilities] = {}
    sender_version = replay.manifest.tool_version if replay is not None else __version__
    for name in enabled:
        cls: Any = classes[name]
        ctx = provider_context(config, name, tool_version=sender_version)
        if issubclass(cls, DatasetProvider):
            dp = cls(dataset_index, ctx)
            datasets[name] = dp
            capabilities[name] = dp.capabilities()
            continue
        # The capabilities do not depend on the transport; build them first for the gate.
        probe = cls(MemoTransport(OfflineTerminal(clock=clock)), ctx)
        caps: ProviderCapabilities = probe.capabilities()
        transport, probe = _stack(
            name,
            config=config,
            mode=mode,
            caps=caps,
            network=network,
            cache=cache,
            sink=sink,
            replay=replay,
            strict=options.strict_replay,
            clock=clock,
            sleeper=sleeper,
            usage=usage,
        )
        instance = (
            cls(transport, ctx, probe=probe)
            if issubclass(cls, RegistrationAgencyResolver)
            else cls(transport, ctx)
        )
        capabilities[name] = caps
        if isinstance(instance, RegistrationAgencyResolver):
            ra = instance
        else:
            http[name] = instance

    base_search = {p for order in SEARCH_ORDER.values() for p in order}
    extra_search = tuple(
        sorted(
            n
            for n, caps in capabilities.items()
            if caps.role is ProviderRole.SEARCH_REGISTRY and n not in base_search
        )
    )
    settings = PlanSettings.from_config(config, extra_search_providers=extra_search)
    providers = ProviderSet(ra=ra, http=http, datasets=datasets, capabilities=capabilities, settings=settings)
    return RunWiring(
        mode=mode,
        providers=providers,
        builder=builder,
        sink=sink,
        evidence_store=evidence_store,
        dataset_versions=dataset_versions,
        clock=clock,
        replay=replay,
        _closers=closers,
    )
