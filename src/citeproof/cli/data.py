"""``citeproof data fetch retraction-watch | ltwa`` and ``citeproof data list``: local datasets.

Two datasets are never shipped with CiteProof and never downloaded automatically. Each is
fetched only when the user runs ``data fetch``:

* ``retraction-watch``: the Retraction Watch database, published by Crossref as one CSV file
  (about 70 MB). It is downloaded into the user cache, then indexed by DOI and PubMed id in the
  user store, so ``check`` can flag retracted works without sending anything anywhere.
* ``ltwa``: the ISSN List of Title Word Abbreviations (ISO 4). It is downloaded into the user
  cache and checked to be the LTWA table; its SHA-256 is recorded.
* ``ip-country``: the "IP to Country Lite" database of DB-IP (https://db-ip.com, CC BY 4.0),
  for a public server that counts its use (``citeproof serve --usage-dir DIR``): ``--dir DIR``
  stores it there as ``dbip-country-lite.mmdb``. DB-IP publishes it on the first day of each
  month; the fetch asks for the current month's file and, before it appears, for the
  previous month's. It is checked to be a country database before it replaces the former
  file, and a sidecar ``dbip-country-lite.mmdb.json`` records its month and SHA-256.

A repeated fetch sends the ``ETag`` of the stored copy (``If-None-Match``), so an unchanged
file is not downloaded again. ``--from-file`` uses a file downloaded by other means instead of
the network (for machines without direct internet access). The only request sent is a plain
``GET`` of the public file, with CiteProof's User-Agent and no personal data.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import gzip
import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Protocol
from urllib.parse import urljoin, urlsplit

import httpx
import typer

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.http.httpx_transport import USER_AGENT
from citeproof.adapters.storage.dataset_index import (
    RETRACTION_WATCH,
    SqliteDatasetIndex,
    import_retraction_watch_file,
)
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import print_table, user_store
from citeproof.errors import InputError, StorageError, UsageError
from citeproof.pipeline.admin import ltwa_word_count
from citeproof.pipeline.service_impl import user_store_path

__all__ = [
    "DATASETS",
    "DATA_HELP",
    "Dataset",
    "DownloadResult",
    "Downloader",
    "FetchOutcome",
    "HttpxDownloader",
    "dataset_dir",
    "fetch_dataset",
    "register",
]

DATA_HELP: Final = """Download the optional local datasets (never done automatically).

\b
  retraction-watch  Retraction Watch database (Crossref), indexed for retraction checks
  ltwa              ISSN List of Title Word Abbreviations (ISO 4)
  ip-country        DB-IP IP to Country Lite, for a server that counts its use (--usage-dir)

\b
Examples:
  citeproof data fetch retraction-watch
  citeproof data fetch retraction-watch --from-file ~/Downloads/retraction_watch.csv
  citeproof data fetch ip-country --dir /srv/citeproof/usage
  citeproof data list
"""

#: Largest file a fetch accepts (the Retraction Watch CSV is about 70 MB).
MAX_DOWNLOAD_BYTES: Final = 1024 * 1024 * 1024
_MAX_REDIRECTS: Final = 5
_CHUNK: Final = 1024 * 1024


@dataclass(frozen=True)
class Dataset:
    """A user-fetched dataset: its command-line name, file name and public download URL."""

    name: str
    file_name: str
    url: str
    description: str
    terms: str


DATASETS: Final[dict[str, Dataset]] = {
    "retraction-watch": Dataset(
        name="retraction-watch",
        file_name="retraction_watch.csv",
        url="https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv",
        description="Retraction Watch database",
        terms="https://gitlab.com/crossref/retraction-watch-data",
    ),
    "ltwa": Dataset(
        name="ltwa",
        file_name="ltwa.csv",
        url="https://www.issn.org/wp-content/uploads/2024/02/ltwa_20240226.csv",
        description="ISSN List of Title Word Abbreviations",
        terms="https://www.issn.org/services/online-services/access-to-the-ltwa/",
    ),
    "ip-country": Dataset(
        name="ip-country",
        file_name="dbip-country-lite.mmdb",
        # {month}: YYYY-MM, the month DB-IP published the file
        url="https://download.db-ip.com/free/dbip-country-lite-{month}.mmdb.gz",
        description="DB-IP IP to Country Lite database",
        terms="https://db-ip.com/db/download/ip-to-country-lite",
    ),
}
#: The licence of the IP-to-country database (attribution to DB-IP is required).
IP_COUNTRY_LICENCE: Final = (
    "CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/), attribution: DB-IP (https://db-ip.com)"
)
#: Largest database a fetch unpacks (the file is about 8 MB unpacked).
MAX_IP_COUNTRY_BYTES: Final = 64 * 1024 * 1024


# ----------------------------------------------------------------------------- download port
@dataclass(frozen=True)
class DownloadResult:
    """One answered download: ``status`` 200 with the file at ``path``, or 304 (not modified)."""

    status: int
    etag: str | None = None
    path: Path | None = None
    size: int = 0
    sha256: str | None = None


class DownloadNotFound(StorageError):
    """The server answered ``404 Not Found`` (a file that is not published yet)."""


class Downloader(Protocol):
    """Fetches one public file into a folder (tests pass a fake that serves fixture bytes)."""

    def download(self, url: str, folder: Path, *, etag: str | None = None) -> DownloadResult: ...


class HttpxDownloader:
    """Streams a public file over HTTPS into a temporary file of ``folder``.

    Redirects are followed by hand, at most five and only to ``https`` URLs. The body is
    limited to :data:`MAX_DOWNLOAD_BYTES`. Network failures and unexpected statuses become a
    :class:`~citeproof.errors.StorageError` that says what happened.
    """

    def __init__(self, client: httpx.Client | None = None, *, timeout_s: float = 60.0) -> None:
        self._client = client
        self._timeout = httpx.Timeout(timeout_s, connect=20.0)

    @contextmanager
    def _session(self) -> Iterator[httpx.Client]:
        if self._client is not None:
            yield self._client
            return
        with httpx.Client(follow_redirects=False) as client:
            yield client

    def download(self, url: str, folder: Path, *, etag: str | None = None) -> DownloadResult:
        headers = {"user-agent": USER_AGENT}
        if etag:
            headers["if-none-match"] = etag
        current = url
        try:
            with self._session() as client:
                for _hop in range(_MAX_REDIRECTS + 1):
                    with client.stream("GET", current, headers=headers, timeout=self._timeout) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308) and "location" in resp.headers:
                            nxt = urljoin(current, resp.headers["location"])
                            if urlsplit(nxt).scheme != "https":
                                raise StorageError(f"download of {url} was redirected to a non-https address")
                            current = nxt
                            continue
                        if resp.status_code == 304:
                            return DownloadResult(status=304, etag=etag)
                        if resp.status_code == 404:
                            raise DownloadNotFound(f"download of {url} failed: the server answered HTTP 404")
                        if resp.status_code != 200:
                            raise StorageError(
                                f"download of {url} failed: the server answered HTTP {resp.status_code}"
                            )
                        return _save_stream(resp.iter_bytes(_CHUNK), folder, resp.headers.get("etag"))
                raise StorageError(f"download of {url} was redirected more than {_MAX_REDIRECTS} times")
        except httpx.TimeoutException:
            raise StorageError(f"download of {url} timed out") from None
        except httpx.HTTPError as exc:
            raise StorageError(f"download of {url} failed ({type(exc).__name__})") from None


def _save_stream(chunks: Iterator[bytes], folder: Path, etag: str | None) -> DownloadResult:
    """Write ``chunks`` to a temporary file in ``folder`` (size-limited, hashed on the way)."""
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".download-", suffix=".tmp", dir=folder)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as fh:
            for chunk in chunks:
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise StorageError(
                        f"the download is larger than {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB"
                    )
                digest.update(chunk)
                fh.write(chunk)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return DownloadResult(
        status=200, etag=etag.strip() if etag else None, path=Path(tmp), size=size, sha256=digest.hexdigest()
    )


# ----------------------------------------------------------------------------- fetching
def dataset_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where downloaded datasets are kept: ``<user cache>/citeproof/datasets``."""
    return user_store_path(env).parent / "datasets"


@dataclass(frozen=True)
class FetchOutcome:
    """What a fetch did: ``downloaded``, ``unchanged`` (304) or ``imported`` (from a file)."""

    dataset: Dataset
    action: str
    path: Path
    sha256: str
    size: int
    etag: str | None
    detail: str


def _sidecar(path: Path) -> Path:
    return path.with_suffix(".json")


def _read_ip_sidecar(path: Path) -> dict[str, Any]:
    side = _ip_sidecar(path)
    if not side.is_file() or not path.is_file():
        return {}
    try:
        data = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_sidecar(path: Path) -> dict[str, Any]:
    side = _sidecar(path)
    if not side.is_file() or not path.is_file():
        return {}
    try:
        data = json.loads(side.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_sidecar(path: Path, meta: Mapping[str, Any]) -> None:
    side = _sidecar(path)
    tmp = side.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(dict(meta), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, side)


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _check_ltwa(path: Path) -> str:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise StorageError("the LTWA file is not UTF-8 text") from None
    counts = ltwa_word_count(text)
    if counts["words"] + counts["prefixes"] + counts["suffixes"] == 0:
        raise StorageError("the file is not the LTWA table (no 'WORDS;ABBREVIATIONS' rows were found)")
    return f"{counts['words']} words, {counts['prefixes']} prefixes, {counts['suffixes']} suffixes"


def _index(
    dataset: Dataset, path: Path, etag: str | None, clock: Clock, *, store_env: Mapping[str, str] | None
) -> str:
    """Index or check the stored file; returns a one-line description of its contents."""
    if dataset.name == "ltwa":
        return _check_ltwa(path)
    with user_store(store_env, create=True) as conn:
        assert conn is not None
        info = import_retraction_watch_file(conn, path, fetched_at=clock.now(), etag=etag)
    return f"{info.row_count} retraction records indexed"


def fetch_dataset(
    dataset: Dataset,
    *,
    downloader: Downloader,
    url: str | None = None,
    from_file: Path | None = None,
    clock: Clock | None = None,
    env: Mapping[str, str] | None = None,
) -> FetchOutcome:
    """Download (or copy) ``dataset`` into the user cache and index it."""
    clk = clock if clock is not None else SystemClock()
    folder = dataset_dir(env)
    target = folder / dataset.file_name
    source_url = url or dataset.url
    if urlsplit(source_url).scheme != "https":
        raise UsageError(f"--url {source_url}: only https:// addresses are accepted")
    meta = _read_sidecar(target)
    if from_file is not None:
        if not from_file.is_file():
            raise InputError(f"dataset file {from_file} does not exist")
        with from_file.open("rb") as fh:
            result = _save_stream(iter(lambda: fh.read(_CHUNK), b""), folder, None)
        action, source_url = "imported", from_file.name
    else:
        etag = meta.get("etag") if meta.get("url") == source_url else None
        result = downloader.download(source_url, folder, etag=etag if isinstance(etag, str) else None)
        action = "downloaded"
        if result.status == 304:
            sha, size = _sha256_file(target)
            if _indexed(dataset, sha, env):
                detail = "the stored copy is current"
            else:
                detail = _index(dataset, target, result.etag, clk, store_env=env)
            return FetchOutcome(dataset, "unchanged", target, sha, size, result.etag, detail)
    assert result.path is not None and result.sha256 is not None
    previous = target.with_name(target.name + ".previous")
    if target.exists():
        os.replace(target, previous)
    os.replace(result.path, target)
    try:
        detail = _index(dataset, target, result.etag, clk, store_env=env)
    except BaseException:
        target.unlink(missing_ok=True)
        if previous.exists():
            os.replace(previous, target)
        raise
    previous.unlink(missing_ok=True)
    _write_sidecar(
        target,
        {
            "dataset": dataset.name,
            "etag": result.etag,
            "fetched_at": clk.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sha256": result.sha256,
            "size": result.size,
            "url": source_url,
        },
    )
    return FetchOutcome(dataset, action, target, result.sha256, result.size, result.etag, detail)


def _indexed(dataset: Dataset, sha256: str, env: Mapping[str, str] | None) -> bool:
    """Whether the stored copy with this hash is already indexed (the LTWA needs no index)."""
    if dataset.name == "ltwa":
        return True
    with user_store(env) as conn:
        info = None if conn is None else SqliteDatasetIndex(conn).info(RETRACTION_WATCH)
    return info is not None and info.sha256 == sha256


# ----------------------------------------------------------------------------- ip-country
def _ip_sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def ip_country_urls(today: dt.date) -> tuple[str, str]:
    """The addresses of this month's and last month's database (DB-IP publishes a new file
    on the first day of each month, some hours into the day)."""
    first = today.replace(day=1)
    previous = (first - dt.timedelta(days=1)).replace(day=1)
    template = DATASETS["ip-country"].url
    return template.format(month=f"{first:%Y-%m}"), template.format(month=f"{previous:%Y-%m}")


def _gunzip_into(source: Path, folder: Path) -> Path:
    """Unpack ``source`` (gzip, or an unpacked database) into a temporary file of ``folder``,
    at most :data:`MAX_IP_COUNTRY_BYTES`."""
    with source.open("rb") as raw:
        packed = raw.read(2) == b"\x1f\x8b"
    fd, tmp = tempfile.mkstemp(prefix=".ip-country-", suffix=".tmp", dir=folder)
    size = 0
    try:
        with os.fdopen(fd, "wb") as out, gzip.open(source, "rb") if packed else source.open("rb") as data:
            while chunk := data.read(_CHUNK):
                size += len(chunk)
                if size > MAX_IP_COUNTRY_BYTES:
                    limit = MAX_IP_COUNTRY_BYTES // (1024 * 1024)
                    raise StorageError(f"the IP-to-country database is larger than {limit} MB")
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except (OSError, EOFError, gzip.BadGzipFile) as exc:
        Path(tmp).unlink(missing_ok=True)
        raise StorageError(f"the downloaded file cannot be unpacked ({type(exc).__name__})") from None
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Path(tmp)


def fetch_ip_country(
    folder: Path,
    *,
    downloader: Downloader,
    from_file: Path | None = None,
    clock: Clock | None = None,
) -> FetchOutcome:
    """Download (or take from ``from_file``) the IP-to-country database into ``folder``,
    check it and replace the former copy in one step."""
    from citeproof.adapters.ip_country import IpCountryError, inspect_database

    dataset = DATASETS["ip-country"]
    clk = clock if clock is not None else SystemClock()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / dataset.file_name
    side = _ip_sidecar(target)
    meta: dict[str, Any] = {}
    if side.is_file() and target.is_file():
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(side.read_text(encoding="utf-8"))
            meta = loaded if isinstance(loaded, dict) else {}
    packed: Path
    remove_packed = False
    etag: str | None = None
    if from_file is not None:
        if not from_file.is_file():
            raise InputError(f"dataset file {from_file} does not exist")
        packed, source, action = from_file, from_file.name, "imported"
    else:
        action = "downloaded"
        result: DownloadResult | None = None
        source = ""
        for url in ip_country_urls(clk.now().astimezone(dt.UTC).date()):
            known = meta.get("etag") if meta.get("source") == url else None
            try:
                result = downloader.download(url, folder, etag=known if isinstance(known, str) else None)
            except DownloadNotFound:
                continue
            source = url
            break
        if result is None:
            raise StorageError(
                "DB-IP has published no IP to Country Lite database for this month or the last"
            )
        if result.status == 304:
            sha, size = _sha256_file(target)
            return FetchOutcome(
                dataset, "unchanged", target, sha, size, result.etag, f"database of {meta.get('month', '?')}"
            )
        assert result.path is not None
        packed, remove_packed, etag = result.path, True, result.etag
    try:
        unpacked = _gunzip_into(packed, folder)
    finally:
        if remove_packed:
            packed.unlink(missing_ok=True)
    try:
        info = inspect_database(unpacked)
    except IpCountryError as exc:
        unpacked.unlink(missing_ok=True)
        reason = str(exc).replace(unpacked.name, "it")
        raise StorageError(f"the file is not a usable IP-to-country database: {reason}") from None
    sha, size = _sha256_file(unpacked)
    os.chmod(unpacked, 0o644)
    os.replace(unpacked, target)
    tmp = side.with_name(side.name + ".tmp")
    tmp.write_text(
        json.dumps(
            {
                "dataset": dataset.name,
                "etag": etag,
                "fetched_at": clk.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                "licence": IP_COUNTRY_LICENCE,
                "month": info.month,
                "sha256": sha,
                "size": size,
                "source": source,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    os.replace(tmp, side)
    return FetchOutcome(dataset, action, target, sha, size, etag, f"{info.database_type} of {info.month}")


# ----------------------------------------------------------------------------- commands
_downloader_factory: Callable[[], Downloader] = HttpxDownloader


@command
def fetch(
    name: Annotated[str, typer.Argument(help="retraction-watch, ltwa or ip-country.", metavar="DATASET")],
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Download from this https address instead of the official one.",
            metavar="URL",
            show_default=False,
        ),
    ] = None,
    from_file: Annotated[
        Path | None,
        typer.Option(
            "--from-file",
            help="Use a file you downloaded yourself instead of the network.",
            metavar="FILE",
            show_default=False,
        ),
    ] = None,
    folder: Annotated[
        Path | None,
        typer.Option(
            "--dir",
            help="ip-country only: store the database in this folder (the server's --usage-dir).",
            metavar="DIR",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Download a dataset into the user cache and index it (only when you ask)."""
    dataset = DATASETS.get(name.strip().lower().replace("_", "-"))
    if dataset is None:
        names = sorted(DATASETS)
        raise UsageError(f"unknown dataset {name!r}: use {', '.join(names[:-1])} or {names[-1]}")
    if folder is not None and dataset.name != "ip-country":
        raise UsageError("--dir applies to the ip-country dataset only")
    if dataset.name == "ip-country" and url is not None:
        raise UsageError("ip-country is always downloaded from DB-IP: use --from-file for a copy of your own")
    if g.no_store or g.dry_run:
        raise UsageError("data fetch stores the dataset in the user cache: drop --dry-run/--no-store")
    if g.offline and from_file is None:
        raise UsageError("--offline forbids downloads: use --from-file FILE, or drop --offline")
    c = Console.for_options(g)
    local = None
    if from_file is not None:
        expanded = Path(os.path.expanduser(os.fspath(from_file)))
        local = expanded if expanded.is_absolute() else Path.cwd() / expanded
    else:
        c.note(
            c.style(
                f"Downloading the {dataset.description} from {urlsplit(url or dataset.url).netloc} ...",
                "muted",
                err=True,
            )
        )
    if dataset.name == "ip-country":
        target = _absolute(folder) if folder is not None else dataset_dir()
        outcome = fetch_ip_country(target, downloader=_downloader_factory(), from_file=local)
    else:
        outcome = fetch_dataset(dataset, downloader=_downloader_factory(), url=url, from_file=local)
    verb = {"downloaded": "Downloaded", "imported": "Imported", "unchanged": "Already up to date:"}[
        outcome.action
    ]
    c.out(
        f"{verb} {dataset.description} ({_size(outcome.size)}, sha256 {outcome.sha256[:12]}): "
        f"{outcome.detail}."
    )
    c.out(c.style(f"Stored at {outcome.path}. Terms of use: {dataset.terms}", "muted"))


def _absolute(raw: Path) -> Path:
    expanded = Path(os.path.expanduser(os.fspath(raw)))
    return expanded if expanded.is_absolute() else Path.cwd() / expanded


def _size(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB" if n >= 1024 * 1024 else f"{n} bytes"


@command
def list_(*, g: GlobalOptions) -> None:
    """List the datasets and whether they are installed."""
    c = Console.for_options(g)
    folder = dataset_dir()
    with user_store() as conn:
        installed = {} if conn is None else {d.name: d for d in SqliteDatasetIndex(conn).installed()}
    rows = []
    for key in sorted(DATASETS):
        ds = DATASETS[key]
        path = folder / ds.file_name
        meta = _read_sidecar(path)
        if key == "ip-country":
            meta = _read_ip_sidecar(path)
        if key == "retraction-watch" and RETRACTION_WATCH in installed:
            info = installed[RETRACTION_WATCH]
            state = f"installed, {info.row_count} records, fetched {info.fetched_at:%Y-%m-%d}"
        elif key == "ip-country" and meta:
            sha = str(meta.get("sha256", ""))[:12]
            licence = IP_COUNTRY_LICENCE.split(" (", 1)[0]
            state = f"installed, database of {meta.get('month', '?')}, sha256 {sha}, licence {licence}"
        elif meta:
            state = f"installed, fetched {str(meta.get('fetched_at', ''))[:10]}"
        elif key == "ip-country":
            # used only by a public server's usage counts, from its own folder (--dir)
            state = "absent (for a server's usage counts only)"
        else:
            state = "not installed"
        rows.append([key, state, ds.description])
    print_table(c, ["DATASET", "STATE", "DESCRIPTION"], rows)
    c.out(c.style("Install one with 'citeproof data fetch DATASET'.", "muted"))


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="data",
        help=DATA_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("fetch", help="Download a dataset into the user cache and index it.", no_args_is_help=True)(
        fetch
    )
    sub.command("list", help="List the datasets and whether they are installed.")(list_)
    app.add_typer(sub, name="data")
