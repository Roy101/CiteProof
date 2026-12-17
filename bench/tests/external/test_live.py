"""Live check against Zenodo: the record still matches the pins and converts to the
committed files byte for byte. Skipped unless CITEPROOF_LIVE=1."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from citeproof_bench.external.badalova_mayr import check_record, convert
from citeproof_bench.external.pins import BADALOVA_MAYR_PINS
from citeproof_bench.external.zenodo import fetch_record

DATA = Path(__file__).resolve().parents[2] / "data" / "external" / "badalova-mayr"

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(os.environ.get("CITEPROOF_LIVE") != "1", reason="live test; set CITEPROOF_LIVE=1"),
]


def test_zenodo_record_converts_to_the_committed_files(tmp_path: Path) -> None:
    pin = BADALOVA_MAYR_PINS[0]
    fetched = fetch_record(pin, tmp_path)
    assert check_record(fetched.record, pin) == []
    conversion = convert(fetched.files, pin)
    for name, data in conversion.files.items():
        assert (DATA / name).read_bytes() == data, name
