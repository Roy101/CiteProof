"""Live Retraction Watch check (``network`` marker; opt-in with ``CITEPROOF_LIVE=1``).

Fetches only the first 256 KiB of the real ``retraction_watch.csv`` from the Crossref GitLab
repository (HTTP Range request), into memory and a temporary SQLite store, never into the
repository: the data is not redistributable. It checks that the live file still has the column
layout the index and provider expect and that rows chosen from it are found by their original
paper DOI and by their notice DOI. No volatile metadata is asserted.

Run with ``CITEPROOF_LIVE=1 .venv/bin/pytest -m network tests/live/providers_retraction_watch``.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import httpx
import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.storage.dataset_index import (
    RW_COLUMNS,
    SqliteDatasetIndex,
    import_retraction_watch,
)
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.core.normalize.identifiers import clean_doi
from citeproof.model.enums import EvidenceKind, IdentifierType, Outcome, WorkKind
from citeproof.model.identifiers import Identifier
from citeproof.providers.base import ProviderContext
from citeproof.providers.retraction_watch import RetractionWatchProvider

pytestmark = pytest.mark.network

URL = "https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv"
USER_AGENT = "CiteProof/0.1 (+https://citeproof.palashroy.me/)"
PREFIX_BYTES = 256 * 1024


def _complete_prefix(data: bytes) -> bytes:
    """The prefix up to the last line break, minus the last (possibly cut) record."""
    text = data.decode("utf-8", errors="ignore")
    rows = list(csv.reader(io.StringIO(text, newline="")))
    keep = rows[:-2]  # the final parsed row may be truncated mid-field
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerows(keep)
    return out.getvalue().encode("utf-8")


def test_real_prefix_maps(tmp_path: Path) -> None:
    resp = httpx.get(
        URL,
        headers={"User-Agent": USER_AGENT, "Range": f"bytes=0-{PREFIX_BYTES - 1}"},
        timeout=60.0,
        follow_redirects=True,
    )
    if resp.status_code == 429 or resp.status_code >= 500:
        pytest.skip(f"GitLab unavailable ({resp.status_code})")
    assert resp.status_code in (200, 206)
    data = _complete_prefix(resp.content[:PREFIX_BYTES])
    header = next(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
    assert tuple(h for h in header if h) == RW_COLUMNS  # the live layout is still the expected one

    conn = open_database(tmp_path / "store.sqlite", USER_STORE_SCHEMA)
    try:
        clock = SystemClock()
        info = import_retraction_watch(conn, data, fetched_at=clock.now(), etag=resp.headers.get("etag"))
        assert info.row_count > 10
        provider = RetractionWatchProvider(
            SqliteDatasetIndex(conn, clock=clock), ProviderContext(tool_version="0.1.0")
        )
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8"), newline="")))
        checked = 0
        for r in rows[:50]:
            orig = clean_doi(r["OriginalPaperDOI"].split(";")[0].strip())
            if orig is None:
                continue
            call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value=orig))
            assert call.result.outcome is Outcome.FOUND, orig
            assert r["Record ID"] in {rec.provider_record_id for rec in call.result.records}
            (ev,) = call.evidence
            assert ev.kind is EvidenceKind.DATASET and ev.dataset_version == info.version
            assert all(rec.evidence.json_paths for rec in call.result.records)
            notice = clean_doi(r["RetractionDOI"].split(";")[0].strip())
            if notice is not None and notice != orig:
                ncall = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value=notice))
                assert ncall.result.outcome is Outcome.FOUND
                assert f"{r['Record ID']}#notice" in {
                    rec.provider_record_id for rec in ncall.result.records if rec.work_kind is WorkKind.NOTICE
                }
            checked += 1
            if checked >= 10:
                break
        assert checked > 0
    finally:
        conn.close()
