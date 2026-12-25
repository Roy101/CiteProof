"""Country lookups in a database written at test time (tests never download the real one)."""

from __future__ import annotations

import builtins
import datetime as dt
import ipaddress
import os
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters import ip_country
from citeproof.adapters.ip_country import IpCountry, IpCountryError, inspect_database
from tests.support.mmdb_writer import country_database, write_database

IP = ipaddress.ip_address
NETWORKS = {
    "1.2.3.0/24": "CA",
    "5.6.0.0/16": "DE",
    "2a01:4f8::/32": "DE",
    "8.8.8.8/32": "US",
    "2400:cb00::/32": "IN",
}


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return country_database(tmp_path / "dbip-country-lite.mmdb", NETWORKS)


def test_lookups(database: Path) -> None:
    countries = IpCountry.open(database)
    assert countries is not None and countries.month == "2025-12"
    assert countries.lookup(IP("1.2.3.4")) == "CA"
    assert countries.lookup(IP("5.6.200.1")) == "DE"
    assert countries.lookup(IP("2a01:4f8:abcd::1")) == "DE"
    assert countries.lookup(IP("2400:cb00::1")) == "IN"
    assert countries.lookup(IP("::ffff:8.8.8.8")) == "US"
    assert countries.lookup(IP("8.8.8.9")) == "ZZ"  # no match


@pytest.mark.parametrize(
    "address",
    [
        "10.1.2.3",
        "192.168.0.1",
        "172.16.5.4",
        "127.0.0.1",
        "169.254.1.1",
        "0.0.0.0",  # noqa: S104 - an address looked up, not one listened on
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "192.0.2.1",
        "2001:db8::1",
        "100.64.0.1",
    ],
)
def test_addresses_that_are_not_public_are_unknown(tmp_path: Path, address: str) -> None:
    # a database that would answer for them, if it were asked
    path = country_database(
        tmp_path / "all.mmdb", {"0.0.0.0/1": "CA", "128.0.0.0/1": "CA", "2000::/3": "CA", "8000::/1": "CA"}
    )
    countries = IpCountry.open(path)
    assert countries is not None
    assert countries.lookup(IP(address)) == "ZZ"


def test_records_without_a_two_letter_code_are_unknown(tmp_path: Path) -> None:
    path = write_database(
        tmp_path / "odd.mmdb",
        [
            ("1.2.3.0/24", {"country": {"iso_code": "ca"}}),
            ("1.2.4.0/24", {"country": {"iso_code": "CAN"}}),
            ("1.2.5.0/24", {"continent": {"code": "EU"}}),
            ("1.2.6.0/24", {"country": "CA"}),
        ],
    )
    countries = IpCountry.open(path)
    assert countries is not None
    for n in (3, 4, 5, 6):
        assert countries.lookup(IP(f"1.2.{n}.9")) == "ZZ"


def test_another_type_of_database_is_refused(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = country_database(tmp_path / "city.mmdb", NETWORKS, database_type="DBIP-City-Lite")
    with pytest.raises(IpCountryError, match="not a country database"):
        inspect_database(path)
    with caplog.at_level("WARNING"):
        assert IpCountry.open(path) is None
    assert "not a country database" in caplog.text


@pytest.mark.parametrize("content", [b"", b"not a database", b"\x00" * 4096])
def test_a_damaged_file_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.mmdb"
    path.write_bytes(content)
    with pytest.raises(IpCountryError, match="not a readable MaxMind DB file"):
        inspect_database(path)
    assert IpCountry.open(path) is None


def test_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(IpCountryError, match="no IP-to-country database"):
        inspect_database(tmp_path / "missing.mmdb")


def test_reload_on_change_keeps_the_old_database_when_the_new_file_is_bad(database: Path) -> None:
    countries = IpCountry.open(database)
    assert countries is not None
    assert not countries.maybe_reload()  # unchanged
    # a new month's file: Canada's network moved to the United States
    country_database(database, {**NETWORKS, "1.2.3.0/24": "US"}, build_epoch=1_767_225_600)
    os.utime(database, ns=(1, 2_000_000_000_000_000_000))
    assert countries.maybe_reload()
    assert countries.lookup(IP("1.2.3.4")) == "US" and countries.month == "2026-01"
    # a broken replacement is not used: the database in use stays
    database.write_bytes(b"garbage")
    assert not countries.maybe_reload()
    assert countries.lookup(IP("1.2.3.4")) == "US"


def test_an_old_database_is_used_with_one_warning_a_day(
    database: Path, caplog: pytest.LogCaptureFixture
) -> None:
    countries = IpCountry.open(database)
    assert countries is not None
    with caplog.at_level("WARNING"):
        countries.maybe_reload(today=dt.date(2026, 1, 20))
        assert "database is from" not in caplog.text
        countries.maybe_reload(today=dt.date(2026, 6, 1))
        countries.maybe_reload(today=dt.date(2026, 6, 1))
        countries.maybe_reload(today=dt.date(2026, 6, 2))
    assert caplog.text.count("the IP-to-country database is from 2025-12") == 2
    assert countries.lookup(IP("1.2.3.4")) == "CA"


def test_without_the_reader_package_every_country_is_unknown(
    database: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_import = builtins.__import__

    def no_maxminddb(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "maxminddb" or name.startswith("maxminddb."):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_maxminddb)
    assert not ip_country.reader_available()
    with caplog.at_level("WARNING"):
        assert IpCountry.open(database) is None
    assert "maxminddb package is not installed" in caplog.text
