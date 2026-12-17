"""Per-item seeds and seeded random streams (EVALUATION.md section 3).

Every random choice of a generator uses ``random.Random(seed)`` with a seed derived from
SHA-256, never from iteration order, ``hash()``, ``PYTHONHASHSEED``, the clock or the
environment::

    seed(item) = int.from_bytes(SHA-256("citeproof-bench" || suite_seed
                                         || generator_id "@" version
                                         || case_index || item_index)[:8], "big")

The parts are joined with the ASCII unit separator (0x1F), so that no two different part
tuples share a byte string. :func:`rank` gives the deterministic order used to sample from
pools ("the k works with the smallest rank").
"""

from __future__ import annotations

import base64
import hashlib
import random
from collections.abc import Iterable, Sequence
from typing import Final, TypeVar

__all__ = [
    "SEED_PREFIX",
    "SUITE_SEED_V1",
    "base32_tag",
    "derive",
    "digest",
    "item_rng",
    "item_seed",
    "pick",
    "rank",
    "sample",
    "shuffled",
]

#: The suite seed of benchmark v1 (recorded in ``release.json``).
SUITE_SEED_V1: Final = 20261211
#: Domain prefix of every seed derivation.
SEED_PREFIX: Final = "citeproof-bench"
_SEP: Final = "\x1f"

T = TypeVar("T")


def digest(*parts: object) -> bytes:
    """SHA-256 of the parts, rendered with ``str`` and joined with the unit separator."""
    text = _SEP.join(str(p) for p in parts)
    return hashlib.sha256(text.encode("utf-8")).digest()


def item_seed(suite_seed: int, generator: str, version: str, case_index: int, item_index: int) -> int:
    """The seed of one generated item (EVALUATION.md section 3)."""
    raw = digest(SEED_PREFIX, suite_seed, f"{generator}@{version}", case_index, item_index)
    return int.from_bytes(raw[:8], "big")


def item_rng(
    suite_seed: int, generator: str, version: str, case_index: int, item_index: int
) -> random.Random:
    """A ``random.Random`` seeded with :func:`item_seed`."""
    return random.Random(item_seed(suite_seed, generator, version, case_index, item_index))  # noqa: S311


def derive(*parts: object) -> random.Random:
    """A ``random.Random`` seeded from arbitrary labelled parts (for build-level choices)."""
    return random.Random(int.from_bytes(digest(SEED_PREFIX, *parts)[:8], "big"))  # noqa: S311


def rank(salt: str, value: str) -> str:
    """The deterministic sampling rank of ``value`` under ``salt`` (hex SHA-256)."""
    return digest(SEED_PREFIX, "rank", salt, value).hex()


def sample(salt: str, values: Iterable[str], k: int) -> list[str]:
    """The ``k`` values with the smallest :func:`rank` (ties are impossible for distinct values)."""
    ordered = sorted(set(values), key=lambda v: (rank(salt, v), v))
    return ordered[:k]


def pick[T](rng: random.Random, options: Sequence[T]) -> T:
    """One element of a non-empty sequence."""
    if not options:
        raise ValueError("cannot pick from an empty sequence")
    return options[rng.randrange(len(options))]


def shuffled[T](rng: random.Random, items: Sequence[T]) -> list[T]:
    """A Fisher-Yates shuffled copy of ``items`` driven only by ``rng``."""
    out = list(items)
    for i in range(len(out) - 1, 0, -1):
        j = rng.randrange(i + 1)
        out[i], out[j] = out[j], out[i]
    return out


def base32_tag(*parts: object, length: int = 4) -> str:
    """``length`` lower-case base32 characters derived from the parts (citation key suffixes)."""
    text = base64.b32encode(digest(SEED_PREFIX, "tag", *parts)).decode("ascii").lower()
    return text[:length]
