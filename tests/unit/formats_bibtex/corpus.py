"""The .bib fixture corpus under tests/fixtures/bib (helpers shared by the codec tests)."""

from __future__ import annotations

from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bib"
DETECT = FIXTURES / "detect"
BIB_FIXTURES: tuple[Path, ...] = tuple(sorted(FIXTURES.glob("*.bib")))


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()
