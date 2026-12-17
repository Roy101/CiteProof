"""Shared set-up of the review page tests.

One app holds three finished runs:

* ``paper``: a strict replay of the ``full_check`` golden snapshot (every stage runs);
* ``dedupe``: an offline ``dedupe`` run over the planted duplicates;
* ``refs``: an online ``check`` of the ``verify_bib`` bibliography answered by recorded registry
  exchanges, so its evidence is in the local store and it proposes corrections.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient

from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.model.evidence import Evidence
from citeproof.model.manifest import Report
from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.api_review.helpers import REFS_BODY, ReviewWorld, _project, open_review_world, start_run
from tests.e2e.web_core.helpers import HtmlCheck, csrf_of, page
from tests.golden.verify_bib import scenario as verify_bib
from tests.support.factories import make_evidence, make_exchange, make_request, make_response

__all__ = [
    "HtmlCheck",
    "Worlds",
    "csrf_of",
    "open_worlds",
    "page",
    "store_evidence",
]


@dataclass
class Worlds:
    review: ReviewWorld
    refs: str  # project id
    refs_run: str

    @property
    def client(self) -> TestClient:
        return self.review.client

    def report(self, run_id: str) -> Report:
        return self.review.report(run_id)


@contextmanager
def open_worlds(base: Path) -> Iterator[Worlds]:
    """The three projects with one finished run each."""
    with isolated_environment(base / "home"):
        review = open_review_world(base)
        try:
            refs, _root = _project(review.api, "refs", verify_bib.GOLDEN_DIR, (verify_bib.BIB,))
            refs_run = start_run(review.api, refs, REFS_BODY)
            yield Worlds(review, refs, refs_run)
        finally:
            review.close()


def store_evidence(store_path: Path, body: bytes, media_type: str = "text/html") -> Evidence:
    """Put an HTTP evidence record answered with ``body`` into the user store."""
    request = make_request(
        "crossref",
        "10.1234/xss",
        url="https://api.crossref.org/works/10.1234/xss",
        params=(("select", "DOI"), ("rows", "1")),
    )
    evidence = make_evidence(request=request, body=body, response_media_type=media_type)
    exchange = make_exchange(request, make_response(request, 200, body))
    conn = open_database(store_path, USER_STORE_SCHEMA)
    try:
        store = EvidenceStore(conn)
        store.record_exchange(exchange, body)
        store.put_evidence(evidence)
    finally:
        conn.close()
    return evidence
