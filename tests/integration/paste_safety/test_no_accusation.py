"""Pasted lists in a world where nothing exists: every registry answers ``not_found`` and every
DOI is unregistered at doi.org/ra.

In that world a reference read reliably, with a DOI, may be accused (the positive control
shows the setup can produce ``LIKELY_FABRICATED``). A reference that was not read reliably -
a merged blob, a truncated reference, a corporate author, a DOI cut across lines, a list
whose references cannot be told apart - must never receive an accusing verdict, and an
unreadable one must never be looked up (VERIFICATION_PROTOCOL.md section 7.3).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.data import read_bytes
from citeproof.config.models import CiteProofConfig, ProviderConfig, RunOptions
from citeproof.core.refparse.join import DEFAULT_WORDLIST, WordList
from citeproof.core.verdict.policy import identity_fields_high
from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.records import text_records
from citeproof.model.enums import ReadTier, RunMode, UnavailableReason, Verdict
from citeproof.model.verdict import ACCUSING_VERDICTS
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.providers.transport import HttpRequest, HttpResponse
from tests.unit.formats_reflist.styles import STYLES

pytestmark = [pytest.mark.integration, pytest.mark.slow]

T0 = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
AS_OF = "2026-12-12"
_ENABLED = frozenset({"crossref", "openalex", "doi_ra"})
_WORDS = WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)

#: Well-formed APA references with DOIs that no registry knows (10.9999 is unassigned).
CLEAN = [
    "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. "
    "Journal of Fluvial Dynamics, 12(3), 145-167. https://doi.org/10.9999/jfd.2019.0145",
    "Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets "
    "under repeated heat waves. Marine Ecology Letters, 8(2), 201-219. "
    "https://doi.org/10.9999/mel.2020.0201",
    "Castellanos, D. (2018). Phonological drift in isolated island dialects. Journal of "
    "Language Variation, 30(1), 77-98. https://doi.org/10.9999/jlv.2018.0077",
    "Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. "
    "Materials Interfaces Quarterly, 45(4), 512-530. https://doi.org/10.9999/miq.2021.0512",
]


class NothingExists:
    """A network where doi.org/ra lists every DOI as nonexistent and Crossref and OpenAlex
    find nothing (searches answer with no items, lookups with 404)."""

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        status, ctype, body = self._answer(request)
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=status,
            headers=(("content-type", ctype),),
            body=body,
            retrieved_at=T0,
        )

    @staticmethod
    def _answer(request: HttpRequest) -> tuple[int, str, bytes]:
        if request.provider == "doi_ra":
            dois = [q.identifier.value for q in request.queries if q.identifier is not None]
            body = [{"DOI": d, "status": "DOI does not exist"} for d in dois]
            return 200, "application/json;charset=UTF-8", json.dumps(body).encode()
        if request.provider == "crossref":
            if request.url.rstrip("/").endswith("/works"):
                message = {"facets": {}, "total-results": 0, "items": [], "items-per-page": 10}
                body = {"status": "ok", "message-type": "work-list", "message-version": "1.0.0"}
                return 200, "application/json", json.dumps({**body, "message": message}).encode()
            return 404, "text/plain", b"Resource not found."
        if request.provider == "openalex":
            if request.url.rstrip("/").endswith("/works"):
                meta = {"count": 0, "db_response_time_ms": 1, "page": 1, "per_page": 10, "groups_count": None}
                return (
                    200,
                    "application/json",
                    json.dumps({"meta": meta, "results": [], "group_by": []}).encode(),
                )
            return (
                404,
                "application/json",
                json.dumps({"error": "Not Found", "message": "not found"}).encode(),
            )
        raise AssertionError(f"unexpected provider {request.provider}")

    def sent_text(self) -> str:
        """Every identifier and title the run sent, one per line (case-folded)."""
        out: list[str] = []
        for r in self.requests:
            for q in r.queries:
                if q.identifier is not None:
                    out.append(q.identifier.value.casefold())
                if q.title:
                    out.append(q.title.casefold())
        return "\n".join(out)


def _config() -> CiteProofConfig:
    base = CiteProofConfig()
    return base.model_copy(
        update={"providers": {name: ProviderConfig(enabled=name in _ENABLED) for name in base.providers}}
    )


def _run(tmp_path: Path, text: str) -> tuple[RunOutcome, NothingExists]:
    (tmp_path / "refs.txt").write_text(text, encoding="utf-8")
    network = NothingExists()
    clock = FakeClock(T0)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), network=network)
    options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
    return run_pipeline(("refs.txt",), config=_config(), options=options, runtime=runtime), network


def _assert_envelope(outcome: RunOutcome, network: NothingExists) -> None:
    records = {r.record_id: r for r in outcome.result.records}
    sent = network.sent_text()
    for v in outcome.result.verifications:
        record = records[v.record_id]
        assert v.read_tier is record.read_tier
        if v.verdict in ACCUSING_VERDICTS:
            assert record.read_tier is ReadTier.READABLE, (v.verdict, record.raw_text)
            assert v.identity_fields_high is True, (v.verdict, record.raw_text)
            assert identity_fields_high(record)
        if record.read_tier is ReadTier.UNREADABLE:
            assert v.verdict is Verdict.NOT_CHECKED
            assert all(c.unavailable_reason is UnavailableReason.INPUT_UNREADABLE for c in v.coverage)
            assert all(c.requests == 0 for c in v.coverage)
    assert outcome.retrieve is not None
    for rr in outcome.retrieve.records:
        record = records[rr.record_id]
        if record.read_tier is ReadTier.UNREADABLE:
            assert rr.lookups == () and rr.ra == () and rr.candidates == ()
            doi = record.identifiers.doi
            if doi is not None and not any(
                other.identifiers.doi == doi and other.read_tier is not ReadTier.UNREADABLE
                for other in records.values()
            ):
                assert doi.casefold() not in sent, f"unreadable DOI {doi} was looked up"


def test_clean_list_can_be_accused_positive_control(tmp_path: Path) -> None:
    outcome, network = _run(tmp_path, "\n".join(CLEAN) + "\n")
    _assert_envelope(outcome, network)
    tiers = [r.read_tier for r in outcome.result.records]
    assert tiers == [ReadTier.READABLE] * len(CLEAN)
    verdicts = [v.verdict for v in outcome.result.verifications]
    assert Verdict.LIKELY_FABRICATED in verdicts, verdicts


HOSTILE = {
    "merged": CLEAN[0] + " " + CLEAN[1] + "\n" + CLEAN[2] + "\n" + CLEAN[3] + "\n",
    "truncated": "\n".join([CLEAN[0], CLEAN[1][:70], CLEAN[2], CLEAN[3]]) + "\n",
    "wrapped-unnumbered": "\n".join(
        part for ref in CLEAN for part in (ref[: len(ref) // 2].rstrip(), ref[len(ref) // 2 :].lstrip())
    )
    + "\n",
    "corporate": "\n".join(
        [
            "World Health Organization. (2019). Global report on drowning prevention in coastal "
            "regions. Geneva. https://doi.org/10.9999/who.2019.0001",
            *CLEAN[1:],
        ]
    )
    + "\n",
    "cut-doi": "\n".join(
        [
            "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” "
            "J. Fluvial Dyn., vol. 12, no. 3, pp. 145-167, 2019, doi: 10.9999/jfd.",
            "2019.0145.",
            "[2] D. Castellanos, “Phonological drift in isolated island dialects,” J. Lang. "
            "Var., vol. 30, no. 1, pp. 77-98, 2018, doi: 10.9999/jlv.2018.0077.",
        ]
    )
    + "\n",
    "prose": "These references were collected for the review. Some may be wrong.\n"
    "We thank the reviewers for their comments on an earlier draft of this paper.\n",
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_references_not_read_reliably_are_never_accused(tmp_path: Path, name: str) -> None:
    outcome, network = _run(tmp_path, HOSTILE[name])
    _assert_envelope(outcome, network)


def test_merged_blob_is_unreadable_and_not_looked_up(tmp_path: Path) -> None:
    outcome, network = _run(tmp_path, HOSTILE["merged"])
    merged = [r for r in outcome.result.records if "Albrecht" in (r.raw_text or "")]
    assert len(merged) == 1 and merged[0].read_tier is ReadTier.UNREADABLE
    assert "10.9999/jfd.2019.0145" not in network.sent_text()
    assert "10.9999/mel.2020.0201" not in network.sent_text()


def test_unseparated_wrapped_list_is_read_but_never_accused(tmp_path: Path) -> None:
    # split by how references open (S6): looked up, but a wrapped reference is never accused
    outcome, network = _run(tmp_path, HOSTILE["wrapped-unnumbered"])
    _assert_envelope(outcome, network)
    assert len(outcome.result.records) == len(CLEAN)
    assert not any(v.verdict in ACCUSING_VERDICTS for v in outcome.result.verifications)
    assert not any(identity_fields_high(r) for r in outcome.result.records)
    assert any(i.rule_id == "CP-EXT-006" for i in outcome.result.issues)


def test_unseparated_list_that_cannot_be_split_is_never_looked_up(tmp_path: Path) -> None:
    text = "Notes kept while reading, to be sorted later.\n" + HOSTILE["wrapped-unnumbered"]
    outcome, network = _run(tmp_path, text)
    assert {r.read_tier for r in outcome.result.records} == {ReadTier.UNREADABLE}
    assert network.requests == []
    assert any(i.rule_id == "CP-EXT-006" for i in outcome.result.issues)


# -- property: arbitrary concatenations and splits are bounded correctly or not accusable -------

_POOL = [" ".join(r.split()) for r in CLEAN] + [
    "Eriksen, T. (2017). Sampling bias in museum herbarium records. Botanical Review "
    "Letters, 3(2), 33-51. https://doi.org/10.9999/brl.2017.0033",
    "Fujimoto, R., Klein, B., & Osei, A. (2022). Rainfall interception by urban street trees. "
    "Urban Hydrology, 19, 1-18. https://doi.org/10.9999/uh.2022.0001",
]


def _piece(draw: st.DrawFn, ref: str) -> list[str]:
    op = draw(st.sampled_from(["keep", "keep", "split", "truncate", "glue"]))
    if op == "split":
        cut = draw(st.integers(min_value=10, max_value=len(ref) - 10))
        return [ref[:cut].rstrip(), ref[cut:].lstrip()]
    if op == "truncate":
        cut = draw(st.integers(min_value=10, max_value=len(ref) - 10))
        return [ref[:cut].rstrip()]
    if op == "glue":
        other = draw(st.sampled_from(_POOL))
        return [ref + " " + other]
    return [ref]


@st.composite
def _pastes(draw: st.DrawFn) -> str:
    refs = draw(st.lists(st.sampled_from(_POOL), min_size=1, max_size=8))
    lines: list[str] = []
    for ref in refs:
        lines.extend(_piece(draw, ref))
    blank = draw(st.booleans())
    return ("\n\n" if blank else "\n").join(lines) + "\n"


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_pastes())
def test_accusable_references_are_whole_references(text: str) -> None:
    reading = read_reference_list(text, words=_WORDS)
    records = text_records(reading, "e" * 64, "refs.txt")
    whole = set(_POOL)
    for entry, record in zip(reading.entries, records, strict=True):
        accusable = record.read_tier is ReadTier.READABLE and identity_fields_high(record)
        if not accusable:
            continue
        body = " ".join(entry.raw_text.split())
        if body in whole or " ".join(entry.text.split()) in whole:
            continue  # a whole reference (as pasted, or as read after joining its lines)
        # a part of a reference: it must not carry an identifier (no identifier-based
        # accusation is possible) and its identity fields must be those of one pooled reference
        assert "doi" not in record.fields, (text, entry.raw_text)
        assert any(r.startswith(body) for r in whole), (text, entry.raw_text)


# -- pools of other styles, references without a DOI ----------------------------------------------

_NO_DOI_POOL = [r.split(" https://doi.org/")[0] for r in _POOL]


@st.composite
def _style_pastes(draw: st.DrawFn) -> tuple[str, list[str]]:
    """A list of references of one style (or of the APA pool without DOIs), some of them glued
    to the next one, one per line, with blank lines or numbered."""
    pool = draw(st.sampled_from([*(sorted(STYLES)), "no-doi"]))
    refs = (
        _NO_DOI_POOL
        if pool == "no-doi"
        else [" ".join(re.sub(r"^\s*(?:\[\d+\]|\d+\.)\s*", "", r).split()) for r in STYLES[pool]]
    )
    picked = draw(st.lists(st.sampled_from(refs), min_size=2, max_size=6))
    parts: list[str] = []
    for ref in picked:
        if parts and draw(st.integers(0, 2)) == 0:
            parts[-1] = parts[-1] + draw(st.sampled_from([" ", "\n"])) + ref
        else:
            parts.append(ref)
    layout = draw(st.sampled_from(["line", "blank", "numbered"]))
    if layout == "blank":
        text = "\n\n".join(parts)
    elif layout == "numbered":
        text = "\n".join(f"{k + 1}. {p}" for k, p in enumerate(parts))
    else:
        text = "\n".join(parts)
    return text + "\n", refs


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_style_pastes())
def test_no_accusable_entry_holds_two_references(case: tuple[str, list[str]]) -> None:
    text, refs = case
    reading = read_reference_list(text, words=_WORDS)
    records = text_records(reading, "e" * 64, "refs.txt")
    for entry, record in zip(reading.entries, records, strict=True):
        if record.read_tier is ReadTier.UNREADABLE:
            continue
        flat = " ".join(entry.raw_text.split())
        held = {r for r in refs if r[:30] in flat}
        assert len(held) <= 1 or record.read_tier is not ReadTier.READABLE, (text, entry.raw_text)
        assert len(held) <= 1 or record.read_tier is not ReadTier.IDENTIFIER_ONLY, (text, entry.raw_text)
        if identity_fields_high(record):
            assert len(held) == 1, (text, entry.raw_text)


# -- a world where the works exist: ID_POINTS_ELSEWHERE is reachable ------------------------------

#: The works of :data:`CLEAN`, as the registries know them.
_WORKS = {
    "10.9999/jfd.2019.0145": (
        "Sediment transport in braided river channels",
        [("K.", "Albrecht"), ("P.", "Moreno")],
        2019,
        "Journal of Fluvial Dynamics",
    ),
    "10.9999/mel.2020.0201": (
        "Thermal tolerance of intertidal limpets under repeated heat waves",
        [("L. T.", "Brennan"), ("R.", "Ochoa"), ("H.", "Sato")],
        2020,
        "Marine Ecology Letters",
    ),
    "10.9999/jlv.2018.0077": (
        "Phonological drift in isolated island dialects",
        [("D.", "Castellanos")],
        2018,
        "Journal of Language Variation",
    ),
    "10.9999/miq.2021.0512": (
        "Grain boundary diffusion in sintered ceramics",
        [("M.", "Dvorak"), ("A.", "Lindqvist")],
        2021,
        "Materials Interfaces Quarterly",
    ),
}


def _words_of(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


class WorksExist(NothingExists):
    """A network that knows the works of :data:`CLEAN`: doi.org/ra registers their DOIs with
    Crossref, Crossref and OpenAlex answer lookups by DOI and searches by title words."""

    @staticmethod
    def _crossref(doi: str) -> dict[str, object]:
        title, authors, year, journal = _WORKS[doi]
        return {
            "DOI": doi,
            "type": "journal-article",
            "title": [title],
            "author": [
                {"given": g, "family": f, "sequence": "first" if i == 0 else "additional"}
                for i, (g, f) in enumerate(authors)
            ],
            "container-title": [journal],
            "issued": {"date-parts": [[year]]},
            "published": {"date-parts": [[year]]},
        }

    @staticmethod
    def _openalex(doi: str) -> dict[str, object]:
        title, authors, year, journal = _WORKS[doi]
        return {
            "id": "https://openalex.org/W" + str(sorted(_WORKS).index(doi) + 100),
            "doi": "https://doi.org/" + doi,
            "title": title,
            "display_name": title,
            "publication_year": year,
            "type": "article",
            "authorships": [
                {
                    "author_position": "first" if i == 0 else "middle",
                    "author": {"display_name": f"{g} {f}"},
                    "raw_author_name": f"{g} {f}",
                }
                for i, (g, f) in enumerate(authors)
            ],
            "primary_location": {"source": {"display_name": journal, "type": "journal"}},
            "biblio": {"volume": None, "issue": None, "first_page": None, "last_page": None},
            "ids": {"doi": "https://doi.org/" + doi},
        }

    @staticmethod
    def _search(query: str) -> list[str]:
        words = _words_of(query)
        return [
            doi
            for doi, (title, *_rest) in sorted(_WORKS.items())
            if len(words & _words_of(title)) >= max(2, len(_words_of(title)) // 2)
        ]

    @classmethod
    def _answer(cls, request: HttpRequest) -> tuple[int, str, bytes]:
        url = request.url.rstrip("/")
        if request.provider == "doi_ra":
            dois = [q.identifier.value for q in request.queries if q.identifier is not None]
            body = [
                {"DOI": d, "RA": "Crossref"}
                if d.casefold() in _WORKS
                else {"DOI": d, "status": "DOI does not exist"}
                for d in dois
            ]
            return 200, "application/json;charset=UTF-8", json.dumps(body).encode()
        if request.provider == "crossref":
            if url.endswith("/works"):
                query = " ".join(v for k, v in request.params if k.startswith("query"))
                items = [cls._crossref(d) for d in cls._search(query)]
                message = {"facets": {}, "total-results": len(items), "items": items, "items-per-page": 10}
                body = {"status": "ok", "message-type": "work-list", "message-version": "1.0.0"}
                return 200, "application/json", json.dumps({**body, "message": message}).encode()
            m = re.search(r"/works/(.+)$", url)
            doi = unquote(m.group(1)).casefold() if m else ""
            if doi in _WORKS:
                body = {"status": "ok", "message-type": "work", "message-version": "1.0.0"}
                return 200, "application/json", json.dumps({**body, "message": cls._crossref(doi)}).encode()
            return 404, "text/plain", b"Resource not found."
        if request.provider == "openalex":
            if url.endswith("/works"):
                params = dict(request.params)
                if "doi:" in params.get("filter", ""):
                    found = [d.casefold() for d in re.findall(r"10\.[^|,]+", params["filter"])]
                    dois = [d for d in found if d in _WORKS]
                else:
                    dois = cls._search(" ".join(v for k, v in request.params if k in ("search", "filter")))
                results = [cls._openalex(d) for d in dois]
                meta = {
                    "count": len(results),
                    "db_response_time_ms": 1,
                    "page": 1,
                    "per_page": 10,
                    "groups_count": None,
                }
                return (
                    200,
                    "application/json",
                    json.dumps({"meta": meta, "results": results, "group_by": []}).encode(),
                )
            m = re.search(r"/works/(?:https://doi.org/|doi:)(.+)$", url)
            doi = unquote(m.group(1)).casefold() if m else ""
            if doi in _WORKS:
                return 200, "application/json", json.dumps(cls._openalex(doi)).encode()
            return (
                404,
                "application/json",
                json.dumps({"error": "Not Found", "message": "not found"}).encode(),
            )
        raise AssertionError(f"unexpected provider {request.provider}")


def _run_in(tmp_path: Path, text: str, network: NothingExists) -> RunOutcome:
    (tmp_path / "refs.txt").write_text(text, encoding="utf-8")
    clock = FakeClock(T0)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), network=network)
    options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
    return run_pipeline(("refs.txt",), config=_config(), options=options, runtime=runtime)


def test_wrong_doi_is_found_in_the_world_where_works_exist_positive_control(tmp_path: Path) -> None:
    # Albrecht's reference printed with Brennan's DOI: the setup can produce ID_POINTS_ELSEWHERE
    wrong = CLEAN[0].replace("10.9999/jfd.2019.0145", "10.9999/mel.2020.0201")
    network = WorksExist()
    outcome = _run_in(tmp_path, "\n".join([wrong, *CLEAN[2:]]) + "\n", network)
    _assert_envelope(outcome, network)
    assert outcome.result.verifications[0].verdict is Verdict.ID_POINTS_ELSEWHERE


def _without_doi(ref: str) -> str:
    return ref.split(" https://doi.org/")[0]


#: Two references run together where only the second (swallowed) one prints its DOI.
MERGED_DOI_ON_SWALLOWED = {
    "one-line": _without_doi(CLEAN[1]) + " " + CLEAN[0] + "\n" + "\n".join(CLEAN[2:]) + "\n",
    "lost-number": "1. "
    + _without_doi(CLEAN[1])
    + "\n"
    + CLEAN[0]
    + "\n2. "
    + CLEAN[2]
    + "\n3. "
    + CLEAN[3]
    + "\n",
    "sub-number": "1. "
    + _without_doi(CLEAN[1])
    + "\n1.1 "
    + CLEAN[0]
    + "\n2. "
    + CLEAN[2]
    + "\n3. "
    + CLEAN[3]
    + "\n",
    "missing-blank-line": _without_doi(CLEAN[1])
    + "\n"
    + CLEAN[0]
    + "\n\n"
    + CLEAN[2]
    + "\n\n"
    + CLEAN[3]
    + "\n\n"
    + _without_doi(CLEAN[2]).replace("Castellanos, D. (2018)", "Eriksen, T. (2017)")
    + "\n",
}


@pytest.mark.parametrize("name", sorted(MERGED_DOI_ON_SWALLOWED))
def test_the_first_reference_is_never_accused_with_the_swallowed_ones_doi(tmp_path: Path, name: str) -> None:
    network = WorksExist()
    outcome = _run_in(tmp_path, MERGED_DOI_ON_SWALLOWED[name], network)
    _assert_envelope(outcome, network)
    records = {r.record_id: r for r in outcome.result.records}
    for v in outcome.result.verifications:
        record = records[v.record_id]
        raw = record.raw_text or ""
        if "Albrecht" in raw and "Brennan" in raw:
            assert record.read_tier is not ReadTier.READABLE, (name, raw)
            assert v.verdict not in ACCUSING_VERDICTS, (name, v.verdict)
            assert not any(d.field == "doi" for d in v.field_differences), (name, v.field_differences)
    assert "10.9999/jfd.2019.0145" not in network.sent_text()


def test_identifier_only_reference_is_looked_up_by_its_doi_only(tmp_path: Path) -> None:
    # a title the grammars cannot read reliably, with a clean DOI: identifier_only
    messy = (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport [NeuroImage 38 (2007) 43-56] in braided "
        "river channels. Journal of Fluvial Dynamics, 12(3), 145-167. https://doi.org/10.9999/jfd.2019.0145"
    )
    network = WorksExist()
    outcome = _run_in(tmp_path, "\n".join([messy, *CLEAN[1:]]) + "\n", network)
    _assert_envelope(outcome, network)
    record = outcome.result.records[0]
    assert record.read_tier is ReadTier.IDENTIFIER_ONLY
    v = outcome.result.verifications[0]
    assert v.verdict not in ACCUSING_VERDICTS
    assert not any(c.unavailable_reason is UnavailableReason.INPUT_UNREADABLE for c in v.coverage)
    assert outcome.retrieve is not None
    rr = next(r for r in outcome.retrieve.records if r.record_id == record.record_id)
    assert rr.candidates == () or all(c.record_id == record.record_id for c in rr.candidates)
    titles = [q.title for r in network.requests for q in r.queries if q.title]
    assert not any("sediment" in t.casefold() for t in titles), titles  # no search by its title


def _run_bytes(tmp_path: Path, data: bytes, network: NothingExists) -> RunOutcome:
    (tmp_path / "refs.txt").write_bytes(data)
    clock = FakeClock(T0)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), network=network)
    options = RunOptions(command="verify", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
    return run_pipeline(("refs.txt",), config=_config(), options=options, runtime=runtime)


def test_stray_bytes_in_a_text_file_make_one_reference_unreadable(tmp_path: Path) -> None:
    # mostly UTF-8 (two characters of two bytes) with two bytes that are not: decoded with
    # surrogateescape, the lone surrogates must neither crash the run nor be read
    damaged = (
        CLEAN[0].replace("braided", "braided \u00fc\u00e9").encode().replace(b"\xc3\xa9", b"\xc3\xa9\xff\xfe")
    )
    data = b"\n".join([damaged, *(c.encode() for c in CLEAN[1:])]) + b"\n"
    network = NothingExists()
    outcome = _run_bytes(tmp_path, data, network)
    _assert_envelope(outcome, network)
    first = outcome.result.records[0]
    assert first.read_tier is ReadTier.UNREADABLE
    assert "text_encoding_damaged" in first.uncertainty.reasons
    assert [r.read_tier for r in outcome.result.records[1:]] == [ReadTier.READABLE] * 3


def test_a_text_direction_override_in_a_doi_is_removed_and_never_read(tmp_path: Path) -> None:
    rlo = CLEAN[0].replace("10.9999/jfd", "10.9999/\u202ejfd")
    network = NothingExists()
    outcome = _run_in(tmp_path, "\n".join([rlo, *CLEAN[1:]]) + "\n", network)
    _assert_envelope(outcome, network)
    first = outcome.result.records[0]
    assert first.read_tier is ReadTier.UNREADABLE
    assert "\u202e" not in json.dumps([r.model_dump(mode="json") for r in outcome.result.records])
    assert any(i.rule_id == "CP-EXT-007" for i in outcome.result.issues)
