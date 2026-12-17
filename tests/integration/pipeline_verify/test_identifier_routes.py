"""Non-DOI identifier routes through the whole verify pipeline: PMCID (Europe PMC), OpenAlex
work id, Semantic Scholar paper id and CorpusId, each found and documented-absent.

The network answers with recorded registry bodies (``tests/fixtures/http``) chosen by URL; every
other request (title searches, retraction lookups) is a 503, so each verdict rests on the
identifier lookup alone.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.matching.constraints import IdentifierState
from citeproof.model.enums import Outcome, RunMode, Verdict
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.providers.transport import HttpRequest, HttpResponse
from tests.golden.verify_bib.scenario import AS_OF, START

pytestmark = [pytest.mark.integration]

HTTP = Path(__file__).resolve().parents[2] / "fixtures" / "http"


def _body(case: str) -> bytes:
    return (HTTP / case / "body.json").read_bytes()


S2_PAPER = json.loads(_body("semanticscholar/found"))["paperId"]
ABSENT_S2 = "0" * 40

BIB = f"""
@article{{pmcid_found,
  author = {{Mehra, Mandeep R. and Desai, Sapan S. and Ruschitzka, Frank and Patel, Amit N.}},
  title = {{Hydroxychloroquine or chloroquine with or without a macrolide for treatment of
           {{COVID-19}}: a multinational registry analysis}},
  journal = {{The Lancet}}, year = {{2020}}, pmcid = {{PMC7255293}}
}}
@article{{pmcid_absent,
  author = {{Zzyzx, Quentin}}, title = {{Nonexistent study of quokka sleep}}, journal = {{J Q}},
  year = {{2019}}, pmcid = {{PMC9999999}}
}}
@inproceedings{{openalex_found,
  author = {{Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion
            and Gomez, Aidan N. and Kaiser, Lukasz and Polosukhin, Illia}},
  title = {{Attention Is All You Need}}, booktitle = {{Advances in Neural Information Processing Systems}},
  year = {{2017}}, openalex = {{W2626778328}}
}}
@article{{openalex_absent,
  author = {{Zzyzx, Quentin}}, title = {{Nonexistent survey of fog harps}}, journal = {{J Q}},
  year = {{2019}}, openalex = {{W9999999999}}
}}
@inproceedings{{s2_found,
  author = {{He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian}},
  title = {{Deep Residual Learning for Image Recognition}},
  booktitle = {{Computer Vision and Pattern Recognition}}, year = {{2016}}, s2 = {{{S2_PAPER}}}
}}
@article{{s2_absent,
  author = {{Zzyzx, Quentin}}, title = {{Nonexistent theory of zebra gaits}}, journal = {{J Q}},
  year = {{2019}}, s2 = {{{ABSENT_S2}}}
}}
@inproceedings{{s2c_found,
  author = {{Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion
            and Gomez, Aidan N. and Kaiser, Lukasz and Polosukhin, Illia}},
  title = {{Attention Is All You Need}}, booktitle = {{Neural Information Processing Systems}},
  year = {{2017}}, s2_corpus = {{CorpusId:13756489}}
}}
@article{{s2c_absent,
  author = {{Zzyzx, Quentin}}, title = {{Nonexistent account of kettle choirs}}, journal = {{J Q}},
  year = {{2019}}, s2_corpus = {{CorpusId:999999999}}
}}
"""

EUROPEPMC_EMPTY = json.dumps(
    {
        "version": "6.9",
        "hitCount": 0,
        "request": {
            "queryString": "PMCID:PMC9999999",
            "resultType": "core",
            "cursorMark": "*",
            "pageSize": 10,
            "sort": "",
            "synonym": False,
        },
        "resultList": {"result": []},
    }
).encode()


class RegistryNet:
    """Recorded registry answers by URL; everything else is a 503."""

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    def _answer(self, request: HttpRequest) -> tuple[int, bytes]:
        url = request.url
        query = dict(request.params).get("query")
        if url == "https://api.openalex.org/works/W2626778328":
            return 200, _body("openalex/found_openalex_id")
        if url == "https://api.openalex.org/works/W9999999999":
            return 404, _body("openalex/not_found")
        s2 = "https://api.semanticscholar.org/graph/v1/paper/"
        if url == s2 + S2_PAPER:
            return 200, _body("semanticscholar/found")
        if url == s2 + "CorpusId:13756489":
            return 200, _body("semanticscholar/found_corpus_id")
        if url in (s2 + ABSENT_S2, s2 + "CorpusId:999999999"):
            paper = url.rsplit("/", 1)[1]
            return 404, json.dumps({"error": f"Paper with id {paper} not found"}).encode()
        if url == "https://www.ebi.ac.uk/europepmc/webservices/rest/search":
            if query == "PMCID:PMC7255293":
                return 200, _body("europepmc/found_pmcid")
            if query == "PMCID:PMC9999999":
                return 200, EUROPEPMC_EMPTY
        return 503, b"{}"

    def send(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        status, body = self._answer(request)
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=status,
            headers=(("content-type", "application/json"),),
            body=body,
            retrieved_at=START,
        )


@cache
def _run() -> tuple[RunOutcome, tuple[HttpRequest, ...], str]:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="citeproof-idroutes-") as root:
        Path(root, "refs.bib").write_text(BIB, encoding="utf-8")
        clock = FakeClock(START)
        net = RegistryNet()
        options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
        out = run_pipeline(
            ("refs.bib",),
            config=CiteProofConfig(),
            options=options,
            runtime=Runtime(clock=clock, sleeper=clock, project_root=root, network=net),
        )
        return out, tuple(net.requests), root


def _by_key() -> dict[str, tuple[object, Verdict]]:
    out, _, _ = _run()
    keys = {r.record_id: str(r.key) for r in out.result.records}
    verdicts = {keys[v.record_id]: v.verdict for v in out.result.verifications}
    assert out.retrieve is not None
    return {keys[r.record_id]: (r, verdicts[keys[r.record_id]]) for r in out.retrieve.records}


ROUTES = [
    (
        "pmcid_found",
        "europepmc",
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        "PMCID:PMC7255293",
    ),
    (
        "pmcid_absent",
        "europepmc",
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        "PMCID:PMC9999999",
    ),
    ("openalex_found", "openalex", "https://api.openalex.org/works/W2626778328", None),
    ("openalex_absent", "openalex", "https://api.openalex.org/works/W9999999999", None),
    ("s2_found", "semanticscholar", f"https://api.semanticscholar.org/graph/v1/paper/{S2_PAPER}", None),
    ("s2_absent", "semanticscholar", f"https://api.semanticscholar.org/graph/v1/paper/{ABSENT_S2}", None),
    (
        "s2c_found",
        "semanticscholar",
        "https://api.semanticscholar.org/graph/v1/paper/CorpusId:13756489",
        None,
    ),
    (
        "s2c_absent",
        "semanticscholar",
        "https://api.semanticscholar.org/graph/v1/paper/CorpusId:999999999",
        None,
    ),
]


@pytest.mark.parametrize(("key", "provider", "url", "query"), ROUTES, ids=[r[0] for r in ROUTES])
def test_each_identifier_is_looked_up_at_its_registry(
    key: str, provider: str, url: str, query: str | None
) -> None:
    _, requests, _ = _run()
    matching = [r for r in requests if r.url == url and dict(r.params).get("query") == query]
    assert len(matching) == 1, [r.url for r in requests if provider in r.url]
    rec, _ = _by_key()[key]
    first = rec.lookups[0]  # type: ignore[attr-defined]
    assert first.provider == provider
    assert first.query.identifier is not None
    expected = Outcome.FOUND if key.endswith("_found") else Outcome.NOT_FOUND
    assert first.outcome is expected


@pytest.mark.parametrize("key", ["pmcid_found", "openalex_found", "s2_found", "s2c_found"])
def test_found_identifiers_give_an_id_candidate(key: str) -> None:
    rec, verdict = _by_key()[key]
    provider = rec.lookups[0].provider  # type: ignore[attr-defined]
    assert any(c.candidate_id.startswith(provider + ":") for c in rec.candidates)  # type: ignore[attr-defined]
    assert verdict not in (Verdict.LIKELY_FABRICATED, Verdict.NOT_CHECKED, Verdict.UNRESOLVED)


@pytest.mark.parametrize(
    ("key", "state_key"),
    [
        ("openalex_absent", "openalex:W9999999999"),
        ("s2_absent", f"s2:{ABSENT_S2}"),
        ("s2c_absent", "s2_corpus:999999999"),
    ],
)
def test_documented_not_found_marks_an_owned_identifier_absent(key: str, state_key: str) -> None:
    rec, _ = _by_key()[key]
    assert dict(rec.identifier_states)[state_key] is IdentifierState.ABSENT  # type: ignore[attr-defined]


@pytest.mark.parametrize("key", ["pmcid_absent", "openalex_absent", "s2_absent", "s2c_absent"])
def test_an_absent_lookup_identifier_alone_is_never_fabricated(key: str) -> None:
    _, verdict = _by_key()[key]
    assert verdict is not Verdict.LIKELY_FABRICATED
    assert verdict in (Verdict.NOT_CHECKED, Verdict.UNRESOLVED)
