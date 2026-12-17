"""Shared fixtures of the suite X tests.

Makes ``citeproof_bench`` importable from ``bench/src`` when the bench distribution is not
installed in the environment, and builds a small synthetic dataset with its own pins.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

BENCH_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BENCH_ROOT.parent

if importlib.util.find_spec("citeproof_bench") is None:  # pragma: no cover - depends on the install
    sys.path.insert(0, str(BENCH_ROOT / "src"))

from citeproof_bench.external.pins import BaselinePin, DocumentPin, PinnedFile, PinnedRecord  # noqa: E402

HEADER = (
    "document_id,document_title,document_url,document_venue,document_year,reference_number,"
    "reference,manual_label,checkifexist,hallucitechecker,hallucinator,halref,refchecker,bibcheck"
)
ROWS = (
    'P1,Doc one ,https://example.org/p1,Venue,2026,R1,"Doe, J. (2020). A & B: 50% of #1 cases. '
    'https://example.org/a_b. ",verified,flagged,not_flagged,not_flagged,not_flagged,not_flagged,not_flagged',
    "P1,Doc one ,https://example.org/p1,Venue,2026,R2,Roe R. Missing work. 2021,problematic,"
    "flagged,flagged,not_flagged,flagged,flagged,not_flagged",
    'P2,Doc two,https://example.org/p2,Venue,2025,R1," Müller, K. Größe $x$ ~ ^ _ {b} \\\\ end.  ",'
    "verified,not_flagged,not_flagged,flagged,flagged,not_flagged,not_flagged",
)
README = b"# Synthetic test dataset\n"


def synthetic_csv(rows: tuple[str, ...] = ROWS, *, bom: bool = True) -> bytes:
    text = "\r\n".join((HEADER, *rows)) + "\r\n"
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def make_pin(csv_bytes: bytes, readme: bytes = README) -> PinnedRecord:
    return PinnedRecord(
        record_id=1,
        doi="10.5281/zenodo.1",
        version="0.0.1",
        publication_date="2026-01-01",
        licence_id="cc-by-4.0",
        title="Synthetic",
        csv_file="data.csv",
        files=(
            PinnedFile("data.csv", len(csv_bytes), hashlib.sha256(csv_bytes).hexdigest()),
            PinnedFile("README.md", len(readme), hashlib.sha256(readme).hexdigest()),
        ),
        documents=(DocumentPin("P1", 2, 1, 1), DocumentPin("P2", 1, 1, 0)),
        baseline=(
            BaselinePin("CheckIfExist", "checkifexist", 1, 1, 1, 0, "1.00", "0.50"),
            BaselinePin("HalluCiteChecker", "hallucitechecker", 1, 2, 0, 0, "1.00", "0.00"),
            BaselinePin("Hallucinator", "hallucinator", 0, 1, 1, 1, "0.00", "0.50"),
            BaselinePin("HalRef", "halref", 1, 1, 1, 0, "1.00", "0.50"),
            BaselinePin("RefChecker", "refchecker", 1, 2, 0, 0, "1.00", "0.00"),
            BaselinePin("bibCheck", "bibcheck", 0, 2, 0, 1, "0.00", "0.00"),
        ),
    )


def zenodo_record(pin: PinnedRecord, **changes: object) -> dict[str, object]:
    record: dict[str, object] = {
        "id": pin.record_id,
        "doi": pin.doi,
        "metadata": {
            "version": pin.version,
            "publication_date": pin.publication_date,
            "title": pin.title,
            "license": {"id": pin.licence_id},
        },
        "files": [{"key": f.name, "size": f.size} for f in pin.files],
    }
    record.update(changes)
    return record


@pytest.fixture
def synthetic() -> tuple[PinnedRecord, dict[str, bytes]]:
    data = synthetic_csv()
    return make_pin(data), {"data.csv": data, "README.md": README}


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
def csv_factory() -> Callable[..., bytes]:
    return synthetic_csv


@pytest.fixture
def pin_factory() -> Callable[..., PinnedRecord]:
    return make_pin


@pytest.fixture
def record_factory() -> Callable[..., dict[str, object]]:
    return zenodo_record
