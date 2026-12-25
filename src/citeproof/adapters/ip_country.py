"""The country of a network address, from an IP-to-country database on this machine.

Used only by a public server that counts its use (``citeproof serve --usage-dir DIR``): the
database file ``DIR/dbip-country-lite.mmdb`` is the "IP to Country Lite" database of DB-IP
(https://db-ip.com, licensed CC BY 4.0), in the MaxMind DB format. It is never shipped with
CiteProof: ``citeproof data fetch ip-country --dir DIR`` downloads it when the operator asks.
No address is ever sent anywhere: the lookup is a search in memory.

The file is read with the ``maxminddb`` package (the optional ``server`` extra), whole into
memory, so no file handle stays open and a monthly replacement of the file is safe;
:meth:`IpCountry.maybe_reload` picks a new file up. Without the package or the file every
address is of unknown country (``ZZ``), and counting works all the same.

A country is the two-letter ISO 3166-1 code the database gives, or ``ZZ``: no database, no
match, or an address that is not public (private, loopback, link-local, reserved).
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

__all__ = [
    "DATABASE_FILE",
    "STALE_DAYS",
    "UNKNOWN",
    "DatabaseInfo",
    "IpCountry",
    "IpCountryError",
    "inspect_database",
    "reader_available",
]

_log = logging.getLogger(__name__)

#: The database's file name in the usage folder.
DATABASE_FILE: Final = "dbip-country-lite.mmdb"
#: The country of an address the database cannot place.
UNKNOWN: Final = "ZZ"
#: A database older than this is still used, with one warning a day.
STALE_DAYS: Final = 120
#: Largest database file read (the DB-IP country file is about 8 MB).
MAX_DATABASE_BYTES: Final = 64 * 1024 * 1024
_CODE_RE: Final = re.compile(r"[A-Z]{2}")

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class IpCountryError(Exception):
    """The database cannot be used; the message says why, in plain words."""


@dataclass(frozen=True)
class DatabaseInfo:
    """What a database file is: its type, the month it was built and its size."""

    database_type: str
    month: str
    size: int


def reader_available() -> bool:
    """Whether the ``maxminddb`` package (the ``server`` extra) is installed."""
    try:
        import maxminddb  # noqa: F401
    except ImportError:
        return False
    return True


def _open(path: Path) -> tuple[Any, DatabaseInfo]:
    try:
        import maxminddb
    except ImportError:
        raise IpCountryError(
            'the maxminddb package is not installed (pip install "citeproof[server]")'
        ) from None
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise IpCountryError(f"there is no IP-to-country database at {path}") from None
    except OSError as exc:
        raise IpCountryError(f"{path.name} cannot be read ({type(exc).__name__})") from None
    if size > MAX_DATABASE_BYTES:
        raise IpCountryError(f"{path.name} is larger than {MAX_DATABASE_BYTES // (1024 * 1024)} MB")
    try:
        reader = maxminddb.open_database(os.fspath(path), maxminddb.MODE_MEMORY)
        meta = reader.metadata()
        database_type = str(meta.database_type)
        epoch = int(meta.build_epoch)
    except Exception as exc:  # a damaged or foreign file: the reader's own errors vary
        raise IpCountryError(
            f"{path.name} is not a readable MaxMind DB file ({type(exc).__name__})"
        ) from None
    if "Country" not in database_type:
        reader.close()
        raise IpCountryError(f"{path.name} is a {database_type!r} database, not a country database")
    month = dt.datetime.fromtimestamp(epoch, tz=dt.UTC).strftime("%Y-%m")
    return reader, DatabaseInfo(database_type=database_type, month=month, size=size)


def inspect_database(path: Path) -> DatabaseInfo:
    """Open and check the database at ``path`` (:class:`IpCountryError` when unusable)."""
    reader, info = _open(path)
    reader.close()
    return info


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


class IpCountry:
    """Country lookups in one database file, reloaded when the file changes."""

    def __init__(self, path: Path, reader: Any, info: DatabaseInfo) -> None:
        self._path = path
        self._reader = reader
        self._info = info
        self._signature = _signature(path)
        self._lock = threading.Lock()
        self._warned_day: str | None = None

    @classmethod
    def open(cls, path: Path) -> IpCountry | None:
        """The lookups of the database at ``path``; ``None`` (with one warning in the log)
        when it cannot be used: every country is then ``ZZ``."""
        try:
            reader, info = _open(path)
        except IpCountryError as exc:
            _log.warning("countries are not looked up: %s", exc)
            return None
        return cls(path, reader, info)

    @property
    def month(self) -> str:
        """The month the database in use was built (``YYYY-MM``)."""
        return self._info.month

    def lookup(self, address: IpAddress) -> str:
        """The country of ``address``: two upper-case letters, or ``ZZ``."""
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast:
            return UNKNOWN
        with self._lock:
            reader = self._reader
        try:
            record = reader.get(address)
        except Exception:  # a damaged record: unknown, never an error of the request
            return UNKNOWN
        country = record.get("country") if isinstance(record, dict) else None
        code = country.get("iso_code") if isinstance(country, dict) else None
        return code if isinstance(code, str) and _CODE_RE.fullmatch(code) else UNKNOWN

    def maybe_reload(self, *, today: dt.date | None = None) -> bool:
        """Read the file again when it changed (size or time); a bad new file keeps the one
        in use. Also logs, once a day, that the database in use is old. True: reloaded."""
        reloaded = False
        signature = _signature(self._path)
        if signature is not None and signature != self._signature:
            try:
                reader, info = _open(self._path)
            except IpCountryError as exc:
                _log.warning("the new IP-to-country database is not used: %s", exc)
                self._signature = signature  # not tried again until the file changes again
            else:
                with self._lock:
                    old, self._reader, self._info = self._reader, reader, info
                    self._signature = signature
                old.close()
                reloaded = True
        if today is not None:
            self._warn_if_stale(today)
        return reloaded

    def _warn_if_stale(self, today: dt.date) -> None:
        built = dt.date.fromisoformat(self._info.month + "-01")
        if (today - built).days > STALE_DAYS and self._warned_day != today.isoformat():
            self._warned_day = today.isoformat()
            _log.warning(
                "the IP-to-country database is from %s; run citeproof data fetch ip-country", self._info.month
            )

    def close(self) -> None:
        with self._lock:
            self._reader.close()
