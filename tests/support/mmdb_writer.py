"""A minimal writer of MaxMind DB files (the format of the DB-IP country database), for tests.

It writes an IPv6 tree (IPv4 networks live under ``::/96``, as in the real files) with 24-bit
records, and encodes maps, strings and unsigned integers: enough for a country database with
a few networks. The output is deterministic. Tests never download the real database.

Format: https://maxmind.github.io/MaxMind-DB/ (search tree, 16-byte separator, data section,
metadata after the marker ``\\xab\\xcd\\xefMaxMind.com``).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["U16", "U32", "U64", "country_database", "encode", "write_database"]

_METADATA_MARKER = b"\xab\xcd\xefMaxMind.com"


def _control(type_id: int, size: int) -> bytes:
    if size < 29:
        head, extra = size, b""
    elif size < 29 + 256:
        head, extra = 29, bytes([size - 29])
    elif size < 285 + 65536:
        head, extra = 30, (size - 285).to_bytes(2, "big")
    else:
        head, extra = 31, (size - 65821).to_bytes(3, "big")
    if type_id <= 7:
        return bytes([(type_id << 5) | head]) + extra
    return bytes([head, type_id - 7]) + extra


def _uint(type_id: int, value: int) -> bytes:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big") if value else b""
    return _control(type_id, len(raw)) + raw


class U16(int):
    """An integer written as uint16 (the reader checks the types of the metadata)."""


class U32(int):
    """An integer written as uint32."""


class U64(int):
    """An integer written as uint64."""


def encode(value: Any) -> bytes:
    """One value of the data section (map, array, string or unsigned integer)."""
    if isinstance(value, U16):
        return _uint(5, value)
    if isinstance(value, U32):
        return _uint(6, value)
    if isinstance(value, U64):
        return _uint(9, value)
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _control(2, len(raw)) + raw
    if isinstance(value, bool):
        return _control(14, int(value))
    if isinstance(value, int):
        if value < 0:
            raise ValueError("only unsigned integers are supported")
        if value < 1 << 16:
            return _uint(5, value)
        if value < 1 << 32:
            return _uint(6, value)
        return _uint(9, value)
    if isinstance(value, Mapping):
        out = _control(7, len(value))
        for key in sorted(value):
            out += encode(str(key)) + encode(value[key])
        return out
    if isinstance(value, (list, tuple)):
        out = _control(11, len(value))
        for item in value:
            out += encode(item)
        return out
    raise TypeError(f"cannot encode {type(value).__name__}")


class _Node:
    __slots__ = ("children",)

    def __init__(self) -> None:
        # each child: None (no data), a _Node, or ("data", index)
        self.children: list[Any] = [None, None]


def _bits(network: ipaddress.IPv4Network | ipaddress.IPv6Network) -> list[int]:
    """The prefix bits of ``network`` in the IPv6 tree (IPv4 under ``::/96``, upper bits 0)."""
    value = int(network.network_address)
    prefix = network.prefixlen + (96 if isinstance(network, ipaddress.IPv4Network) else 0)
    return [(value >> (127 - i)) & 1 for i in range(prefix)]


def write_database(
    path: Path,
    networks: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    database_type: str = "DBIP-Country-Lite",
    build_epoch: int = 1_764_547_200,  # 2025-12-01 00:00 UTC
) -> Path:
    """Write ``networks`` (``[(cidr, record)]``, not overlapping) to ``path``."""
    records: list[Mapping[str, Any]] = []
    root = _Node()
    for cidr, record in networks:
        network = ipaddress.ip_network(cidr)
        bits = _bits(network)
        if not bits:
            raise ValueError("a network needs a prefix")
        records.append(record)
        node = root
        for bit in bits[:-1]:
            child = node.children[bit]
            if child is None:
                child = _Node()
                node.children[bit] = child
            elif not isinstance(child, _Node):
                raise ValueError(f"{cidr} overlaps another network")
            node = child
        if node.children[bits[-1]] is not None:
            raise ValueError(f"{cidr} overlaps another network")
        node.children[bits[-1]] = ("data", len(records) - 1)
    # number the nodes breadth first (root is 0)
    order: list[_Node] = [root]
    index = {id(root): 0}
    i = 0
    while i < len(order):
        for child in order[i].children:
            if isinstance(child, _Node):
                index[id(child)] = len(order)
                order.append(child)
        i += 1
    data = b""
    offsets: list[int] = []
    for record in records:
        offsets.append(len(data))
        data += encode(record)
    node_count = len(order)
    tree = b""
    for node in order:
        for child in node.children:
            if child is None:
                value = node_count
            elif isinstance(child, _Node):
                value = index[id(child)]
            else:
                value = node_count + 16 + offsets[child[1]]
            tree += value.to_bytes(3, "big")
    metadata = {
        "binary_format_major_version": U16(2),
        "binary_format_minor_version": U16(0),
        "build_epoch": U64(build_epoch),
        "database_type": database_type,
        "description": {"en": "test database"},
        "ip_version": U16(6),
        "languages": ["en"],
        "node_count": U32(node_count),
        "record_size": U16(24),
    }
    path.write_bytes(tree + b"\x00" * 16 + data + _METADATA_MARKER + encode(metadata))
    return path


def country_database(path: Path, countries: Mapping[str, str], **options: Any) -> Path:
    """A country database: ``{cidr: country code}``, records shaped like DB-IP's."""
    networks = [
        (cidr, {"continent": {"code": "XX"}, "country": {"iso_code": code, "names": {"en": code}}})
        for cidr, code in sorted(countries.items())
    ]
    return write_database(path, networks, **options)
