"""Pinned facts about the Badalova & Mayr dataset (EVALUATION.md section 2.13).

Everything here is copied from EVALUATION.md and checked against it by
``bench/tests/external/test_pins.py``: the Zenodo record and version, the licence, the file
sizes and SHA-256 values, the per-document label counts and the six-tool baseline table.
The fetch command stops with a precise report when the live record differs from these pins.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "BADALOVA_MAYR_PINS",
    "LICENCE_ALLOW_LIST",
    "TOOLS",
    "BaselinePin",
    "DocumentPin",
    "PinnedFile",
    "PinnedRecord",
    "pinned_record",
]


@dataclass(frozen=True, slots=True)
class PinnedFile:
    """One file of a pinned Zenodo record."""

    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class DocumentPin:
    """Reference and label counts of one source document."""

    document_id: str
    references: int
    verified: int
    problematic: int


@dataclass(frozen=True, slots=True)
class BaselinePin:
    """One row of the published baseline table (recall and FP rate as printed, 2 decimals)."""

    tool: str
    column: str
    tp: int
    tn: int
    fp: int
    fn: int
    recall: str
    fp_rate: str


@dataclass(frozen=True, slots=True)
class PinnedRecord:
    """A Zenodo record version with everything the conversion relies on."""

    record_id: int
    doi: str
    version: str
    publication_date: str
    licence_id: str
    title: str
    csv_file: str
    files: tuple[PinnedFile, ...]
    documents: tuple[DocumentPin, ...]
    baseline: tuple[BaselinePin, ...]


#: Licence ids (Zenodo ``metadata.license.id``) whose terms permit redistribution of the
#: converted form with attribution (EVALUATION.md section 4).
LICENCE_ALLOW_LIST: Final[tuple[str, ...]] = ("cc-by-4.0", "cc0-1.0")

#: The six tools of the dataset as ``(display name, CSV column)``, in the published order.
TOOLS: Final[tuple[tuple[str, str], ...]] = (
    ("CheckIfExist", "checkifexist"),
    ("HalluCiteChecker", "hallucitechecker"),
    ("Hallucinator", "hallucinator"),
    ("HalRef", "halref"),
    ("RefChecker", "refchecker"),
    ("bibCheck", "bibcheck"),
)

BADALOVA_MAYR_PINS: Final[tuple[PinnedRecord, ...]] = (
    PinnedRecord(
        record_id=24762550,
        doi="10.5281/zenodo.24762550",
        version="1.3.0",
        publication_date="2026-12-02",
        licence_id="cc-by-4.0",
        title=(
            "Manual Reference Verification Dataset for Hallucinated and Suspicious Citation Detection Tools"
        ),
        csv_file="manual_reference_verification_dataset.csv",
        files=(
            PinnedFile(
                name="manual_reference_verification_dataset.csv",
                size=47918,
                sha256="27e9e9da5a729fb78484f8848dab8dc4a2b20d8ec0a953a44067e5ab57285da8",
            ),
            PinnedFile(
                name="README.md",
                size=6143,
                sha256="03e4963ff8d926dbfb6bf9049b19c65678de0c5099bc6eec0e66d86b7c89415c",
            ),
        ),
        documents=(
            DocumentPin("P1", 24, 21, 3),
            DocumentPin("P2", 15, 10, 5),
            DocumentPin("P3", 65, 37, 28),
        ),
        baseline=(
            BaselinePin("CheckIfExist", "checkifexist", 31, 34, 34, 5, "0.86", "0.50"),
            BaselinePin("HalluCiteChecker", "hallucitechecker", 18, 48, 20, 18, "0.50", "0.29"),
            BaselinePin("Hallucinator", "hallucinator", 30, 41, 27, 6, "0.83", "0.40"),
            BaselinePin("HalRef", "halref", 27, 18, 50, 9, "0.75", "0.74"),
            BaselinePin("RefChecker", "refchecker", 34, 34, 34, 2, "0.94", "0.50"),
            BaselinePin("bibCheck", "bibcheck", 15, 51, 17, 21, "0.42", "0.25"),
        ),
    ),
)


def pinned_record(version: str) -> PinnedRecord | None:
    """The pinned record of ``version``, or ``None`` when that version is not pinned."""
    for pin in BADALOVA_MAYR_PINS:
        if pin.version == version:
            return pin
    return None
