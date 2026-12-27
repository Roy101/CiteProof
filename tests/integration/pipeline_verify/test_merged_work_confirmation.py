"""A NeurIPS paper without a DOI through the whole verify pipeline: OpenAlex holds it as one work
merged from the arXiv preprint and the proceedings paper (``openalex.preprint_doi_moved``), and
DBLP holds the proceedings record on its own.

The network answers with recorded registry bodies (``tests/fixtures/http``) chosen by URL:
Crossref finds nothing, OpenAlex returns the merged work W2626778328, DBLP returns
``conf/nips/VaswaniSPUJGKP17`` (no arXiv id) and the CoRR record of the preprint, or a 429.
Every other request is a 503.
"""

from __future__ import annotations

import json
import tempfile
from functools import cache
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import Outcome, RunMode, UnavailableReason, Verdict
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.providers.transport import HttpRequest, HttpResponse
from tests.golden.verify_bib.scenario import AS_OF, START

pytestmark = [pytest.mark.integration]

HTTP = Path(__file__).resolve().parents[2] / "fixtures" / "http"
MERGED_RULE = "verdict.merged_versions@1"
CERTIFIED = (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)

VASWANI = (
    "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion and "
    "Gomez, Aidan N. and Kaiser, Lukasz and Polosukhin, Illia"
)

BIB = f"""
@inproceedings{{vaswani2017,
  author = {{{VASWANI}}},
  title = {{Attention Is All You Need}}, booktitle = {{Advances in Neural Information Processing Systems}},
  volume = {{30}}, year = {{2017}}
}}
@inproceedings{{vaswani2017pages,
  author = {{{VASWANI}}},
  title = {{Attention Is All You Need}}, booktitle = {{Advances in Neural Information Processing Systems}},
  volume = {{30}}, pages = {{5998--6008}}, year = {{2017}}
}}
@inproceedings{{wrong_authors,
  author = {{Hartmann, Petra and Lindqvist, Oskar and Moreau, Celine}},
  title = {{Attention Is All You Need}}, booktitle = {{Advances in Neural Information Processing Systems}},
  volume = {{30}}, year = {{2017}}
}}
"""


def _body(case: str, name: str = "body.json") -> bytes:
    return (HTTP / case / name).read_bytes()


def _openalex_search() -> bytes:
    """The OpenAlex search answer: the recorded singleton W2626778328 as the only result."""
    work = json.loads(_body("openalex/found_openalex_id"))
    meta = {"count": 1, "db_response_time_ms": 20, "page": 1, "per_page": 10, "groups_count": None}
    return json.dumps({"meta": meta, "results": [work], "group_by": []}).encode()


class RegistryNet:
    """Recorded registry answers by URL; ``dblp`` chooses DBLP's answer to the search."""

    def __init__(self, dblp: str) -> None:
        self.dblp = dblp
        self.requests: list[HttpRequest] = []

    def _answer(self, request: HttpRequest) -> tuple[int, tuple[tuple[str, str], ...], bytes]:
        json_type = (("content-type", "application/json"),)
        if request.url == "https://api.crossref.org/works":
            return 200, json_type, _body("crossref/search_no_items")
        if request.url == "https://api.openalex.org/works":
            return 200, json_type, _openalex_search()
        if request.url == "https://dblp.org/search/publ/api":
            if self.dblp == "rate_limited":
                return 429, (("retry-after", "60"),), b""
            return 200, json_type, _body("dblp/search_found_proceedings")
        return 503, json_type, b"{}"

    def send(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        status, headers, body = self._answer(request)
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=status,
            headers=headers,
            body=body,
            retrieved_at=START,
        )


@cache
def _run(dblp: str) -> tuple[dict[str, VerificationResult], tuple[HttpRequest, ...]]:
    with tempfile.TemporaryDirectory(prefix="citeproof-merged-") as root:
        Path(root, "refs.bib").write_text(BIB, encoding="utf-8")
        clock = FakeClock(START)
        net = RegistryNet(dblp)
        options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
        out = run_pipeline(
            ("refs.bib",),
            config=CiteProofConfig(),
            options=options,
            runtime=Runtime(clock=clock, sleeper=clock, project_root=root, network=net),
        )
    keys = {r.record_id: str(r.key) for r in out.result.records}
    return {keys[v.record_id]: v for v in out.result.verifications}, tuple(net.requests)


def _rules(v: VerificationResult) -> set[str]:
    return {t.rule for t in v.trace}


def _searched(v: VerificationResult) -> dict[str, Outcome]:
    return {c.provider: c.outcome for c in v.coverage}


def test_dblp_confirms_the_proceedings_paper_that_openalex_merged() -> None:
    """Before: UNVERIFIED (``verdict.merged_versions@1``), the search having stopped after
    OpenAlex without asking DBLP. The entry gives no pages, which DBLP's record proposes."""
    v = _run("found")[0]["vaswani2017"]
    assert v.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert MERGED_RULE not in _rules(v)
    assert v.best_match is not None and v.best_match.candidate_id == "dblp:conf/nips/VaswaniSPUJGKP17"
    assert [(d.field, d.op.value) for d in v.field_differences] == [("pages", "add")]
    assert _searched(v)["dblp"] is Outcome.FOUND


def test_the_complete_reference_is_verified() -> None:
    v = _run("found")[0]["vaswani2017pages"]
    assert v.verdict is Verdict.VERIFIED
    assert v.best_match is not None and v.best_match.candidate_id == "dblp:conf/nips/VaswaniSPUJGKP17"


def test_the_continued_search_asks_registries_of_record_only() -> None:
    """DBLP is asked for every entry; Semantic Scholar, an aggregator that merges versions
    too, is not asked while the merged work is the only certifiable match."""
    results, _ = _run("found")
    for key in ("vaswani2017", "vaswani2017pages"):
        assert "semanticscholar" not in _searched(results[key])
    assert all(_searched(v)["dblp"] is Outcome.FOUND for v in results.values())


def test_a_wrong_author_list_under_the_merged_title_is_not_verified() -> None:
    """The title of the merged work with three other people as its authors: neither the
    OpenAlex work nor DBLP's proceedings record is certified for it."""
    v = _run("found")[0]["wrong_authors"]
    assert v.verdict not in CERTIFIED
    assert v.verdict is not Verdict.LIKELY_FABRICATED


def test_dblp_rate_limited_leaves_the_merged_work_unverified_never_fabricated() -> None:
    results, _ = _run("rate_limited")
    v = results["vaswani2017"]
    assert v.verdict is Verdict.UNVERIFIED
    assert MERGED_RULE in _rules(v)
    dblp = next(c for c in v.coverage if c.provider == "dblp")
    assert dblp.outcome is Outcome.UNAVAILABLE
    assert dblp.unavailable_reason is UnavailableReason.RATE_LIMITED
    for v in results.values():
        assert v.verdict not in (*CERTIFIED, Verdict.LIKELY_FABRICATED)
