"""Regressions of the full paste check: real references that must not be accused or charged
with a mismatch, and corrected lists that must hold only right, repeatable changes.

Every case runs the real pipeline against a :class:`~tests.support.paste_world.PasteWorld` (no
network). Each world is built from synthetic works (prefix ``10.9999``) shaped like the problem.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.model.enums import ReadTier, RunMode, Verdict
from citeproof.model.record import BibRecord
from citeproof.model.verdict import ACCUSING_VERDICTS, VerificationResult
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.report.json_report import parse_json_report
from citeproof.report.reflist_exports import Change, corrected_text, plan_changes, reference_lists
from tests.support.paste_world import WORKS, PasteWorld, Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: Verdicts a genuine reference read reliably must not receive in these cases.
ACCUSING_OR_MISMATCH = ACCUSING_VERDICTS | {Verdict.METADATA_MISMATCH}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


class AuthorSearchWorld(PasteWorld):
    """:class:`PasteWorld` whose searches also return the works of an author named in the query
    (a registry search on title words and surnames finds other papers of the same surname)."""

    def _search(self, query: str) -> list[str]:
        found = super()._search(query)
        words = _words(query)
        for doi, w in sorted(self.works.items()):
            if doi not in found and any(_words(family) <= words for _, family in w.authors):
                found.append(doi)
        return found


class PreprintWorld(PasteWorld):
    """:class:`PasteWorld` whose works are preprints (Crossref ``posted-content``, OpenAlex
    ``preprint`` in a repository)."""

    def _crossref(self, doi: str) -> dict[str, object]:
        d = super()._crossref(doi)
        d.update(type="posted-content", subtype="preprint", institution=[{"name": self.works[doi].journal}])
        d.pop("container-title", None)
        return d

    def _openalex(self, doi: str) -> dict[str, object]:
        d = super()._openalex(doi)
        d["type"] = "preprint"
        d["primary_location"] = {"source": {"display_name": self.works[doi].journal, "type": "repository"}}
        return d


def _run(tmp_path: Path, text: str, world: PasteWorld | None = None) -> RunOutcome:
    (tmp_path / "refs.txt").write_text(text, encoding="utf-8")
    base = CiteProofConfig()
    config = base.model_copy(
        update={
            "providers": {
                n: ProviderConfig(enabled=n in {"crossref", "openalex", "doi_ra"}) for n in base.providers
            },
            "report": ReportConfig(formats=("json",), output_dir="citeproof-out"),
        }
    )
    clock = FakeClock(datetime(2026, 12, 12, 9, 0, tzinfo=UTC))
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of="2026-12-12", dry_run=True)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(tmp_path),
        network=PasteWorld() if world is None else world,
    )
    return run_pipeline(("refs.txt",), config=config, options=options, runtime=runtime)


def _results(outcome: RunOutcome) -> list[tuple[BibRecord, VerificationResult]]:
    records = {r.record_id: r for r in outcome.result.records}
    return [(records[v.record_id], v) for v in outcome.result.verifications]


def _corrected(outcome: RunOutcome) -> str:
    (rl,) = reference_lists(parse_json_report(outcome.outputs["report.json"]))
    return corrected_text(rl)


def _changes(outcome: RunOutcome) -> list[Change]:
    return [c for r, v in _results(outcome) for c in plan_changes(r, v)]


def _rechecked_applies_nothing(tmp_path: Path, corrected: str, world: PasteWorld) -> None:
    """Checking the corrected list again applies no change (patching is idempotent)."""
    again = tmp_path / "again"
    again.mkdir()
    outcome = _run(again, corrected, world)
    assert not [c for c in _changes(outcome) if c.applied], corrected


# --------------------------------------------------------------------------------- hybrid H1
_IRAN = Work(
    "Wilson disease in southern Iran",
    (("Ali A.", "Pooya"), ("Nasrin", "Eslami"), ("Mahmood", "Haghighat")),
    2005,
    "The Turkish Journal of Gastroenterology",
    "16",
    "2",
    "71-74",
)
_NURSES = Work(
    "Nurses' perceptions of missed care in intensive care units",
    (("Parisa", "Asadi"),),
    2023,
    "BMC Nursing",
    "22",
    "1",
    "1-9",
)
_GENOME = Work(
    "Initial sequencing and analysis of the human genome",
    (("", "International Human Genome Sequencing Consortium"),),
    2001,
    "Nature",
    "409",
    "6822",
    "860-921",
)
_LANDER = Work(
    "Genomics in the post-sequence era of model organisms",
    (("Eric S.", "Lander"),),
    1999,
    "Science",
    "285",
    "5428",
    "1001-1005",
)


@pytest.mark.parametrize(
    ("works", "text"),
    [
        pytest.param(
            {"10.9999/tjg.2005.0071": _IRAN, "10.9999/bmcn.2023.1578": _NURSES},
            'Asadi, P. A. A., et al. "Wilson Disease in Southern Iran." The Turkish Journal of '
            "Gastroenterology, vol. 16, 2005, pp. 71-74.\n",
            id="mla-wrong-author-et-al",
        ),
        pytest.param(
            {"10.9999/nat.2001.0860": _GENOME, "10.9999/sci.1999.1001": _LANDER},
            "1. Lander ES, Linton LM, Birren B, et al. Initial sequencing and analysis of the human genome. "
            "Nature. 2001;409(6822):860-921.\n"
            "2. Lander ES, et al. Initial sequencing and analysis of the human genome. Nature. "
            "2001;409(6822):860-921.\n",
            id="vancouver-consortium-in-registry",
        ),
    ],
)
def test_a_first_author_match_alone_never_makes_a_hybrid(
    tmp_path: Path, works: dict[str, Work], text: str
) -> None:
    """An unrelated paper by an author of the same surname is not the second work of a hybrid
    when the reference's list was cut to that one name (``hybrid.author_side@1``)."""
    results = _results(_run(tmp_path, text, AuthorSearchWorld(works)))
    assert results
    for record, v in results:
        assert record.read_tier is ReadTier.READABLE
        assert v.verdict is not Verdict.HYBRID_SUSPECTED and v.verdict not in ACCUSING_VERDICTS, v.verdict


# --------------------------------------------------------------------------------- preprint in Chicago
_PREPRINT = {
    "10.9999/arxiv.2010.07986": Work(
        "An empowerment-based solution to robotic manipulation tasks with sparse rewards",
        (("Siyu", "Dai"), ("Wei", "Xu"), ("Andreas", "Hofmann"), ("Brian", "Williams")),
        2020,
        "arXiv",
        "",
        "",
        "",
    )
}


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            'Dai, S., W. Xu, A. Hofmann, and B. Williams. 2020. "An Empowerment-based Solution to Robotic '
            'Manipulation Tasks with Sparse Rewards." Preprint, ArXiv. https://doi.org/10.9999/arxiv.2010.07986.\n',
            id="chicago",
        ),
        pytest.param(
            "Dai, S., Xu, W., Hofmann, A., & Williams, B. (2020). An empowerment-based solution to robotic "
            "manipulation tasks with sparse rewards. arXiv. https://doi.org/10.9999/arxiv.2010.07986\n",
            id="apa",
        ),
    ],
)
def test_a_preprint_cited_as_a_preprint_is_verified(tmp_path: Path, text: str) -> None:
    ((record, v),) = _results(_run(tmp_path, text, PreprintWorld(_PREPRINT)))
    assert record.read_tier is ReadTier.READABLE
    assert v.verdict is Verdict.VERIFIED, v.verdict


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under "
            "repeated heat waves. In Lecture Notes in Social Networks (pp. 201\u2013219). Springer Berlin "
            "Heidelberg. https://doi.org/10.9999/mel.2020.0201\n",
            Verdict.UNVERIFIED,
            id="apa-chapter-uncertain",
        ),
        pytest.param(
            '[1] L. T. Brennan, R. Ochoa, and H. Sato, "Thermal tolerance of intertidal limpets under repeated '
            'heat waves," in Lecture Notes in Social Networks, Springer Berlin Heidelberg, 2020, pp. 201\u2013219. '
            "doi: 10.9999/mel.2020.0201.\n",
            Verdict.UNVERIFIED,
            id="ieee-chapter-uncertain",
        ),
        pytest.param(
            "Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under "
            "repeated heat waves. Journal of Fluvial Dynamics, 8(2), 201\u2013219. "
            "https://doi.org/10.9999/mel.2020.0201\n",
            Verdict.METADATA_MISMATCH,
            id="apa-journal-reliable",
        ),
    ],
)
def test_a_wrong_venue_is_never_verified_whether_read_reliably_or_not(
    tmp_path: Path, text: str, expected: Verdict
) -> None:
    """The preprint rule drops a venue difference only for a preprint container next to a
    preprint record; any other venue that differs keeps the reference from VERIFIED (a venue read
    with an uncertain role or boundary is held back to UNVERIFIED, never dropped)."""
    ((_, v),) = _results(_run(tmp_path, text))
    assert v.verdict is expected, v.verdict


# --------------------------------------------------------------------------------- DOI split by a space
_PREFIX_WORK = Work(
    "Ice rafting of boulders in subarctic lakes", (("Inga", "Solberg"),), 2017, "Polar Lakes", "3", "1", "1-9"
)
_BRENNAN_VANCOUVER = (
    "1. Brennan LT, Ochoa R, Sato H. Thermal tolerance of intertidal limpets under repeated heat waves. "
    "Mar Ecol Lett. 2020;8(2):201-19. doi: 10.9999/mel.2020.0201\n"
)


@pytest.mark.parametrize("gap", [" ", "\t"], ids=["space", "tab"])
@pytest.mark.parametrize(
    "line",
    [
        pytest.param(
            _BRENNAN_VANCOUVER
            + "2. Albrecht K, Moreno P. Sediment transport in braided river channels. J Fluv Dyn. "
            "2019;12(3):145-67. doi: 10.9999/jfd.2019.01{gap}45\n",
            id="vancouver",
        ),
        pytest.param(
            '[1] K. Albrecht and P. Moreno, "Sediment transport in braided river channels," J. Fluv. Dyn., '
            "vol. 12, no. 3, pp. 145-167, 2019, doi: 10.9999/jfd.2019.01{gap}45.\n",
            id="ieee",
        ),
    ],
)
@pytest.mark.parametrize("registered", [True, False], ids=["joined-registered", "joined-unknown"])
def test_a_doi_split_by_a_space_is_never_read_as_its_prefix(
    tmp_path: Path, line: str, gap: str, registered: bool
) -> None:
    """``10.9999/jfd.2019.01 45`` (a line break joined with a space or tab): the prefix is a
    registered DOI of another work. The reference is never accused through it; when the joined
    reading is registered, the reference is verified."""
    works = dict(WORKS) if registered else {k: w for k, w in WORKS.items() if k != "10.9999/jfd.2019.0145"}
    works["10.9999/jfd.2019.01"] = _PREFIX_WORK
    results = _results(_run(tmp_path, line.format(gap=gap), PasteWorld(works)))
    record, v = results[-1]
    assert v.verdict not in ACCUSING_OR_MISMATCH, v.verdict
    if registered:
        assert v.verdict is Verdict.VERIFIED, v.verdict
    assert not [c for c in plan_changes(record, v) if c.applied]


# --------------------------------------------------------------------------------- title slips
def test_a_title_one_letter_off_is_not_a_mismatch_and_is_only_reported(tmp_path: Path) -> None:
    works = dict(WORKS)
    works["10.9999/jfd.2019.0145"] = Work(
        "Sediment transport in braided river channel",
        (("Klara", "Albrecht"), ("Pablo", "Moreno")),
        2019,
        "Journal of Fluvial Dynamics",
        "12",
        "3",
        "145-167",
    )
    text = (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial "
        "Dynamics, 12(3), 145\u2013167. https://doi.org/10.9999/jfd.2019.0145\n"
    )
    ((record, v),) = _results(_run(tmp_path, text, PasteWorld(works)))
    assert v.verdict is Verdict.VERIFIED_WITH_CORRECTIONS, v.verdict
    (title,) = [c for c in plan_changes(record, v) if c.field == "title"]
    assert not title.applied and "typing slip" in title.note


# --------------------------------------------------------------------------------- corrected list
_COMBER = {
    "10.9999/stoten.2018.0538": Work(
        "Pharmaceuticals in rivers of the north",
        (("Sean", "Comber"), ("Mike", "Gardner")),
        2018,
        "Science of The Total Environment",
        "613-614",
        "",
        "538-547",
    )
}


def test_a_volume_printed_as_a_range_is_never_patched_and_rechecking_adds_nothing(tmp_path: Path) -> None:
    """``2018;613\u2013614:538\u201347`` read as volume ``614``: the registry's ``613-614`` is
    not written in (it would give ``613\u2013613-614``)."""
    text = (
        "1. Comber S, Gardner M. Pharmaceuticals in rivers of the north. Science of The Total Environment. "
        "2018;613\u2013614:538\u201347. doi: 10.9999/stoten.2018.0538\n"
    )
    world = PasteWorld(_COMBER)
    outcome = _run(tmp_path, text, world)
    assert not [c for c in _changes(outcome) if c.applied and c.field == "volume"]
    corrected = _corrected(outcome)
    assert "613\u2013614:538" in corrected and "613-614" not in corrected
    _rechecked_applies_nothing(tmp_path, corrected, PasteWorld(_COMBER))


@pytest.mark.parametrize(
    "tail",
    [
        "doi:10.9999/jfd.2019.0145 https://doi.org/10.9999/jfd.2019.0145",
        "Available from: https://doi.org/10.9999/jfd.2019.0145 (accessed 10.9999/jfd.2019.0145)",
    ],
    ids=["doi-and-link", "link-and-accessed"],
)
def test_a_wrong_doi_printed_twice_is_only_reported(tmp_path: Path, tail: str) -> None:
    text = (
        "3. Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under "
        f"repeated heat waves. Marine Ecology Letters, 8(2), 201\u2013219. {tail}\n"
    )
    outcome = _run(tmp_path, text)
    ((record, v),) = _results(outcome)
    assert v.verdict is Verdict.ID_POINTS_ELSEWHERE
    (doi,) = [c for c in plan_changes(record, v) if c.field == "doi"]
    assert not doi.applied and doi.review and "more than once" in doi.note
    assert _corrected(outcome) == text.removeprefix("")
    _rechecked_applies_nothing(tmp_path, _corrected(outcome), PasteWorld())


def test_a_year_printed_twice_is_only_reported(tmp_path: Path) -> None:
    text = (
        "Castellanos, D. (2017). Phonological drift in isolated island dialects. Journal of Language Variation, "
        "30(1), 77\u201398. Published 2017. https://doi.org/10.9999/jlv.2018.0077\n"
    )
    outcome = _run(tmp_path, text)
    ((record, v),) = _results(outcome)
    (year,) = [c for c in plan_changes(record, v) if c.field == "year"]
    assert not year.applied
    assert _corrected(outcome) == text


@pytest.mark.parametrize(
    ("form", "expected"),
    [
        ("https://onlinelibrary.wiley.com/doi/10.9999/jfd.2019.0145", None),
        ("doi:10.9999/JFD.2019.0145", "doi:10.9999/MEL.2020.0201"),
        ("https://doi.org/10.9999/jfd.2019.0145", "https://doi.org/10.9999/mel.2020.0201"),
    ],
    ids=["publisher-link", "upper-case", "resolver"],
)
def test_a_replaced_doi_keeps_the_users_form(tmp_path: Path, form: str, expected: str | None) -> None:
    text = (
        "Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under repeated "
        f"heat waves. Marine Ecology Letters, 8(2), 201\u2013219. {form}\n"
    )
    outcome = _run(tmp_path, text)
    ((record, v),) = _results(outcome)
    (doi,) = [c for c in plan_changes(record, v) if c.field == "doi"]
    corrected = _corrected(outcome)
    if expected is None:
        assert not doi.applied and "web address" in doi.note
        assert corrected == text
    else:
        assert doi.applied and doi.review
        assert corrected == text.replace(form, expected)
        _rechecked_applies_nothing(tmp_path, corrected, PasteWorld())


def test_leading_zeros_are_formatting_not_a_correction(tmp_path: Path) -> None:
    works = dict(WORKS)
    works["10.9999/miq.2021.0512"] = Work(
        "Grain boundary diffusion in sintered ceramics",
        (("Marek", "Dvorak"), ("Anna", "Lindqvist")),
        2021,
        "Materials Interfaces Quarterly",
        "04",
        "01",
        "512-530",
    )
    text = (
        '[1] M. Dvorak and A. Lindqvist, "Grain boundary diffusion in sintered ceramics," Materials Interfaces '
        "Quarterly, vol. 4, no. 1, pp. 512-530, 2021, doi: 10.9999/miq.2021.0512.\n"
    )
    outcome = _run(tmp_path, text, PasteWorld(works))
    ((_, v),) = _results(outcome)
    assert v.verdict is Verdict.VERIFIED, v.verdict
    assert _corrected(outcome) == text


def test_a_changed_reference_keeps_the_users_line_breaks(tmp_path: Path) -> None:
    """Only the changed detail is written in: the continuation lines, their indent and a
    hyphen-broken word stay as the user wrote them."""
    text = (
        "Castellanos, D. (2017). Phonological drift in isolated island dialects. Journal of Language\n"
        "    Variation, 30(1), 77\u201398. https://doi.org/10.9999/jlv.2018.0077\n"
        "Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. Materials Inter-\n"
        "    faces Quarterly, 45(4), 512\u2013533. https://doi.org/10.9999/miq.2021.0512\n"
    )
    outcome = _run(tmp_path, text)
    applied = [c for c in _changes(outcome) if c.applied]
    assert [c.field for c in applied] == ["pages"], "the pages are corrected; the year is only reported"
    corrected = _corrected(outcome)
    expected = text
    for c in applied:
        expected = expected.replace(
            f"({c.before})" if c.field == "year" else c.before,
            f"({c.after})" if c.field == "year" else c.after,
        )
    assert corrected == expected
    assert "Language\n    Variation" in corrected
    assert "Inter-\n    faces" in corrected
