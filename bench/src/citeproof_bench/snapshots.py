"""Evidence recording, redaction, fault derivation and the release manifest (EVALUATION.md section 5).

Every scored benchmark run is an offline replay of evidence recorded once. This module
provides the four steps that produce that evidence:

``record``
    One live ``citeproof check --self-check`` per *partition* (one case read through one
    input track, see :func:`plan_partitions`), in a fresh process, with a shared recording
    store so repeated lookups are answered from the cache (a cache hit still becomes an
    exchange of the run's own snapshot). Each snapshot is exported with ``citeproof snapshot
    export``. Unavailable providers are kept as recorded evidence and counted; nothing is
    retried until it succeeds. A ``--self-check`` mismatch (exit 70) aborts the recording.
``redact``
    Produces the publishable bundle: members that can carry third-party text (abstracts,
    descriptions, Atom summaries) are removed from response bodies, record ids and the
    snapshot id are recomputed, the recorded ``json_paths_used`` are checked against the
    removed members, and the original and redacted bundles are replayed and their
    :func:`semantic_projection` compared.
``derive``
    Builds the fault-injected snapshots of ablation A5: recorded exchanges of one provider
    are replaced by transport errors (``timeout``) or by 429, 202 or 503 answers, ids are
    recomputed, and requests that only the faulted run plans (for example a title search
    after a failed DOI lookup) receive the same fault, so a lenient replay has no
    ``not_in_snapshot`` outcome for the faulted provider. Nothing is mocked inside
    ``citeproof``.
``release``
    Writes ``release.json`` (canonical JSON) and verifies every partition: the bundles import
    into an empty store, a strict replay of the recorded bundle reproduces the recorded
    ``result_hash``, and a strict replay of the published bundle gives the reference hash.

The benchmark treats CiteProof as a black box: every analysis runs through the ``citeproof``
command line in a fresh process. The bundle codec and the snapshot models
(``citeproof.snapshot.bundle``, ``citeproof.model.snapshot``) are imported only to read,
rewrite and verify ``.cpsnap`` files; no pipeline code is called from here.

Exit codes: 0 success, 2 usage, 3 data integrity (an input differs from its pinned
SHA-256), 5 snapshot errors (a bundle does not import, a replay misses, a hash differs),
70 a ``--self-check`` mismatch while recording.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final, Protocol

import typer

from citeproof.adapters.http.cache import NEGATIVE_STATUSES, RETRACTION_PROVIDERS, looks_like_anti_bot
from citeproof.adapters.storage.cache_store import CacheCategory, CacheStore, is_cacheable
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, default_user_store_path, open_database
from citeproof.errors import IntegrityError, SnapshotError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import SnapshotEntryKind, UnavailableReason
from citeproof.model.snapshot import Exchange, SnapshotEntry, SnapshotManifest
from citeproof.providers.transport import HttpResponse
from citeproof.snapshot.bundle import SnapshotBundle, export_bundle, read_bundle
from citeproof_bench.gold import GoldCase, GoldPasteDocument, GoldReference, load_gold

__all__ = [
    "DEFAULT_DEPOSIT",
    "FAULT_KINDS",
    "LIVE_ENV",
    "PROFILES",
    "PUBLIC_TRACK_SETTINGS",
    "REDACTED_MEMBERS",
    "FaultSpec",
    "InputFile",
    "Partition",
    "Profile",
    "RecordOutcome",
    "ReplayOutcome",
    "availability_table",
    "check_arguments",
    "derive_fault_bundle",
    "env_fingerprint",
    "fault_exchange",
    "fault_selected",
    "parse_fault",
    "paths_touching_redacted",
    "plan_partitions",
    "provider_counts",
    "redact_body",
    "redact_bundle",
    "register",
    "replace_exchanges",
    "seed_category",
    "seed_recording_cache",
    "semantic_projection",
]

BENCH_ROOT: Final = Path(__file__).resolve().parents[2]
DATA_DIR: Final = BENCH_ROOT / "data"
#: The corpus folder; ``CITEPROOF_BENCH_CORPUS`` selects another one (``bench/data/corpus-v2``
#: for the held-out test release of benchmark v2). Read once, when the module is imported.
CORPUS_ENV: Final = "CITEPROOF_BENCH_CORPUS"
CORPUS_DIR: Final = Path(os.environ[CORPUS_ENV]) if os.environ.get(CORPUS_ENV) else DATA_DIR / "corpus"
EXTERNAL_DIR: Final = DATA_DIR / "external" / "badalova-mayr"
#: The paste-track build (``build --track paste --out DIR``, EVALUATION.md 2.17) whose
#: partitions are planned beside the corpus's; unset: no paste partitions.
PASTE_ENV: Final = "CITEPROOF_BENCH_PASTE"
PASTE_DIR: Final = Path(os.environ[PASTE_ENV]) if os.environ.get(PASTE_ENV) else None
#: Track families of the paste track (partition tracks ``paste-<style>[-<noise>]``, ``docx-<style>``).
PASTE_FAMILIES: Final[tuple[str, ...]] = ("paste", "docx")

#: The release deposit (outside git). ``CITEPROOF_BENCH_DEPOSIT`` overrides it.
DEFAULT_DEPOSIT: Final = "snapshots-v1"
#: Recording needs this environment variable set to ``1`` as well as ``--live``.
LIVE_ENV: Final = "CITEPROOF_LIVE"

EXIT_OK: Final = 0
EXIT_USAGE: Final = 2
EXIT_DATA: Final = 3
EXIT_SNAPSHOT: Final = 5
EXIT_SELF_CHECK: Final = 70

#: Release manifest format.
RELEASE_FORMAT: Final = 1

#: Providers of the public track (EVALUATION.md section 5.2): ``doi_ra``, ``crossref``,
#: ``datacite``, ``openalex``, ``dblp`` and ``arxiv``. Retraction Watch is disabled, and the
#: providers added after the benchmark design (Semantic Scholar, PubMed, Europe PMC) enter
#: only through a recording of their own (EVALUATION.md section 12, item 5).
PUBLIC_TRACK_SETTINGS: Final[tuple[str, ...]] = (
    "providers.europepmc.enabled=false",
    "providers.pubmed.enabled=false",
    "providers.retraction_watch.enabled=false",
    "providers.semanticscholar.enabled=false",
)

#: The providers of the public track.
PUBLIC_PROVIDERS: Final[tuple[str, ...]] = ("arxiv", "crossref", "datacite", "dblp", "doi_ra", "openalex")

#: Environment variables passed to ``citeproof`` when the user has set them. The recording
#: never invents a contact address or a key; without them the keyless pools are used.
PASSTHROUGH_ENV: Final[tuple[str, ...]] = (
    "CITEPROOF_CONTACT_EMAIL",
    "CITEPROOF_CROSSREF_API_KEY",
    "CITEPROOF_OPENALEX_API_KEY",
    "CITEPROOF_SEMANTICSCHOLAR_API_KEY",
    "CITEPROOF_PUBMED_API_KEY",
    "CITEPROOF_EUROPEPMC_API_KEY",
)

#: Environment variables a ``citeproof`` subprocess keeps (everything else is dropped).
BASE_ENV: Final[tuple[str, ...]] = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "TEXMFHOME", "TEXMFVAR")

TRACKS: Final[tuple[str, ...]] = (
    "bib",
    "bbl-ieeetran",
    "bbl-plainnat",
    "pdf-ieeetran",
    "pdf-plainnat",
    "bbl",
    "tex",
    "pdf",
    "paste",
    "docx",
)


def paste_family(track: str) -> str | None:
    """``paste`` or ``docx`` for a paste-track partition track, else ``None``."""
    head = track.split("-", 1)[0]
    return head if head in PASTE_FAMILIES else None


# ============================================================================ partitions


@dataclass(frozen=True)
class InputFile:
    """One input of a partition: the file name inside the run folder, where it comes from
    and its pinned SHA-256."""

    name: str
    source: str
    sha256: str

    def jsonable(self) -> dict[str, str]:
        return {"name": self.name, "sha256": self.sha256, "source": self.source}


@dataclass(frozen=True)
class Partition:
    """One case read through one input track: the unit of recording and replay."""

    partition_id: str
    case_id: str
    suite: str
    split: str
    track: str
    inputs: tuple[InputFile, ...]
    style: str | None = None
    licence: str = "CC0-1.0"

    def jsonable(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "inputs": [i.jsonable() for i in self.inputs],
            "licence": self.licence,
            "partition_id": self.partition_id,
            "split": self.split,
            "style": self.style,
            "suite": self.suite,
            "track": self.track,
        }

    @property
    def priority(self) -> int:
        """Recording order: every case's primary track first, then the derived tracks."""
        if paste_family(self.track) is not None:
            return 4
        return {"bib": 0, "tex": 0, "bbl": 0, "bbl-plainnat": 1, "bbl-ieeetran": 2}.get(self.track, 3)


def _style_option(style: str | None) -> str | None:
    if style is None:
        return None
    kind, _, name = style.partition(":")
    if kind == "bst" and name:
        return name
    if kind == "csl" and name:
        return f"csl:{name}"
    return style


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plan_partitions(
    corpus_dir: Path = CORPUS_DIR,
    external_dir: Path | None = EXTERNAL_DIR,
    pdf_dir: Path | None = None,
    paste_dir: Path | None = PASTE_DIR,
) -> tuple[Partition, ...]:
    """Every recordable partition of the corpus, sorted by (priority, partition id).

    * ``R-*`` reference cases: ``bib`` (``refs.bib``), ``bbl-ieeetran`` and ``bbl-plainnat``
      (the frozen renders), and ``pdf-<style>`` for every compiled PDF found in ``pdf_dir``.
    * ``D-*`` duplicate files and ``SYN-*`` syntax files: ``bib`` (with ``main.tex`` when the
      case has one).
    * ``K-*`` manuscripts: ``tex`` (``main.tex``, ``refs.bib``, ``main.bbl``, checked against
      the case style) and ``pdf`` when the compiled manuscript is in ``pdf_dir``.
    * ``S-*`` style sets: ``bbl`` (``refs.bib`` and ``actual.bbl`` against the case style;
      ``expected.bbl`` is gold and never an input).
    * ``X-*`` (Badalova & Mayr): ``bbl``, one per document.
    * paste track (with ``paste_dir``, EVALUATION.md 2.17): one partition per built list of
      ``<paste_dir>/gold/paste.jsonl`` whose case is in the corpus, its id the document id
      (``R-dev-001.paste-apa7-word``, ``R-dev-001.docx-ieee``).

    Input hashes come from ``gold/cases.jsonl``, the PDF deposit manifest, the suite X
    manifest and the paste gold; they are checked again when a partition is copied into its
    run folder.
    """
    cases = [c for c in load_gold(corpus_dir / "gold" / "cases.jsonl", "case") if isinstance(c, GoldCase)]
    pdf_hashes: dict[str, str] = {}
    if pdf_dir is not None:
        manifest = pdf_dir.parent / "deposit-manifest.json"
        if manifest.is_file():
            files = json.loads(manifest.read_text(encoding="utf-8")).get("files", {})
            pdf_hashes = {Path(k).name: str(v) for k, v in files.items() if k.endswith(".pdf")}
    out: list[Partition] = []

    def corpus_input(case: GoldCase, name: str) -> InputFile:
        return InputFile(name, f"corpus:cases/{case.case_id}/{name}", case.inputs[name])

    def pdf_inputs(case: GoldCase) -> list[tuple[str, InputFile]]:
        found: list[tuple[str, InputFile]] = []
        for name in sorted(pdf_hashes):
            stem = name.removesuffix(".pdf")
            if stem == case.case_id:
                found.append(("pdf", InputFile(name, f"pdf:{name}", pdf_hashes[name])))
            elif stem.startswith(case.case_id + "."):
                style = stem[len(case.case_id) + 1 :]
                found.append((f"pdf-{style}", InputFile(name, f"pdf:{name}", pdf_hashes[name])))
        return found

    for case in sorted(cases, key=lambda c: c.case_id):
        cid = case.case_id
        family = cid.split("-", 1)[0]

        def add(
            track: str, names: Sequence[InputFile], style: str | None = None, *, c: GoldCase = case
        ) -> None:
            out.append(
                Partition(
                    partition_id=f"{c.case_id}.{track}",
                    case_id=c.case_id,
                    suite=c.suite,
                    split=c.split,
                    track=track,
                    inputs=tuple(names),
                    style=style,
                )
            )

        if family == "R":
            add("bib", [corpus_input(case, "refs.bib")])
            for style in ("ieeetran", "plainnat"):
                name = f"refs.{style}.bbl"
                if name in case.inputs:
                    add(f"bbl-{style}", [corpus_input(case, name)])
            for track, pdf in pdf_inputs(case):
                add(track, [pdf])
        elif family in ("D", "SYN"):
            names = ["refs.bib"] + (["main.tex"] if "main.tex" in case.inputs else [])
            add("bib", [corpus_input(case, n) for n in names])
        elif family == "K":
            names = [n for n in ("main.tex", "refs.bib", "main.bbl") if n in case.inputs]
            add("tex", [corpus_input(case, n) for n in names], _style_option(case.style))
            for track, pdf in pdf_inputs(case):
                add(track, [pdf])
        elif family == "S":
            add(
                "bbl",
                [corpus_input(case, "refs.bib"), corpus_input(case, "actual.bbl")],
                _style_option(case.style),
            )
    if paste_dir is not None and (paste_dir / "gold" / "paste.jsonl").is_file():
        by_case = {c.case_id: c for c in cases}
        for doc in load_gold(paste_dir / "gold" / "paste.jsonl", "paste"):
            assert isinstance(doc, GoldPasteDocument)
            owner = by_case.get(doc.case_id)
            if owner is None:
                continue
            out.append(
                Partition(
                    partition_id=doc.document_id,
                    case_id=doc.case_id,
                    suite=owner.suite,
                    split=owner.split,
                    track=doc.document_id.split(".", 1)[1],
                    inputs=(InputFile(doc.file, f"paste:cases/{doc.case_id}/{doc.file}", doc.sha256),),
                )
            )
    if external_dir is not None and (external_dir / "MANIFEST.json").is_file():
        manifest = json.loads((external_dir / "MANIFEST.json").read_text(encoding="utf-8"))
        hashes = {o["name"]: o["sha256"] for o in manifest.get("outputs", [])}
        for doc in sorted(manifest.get("documents", []), key=lambda d: str(d["case_id"])):
            name = str(doc["bbl"])
            out.append(
                Partition(
                    partition_id=f"{doc['case_id']}.bbl",
                    case_id=str(doc["case_id"]),
                    suite="X",
                    split="external",
                    track="bbl",
                    inputs=(InputFile(name, f"external:{name}", hashes[name]),),
                    licence="CC-BY-4.0",
                )
            )
    return tuple(sorted(out, key=lambda p: (p.priority, p.partition_id)))


def resolve_source(
    source: str,
    *,
    corpus_dir: Path,
    external_dir: Path,
    pdf_dir: Path | None,
    paste_dir: Path | None = None,
) -> Path:
    """The file behind an :class:`InputFile` source string (``paste:`` sources live in
    ``paste_dir``, default ``$CITEPROOF_BENCH_PASTE``)."""
    kind, _, rel = source.partition(":")
    if kind == "corpus":
        return corpus_dir / rel
    if kind == "paste":
        root = paste_dir if paste_dir is not None else PASTE_DIR
        if root is None:
            raise FileNotFoundError(f"no paste-track folder given for {rel} (set {PASTE_ENV})")
        return root / rel
    if kind == "external":
        return external_dir / rel
    if kind == "pdf":
        if pdf_dir is None:
            raise FileNotFoundError(f"no PDF folder given for {rel}")
        return pdf_dir / rel
    raise ValueError(f"unknown input source {source!r}")


class InputIntegrityError(Exception):
    """An input file differs from its pinned SHA-256 or is missing."""


def stage_inputs(
    partition: Partition,
    dest: Path,
    *,
    corpus_dir: Path,
    external_dir: Path,
    pdf_dir: Path | None,
    paste_dir: Path | None = None,
) -> list[Path]:
    """Copy the inputs of ``partition`` into ``dest`` (fresh) after checking their SHA-256."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    paths: list[Path] = []
    for item in partition.inputs:
        src = resolve_source(
            item.source,
            corpus_dir=corpus_dir,
            external_dir=external_dir,
            pdf_dir=pdf_dir,
            paste_dir=paste_dir,
        )
        if not src.is_file():
            raise InputIntegrityError(f"{partition.partition_id}: input {src} is missing")
        data = src.read_bytes()
        if sha256_hex(data) != item.sha256:
            raise InputIntegrityError(f"{partition.partition_id}: {item.name} does not match its SHA-256")
        target = dest / item.name
        target.write_bytes(data)
        paths.append(target)
    return paths


# ============================================================================ profiles


@dataclass(frozen=True)
class Profile:
    """A recording configuration: the ``--set`` overrides and the tracks it applies to.

    ``public`` is the default recording every headline number replays. The others are the
    dedicated recordings of the variants that plan more or different requests than the
    default (EVALUATION.md section 7.2, rule 2).
    """

    name: str
    settings: tuple[str, ...]
    description: str
    tracks: tuple[str, ...] | None = None
    suites: tuple[str, ...] | None = None

    def applies(self, partition: Partition) -> bool:
        if self.tracks is not None and partition.track not in self.tracks:
            return False
        return self.suites is None or partition.suite in self.suites


# The public recording ran with OpenAlex mostly unavailable (its keyless daily budget ran
# out), so a fault injected into another provider is combined with that OpenAlex outage. The
# gap recordings reproduce the combination to capture the fallback searches it plans.
GAP_COMPANION_SETTING: Final = "providers.openalex.max_requests_per_run=0"

PROFILES: Final[dict[str, Profile]] = {
    p.name: p
    for p in (
        Profile("public", PUBLIC_TRACK_SETTINGS, "public track, default configuration (EVALUATION.md 5.2)"),
        Profile(
            "a8-title-medium",
            (*PUBLIC_TRACK_SETTINGS, "privacy.min_title_confidence=medium"),
            "ablation A8: titles of medium extraction confidence may be searched",
            tracks=("bbl-ieeetran", "bbl-plainnat", "pdf-ieeetran", "pdf-plainnat", "pdf"),
        ),
        Profile(
            "planned-providers",
            ("providers.retraction_watch.enabled=false",),
            "Semantic Scholar, PubMed and Europe PMC enabled (EVALUATION.md 12, item 5)",
            tracks=("bib",),
            suites=("G",),
        ),
        *(
            Profile(
                f"a5-fill-{name}",
                (*PUBLIC_TRACK_SETTINGS, f"providers.{name}.enabled=false"),
                f"ablation A5: the requests planned when {name} cannot answer (fills derived snapshots)",
            )
            for name in PUBLIC_PROVIDERS
        ),
        *(
            Profile(
                f"a5-gap-{name}",
                (
                    *PUBLIC_TRACK_SETTINGS,
                    *sorted({f"providers.{name}.max_requests_per_run=0", GAP_COMPANION_SETTING}),
                ),
                f"ablation A5: the requests planned when {name} and openalex are enabled but answer "
                "nothing (a zero request budget makes every request to them unavailable)",
            )
            for name in PUBLIC_PROVIDERS
        ),
    )
}


def check_arguments(
    partition: Partition,
    *,
    as_of: str,
    settings: Sequence[str],
    run_dir: Path,
    out_dir: Path,
    snapshot: str | None = None,
    strict: bool = True,
    self_check: bool = False,
) -> list[str]:
    """The ``citeproof check`` arguments of one partition; with ``snapshot`` the run is a
    replay (``--replay SNAPSHOT [--strict]``; ``citeproof replay`` has no ``--style``, so
    ``check --replay`` is used, which gives the same result). Inputs lie in ``run_dir``, the
    project folder."""
    inputs = [str(run_dir / i.name) for i in partition.inputs]
    args: list[str] = ["check", *inputs]
    if snapshot is not None:
        args += ["--replay", snapshot]
        if strict:
            args.append("--strict")
    if self_check:
        args.append("--self-check")
    if partition.style is not None:
        args += ["--style", partition.style]
    args += [
        "--as-of",
        as_of,
        "--project-root",
        str(run_dir),
        "--out",
        str(out_dir),
        "--format",
        "json",
        "--fail-on",
        "off",
        "--quiet",
        "--no-color",
    ]
    for s in settings:
        args += ["--set", s]
    return args


# ============================================================================ the citeproof process


def default_citeproof() -> str:
    """The ``citeproof`` executable next to this interpreter, else the one on ``PATH``."""
    sibling = Path(sys.executable).parent / "citeproof"
    if sibling.is_file():
        return str(sibling)
    found = shutil.which("citeproof")
    if found is None:
        raise FileNotFoundError("citeproof is not installed")
    return found


def process_env(xdg_root: Path, *, passthrough: bool) -> dict[str, str]:
    """A minimal environment with private XDG folders (no user configuration, no shared cache)."""
    env = {k: os.environ[k] for k in BASE_ENV if k in os.environ}
    env["HOME"] = str(xdg_root / "home")
    env["XDG_CACHE_HOME"] = str(xdg_root / "cache")
    env["XDG_DATA_HOME"] = str(xdg_root / "data")
    env["XDG_CONFIG_HOME"] = str(xdg_root / "config")
    env["XDG_STATE_HOME"] = str(xdg_root / "state")
    env["NO_COLOR"] = "1"
    if passthrough:
        for name in PASSTHROUGH_ENV:
            value = os.environ.get(name)
            if value:
                env[name] = value
    for key in ("HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        Path(env[key]).mkdir(parents=True, exist_ok=True)
    return env


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str
    seconds: float


def run_citeproof(
    binary: str, args: Sequence[str], env: Mapping[str, str], *, timeout: float | None = None
) -> ProcessResult:
    start = time.monotonic()
    proc = subprocess.run(  # noqa: S603 - fixed executable, argument list
        [binary, *args],
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return ProcessResult(proc.returncode, proc.stdout, proc.stderr, round(time.monotonic() - start, 3))


# ============================================================================ evidence summaries


def provider_counts(evidence: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Per provider: HTTP evidence by outcome and unavailable reasons (from ``evidence.json``).

    Reasons that never send a request (``disabled``, ``unsupported``, ``privacy_blocked``,
    ...) are counted under ``not_sent`` and not as ``unavailable``.
    """
    out: dict[str, dict[str, Any]] = {}
    for ev in evidence.get("evidence", []):
        if ev.get("kind") != "http":
            continue
        provider = str(ev.get("provider"))
        slot = out.setdefault(
            provider, {"found": 0, "not_found": 0, "unavailable": 0, "not_sent": 0, "reasons": {}}
        )
        outcome = str(ev.get("outcome"))
        reason = ev.get("unavailable_reason")
        if outcome == "unavailable" and reason is not None and not UnavailableReason(reason).sends_request:
            slot["not_sent"] += 1
        elif outcome in ("found", "not_found", "unavailable"):
            slot[outcome] += 1
        if reason is not None:
            slot["reasons"][reason] = slot["reasons"].get(reason, 0) + 1
    for slot in out.values():
        slot["reasons"] = dict(sorted(slot["reasons"].items()))
    return dict(sorted(out.items()))


def exchange_summary(bundle: SnapshotBundle) -> dict[str, dict[str, Any]]:
    """Per provider, what happened on the wire: requests sent (with HTTP status or transport
    error), requests held back by the client before sending (``attempts == 0``: a rate-limit
    block or a spent budget), and answers served from the recording cache."""
    out: dict[str, dict[str, Any]] = {}
    for ex in bundle.exchanges.values():
        slot = out.setdefault(ex.provider, {"from_cache": 0, "held_back": 0, "outcomes": {}, "sent": 0})
        if ex.from_cache:
            slot["from_cache"] += 1
        elif ex.attempts == 0:
            slot["held_back"] += 1
        else:
            slot["sent"] += 1
        key = f"http_{ex.status}" if ex.status is not None else str(ex.transport_error)
        slot["outcomes"][key] = slot["outcomes"].get(key, 0) + 1
    for slot in out.values():
        slot["outcomes"] = dict(sorted(slot["outcomes"].items()))
    return dict(sorted(out.items()))


def merge_exchange_summaries(rows: Iterable[Mapping[str, Mapping[str, Any]]]) -> dict[str, dict[str, Any]]:
    total: dict[str, dict[str, Any]] = {}
    for row in rows:
        for provider, slot in row.items():
            t = total.setdefault(provider, {"from_cache": 0, "held_back": 0, "outcomes": {}, "sent": 0})
            for k in ("from_cache", "held_back", "sent"):
                t[k] += int(slot.get(k, 0))
            for o, n in slot.get("outcomes", {}).items():
                t["outcomes"][o] = t["outcomes"].get(o, 0) + int(n)
    for t in total.values():
        t["outcomes"] = dict(sorted(t["outcomes"].items()))
    return dict(sorted(total.items()))


def wire_table(summary: Mapping[str, Mapping[str, Any]]) -> str:
    """A Markdown table of :func:`exchange_summary`-shaped totals."""
    lines = [
        "| Provider | requests sent | held back (not sent) | from cache | outcomes |",
        "|---|---:|---:|---:|---|",
    ]
    for provider, slot in sorted(summary.items()):
        outcomes = ", ".join(f"{k} {v}" for k, v in sorted(slot["outcomes"].items()))
        lines.append(
            f"| {provider} | {slot['sent']} | {slot['held_back']} | {slot['from_cache']} "
            f"| {outcomes or '-'} |"
        )
    return "\n".join(lines) + "\n"


def merge_counts(rows: Iterable[Mapping[str, Mapping[str, Any]]]) -> dict[str, dict[str, Any]]:
    total: dict[str, dict[str, Any]] = {}
    for row in rows:
        for provider, slot in row.items():
            t = total.setdefault(
                provider, {"found": 0, "not_found": 0, "unavailable": 0, "not_sent": 0, "reasons": {}}
            )
            for k in ("found", "not_found", "unavailable", "not_sent"):
                t[k] += int(slot.get(k, 0))
            for r, n in slot.get("reasons", {}).items():
                t["reasons"][r] = t["reasons"].get(r, 0) + int(n)
    for t in total.values():
        t["reasons"] = dict(sorted(t["reasons"].items()))
    return dict(sorted(total.items()))


def availability_table(counts: Mapping[str, Mapping[str, Any]]) -> str:
    """A Markdown table of :func:`provider_counts`-shaped totals."""
    lines = [
        "| Provider | found | not_found | unavailable | not sent | unavailable reasons |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for provider, slot in sorted(counts.items()):
        reasons = ", ".join(
            f"{r} {n}"
            for r, n in sorted(slot.get("reasons", {}).items())
            if UnavailableReason(r).sends_request
        )
        lines.append(
            f"| {provider} | {slot['found']} | {slot['not_found']} | {slot['unavailable']} | "
            f"{slot['not_sent']} | {reasons or '-'} |"
        )
    return "\n".join(lines) + "\n"


def env_fingerprint(versions: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical ``SoftwareVersions`` of a run manifest (EVALUATION.md 5.5)."""
    return sha256_hex(canonical_dumps(dict(versions)))


def _gz(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0, filename="") as fh:
        fh.write(data)
    return buf.getvalue()


def read_json_gz(path: Path) -> Any:
    return json.loads(gzip.decompress(path.read_bytes()))


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append_jsonl(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as fh:
        fh.write(canonical_dumps(dict(row)))


# ============================================================================ semantic projection


def semantic_projection(report: Mapping[str, Any]) -> dict[str, Any]:
    """The redaction-invariant content of a ``report.json`` (EVALUATION.md 5.3).

    The sequence of ``(logical key, verdict, best candidate, decision)`` per verified record,
    the ``FieldDiff`` identities ``(logical_key, field, op, before, after)`` and the issue
    triples ``(rule_id, identity fingerprint, value fingerprint)``. Evidence ids and body
    hashes are not part of it.
    """
    result = report.get("result", report)
    keys: dict[str, str] = {}
    for rec in result.get("records", []):
        rid = str(rec.get("record_id"))
        keys[rid] = str(rec.get("logical_key") or rec.get("key") or rid)
    verifications = []
    for v in result.get("verifications", []):
        best = v.get("best_match") or {}
        verifications.append(
            [
                keys.get(str(v.get("record_id")), str(v.get("record_id"))),
                v.get("verdict"),
                best.get("candidate_id"),
                best.get("decision"),
            ]
        )
    diffs = []
    for corr in result.get("corrections", []):
        for d in corr.get("diffs", []):
            diffs.append([d.get("logical_key"), d.get("field"), d.get("op"), d.get("before"), d.get("after")])
    issues = []
    for issue in result.get("issues", []):
        fps = issue.get("fingerprints") or {}
        issues.append([issue.get("rule_id"), fps.get("citeproofIdentity/v1"), fps.get("citeproofValue/v1")])

    def order(rows: list[list[Any]]) -> list[list[Any]]:
        return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True))

    return {"diffs": order(diffs), "issues": order(issues), "verifications": order(verifications)}


def first_difference(a: Any, b: Any, path: str = "$") -> str | None:
    """The first JSON path where ``a`` and ``b`` differ (None when equal)."""
    if type(a) is not type(b):
        return path
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}"
            sub = first_difference(a[k], b[k], f"{path}.{k}")
            if sub is not None:
                return sub
        return None
    if isinstance(a, list):
        for i, (x, y) in enumerate(zip(a, b, strict=False)):
            sub = first_difference(x, y, f"{path}[{i}]")
            if sub is not None:
                return sub
        return None if len(a) == len(b) else f"{path}[{min(len(a), len(b))}]"
    return None if a == b else path


# ============================================================================ redaction


#: Members removed from response bodies, per provider: JSON object keys (removed at any
#: depth) and XML elements. These are the members that can carry third-party prose
#: (abstracts, descriptions); bibliographic facts are kept.
REDACTED_MEMBERS: Final[dict[str, dict[str, tuple[str, ...]]]] = {
    "crossref": {"json": ("abstract",)},
    "openalex": {"json": ("abstract_inverted_index",)},
    "datacite": {"json": ("descriptions",)},
    "arxiv": {"xml": ("summary",)},
    "semanticscholar": {"json": ("abstract", "tldr")},
    "europepmc": {"json": ("abstractText",)},
    "pubmed": {"xml": ("Abstract", "OtherAbstract")},
}


def _strip_json(node: Any, names: frozenset[str], path: str, removed: list[str]) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k in names:
                removed.append(f"{path}.{k}")
                continue
            out[k] = _strip_json(v, names, f"{path}.{k}", removed)
        return out
    if isinstance(node, list):
        return [_strip_json(v, names, f"{path}[{i}]", removed) for i, v in enumerate(node)]
    return node


def redact_body(provider: str, body: bytes) -> tuple[bytes, tuple[str, ...]]:
    """Remove the :data:`REDACTED_MEMBERS` of ``provider`` from one response body.

    Returns the new body and the removed member paths (sorted). A body without such members,
    or one that is not JSON or XML, is returned unchanged (byte for byte). JSON is
    re-serialized compactly (UTF-8, key order kept); XML elements are cut out of the bytes
    without re-serializing the rest of the document.
    """
    spec = REDACTED_MEMBERS.get(provider)
    if not spec or not body:
        return body, ()
    removed: list[str] = []
    names = spec.get("json", ())
    if names and body.lstrip()[:1] in (b"{", b"["):
        try:
            doc = json.loads(body)
        except ValueError:
            return body, ()
        stripped = _strip_json(doc, frozenset(names), "$", removed)
        if not removed:
            return body, ()
        new = json.dumps(stripped, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        return new, tuple(sorted(removed))
    elements = spec.get("xml", ())
    if elements and body.lstrip()[:1] == b"<":
        new = body
        for name in elements:
            tag = re.escape(name.encode("ascii"))
            pattern = re.compile(
                rb"<(?:[A-Za-z_][\w.-]*:)?"
                + tag
                + rb"(?:\s[^>]*)?(?:/>|>.*?</(?:[A-Za-z_][\w.-]*:)?"
                + tag
                + rb"\s*>)",
                re.DOTALL,
            )
            count = len(pattern.findall(new))
            if count:
                new = pattern.sub(b"", new)
                removed.extend([f"<{name}>"] * count)
        if not removed:
            return body, ()
        return new, tuple(sorted(removed))
    return body, ()


def paths_touching_redacted(provider: str, paths: Iterable[str]) -> list[str]:
    """The recorded ``json_paths_used`` that refer to a member :func:`redact_body` removes."""
    spec = REDACTED_MEMBERS.get(provider, {})
    names = (*spec.get("json", ()), *spec.get("xml", ()))
    hits = []
    for p in paths:
        parts = re.split(r"[.\[\]/@]+", p)
        if any(n in parts for n in names):
            hits.append(p)
    return sorted(hits)


def replace_exchanges(
    bundle: SnapshotBundle,
    replacements: Mapping[str, tuple[Exchange, bytes | None]],
    additions: Iterable[tuple[Exchange, bytes | None]] = (),
) -> SnapshotBundle:
    """A new verified bundle where the exchanges named by fingerprint in ``replacements`` are
    replaced and ``additions`` are added; record ids, blobs and the snapshot id are recomputed."""
    exchanges: dict[str, Exchange] = {}
    blobs: dict[str, bytes] = {}
    entries: list[SnapshotEntry] = []

    def put(ex: Exchange, body: bytes | None) -> None:
        exchanges[ex.exchange_id] = ex
        blob_ids: tuple[str, ...] = ()
        if ex.body_sha256 is not None:
            assert body is not None
            blobs[ex.body_sha256] = body
            blob_ids = (ex.body_sha256,)
        entries.append(
            SnapshotEntry(
                kind=SnapshotEntryKind.HTTP,
                fingerprint=ex.request_fingerprint,
                record_id=ex.exchange_id,
                blob_ids=blob_ids,
            )
        )

    for entry in bundle.manifest.entries:
        if entry.kind is SnapshotEntryKind.HTTP:
            original = bundle.exchanges[entry.record_id]
            if entry.fingerprint in replacements:
                put(*replacements[entry.fingerprint])
            else:
                body = None if original.body_sha256 is None else bundle.blobs[original.body_sha256]
                put(original, body)
        else:
            entries.append(entry)
            for sha in entry.blob_ids:
                blobs[sha] = bundle.blobs[sha]
    known = {e.fingerprint for e in entries if e.kind is SnapshotEntryKind.HTTP}
    for ex, body in additions:
        if ex.request_fingerprint in known:
            raise ValueError(f"exchange {ex.request_fingerprint} is already in the snapshot")
        known.add(ex.request_fingerprint)
        put(ex, body)
    ordered = tuple(sorted(entries, key=SnapshotEntry.sort_key))
    m = bundle.manifest
    manifest = SnapshotManifest(
        format=m.format,
        snapshot_id=SnapshotManifest.compute_id(m.as_of_date, ordered, m.datasets),
        as_of_date=m.as_of_date,
        datasets=m.datasets,
        entries=ordered,
        tool_version=m.tool_version,
        created_at=m.created_at,
    )
    return SnapshotBundle(
        manifest=manifest,
        exchanges=exchanges,
        datasets=dict(bundle.datasets),
        renders=dict(bundle.renders),
        blobs=blobs,
    )


@dataclass(frozen=True)
class RedactionReport:
    exchanges_changed: int
    members_removed: dict[str, int]
    removed_paths: dict[str, tuple[str, ...]]


def redact_bundle(bundle: SnapshotBundle) -> tuple[SnapshotBundle, RedactionReport]:
    """The redacted bundle (a new verified :class:`SnapshotBundle`) and what was removed."""
    replacements: dict[str, tuple[Exchange, bytes | None]] = {}
    per_provider: Counter[str] = Counter()
    removed_paths: dict[str, tuple[str, ...]] = {}
    for ex in bundle.exchanges.values():
        if ex.body_sha256 is None:
            continue
        body = bundle.blobs[ex.body_sha256]
        new, removed = redact_body(ex.provider, body)
        if not removed:
            continue
        fields = ex.model_dump()
        fields.pop("exchange_id")
        fields.update(body_sha256=sha256_hex(new), body_size=len(new))
        replacements[ex.request_fingerprint] = (Exchange.build(**fields), new)
        per_provider[ex.provider] += len(removed)
        removed_paths[ex.request_fingerprint] = removed
    if not replacements:
        return bundle, RedactionReport(0, {}, {})
    return replace_exchanges(bundle, replacements), RedactionReport(
        len(replacements), dict(sorted(per_provider.items())), dict(sorted(removed_paths.items()))
    )


# ============================================================================ fault derivation


#: Fault kinds of ablation A5 and how each replaces an exchange.
FAULT_KINDS: Final[dict[str, str]] = {
    "timeout": "transport error: timeout",
    "rate_limited": "HTTP 429, empty body",
    "anti_bot": "HTTP 202, empty body (the DBLP challenge answer)",
    "server_error": "HTTP 503, empty body",
}
_FAULT_STATUS: Final[dict[str, int]] = {"rate_limited": 429, "anti_bot": 202, "server_error": 503}
DEFAULT_FAULT_SEED: Final = 20261211


@dataclass(frozen=True)
class FaultSpec:
    provider: str
    kind: str
    fraction: float = 1.0

    @property
    def name(self) -> str:
        pct = "" if self.fraction >= 1.0 else f"-{round(self.fraction * 100):d}pct"
        return f"{self.provider}-{self.kind}{pct}"


def parse_fault(text: str) -> FaultSpec:
    """``PROVIDER:KIND[:FRACTION]``, e.g. ``crossref:timeout`` or ``dblp:server_error:0.5``."""
    parts = text.split(":")
    if len(parts) not in (2, 3) or not re.fullmatch(r"[a-z][a-z0-9_]*", parts[0]):
        raise ValueError(f"fault {text!r}: expected PROVIDER:KIND[:FRACTION]")
    if parts[1] not in FAULT_KINDS:
        raise ValueError(f"fault {text!r}: kind must be one of {', '.join(sorted(FAULT_KINDS))}")
    fraction = 1.0
    if len(parts) == 3:
        try:
            fraction = float(parts[2])
        except ValueError:
            raise ValueError(f"fault {text!r}: fraction must be a number") from None
        if not 0.0 < fraction <= 1.0:
            raise ValueError(f"fault {text!r}: fraction must be in (0, 1]")
    return FaultSpec(parts[0], parts[1], fraction)


def fault_selected(spec: FaultSpec, fingerprint: str, seed: int) -> bool:
    """Whether the request ``fingerprint`` is faulted: all of them at fraction 1, otherwise
    those whose seeded SHA-256 falls below the fraction (a fixed, order-free choice)."""
    if spec.fraction >= 1.0:
        return True
    h = int.from_bytes(hashlib.sha256(f"{seed}:{spec.name}:{fingerprint}".encode()).digest()[:8], "big")
    return h % 1_000_000 < round(spec.fraction * 1_000_000)


def fault_exchange(
    *, kind: str, fingerprint: str, provider: str, method: str, sanitized_url: str, retrieved_at: datetime
) -> tuple[Exchange, bytes | None]:
    """The exchange that replaces a request under fault ``kind`` (and its body)."""
    common: dict[str, Any] = {
        "request_fingerprint": fingerprint,
        "provider": provider,
        "method": method,
        "sanitized_url": sanitized_url,
        "retrieved_at": retrieved_at,
    }
    if kind == "timeout":
        return Exchange.build(transport_error=UnavailableReason.TIMEOUT, **common), None
    body = b""
    return Exchange.build(
        status=_FAULT_STATUS[kind], body_sha256=sha256_hex(body), body_size=0, **common
    ), body


class ExchangeSource(Protocol):
    """Recorded exchanges by request fingerprint (a ``dict`` or a :class:`FillIndex`)."""

    def get(self, fingerprint: str, /) -> tuple[Exchange, bytes | None] | None: ...


def derive_fault_bundle(
    bundle: SnapshotBundle,
    spec: FaultSpec,
    *,
    seed: int = DEFAULT_FAULT_SEED,
    extra_requests: Iterable[Mapping[str, str]] = (),
    fills: ExchangeSource | None = None,
) -> tuple[SnapshotBundle, int, int]:
    """Replace the selected exchanges of ``spec.provider`` with fault exchanges.

    ``extra_requests`` are requests (``request_fingerprint``, ``provider``, ``method``,
    ``sanitized_url``) that the faulted run plans but the base snapshot does not hold. Those
    of the faulted provider are added with the same fault when :func:`fault_selected` picks
    them or when no recording holds an answer (a request nobody answered can only fail);
    every other one is added from ``fills`` (recorded exchanges keyed by request fingerprint)
    when it is there, and otherwise stays missing. Returns the new bundle, the number of
    faulted exchanges and the number of exchanges added from ``fills``.
    """
    when = bundle.manifest.created_at
    replacements: dict[str, tuple[Exchange, bytes | None]] = {}
    for ex in bundle.exchanges.values():
        if ex.provider != spec.provider or not fault_selected(spec, ex.request_fingerprint, seed):
            continue
        replacements[ex.request_fingerprint] = fault_exchange(
            kind=spec.kind,
            fingerprint=ex.request_fingerprint,
            provider=ex.provider,
            method=ex.method,
            sanitized_url=ex.sanitized_url,
            retrieved_at=ex.retrieved_at,
        )
    present = {e.fingerprint for e in bundle.manifest.entries if e.kind is SnapshotEntryKind.HTTP}
    additions: dict[str, tuple[Exchange, bytes | None]] = {}
    filled = 0
    for req in extra_requests:
        fp = str(req["request_fingerprint"])
        if fp in present or fp in additions:
            continue
        found = None if fills is None else fills.get(fp)
        own = req.get("provider") == spec.provider
        if own and (fault_selected(spec, fp, seed) or found is None):
            additions[fp] = fault_exchange(
                kind=spec.kind,
                fingerprint=fp,
                provider=spec.provider,
                method=str(req.get("method") or "GET"),
                sanitized_url=str(req.get("sanitized_url") or ""),
                retrieved_at=when,
            )
            continue
        if found is not None:
            additions[fp] = found
            filled += 1
    faulted = len(replacements) + len(additions) - filled
    if not replacements and not additions:
        return bundle, 0, 0
    return replace_exchanges(bundle, replacements, [additions[k] for k in sorted(additions)]), faulted, filled


class FillIndex:
    """Recorded exchanges of other bundles, found by request fingerprint.

    Only the manifests are read up front; an exchange is loaded (its id and body hash
    checked, and its body redacted like a published bundle) when it is asked for. Candidates
    are tried in the order of ``paths``, so the caller decides which recording is preferred.
    """

    def __init__(self, paths: Sequence[Path]) -> None:
        self._where: dict[str, list[tuple[Path, str]]] = {}
        for path in paths:
            with zipfile.ZipFile(path) as zf:
                manifest = SnapshotManifest.model_validate_json(zf.read("manifest.json"))
            for e in manifest.entries:
                if e.kind is SnapshotEntryKind.HTTP:
                    self._where.setdefault(e.fingerprint, []).append((path, e.record_id))
        self._cache: dict[str, tuple[Exchange, bytes | None] | None] = {}

    def __len__(self) -> int:
        return len(self._where)

    def __contains__(self, fingerprint: object) -> bool:
        return isinstance(fingerprint, str) and self.get(fingerprint) is not None

    def __getitem__(self, fingerprint: str) -> tuple[Exchange, bytes | None]:
        found = self.get(fingerprint)
        if found is None:
            raise KeyError(fingerprint)
        return found

    def get(self, fingerprint: str) -> tuple[Exchange, bytes | None] | None:
        if fingerprint in self._cache:
            return self._cache[fingerprint]
        found: tuple[Exchange, bytes | None] | None = None
        for path, record_id in self._where.get(fingerprint, ()):
            with zipfile.ZipFile(path) as zf:
                ex = Exchange.model_validate_json(zf.read(f"exchanges/{record_id}.json"))
                body = None if ex.body_sha256 is None else zf.read(f"blobs/{ex.body_sha256}")
            if ex.expected_id() != record_id or ex.request_fingerprint != fingerprint:
                continue
            if body is not None and sha256_hex(body) != ex.body_sha256:
                continue
            if body is not None:
                new, removed = redact_body(ex.provider, body)
                if removed:
                    fields = ex.model_dump()
                    fields.pop("exchange_id")
                    fields.update(body_sha256=sha256_hex(new), body_size=len(new))
                    ex, body = Exchange.build(**fields), new
            found = (ex, body)
            break
        self._cache[fingerprint] = found
        return found


def missing_requests(evidence: Mapping[str, Any]) -> list[dict[str, str]]:
    """The ``not_in_snapshot`` requests of a replay's ``evidence.json`` (sorted, unique)."""
    seen: dict[str, dict[str, str]] = {}
    for ev in evidence.get("evidence", []):
        if (
            ev.get("kind") == "http"
            and ev.get("unavailable_reason") == UnavailableReason.NOT_IN_SNAPSHOT.value
        ):
            fp = str(ev.get("request_fingerprint"))
            seen.setdefault(
                fp,
                {
                    "method": str(ev.get("method") or "GET"),
                    "provider": str(ev.get("provider")),
                    "request_fingerprint": fp,
                    "sanitized_url": str(ev.get("sanitized_url") or ""),
                },
            )
    return [seen[k] for k in sorted(seen)]


# ============================================================================ deposit layout


@dataclass(frozen=True)
class Deposit:
    """Paths of the snapshot release deposit (outside the repository)."""

    root: Path

    def recorded(self, profile: str) -> Path:
        return self.root / "recorded" / profile

    def recorded_bundle(self, profile: str, pid: str) -> Path:
        return self.recorded(profile) / "bundles" / f"{pid}.cpsnap"

    def run_dir(self, profile: str, pid: str) -> Path:
        return self.recorded(profile) / "runs" / pid

    def record_log(self, profile: str) -> Path:
        return self.recorded(profile) / "record-log.jsonl"

    def timing_log(self, profile: str) -> Path:
        return self.recorded(profile) / "timing.volatile.jsonl"

    def published(self, profile: str) -> Path:
        return self.root / "published" / profile

    def published_bundle(self, profile: str, pid: str) -> Path:
        return self.published(profile) / f"{pid}.cpsnap"

    def redact_log(self, profile: str) -> Path:
        return self.published(profile) / "redact-log.jsonl"

    def derived(self, name: str) -> Path:
        return self.root / "derived" / name

    @property
    def release(self) -> Path:
        return self.root / "release.json"


def latest_rows(path: Path) -> dict[str, dict[str, Any]]:
    """The last row per partition id of a JSONL log."""
    rows: dict[str, dict[str, Any]] = {}
    for row in _read_jsonl(path):
        rows[str(row["partition_id"])] = row
    return dict(sorted(rows.items()))


# ============================================================================ record


@dataclass(frozen=True)
class RecordOutcome:
    partition_id: str
    status: str
    exit_code: int
    result_hash: str | None = None
    snapshot_id: str | None = None
    detail: str | None = None


def _summary_line(stderr: str, stdout: str) -> str:
    for text in (stderr, stdout):
        for line in text.splitlines():
            if line.startswith("error:"):
                return line[:300]
    lines = [ln for ln in (stderr or stdout).splitlines() if ln.strip()]
    return lines[-1][:300] if lines else ""


def recording_store(work: Path) -> Path:
    """The recording store (cache, evidence, snapshots) shared by every profile, so that a
    dedicated recording answers the lookups the default recording already made from the
    recording cache and sends only the new ones."""
    return work / "public" / "store"


#: Lifetime of the cache rows seeded from an earlier recording. The seeded answers are the
#: recorded evidence itself; the lifetime only has to outlast the recording that reuses them.
SEED_TTL_DAYS: Final = 30


def seed_category(exchange: Exchange, body: bytes | None) -> CacheCategory | None:
    """The cache category a live run gives this recorded answer, or ``None`` when a live run
    would not cache it (and so sends the request again).

    The rule is the recording's own (:func:`citeproof.adapters.http.cache.default_cache_category`
    over :func:`citeproof.adapters.storage.cache_store.is_cacheable`): 2xx answers and the
    documented not-found statuses 400/404/410 are kept; transport errors, 202, 3xx, 401, 403, 429,
    5xx, other 4xx and anti-bot pages are not, so an unavailable answer is never reused.
    """
    if exchange.status is None or body is None or not is_cacheable(exchange):
        return None
    response = HttpResponse(
        request_fingerprint=exchange.request_fingerprint,
        status=exchange.status,
        headers=exchange.response_headers,
        body=body,
        retrieved_at=exchange.retrieved_at,
    )
    if looks_like_anti_bot(response):
        return None
    if exchange.status in NEGATIVE_STATUSES:
        return "negative"
    if 200 <= exchange.status < 300:
        return "retraction" if exchange.provider in RETRACTION_PROVIDERS else "metadata"
    return None


def seed_recording_cache(
    work: Path, bundles: Sequence[Path], *, ttl_days: int = SEED_TTL_DAYS
) -> dict[str, int]:
    """Load the reusable answers of earlier recorded bundles into the recording cache of ``work``.

    This makes a re-recording incremental: a request that the current code issues exactly as
    before (same request fingerprint) is answered from the cache with the answer recorded
    before (``from_cache``, original ``retrieved_at``) and is exported into the new bundle
    unchanged; only new or changed requests, and requests whose earlier answer was not
    cacheable (unavailable), go to the registries. When several bundles hold an answer for the
    same fingerprint, the earliest one (``retrieved_at``, then exchange id) is used. Rows
    already in the cache are left alone. Returns counts by outcome.
    """
    counts: Counter[str] = Counter()
    chosen: dict[str, tuple[Exchange, bytes, CacheCategory]] = {}
    for path in sorted(bundles):
        bundle = read_bundle(path)
        for ex in bundle.exchanges.values():
            counts["exchanges"] += 1
            body = None if ex.body_sha256 is None else bundle.blobs[ex.body_sha256]
            category = seed_category(ex, body)
            if category is None or body is None:
                counts["not_reusable"] += 1
                continue
            prev = chosen.get(ex.request_fingerprint)
            key = (ex.retrieved_at, ex.exchange_id)
            if prev is None or key < (prev[0].retrieved_at, prev[0].exchange_id):
                chosen[ex.request_fingerprint] = (ex, body, category)
    env = process_env(recording_store(work), passthrough=False)
    store_path = default_user_store_path(env)
    store_path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_database(store_path, USER_STORE_SCHEMA)
    try:
        cache = CacheStore(conn)
        for fingerprint in sorted(chosen):
            ex, body, category = chosen[fingerprint]
            if cache.get(fingerprint) is not None:
                counts["already_cached"] += 1
                continue
            if cache.put(ex, body, category=category, ttl=timedelta(days=ttl_days)):
                counts[f"seeded_{ex.provider}"] += 1
                counts["seeded"] += 1
    finally:
        conn.close()
    counts["fingerprints"] = len(chosen)
    return dict(sorted(counts.items()))


def record_partition(
    partition: Partition,
    profile: Profile,
    *,
    deposit: Deposit,
    work: Path,
    as_of: str,
    binary: str,
    corpus_dir: Path,
    external_dir: Path,
    pdf_dir: Path | None,
    echo: Callable[[str], None] = lambda _m: None,
    extra_args: Sequence[str] = (),
) -> RecordOutcome:
    """One live ``citeproof check --self-check`` of ``partition``, its export and its log row.

    ``extra_args`` are appended to the ``check`` command line (the test suite records with
    ``--offline`` this way, which exercises every step without contacting a registry).
    """
    pid = partition.partition_id
    run_dir = work / profile.name / "runs" / pid / "in"
    out_dir = work / profile.name / "runs" / pid / "out"
    stage_inputs(partition, run_dir, corpus_dir=corpus_dir, external_dir=external_dir, pdf_dir=pdf_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    env = process_env(recording_store(work), passthrough=True)
    args = check_arguments(
        partition, as_of=as_of, settings=profile.settings, run_dir=run_dir, out_dir=out_dir, self_check=True
    ) + list(extra_args)
    started = datetime.now(UTC)
    res = run_citeproof(binary, args, env)
    timing = {
        "exit_code": res.returncode,
        "partition_id": pid,
        "seconds": res.seconds,
        "started_at": started.isoformat(timespec="seconds"),
    }
    _append_jsonl(deposit.timing_log(profile.name), timing)
    row: dict[str, Any] = {
        "as_of_date": as_of,
        "exit_code": res.returncode,
        "partition_id": pid,
        "profile": profile.name,
        "settings": list(profile.settings),
    }
    report_path = out_dir / "report.json"
    if res.returncode == EXIT_SELF_CHECK and "internal error" in res.stderr:
        row.update(status="internal_error", detail=_summary_line(res.stderr, res.stdout))
        _append_jsonl(deposit.record_log(profile.name), row)
        return RecordOutcome(pid, "internal_error", res.returncode, detail=row["detail"])
    if res.returncode == EXIT_SELF_CHECK:
        row.update(status="self_check_failed", detail=_summary_line(res.stderr, res.stdout))
        _append_jsonl(deposit.record_log(profile.name), row)
        return RecordOutcome(pid, "self_check_failed", res.returncode, detail=row["detail"])
    if res.returncode not in (0, 1) or not report_path.is_file():
        row.update(status="failed", detail=_summary_line(res.stderr, res.stdout))
        _append_jsonl(deposit.record_log(profile.name), row)
        return RecordOutcome(pid, "failed", res.returncode, detail=row["detail"])
    report_bytes = report_path.read_bytes()
    evidence_bytes = (out_dir / "evidence.json").read_bytes()
    report = json.loads(report_bytes)
    evidence = json.loads(evidence_bytes)
    manifest = report["manifest"]
    snapshot_id = str(manifest["snapshot_id"])
    bundle_path = deposit.recorded_bundle(profile.name, pid)
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    exp = run_citeproof(binary, ["snapshot", "export", snapshot_id, "--output", str(bundle_path)], env)
    if exp.returncode != 0 or not bundle_path.is_file():
        row.update(
            status="export_failed", detail=_summary_line(exp.stderr, exp.stdout), snapshot_id=snapshot_id
        )
        _append_jsonl(deposit.record_log(profile.name), row)
        return RecordOutcome(pid, "export_failed", exp.returncode, detail=row["detail"])
    runs = deposit.run_dir(profile.name, pid)
    _write_atomic(runs / "report.json.gz", _gz(report_bytes))
    _write_atomic(runs / "evidence.json.gz", _gz(evidence_bytes))
    bundle = read_bundle(bundle_path)
    exchanges = Counter(ex.provider for ex in bundle.exchanges.values())
    row.update(
        status="recorded",
        bundle=str(bundle_path.relative_to(deposit.root)),
        bundle_sha256=_sha256_file(bundle_path),
        config_hash=manifest.get("config_hash"),
        env_fingerprint=env_fingerprint(manifest.get("versions", {})),
        exchanges=dict(sorted(exchanges.items())),
        entries=len(bundle.manifest.entries),
        mode=manifest.get("mode"),
        providers=provider_counts(evidence),
        references=len(report.get("result", {}).get("verifications", [])),
        result_hash=manifest["result_hash"],
        snapshot_id=snapshot_id,
        citeproof_version=manifest.get("versions", {}).get("citeproof"),
    )
    _append_jsonl(deposit.record_log(profile.name), row)
    shutil.rmtree(work / profile.name / "runs" / pid, ignore_errors=True)
    echo(
        f"{pid}: recorded {len(bundle.manifest.entries)} entries, "
        f"result {str(manifest['result_hash'])[:16]} ({res.seconds:.0f} s)"
    )
    return RecordOutcome(pid, "recorded", res.returncode, manifest["result_hash"], snapshot_id)


#: The corpus tracks of a reference case whose recordings seed its paste-track partitions.
SEED_TRACKS_FOR_PASTE: Final[tuple[str, ...]] = (
    "bib",
    "bbl-ieeetran",
    "bbl-plainnat",
    "pdf-ieeetran",
    "pdf-plainnat",
)


def seed_partition_ids(partition: Partition) -> list[str]:
    """The partitions of an earlier deposit whose bundles seed ``partition``: itself, and for a
    paste-track partition also every corpus track of its case (the same works, so their DOI
    lookups and many searches are the same requests)."""
    ids = [partition.partition_id]
    if paste_family(partition.track) is not None:
        ids += [f"{partition.case_id}.{t}" for t in SEED_TRACKS_FOR_PASTE]
    return ids


def seed_bundles(earlier: Deposit, profile: str, partitions: Sequence[Partition]) -> list[Path]:
    """The recorded bundles of ``earlier`` that seed ``partitions`` (each once, sorted)."""
    found: set[Path] = set()
    for p in partitions:
        for pid in seed_partition_ids(p):
            path = earlier.recorded_bundle(profile, pid)
            if path.is_file():
                found.add(path)
    return sorted(found)


def select_partitions(
    partitions: Sequence[Partition],
    profile: Profile,
    *,
    suites: Sequence[str] = (),
    splits: Sequence[str] = (),
    tracks: Sequence[str] = (),
    ids: Sequence[str] = (),
) -> list[Partition]:
    out = []
    for p in partitions:
        if not profile.applies(p):
            continue
        if suites and p.suite not in suites:
            continue
        if splits and p.split not in splits:
            continue
        if tracks and p.track not in tracks:
            continue
        if ids and p.partition_id not in ids and p.case_id not in ids:
            continue
        out.append(p)
    return out


# ============================================================================ replay


@dataclass(frozen=True)
class ReplayOutcome:
    partition_id: str
    exit_code: int
    result_hash: str | None
    missing: tuple[dict[str, str], ...]
    report: dict[str, Any] | None
    evidence: dict[str, Any] | None
    detail: str = ""


def replay_partition(
    partition: Partition,
    bundle_path: Path,
    *,
    settings: Sequence[str],
    as_of: str,
    binary: str,
    corpus_dir: Path,
    external_dir: Path,
    pdf_dir: Path | None,
    strict: bool,
    scratch: Path,
    keep_report: bool = False,
) -> ReplayOutcome:
    """Import ``bundle_path`` into an empty store and replay ``partition`` from it in a fresh
    process (``citeproof snapshot import`` + ``citeproof check --replay <id>``)."""
    pid = partition.partition_id
    with tempfile.TemporaryDirectory(prefix=f"replay-{pid}-", dir=scratch) as tmp:
        root = Path(tmp)
        env = process_env(root / "xdg", passthrough=False)
        imp = run_citeproof(binary, ["snapshot", "import", str(bundle_path)], env)
        if imp.returncode != 0:
            return ReplayOutcome(
                pid, imp.returncode, None, (), None, None, "import: " + _summary_line(imp.stderr, imp.stdout)
            )
        bundle = read_bundle(bundle_path)
        run_dir = root / "in"
        out_dir = root / "out"
        stage_inputs(partition, run_dir, corpus_dir=corpus_dir, external_dir=external_dir, pdf_dir=pdf_dir)
        args = check_arguments(
            partition,
            as_of=as_of,
            settings=settings,
            run_dir=run_dir,
            out_dir=out_dir,
            snapshot=bundle.snapshot_id,
            strict=strict,
        )
        res = run_citeproof(binary, args, env)
        report_path = out_dir / "report.json"
        if res.returncode not in (0, 1) or not report_path.is_file():
            return ReplayOutcome(
                pid, res.returncode, None, (), None, None, _summary_line(res.stderr, res.stdout)
            )
        report = json.loads(report_path.read_bytes())
        evidence = json.loads((out_dir / "evidence.json").read_bytes())
        return ReplayOutcome(
            pid,
            res.returncode,
            str(report["manifest"]["result_hash"]),
            tuple(missing_requests(evidence)),
            report if keep_report else None,
            evidence if keep_report else None,
        )


# ============================================================================ validity checks


def fabricated_validity(
    partitions: Sequence[Partition], deposit: Deposit, profile: str, corpus_dir: Path, lower: int = 4000
) -> list[dict[str, Any]]:
    """EVALUATION.md 2.5: every fabricated item's best recorded candidate.

    For each ``F`` gold reference of a recorded ``bib`` partition, the row gives the verdict,
    the best candidate and its total weight. ``review`` is ``yes`` when the candidate weight
    reaches ``lower`` or the titles are loose-equal (comparator level ``exact`` or ``near``);
    those items need a human decision (keep or drop as ``generator_collision``).
    """
    gold = [
        g
        for g in load_gold(corpus_dir / "gold" / "references.jsonl", "reference")
        if isinstance(g, GoldReference)
    ]
    fabricated: dict[tuple[str, str], GoldReference] = {
        (g.case_id, g.key): g for g in gold if g.suite == "F" and g.track == "bib"
    }
    rows: list[dict[str, Any]] = []
    for p in partitions:
        if p.track != "bib" or not p.case_id.startswith("R-"):
            continue
        path = deposit.run_dir(profile, p.partition_id) / "report.json.gz"
        if not path.is_file():
            continue
        result = read_json_gz(path)["result"]
        keys = {str(r["record_id"]): str(r.get("key")) for r in result.get("records", [])}
        for v in result.get("verifications", []):
            key = keys.get(str(v["record_id"]), "")
            g = fabricated.get((p.case_id, key))
            if g is None:
                continue
            cands = [c for c in [v.get("best_match"), *v.get("alternatives", [])] if c]
            best = max(cands, key=lambda c: int(c.get("total_weight", 0)), default=None)
            weight = None if best is None else int(best.get("total_weight", 0))
            title_level = None
            if best is not None:
                for comp in best.get("comparisons", []):
                    if comp.get("field") == "title":
                        title_level = comp.get("level")
            review = best is not None and (
                (weight is not None and weight >= lower) or title_level in ("exact", "near")
            )
            rows.append(
                {
                    "best_candidate": None if best is None else best.get("candidate_id"),
                    "case_id": p.case_id,
                    "generator_type": g.generator_type,
                    "key": key,
                    "review": "yes" if review else "no",
                    "title_level": title_level,
                    "total_weight": weight,
                    "verdict": v.get("verdict"),
                }
            )
    return sorted(rows, key=lambda r: (r["case_id"], r["key"]))


def normalize_doi(value: str) -> str:
    """Lower case, without a resolver prefix or ``doi:``."""
    v = value.strip().lower()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
    ):
        if v.startswith(prefix):
            v = v[len(prefix) :]
    return v


def doi_ra_outcomes(evidence: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """doi.org/ra outcome per DOI (from each evidence's ``query_interpretation``)."""
    out: dict[str, str] = {}
    for ev in evidence:
        if ev.get("provider") != "doi_ra" or ev.get("kind") != "http":
            continue
        q = str(ev.get("query_interpretation") or "")
        if q.startswith("doi:"):
            out[normalize_doi(q)] = str(ev.get("outcome"))
    return dict(sorted(out.items()))


def doi_typo_checks(
    partitions: Sequence[Partition], deposit: Deposit, profile: str, corpus_dir: Path
) -> list[dict[str, Any]]:
    """The recorded doi.org/ra answers for ``W-TYPO-*`` items (EVALUATION.md 2.7 and 5.1):
    ``W-TYPO-UNREG`` DOIs must be unregistered and ``W-TYPO-OTHER`` DOIs registered."""
    gold = [
        g
        for g in load_gold(corpus_dir / "gold" / "references.jsonl", "reference")
        if isinstance(g, GoldReference)
    ]
    wanted = {
        (g.case_id, g.key): g
        for g in gold
        if g.track == "bib" and g.generator_type in ("W-TYPO-UNREG", "W-TYPO-OTHER")
    }
    rows: list[dict[str, Any]] = []
    for p in partitions:
        if p.track != "bib":
            continue
        rpath = deposit.run_dir(profile, p.partition_id) / "report.json.gz"
        epath = deposit.run_dir(profile, p.partition_id) / "evidence.json.gz"
        if not rpath.is_file() or not epath.is_file():
            continue
        result = read_json_gz(rpath)["result"]
        evidence = read_json_gz(epath)["evidence"]
        doi_ra = doi_ra_outcomes(evidence)
        for rec in result.get("records", []):
            g = wanted.get((p.case_id, str(rec.get("key"))))
            if g is None:
                continue
            doi = ((rec.get("fields") or {}).get("doi") or {}).get("value")
            outcome = doi_ra.get(normalize_doi(str(doi))) if doi else None
            expected = "not_found" if g.generator_type == "W-TYPO-UNREG" else "found"
            rows.append(
                {
                    "case_id": p.case_id,
                    "doi": doi,
                    "doi_ra_outcome": outcome,
                    "expected": expected,
                    "generator_type": g.generator_type,
                    "key": g.key,
                    "status": "ok"
                    if outcome == expected
                    else {None: "not_checked", "unavailable": "unavailable"}.get(outcome, "violated"),
                }
            )
    return sorted(rows, key=lambda r: (r["case_id"], r["key"]))


# ============================================================================ release manifest


def build_release(
    partitions: Sequence[Partition],
    deposit: Deposit,
    *,
    profiles: Sequence[str],
    corpus_dir: Path,
    verification: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The ``release.json`` document (EVALUATION.md 5.4). Volatile data (wall-clock times,
    durations) is not part of it."""
    corpus = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    gold_dir = corpus_dir / "gold"
    gold_files = {p.name: _sha256_file(p) for p in sorted(gold_dir.glob("*.jsonl"))}
    review = corpus_dir / "review" / "genuine-double-check.csv"
    by_id = {p.partition_id: p for p in partitions}
    recordings: dict[str, Any] = {}
    as_of: set[str] = set()
    versions: set[str] = set()
    for name in profiles:
        rec = latest_rows(deposit.record_log(name))
        red = latest_rows(deposit.redact_log(name))
        profile = PROFILES[name]
        parts: dict[str, Any] = {}
        for pid, row in rec.items():
            p = by_id.get(pid)
            if p is None:
                continue
            entry: dict[str, Any] = {**p.jsonable(), "status": row["status"], "exit_code": row["exit_code"]}
            if row["status"] == "recorded":
                as_of.add(str(row["as_of_date"]))
                versions.add(str(row.get("citeproof_version")))
                r = red.get(pid, {})
                ver = verification.get(f"{name}/{pid}", {})
                entry.update(
                    config_hash=row.get("config_hash"),
                    env_fingerprint=row.get("env_fingerprint"),
                    providers=row.get("providers"),
                    recorded={
                        "bundle": row["bundle"],
                        "bundle_sha256": row["bundle_sha256"],
                        "result_hash": row["result_hash"],
                        "snapshot_id": row["snapshot_id"],
                    },
                    published=None
                    if r.get("status") != "redacted"
                    else {
                        "bundle": r["bundle"],
                        "bundle_sha256": r["bundle_sha256"],
                        "members_removed": r.get("members_removed", {}),
                        "projection_equal": r.get("projection_equal"),
                        "snapshot_id": r["snapshot_id"],
                    },
                    reference_result_hash=(
                        {str(row.get("env_fingerprint")): r["result_hash"]} if r.get("result_hash") else {}
                    ),
                    verification=dict(ver),
                )
            else:
                entry["detail"] = row.get("detail")
            parts[pid] = entry
        recordings[name] = {
            "description": profile.description,
            "partitions": dict(sorted(parts.items())),
            "settings": list(profile.settings),
        }
    return {
        "derived": derived_release(deposit, profiles),
        "adjudication_log_sha256": _sha256_file(review) if review.is_file() else None,
        "as_of_date": sorted(as_of)[0] if len(as_of) == 1 else sorted(as_of),
        "benchmark_version": corpus.get("benchmark_version"),
        "citeproof_version": sorted(versions)[0] if len(versions) == 1 else sorted(versions),
        "corpus_tree_hash": corpus.get("tree_hash"),
        "format": RELEASE_FORMAT,
        "generator_versions": corpus.get("generators"),
        "gold_files": gold_files,
        "pool_set_hash": corpus.get("pool_set_hash"),
        "recordings": recordings,
        "replay": {
            "command": "citeproof snapshot import BUNDLE; citeproof check INPUTS --replay SNAPSHOT_ID "
            "--strict --as-of AS_OF --project-root RUN_DIR --format json --fail-on off --set SETTING ...",
            "style_option": "--style STYLE when the partition has one",
        },
        "split_salt": corpus.get("split_salt"),
        "suite_seed": corpus.get("suite_seed"),
    }


DERIVED_RELEASE_FIELDS: Final[tuple[str, ...]] = (
    "bundle",
    "bundle_sha256",
    "faulted_exchanges",
    "filled_exchanges",
    "not_in_snapshot",
    "result_hash",
    "seed",
    "snapshot_id",
    "status",
)


def derived_release(deposit: Deposit, profiles: Sequence[str]) -> dict[str, Any]:
    """The derived fault snapshots of each released profile, per fault and partition, with the
    totals of those that replay without ``not_in_snapshot`` outcomes."""
    out: dict[str, Any] = {}
    for name in profiles:
        root = deposit.derived(name)
        if not root.is_dir():
            continue
        faults: dict[str, Any] = {}
        for log in sorted(root.glob("*/derive-log.jsonl")):
            rows = latest_rows(log)
            faults[log.parent.name] = {
                "complete": sum(1 for r in rows.values() if r.get("status") == "ok"),
                "partitions": {
                    pid: {k: row.get(k) for k in DERIVED_RELEASE_FIELDS} for pid, row in rows.items()
                },
                "total": len(rows),
            }
        if faults:
            out[name] = faults
    return out


def deposit_checksums(deposit: Deposit) -> dict[str, Any]:
    """SHA-256 and size of every file of the deposit except the checksum file itself."""
    files: dict[str, Any] = {}
    for path in sorted(deposit.root.rglob("*")):
        if not path.is_file() or path.name == "SHA256SUMS.json":
            continue
        rel = path.relative_to(deposit.root).as_posix()
        files[rel] = {"sha256": _sha256_file(path), "size": path.stat().st_size}
    return {"files": files, "format": 1}


# ============================================================================ CLI


def _deposit_option(value: Path | None) -> Deposit:
    if value is not None:
        return Deposit(value.resolve())
    env = os.environ.get("CITEPROOF_BENCH_DEPOSIT")
    if env:
        return Deposit(Path(env).resolve() / DEFAULT_DEPOSIT)
    raise typer.BadParameter("give --deposit DIR (or set CITEPROOF_BENCH_DEPOSIT)")


def _default_pdf_dir(deposit: Deposit) -> Path | None:
    candidate = deposit.root.parent / "corpus-v1" / "pdf"
    return candidate if candidate.is_dir() else None


def _profile(name: str) -> Profile:
    if name not in PROFILES:
        raise typer.BadParameter(f"unknown profile {name!r} (known: {', '.join(sorted(PROFILES))})")
    return PROFILES[name]


def _split_csv(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or ():
        out += [x.strip() for x in v.split(",") if x.strip()]
    return out


DepositOpt = Annotated[
    Path | None, typer.Option("--deposit", help="Snapshot deposit folder (outside the repository).")
]
ProfileOpt = Annotated[
    str, typer.Option("--profile", help="Recording profile: " + ", ".join(sorted(PROFILES)) + ".")
]
SuiteOpt = Annotated[list[str] | None, typer.Option("--suite", help="Only these suites (comma-separated).")]
SplitOpt = Annotated[list[str] | None, typer.Option("--split", help="Only these splits (comma-separated).")]
TrackOpt = Annotated[list[str] | None, typer.Option("--track", help="Only these tracks (comma-separated).")]
PartOpt = Annotated[list[str] | None, typer.Option("--partition", help="Only these partition or case ids.")]
PdfOpt = Annotated[Path | None, typer.Option("--pdf-dir", help="Folder of the compiled corpus PDFs.")]
BinOpt = Annotated[str | None, typer.Option("--citeproof", help="The citeproof executable.")]
JobsOpt = Annotated[int, typer.Option("--jobs", min=1, help="Parallel replays (replays send no requests).")]


def cmd_record(
    live: Annotated[
        bool, typer.Option("--live", help="Required: this command queries the registries.")
    ] = False,
    as_of: Annotated[str, typer.Option("--as-of", help="Freeze date YYYY-MM-DD of the recording.")] = "",
    profile: ProfileOpt = "public",
    suite: SuiteOpt = None,
    split: SplitOpt = None,
    track: TrackOpt = None,
    partition: PartOpt = None,
    limit: Annotated[int, typer.Option("--limit", min=0, help="Record at most N partitions (0: all).")] = 0,
    deposit: DepositOpt = None,
    work: Annotated[Path | None, typer.Option("--work", help="Working folder (recording store).")] = None,
    pdf_dir: PdfOpt = None,
    citeproof: BinOpt = None,
    incomplete_for: Annotated[
        list[str] | None,
        typer.Option(
            "--incomplete-for",
            help="Only partitions whose derived snapshot for this fault (e.g. doi_ra-timeout) "
            "still misses evidence.",
        ),
    ] = None,
    seed_from: Annotated[
        Path | None,
        typer.Option(
            "--seed-from",
            help="An earlier deposit: its recorded bundles of the selected partitions answer every "
            "request the current code issues unchanged (incremental re-recording).",
        ),
    ] = None,
) -> None:
    """Record live evidence: one 'citeproof check --self-check' per partition, exported as .cpsnap.

    Partitions already recorded are skipped, so an interrupted recording resumes. A provider
    that is unavailable stays unavailable in the snapshot; nothing is retried. With
    ``--seed-from`` the cacheable answers of the earlier deposit's recorded bundles of the same
    partitions are loaded into the recording cache first, so only new or changed requests (and
    requests that were unavailable before) are sent.
    """
    if not live or os.environ.get(LIVE_ENV) != "1":
        typer.echo(f"error: recording needs --live and {LIVE_ENV}=1", err=True)
        raise typer.Exit(EXIT_USAGE)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
        typer.echo("error: give the freeze date with --as-of YYYY-MM-DD", err=True)
        raise typer.Exit(EXIT_USAGE)
    dep = _deposit_option(deposit)
    prof = _profile(profile)
    pdfs = pdf_dir or _default_pdf_dir(dep)
    work_dir = (work or dep.root.parent / "snapshot-work").resolve()
    binary = citeproof or default_citeproof()
    parts = select_partitions(
        plan_partitions(CORPUS_DIR, EXTERNAL_DIR, pdfs),
        prof,
        suites=_split_csv(suite),
        splits=_split_csv(split),
        tracks=_split_csv(track),
        ids=_split_csv(partition),
    )
    wanted = _split_csv(incomplete_for)
    if wanted:
        incomplete = {
            pid
            for name in wanted
            for pid, row in latest_rows(dep.derived(f"public/{name}") / "derive-log.jsonl").items()
            if row.get("status") == "incomplete_evidence"
        }
        parts = [p for p in parts if p.partition_id in incomplete]
    done = latest_rows(dep.record_log(prof.name))
    previous = {str(r.get("as_of_date")) for r in done.values() if r.get("status") == "recorded"}
    if previous and previous != {as_of}:
        typer.echo(
            f"error: this deposit was recorded as of {sorted(previous)}; use the same --as-of", err=True
        )
        raise typer.Exit(EXIT_USAGE)
    todo = [p for p in parts if done.get(p.partition_id, {}).get("status") != "recorded"]
    if limit:
        todo = todo[:limit]
    if seed_from is not None:
        earlier = Deposit(seed_from.resolve())
        seeds = seed_bundles(earlier, prof.name, todo)
        seeded = seed_recording_cache(work_dir, seeds)
        typer.echo(
            f"seeded the recording cache from {len(seeds)} bundle(s) of {earlier.root.name}: "
            + ", ".join(f"{k} {v}" for k, v in seeded.items())
        )
    typer.echo(f"recording {len(todo)} of {len(parts)} partitions ({prof.name}) as of {as_of}")
    counts: Counter[str] = Counter()
    for p in todo:
        try:
            outcome = record_partition(
                p,
                prof,
                deposit=dep,
                work=work_dir,
                as_of=as_of,
                binary=binary,
                corpus_dir=CORPUS_DIR,
                external_dir=EXTERNAL_DIR,
                pdf_dir=pdfs,
                echo=typer.echo,
            )
        except InputIntegrityError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(EXIT_DATA) from None
        counts[outcome.status] += 1
        if outcome.status != "recorded":
            typer.echo(
                f"{p.partition_id}: {outcome.status} (exit {outcome.exit_code}) {outcome.detail or ''}"
            )
        if outcome.status == "self_check_failed":
            typer.echo("error: the self-check replay differs from the live run; recording stopped", err=True)
            raise typer.Exit(EXIT_SELF_CHECK)
    typer.echo("done: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))


def cmd_redact(
    profile: ProfileOpt = "public",
    deposit: DepositOpt = None,
    pdf_dir: PdfOpt = None,
    citeproof: BinOpt = None,
    jobs: JobsOpt = 4,
    force: Annotated[bool, typer.Option("--force", help="Redo partitions already redacted.")] = False,
) -> None:
    """Produce the publishable bundles and check their semantic projections."""
    dep = _deposit_option(deposit)
    prof = _profile(profile)
    pdfs = pdf_dir or _default_pdf_dir(dep)
    binary = citeproof or default_citeproof()
    recorded = {
        k: v for k, v in latest_rows(dep.record_log(prof.name)).items() if v.get("status") == "recorded"
    }
    done = latest_rows(dep.redact_log(prof.name))
    by_id = {p.partition_id: p for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, pdfs)}
    scratch = dep.root.parent / "snapshot-work" / "replays"
    scratch.mkdir(parents=True, exist_ok=True)
    todo = [pid for pid in recorded if force or done.get(pid, {}).get("status") != "redacted"]

    def one(pid: str) -> dict[str, Any]:
        row = recorded[pid]
        p = by_id[pid]
        src = dep.root / row["bundle"]
        original = read_bundle(src)
        redacted, rep = redact_bundle(original)
        target = dep.published_bundle(prof.name, pid)
        _write_atomic(target, export_bundle(redacted))
        evidence = read_json_gz(dep.run_dir(prof.name, pid) / "evidence.json.gz")
        touching = sorted(
            {
                path
                for ev in evidence.get("evidence", [])
                if ev.get("request_fingerprint") in rep.removed_paths
                for path in paths_touching_redacted(str(ev.get("provider")), ev.get("json_paths_used", []))
            }
        )
        out: dict[str, Any] = {
            "bundle": str(target.relative_to(dep.root)),
            "bundle_sha256": _sha256_file(target),
            "exchanges_changed": rep.exchanges_changed,
            "members_removed": rep.members_removed,
            "partition_id": pid,
            "paths_touching_removed": touching,
            "snapshot_id": redacted.snapshot_id,
        }

        def replay(path: Path) -> ReplayOutcome:
            return replay_partition(
                p,
                path,
                settings=prof.settings,
                as_of=str(row["as_of_date"]),
                binary=binary,
                corpus_dir=CORPUS_DIR,
                external_dir=EXTERNAL_DIR,
                pdf_dir=pdfs,
                strict=True,
                scratch=scratch,
                keep_report=True,
            )

        new = replay(target)
        if new.result_hash is None or new.report is None:
            out.update(status="replay_failed", detail=new.detail, exit_code=new.exit_code)
            return out
        orig_hash: str | None = new.result_hash
        diff: str | None = None
        if rep.exchanges_changed == 0:
            equal = True
        else:
            old = replay(src)
            if old.report is None:
                out.update(status="replay_failed", detail="original: " + old.detail, exit_code=old.exit_code)
                return out
            a, b = semantic_projection(old.report), semantic_projection(new.report)
            diff = first_difference(a, b)
            equal = diff is None
            orig_hash = old.result_hash
        out.update(
            original_replay_hash=orig_hash,
            projection_equal=equal,
            first_difference=diff,
            result_hash=new.result_hash,
            status="redacted" if equal and not touching else "projection_differs",
        )
        return out

    failures = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for row in pool.map(one, todo):
            _append_jsonl(dep.redact_log(prof.name), row)
            if row["status"] != "redacted":
                failures += 1
                typer.echo(
                    f"{row['partition_id']}: {row['status']} "
                    f"{row.get('first_difference') or row.get('detail') or ''}"
                )
    typer.echo(f"redacted {len(todo) - failures} of {len(todo)} partitions ({prof.name})")
    if failures:
        raise typer.Exit(EXIT_SNAPSHOT)


def fill_sources(dep: Deposit, provider: str) -> list[Path]:
    """Recorded bundles that may answer requests a faulted run plans, in order of preference:
    the dedicated recording without ``provider``, then the one in which ``provider`` and
    OpenAlex answer nothing (it holds the fallback searches planned when both fail, as they
    did together in the public recording), then every other recording."""
    first: list[Path] = []
    for profile in (f"a5-fill-{provider}", f"a5-gap-{provider}"):
        preferred = dep.recorded(profile) / "bundles"
        if preferred.is_dir():
            first.extend(sorted(preferred.glob("*.cpsnap")))
    chosen = set(first)
    rest = sorted(p for p in (dep.root / "recorded").glob("*/bundles/*.cpsnap") if p not in chosen)
    return first + rest


def cmd_derive(
    fault: Annotated[list[str], typer.Option("--fault", help="PROVIDER:KIND[:FRACTION], repeatable.")],
    profile: ProfileOpt = "public",
    deposit: DepositOpt = None,
    pdf_dir: PdfOpt = None,
    citeproof: BinOpt = None,
    seed: Annotated[
        int, typer.Option("--seed", help="Seed of the fractional fault choice.")
    ] = DEFAULT_FAULT_SEED,
    jobs: JobsOpt = 4,
    partition: PartOpt = None,
    split: SplitOpt = None,
    track: TrackOpt = None,
    rounds: Annotated[
        int, typer.Option("--rounds", min=1, help="Replay rounds to fault newly planned requests.")
    ] = 6,
) -> None:
    """Build fault-injected snapshots (ablation A5) from the published bundles.

    Each derived bundle is replayed leniently. Requests that only the faulted run plans get
    the same fault when they go to the faulted provider, and are otherwise taken from the
    recorded bundles (preferring the dedicated 'a5-fill-PROVIDER' recording) when one holds
    them, until a replay misses nothing. Remaining misses are reported.
    """
    try:
        specs = [parse_fault(f) for f in fault]
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_USAGE) from None
    dep = _deposit_option(deposit)
    prof = _profile(profile)
    pdfs = pdf_dir or _default_pdf_dir(dep)
    binary = citeproof or default_citeproof()
    redacted = {
        k: v for k, v in latest_rows(dep.redact_log(prof.name)).items() if v.get("status") == "redacted"
    }
    recorded = latest_rows(dep.record_log(prof.name))
    ids = _split_csv(partition)
    by_id = {p.partition_id: p for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, pdfs)}
    scratch = dep.root.parent / "snapshot-work" / "replays"
    scratch.mkdir(parents=True, exist_ok=True)
    bad = 0
    for spec in specs:
        out_dir = dep.derived(f"{prof.name}/{spec.name}")
        log = out_dir / "derive-log.jsonl"
        tracks = _split_csv(track)
        splits = _split_csv(split)
        todo = [
            pid
            for pid in redacted
            if (not ids or pid in ids or by_id[pid].case_id in ids)
            and (not tracks or by_id[pid].track in tracks)
            and (not splits or by_id[pid].split in splits)
        ]

        fills = FillIndex(fill_sources(dep, spec.provider))

        def one(
            pid: str, spec: FaultSpec = spec, out_dir: Path = out_dir, fills: FillIndex = fills
        ) -> dict[str, Any]:
            p = by_id[pid]
            base = read_bundle(dep.root / redacted[pid]["bundle"])
            target = out_dir / f"{pid}.cpsnap"
            extra: dict[str, dict[str, str]] = {}
            derived, faulted, filled = derive_fault_bundle(base, spec, seed=seed)
            outcome: ReplayOutcome | None = None
            for _ in range(rounds):
                _write_atomic(target, export_bundle(derived))
                outcome = replay_partition(
                    p,
                    target,
                    settings=prof.settings,
                    as_of=str(recorded[pid]["as_of_date"]),
                    binary=binary,
                    corpus_dir=CORPUS_DIR,
                    external_dir=EXTERNAL_DIR,
                    pdf_dir=pdfs,
                    strict=False,
                    scratch=scratch,
                    keep_report=True,
                )
                new = [
                    m
                    for m in outcome.missing
                    if m["request_fingerprint"] not in extra
                    and (m["provider"] == spec.provider or m["request_fingerprint"] in fills)
                ]
                if outcome.result_hash is None or not new:
                    break
                for m in new:
                    extra[m["request_fingerprint"]] = m
                derived, faulted, filled = derive_fault_bundle(
                    base, spec, seed=seed, extra_requests=[extra[k] for k in sorted(extra)], fills=fills
                )
            assert outcome is not None
            others = [m for m in outcome.missing if m["provider"] != spec.provider]
            own = [m for m in outcome.missing if m["provider"] == spec.provider]
            verdicts = Counter(
                str(v.get("verdict"))
                for v in ((outcome.report or {}).get("result", {}).get("verifications", []))
            )
            return {
                "bundle": str(target.relative_to(dep.root)),
                "bundle_sha256": _sha256_file(target),
                "exit_code": outcome.exit_code,
                "fault": spec.name,
                "faulted_exchanges": faulted,
                "filled_exchanges": filled,
                "not_in_snapshot": len(outcome.missing),
                "not_in_snapshot_by_provider": dict(
                    sorted(Counter(m["provider"] for m in outcome.missing).items())
                ),
                "partition_id": pid,
                "result_hash": outcome.result_hash,
                "seed": seed,
                "snapshot_id": derived.snapshot_id,
                "status": "ok"
                if outcome.result_hash is not None and not outcome.missing
                else ("incomplete_evidence" if outcome.result_hash is not None else "replay_failed"),
                "unfaulted_misses": len(others),
                "own_misses": len(own),
                "verdicts": dict(sorted(verdicts.items())),
            }

        rows: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            rows = list(pool.map(one, todo))
        if log.exists():
            log.unlink()
        for row in sorted(rows, key=lambda r: r["partition_id"]):
            _append_jsonl(log, row)
        n_bad = sum(1 for r in rows if r["status"] != "ok")
        bad += n_bad
        typer.echo(f"{spec.name}: {len(rows) - n_bad} of {len(rows)} derived snapshots replay without misses")
        for r in rows:
            if r["status"] != "ok":
                typer.echo(f"  {r['partition_id']}: {r['status']} {r['not_in_snapshot_by_provider']}")
    if bad:
        raise typer.Exit(EXIT_SNAPSHOT)


def cmd_release(
    profiles: Annotated[
        list[str] | None, typer.Option("--profile", help="Profiles to include (default: all recorded).")
    ] = None,
    deposit: DepositOpt = None,
    pdf_dir: PdfOpt = None,
    citeproof: BinOpt = None,
    jobs: JobsOpt = 4,
    verify: Annotated[
        bool, typer.Option("--verify/--no-verify", help="Import and strictly replay every bundle.")
    ] = True,
) -> None:
    """Verify every snapshot (import, strict replay, hashes) and write release.json and checksums."""
    dep = _deposit_option(deposit)
    pdfs = pdf_dir or _default_pdf_dir(dep)
    binary = citeproof or default_citeproof()
    names = _split_csv(profiles) or [n for n in sorted(PROFILES) if dep.record_log(n).is_file()]
    parts = plan_partitions(CORPUS_DIR, EXTERNAL_DIR, pdfs)
    by_id = {p.partition_id: p for p in parts}
    scratch = dep.root.parent / "snapshot-work" / "replays"
    scratch.mkdir(parents=True, exist_ok=True)
    verification: dict[str, dict[str, Any]] = {}
    failures = 0
    if verify:
        jobs_list: list[tuple[str, str, Path, str, str | None, Profile, str]] = []
        for name in names:
            prof = _profile(name)
            red = latest_rows(dep.redact_log(name))
            for pid, row in latest_rows(dep.record_log(name)).items():
                if row.get("status") != "recorded" or pid not in by_id:
                    continue
                jobs_list.append(
                    (name, pid, dep.root / row["bundle"], row["result_hash"], None, prof, row["as_of_date"])
                )
                r = red.get(pid, {})
                if r.get("status") == "redacted":
                    jobs_list.append(
                        (
                            name,
                            pid,
                            dep.root / r["bundle"],
                            r["result_hash"],
                            "published",
                            prof,
                            row["as_of_date"],
                        )
                    )

        def one(job: tuple[str, str, Path, str, str | None, Profile, str]) -> tuple[str, str, dict[str, Any]]:
            name, pid, path, expected, which, prof, as_of = job
            res = replay_partition(
                by_id[pid],
                path,
                settings=prof.settings,
                as_of=as_of,
                binary=binary,
                corpus_dir=CORPUS_DIR,
                external_dir=EXTERNAL_DIR,
                pdf_dir=pdfs,
                strict=True,
                scratch=scratch,
            )
            ok = res.result_hash == expected and not res.missing
            return (
                f"{name}/{pid}",
                which or "recorded",
                {
                    "exit_code": res.exit_code,
                    "expected": expected,
                    "ok": ok,
                    "result_hash": res.result_hash,
                    "detail": res.detail or None,
                },
            )

        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for key, which, info in pool.map(one, jobs_list):
                slot = verification.setdefault(key, {})
                slot[f"{which}_strict_replay"] = info["ok"]
                if not info["ok"]:
                    failures += 1
                    typer.echo(
                        f"{key} ({which}): expected {info['expected']}, "
                        f"got {info['result_hash']} {info['detail'] or ''}"
                    )
        typer.echo(f"strict replays: {len(jobs_list) - failures} of {len(jobs_list)} reproduce their hash")
    release = build_release(parts, dep, profiles=names, corpus_dir=CORPUS_DIR, verification=verification)
    _write_atomic(dep.release, canonical_dumps(release))
    totals: dict[str, Any] = {}
    md = []
    for name in names:
        recorded_rows = [
            r for r in latest_rows(dep.record_log(name)).values() if r.get("status") == "recorded"
        ]
        evidence_totals = merge_counts(r.get("providers", {}) for r in recorded_rows)
        wire = merge_exchange_summaries(_bundle_summary(dep.root / r["bundle"]) for r in recorded_rows)
        totals[name] = {"evidence": evidence_totals, "partitions": len(recorded_rows), "wire": wire}
        md.append(
            f"## {name} ({len(recorded_rows)} partitions)\n\n### Evidence outcomes\n\n"
            + availability_table(evidence_totals)
            + "\n### Requests on the wire\n\n"
            + wire_table(wire)
        )
    _write_atomic(dep.root / "availability.json", canonical_dumps(totals))
    _write_atomic(dep.root / "availability.md", ("\n".join(md)).encode("utf-8"))
    if "public" in names:
        validity = fabricated_validity(parts, dep, "public", CORPUS_DIR)
        _write_csv(dep.root / "validity" / "fabricated-review.csv", validity)
        typos = doi_typo_checks(parts, dep, "public", CORPUS_DIR)
        _write_csv(dep.root / "validity" / "doi-typo-checks.csv", typos)
    _write_atomic(dep.root / "SHA256SUMS.json", canonical_dumps(deposit_checksums(dep)))
    typer.echo(f"wrote {dep.release}")
    if failures:
        raise typer.Exit(EXIT_SNAPSHOT)


def _bundle_summary(path: Path) -> dict[str, dict[str, Any]]:
    """:func:`exchange_summary` of a bundle file; an unreadable bundle (already reported by the
    verification) contributes nothing."""
    try:
        return exchange_summary(read_bundle(path))
    except (SnapshotError, IntegrityError, zipfile.BadZipFile, zlib.error, OSError):
        return {}


def _write_csv(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=sorted(rows[0]), lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: "" if v is None else v for k, v in r.items()})
    _write_atomic(path, buf.getvalue().encode("utf-8"))


def cmd_partitions(
    profile: ProfileOpt = "public",
    deposit: DepositOpt = None,
    pdf_dir: PdfOpt = None,
) -> None:
    """List the partitions a profile records (id, suite, split, track, inputs)."""
    pdfs = pdf_dir
    if pdfs is None and (deposit is not None or os.environ.get("CITEPROOF_BENCH_DEPOSIT")):
        pdfs = _default_pdf_dir(_deposit_option(deposit))
    prof = _profile(profile)
    for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, pdfs):
        if prof.applies(p):
            names = " ".join(i.name for i in p.inputs)
            typer.echo(f"{p.partition_id}\t{p.suite}\t{p.split}\t{p.track}\t{p.style or '-'}\t{names}")


# ============================================================================ dry plan

#: Price of one OpenAlex list request (title search or ``filter=doi:`` batch); singletons are
#: free (``citeproof.providers.openalex``).
OPENALEX_LIST_USD: Final = "0.001"


def _request_kind(provider: str, url: str) -> str:
    """``search``, ``lookup`` or ``doi_ra``; for OpenAlex ``list`` (priced) or ``singleton``."""
    if provider == "openalex":
        path, _, query = url.partition("?")
        return "list" if query and path.rstrip("/").endswith("/works") else "singleton"
    if "doi.org/ra/" in url:
        return "doi_ra"
    if (
        re.search(r"[?&](query(\.bibliographic)?|q|filter=title\.search|filter=title)=", url)
        or "/search" in url
    ):
        return "search"
    return "lookup"


@dataclass
class DryPlan:
    """What an offline run of paste partitions against a seeded cache leaves unanswered."""

    partitions: int = 0
    failed: list[str] | None = None
    #: provider -> kind -> distinct request fingerprints answered ``unavailable(offline)``.
    missing: dict[str, dict[str, set[str]]] | None = None
    budget_held: dict[str, set[str]] | None = None
    seeded: dict[str, int] | None = None
    seed_bundles: int = 0
    by_split: Counter[str] | None = None
    by_family: Counter[str] | None = None
    verdicts: Counter[str] | None = None

    def add_evidence(self, evidence: Mapping[str, Any]) -> None:
        assert self.missing is not None and self.budget_held is not None
        for ev in evidence.get("evidence") or []:
            if ev.get("kind") != "http" or ev.get("outcome") != "unavailable":
                continue
            provider = str(ev.get("provider"))
            fp = str(ev.get("request_fingerprint"))
            reason = ev.get("unavailable_reason")
            if reason == "offline":
                kind = _request_kind(provider, str(ev.get("sanitized_url") or ""))
                self.missing.setdefault(provider, {}).setdefault(kind, set()).add(fp)
            elif reason in ("run_budget_exhausted", "budget_exhausted"):
                self.budget_held.setdefault(provider, set()).add(fp)

    def jsonable(self) -> dict[str, Any]:
        missing = self.missing or {}
        per = {p: {k: len(v) for k, v in sorted(kinds.items())} for p, kinds in sorted(missing.items())}
        totals = {p: sum(v.values()) for p, v in per.items()}
        openalex_list = per.get("openalex", {}).get("list", 0)
        return {
            "budget_held_requests": {p: len(v) for p, v in sorted((self.budget_held or {}).items())},
            "failed_partitions": sorted(self.failed or []),
            "new_requests_lower_bound": {
                "per_provider": totals,
                "per_kind": per,
                "total": sum(totals.values()),
            },
            "openalex_cost_usd_lower_bound": str(Decimal(OPENALEX_LIST_USD) * openalex_list),
            "openalex_list_requests": openalex_list,
            "partitions": self.partitions,
            "partitions_by_family": dict(sorted((self.by_family or Counter()).items())),
            "partitions_by_split": dict(sorted((self.by_split or Counter()).items())),
            "seed_bundles": self.seed_bundles,
            "seeded": dict(sorted((self.seeded or {}).items())),
            "verdicts": dict(sorted((self.verdicts or Counter()).items())),
        }


def dry_plan(
    partitions: Sequence[Partition],
    seed_from: Deposit,
    work: Path,
    *,
    paste_dir: Path,
    as_of: str,
    binary: str,
    jobs: int = 1,
    echo: Callable[[str], None] = lambda _m: None,
) -> DryPlan:
    """Run ``partitions`` offline against a cache seeded from ``seed_from`` (no request leaves
    the machine: ``--offline``, no credentials, and a network namespace when bubblewrap is
    available) and collect the requests the cache cannot answer. They are a lower bound of a
    live recording's new requests: an unanswered request also hides the requests that would
    follow its answer (EVALUATION.md 2.17, "Recording")."""
    if work.exists():
        shutil.rmtree(work)
    seeds = seed_bundles(seed_from, "public", partitions)
    plan = DryPlan(
        partitions=len(partitions),
        failed=[],
        missing={},
        budget_held={},
        seed_bundles=len(seeds),
        by_split=Counter(p.split for p in partitions),
        by_family=Counter(paste_family(p.track) or p.track for p in partitions),
        verdicts=Counter(),
    )
    plan.seeded = seed_recording_cache(work, seeds)
    store = recording_store(work)
    bwrap = shutil.which("bwrap")
    if bwrap is not None:
        probe = subprocess.run(  # noqa: S603 - fixed argument vector
            [bwrap, "--dev-bind", "/", "/", "--unshare-net", "--", "true"], capture_output=True, check=False
        )
        bwrap = bwrap if probe.returncode == 0 else None
    stores = []
    for n in range(max(1, jobs)):
        copy = work / f"worker-{n}"
        shutil.copytree(store, copy)
        stores.append(copy)

    def one(index: int, p: Partition) -> tuple[Partition, int, dict[str, Any] | None, dict[str, Any] | None]:
        xdg = stores[index % len(stores)]
        run = work / "runs" / p.partition_id
        stage_inputs(
            p, run / "in", corpus_dir=CORPUS_DIR, external_dir=EXTERNAL_DIR, pdf_dir=None, paste_dir=paste_dir
        )
        args = check_arguments(
            p, as_of=as_of, settings=PUBLIC_TRACK_SETTINGS, run_dir=run / "in", out_dir=run / "out"
        )
        args.append("--offline")
        argv = [binary, *args]
        if bwrap is not None:
            argv = [bwrap, "--dev-bind", "/", "/", "--unshare-net", "--", *argv]
        env = process_env(xdg, passthrough=False)
        proc = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)  # noqa: S603
        report = run / "out" / "report.json"
        evidence = run / "out" / "evidence.json"
        rep = json.loads(report.read_bytes()) if report.is_file() else None
        ev = json.loads(evidence.read_bytes()) if evidence.is_file() else None
        shutil.rmtree(run, ignore_errors=True)
        return p, proc.returncode, rep, ev

    ordered = list(partitions)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        # one partition per worker store at a time: index i runs on store i % jobs, and the pool
        # has exactly jobs threads, so submit in waves to keep a store single-user
        for start in range(0, len(ordered), max(1, jobs)):
            wave = ordered[start : start + max(1, jobs)]
            for p, code, rep, ev in pool.map(lambda t: one(*t), enumerate(wave)):
                if code not in (0, 1) or rep is None:
                    assert plan.failed is not None
                    plan.failed.append(p.partition_id)
                    echo(f"{p.partition_id}: failed (exit {code})")
                    continue
                if ev is not None:
                    plan.add_evidence(ev)
                assert plan.verdicts is not None
                for v in (rep.get("result") or {}).get("verifications") or []:
                    plan.verdicts[str(v.get("verdict"))] += 1
            echo(f"dry plan: {min(start + len(wave), len(ordered))}/{len(ordered)} partitions")
    for s in stores:
        shutil.rmtree(s, ignore_errors=True)
    return plan


def cmd_dry_plan(
    seed_from: Annotated[
        Path, typer.Option("--seed-from", help="Earlier deposit whose bundles seed the cache.")
    ],
    out: Annotated[Path, typer.Option("--out", help="Summary file (JSON) to write.")],
    paste_dir: Annotated[
        Path | None, typer.Option("--paste", help="Paste-track build (default: $CITEPROOF_BENCH_PASTE).")
    ] = None,
    split: SplitOpt = None,
    track: TrackOpt = None,
    partition: PartOpt = None,
    as_of: Annotated[
        str, typer.Option("--as-of", help="Freeze date of the planned recording.")
    ] = "2026-12-15",
    work: Annotated[Path | None, typer.Option("--work", help="Working folder (deleted first).")] = None,
    jobs: Annotated[int, typer.Option("--jobs", min=1, help="Parallel offline runs.")] = 1,
    citeproof: BinOpt = None,
) -> None:
    """Estimate a paste-track recording offline: partitions and the requests a seeded cache
    cannot answer, per provider (a lower bound), with the OpenAlex cost. Sends no request."""
    root = paste_dir or PASTE_DIR
    if root is None:
        typer.echo(f"error: give --paste DIR or set {PASTE_ENV}", err=True)
        raise typer.Exit(EXIT_USAGE)
    parts = [p for p in plan_partitions(CORPUS_DIR, None, None, root) if paste_family(p.track) is not None]
    parts = select_partitions(
        parts,
        PROFILES["public"],
        splits=_split_csv(split),
        tracks=_split_csv(track),
        ids=_split_csv(partition),
    )
    work_dir = (work or out.parent / "dry-plan-work").resolve()
    plan = dry_plan(
        parts,
        Deposit(seed_from.resolve()),
        work_dir,
        paste_dir=root.resolve(),
        as_of=as_of,
        binary=citeproof or default_citeproof(),
        jobs=jobs,
        echo=typer.echo,
    )
    shutil.rmtree(work_dir, ignore_errors=True)
    doc = plan.jsonable()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    typer.echo(json.dumps(doc["new_requests_lower_bound"], sort_keys=True))
    typer.echo(
        f"{doc['partitions']} partitions; OpenAlex list requests {doc['openalex_list_requests']} "
        f"(>= {doc['openalex_cost_usd_lower_bound']} USD)"
    )


def register(app: typer.Typer) -> None:
    """Add ``record``, ``redact``, ``derive``, ``release`` and ``partitions``."""
    app.command("record")(cmd_record)
    app.command("redact")(cmd_redact)
    app.command("derive")(cmd_derive)
    app.command("release")(cmd_release)
    app.command("partitions")(cmd_partitions)
    app.command("dry-plan")(cmd_dry_plan)
