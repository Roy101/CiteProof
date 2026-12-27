# ruff: noqa: RUF001
"""Regression tests of the full paste check (0.2.0): identifiers and glued references.

Each test pins a general rule with made-up works of the unassigned prefix ``10.9999`` (no real
publication, no benchmark reference) and runs the real pipeline against
:class:`~tests.support.paste_world.PasteWorld` (no network).

* Two references glued together without a space are not read as one (``gate`` glued opening),
  and a DOI printed after a second author-year head is never replaced.
* A SICI-style DOI (``<`` and ``>`` inside) is read whole; one cut at ``<`` is held below HIGH.
* A download banner or a footer DOI line copied from a PDF never lends its DOI to a reference.
* Names and titles written in another script are not compared (``match.script@1``).
* An exact title by other authors accuses a pasted reference without a DOI only when another
  detail agrees with the record (``hybrid.text_second_side@1``).
* An abbreviation of a venue without its subtitle, one part of a compound family name and a
  registry author list that is a part of the reference's are no differences.
* A reference to a preprint matched to the published version is not corrected.
* Volume, issue and pages are not written when the number may stand in another slot.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from citeproof.model.enums import ReadTier, Verdict
from citeproof.model.verdict import ACCUSING_VERDICTS
from citeproof.report.reflist_exports import plan_changes
from tests.integration.paste_safety.test_unreliable_reading import _pairs, _run
from tests.support.full_reading import full_reading
from tests.support.paste_world import WORKS, PasteWorld, Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

NEVER = ACCUSING_VERDICTS | {Verdict.METADATA_MISMATCH}


@pytest.fixture(autouse=True)
def _read_in_full() -> object:
    with full_reading():
        yield


def _world(extra: dict[str, Work] | None = None) -> PasteWorld:
    return PasteWorld({**WORKS, **(extra or {})})


def _results(tmp_path: Path, text: str, extra: dict[str, Work] | None = None) -> list[tuple[object, object]]:
    return _pairs(_run(tmp_path, text if text.endswith("\n") else text + "\n", _world(extra)))


def _applied(tmp_path: Path, text: str, extra: dict[str, Work] | None = None) -> list[tuple[str, str, str]]:
    out = []
    for record, v in _results(tmp_path, text, extra):
        out += [(c.field, c.before, c.after) for c in plan_changes(record, v) if c.applied]  # type: ignore[arg-type]
    return out


def _verdicts(tmp_path: Path, text: str, extra: dict[str, Work] | None = None) -> list[Verdict]:
    return [v.verdict for _, v in _results(tmp_path, text, extra)]  # type: ignore[attr-defined]


# -- glued references ------------------------------------------------------------------------

_A = "https://doi.org/10.9999/jfd.2019.0145"
_B = "https://doi.org/10.9999/mel.2020.0201"
GLUED = {
    "apa": (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–167.{a}Brennan, L., & Ochoa, R. (2020). Thermal tolerance of "
        "intertidal limpets under repeated heat waves. Marine Ecology Letters, 8(2), 201–219. " + _B
    ),
    "harvard": (
        "Albrecht, K. and Moreno, P. (2019) ‘Sediment transport in braided river channels’, Journal of "
        "Fluvial Dynamics, 12(3), pp. 145–167.{a}Brennan, L. and Ochoa, R. (2020) ‘Thermal tolerance of "
        "intertidal limpets under repeated heat waves’, Marine Ecology Letters, 8(2), pp. 201–219. " + _B
    ),
    "acm": (
        "Klara Albrecht and Pablo Moreno. 2019. Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics 12, 3 (2019), 145–167.{a}Laura Brennan and Rafael Ochoa. 2020. Thermal tolerance "
        "of intertidal limpets under repeated heat waves. Marine Ecology Letters 8, 2 (2020), 201–219. " + _B
    ),
    "springer": (
        "Albrecht K, Moreno P (2019) Sediment transport in braided river channels. J Fluv Dyn 12:145–167"
        "{a}Brennan L, Ochoa R (2020) Thermal tolerance of intertidal limpets under repeated heat waves. "
        "Mar Ecol Lett 8:201–219. " + _B
    ),
}


@pytest.mark.parametrize("style", sorted(GLUED))
@pytest.mark.parametrize("first_doi", [False, True])
def test_two_references_glued_without_a_space_are_not_read_as_one(
    tmp_path: Path, style: str, first_doi: bool
) -> None:
    text = GLUED[style].format(a=f" {_A}." if first_doi else "")
    if first_doi:
        text = text.replace(f" {_A}.", f" {_A}.", 1)
    for record, v in _results(tmp_path, text):
        assert v.verdict not in NEVER, (style, v.verdict)  # type: ignore[attr-defined]
        assert record.read_tier is not ReadTier.READABLE  # type: ignore[attr-defined]
        assert not [c for c in plan_changes(record, v) if c.applied]  # type: ignore[arg-type]


def test_a_doi_after_a_second_author_year_head_is_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the second line of defence: the merge detector is switched off, so the glued text is read
    # as one reference pointing elsewhere; the DOI is still not replaced
    monkeypatch.setattr(
        importlib.import_module("citeproof.formats.reflist.gate"), "merged_suspected", lambda *a, **k: False
    )
    text = GLUED["apa"].format(a="")
    changes = []
    for record, v in _results(tmp_path, text):
        changes += [c for c in plan_changes(record, v) if c.field == "doi"]  # type: ignore[arg-type]
    # the merge backstop of the policy (``verdict.text_merged@1``) leaves no DOI difference at
    # all; whatever is left is never written
    assert not [c for c in changes if c.applied]


def test_a_reference_followed_by_another_on_its_own_line_is_still_read_positive_control(
    tmp_path: Path,
) -> None:
    text = GLUED["apa"].format(a="\n")
    assert [r.read_tier for r, _ in _results(tmp_path, text)] == [ReadTier.READABLE, ReadTier.READABLE]  # type: ignore[attr-defined]


# -- SICI DOIs -------------------------------------------------------------------------------

_SICI = {
    "10.9999/(sici)1097-0000(199901)55:1<1::aid-jfd1>3.0.co;2-x": Work(
        "Relapse predictors in coastal sediment cores",
        (("M", "Tanaka"), ("L", "Berg")),
        1999,
        "J X",
        "55",
        "1",
        "1-12",
    ),
    "10.9999/1520-0000(1998)055<0377:rpicsc>2.0.co;2": Work(
        "Wind stress over shallow lagoons", (("M", "Tanaka"),), 1998, "J Y", "55", "4", "377-390"
    ),
}


@pytest.mark.parametrize(
    ("line", "doi"),
    [
        (
            "Tanaka, M., & Berg, L. (1999). Relapse predictors in coastal sediment cores. J X, 55(1), 1–12. "
            "https://doi.org/10.9999/(SICI)1097-0000(199901)55:1<1::AID-JFD1>3.0.CO;2-X",
            "10.9999/(SICI)1097-0000(199901)55:1<1::AID-JFD1>3.0.CO;2-X",
        ),
        (
            "1. Tanaka M. Wind stress over shallow lagoons. J Y. 1998;55(4):377-90. "
            "doi:10.9999/1520-0000(1998)055<0377:RPICSC>2.0.CO;2",
            "10.9999/1520-0000(1998)055<0377:RPICSC>2.0.CO;2",
        ),
        (
            "1. Tanaka M. Wind stress over shallow lagoons. J Y. 1998;55(4):377-90. "
            "https://doi.org/10.9999/1520-0000(1998)055%3C0377:RPICSC%3E2.0.CO;2",
            "10.9999/1520-0000(1998)055%3C0377:RPICSC%3E2.0.CO;2",
        ),
    ],
)
def test_a_sici_doi_is_read_whole(tmp_path: Path, line: str, doi: str) -> None:
    [(record, v)] = _results(tmp_path, line, _SICI)
    assert record.fields["doi"].value == doi  # type: ignore[attr-defined]
    assert v.verdict is Verdict.VERIFIED  # type: ignore[attr-defined]


def test_a_doi_cut_at_an_angle_bracket_is_not_trusted(tmp_path: Path) -> None:
    line = (
        "1. Tanaka M. Wind stress over shallow lagoons. J Y. 1998;55(4):377-90. "
        "doi:10.9999/1520-0000(1998)055<0377:RPICSC>2.1.XY"
    )
    [(record, v)] = _results(tmp_path, line, _SICI)
    assert "identifier_cut_short" in record.uncertainty.reasons  # type: ignore[attr-defined]
    assert v.verdict not in NEVER  # type: ignore[attr-defined]


# -- PDF page furniture ----------------------------------------------------------------------

_CITING = {
    "10.9999/cite.2021.1": Work(
        "A citing paper about something else entirely", (("Q", "Zed"),), 2021, "E", "1", "1", "1-9"
    )
}
_R2 = (
    "[2] L. Brennan, R. Ochoa, and H. Sato, “Thermal tolerance of intertidal limpets under repeated heat "
    "waves,” Mar. Ecol. Lett., vol. 8, no. 2, pp. 201–219, 2020.\n"
)


@pytest.mark.parametrize(
    "first",
    [
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” J.\nDownloaded from "
        "https://example.org/doi/10.9999/cite.2021.1 by guest on 12 May 2021\nFluv. Dyn., vol. 12, no. 3, pp. "
        "145–167, 2019.\n",
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” J. Fluv. Dyn., vol. "
        "12, no. 3, pp. 145–167, 2019.\nDownloaded from https://example.org/doi/10.9999/cite.2021.1 by guest "
        "on 12 May 2021\n",
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” J.\n"
        "https://doi.org/10.9999/cite.2021.1\nFluv. Dyn., vol. 12, no. 3, pp. 145–167, 2019.\n",
    ],
)
def test_a_pdf_banner_never_lends_its_doi_to_a_reference(tmp_path: Path, first: str) -> None:
    results = _results(tmp_path, first + _R2, _CITING)
    record, v = results[0]
    assert v.verdict not in NEVER  # type: ignore[attr-defined]
    assert not [c for c in plan_changes(record, v) if c.applied]  # type: ignore[arg-type]


# -- scripts ---------------------------------------------------------------------------------

_SCRIPTS = {
    "10.9999/zh.2017.12": Work(
        "基于深度学习的图像识别方法研究",
        (("伟", "王"), ("芳", "李")),
        2017,
        "计算机学报",
        "40",
        "6",
        "1229-1251",
    ),
    "10.9999/zh.2017.13": Work(
        "Image recognition methods based on deep convolutional learning",
        (("伟", "王"), ("芳", "李")),
        2017,
        "Chinese Journal of Computation",
        "40",
        "6",
        "1252-1260",
    ),
    "10.9999/ja.2015.3": Work(
        "日本語の音韻変化の研究",
        (("太郎", "山田"),),
        2015,
        "言語研究",
        "12",
        "2",
        "33-50",
    ),
    "10.9999/ko.2016.4": Work(
        "한국어 음운 변화 연구",
        (("민수", "김"),),
        2016,
        "언어학",
        "8",
        "1",
        "5-20",
    ),
    "10.9999/ru.2015.5": Work(
        "Исследование фонологии",
        (("Юрий", "Щукин"), ("Ольга", "Юдина")),
        2015,
        "Вопросы",
        "3",
        "2",
        "45-60",
    ),
    "10.9999/ru.2016.6": Work(
        "A study of phonological change in northern dialects",
        (("Юрий", "Щукин"), ("Ольга", "Юдина")),
        2016,
        "Voprosy Yazykoznaniya",
        "3",
        "2",
        "61-70",
    ),
}


@pytest.mark.parametrize(
    "line",
    [
        "1. Wang W, Li F. Research on image recognition methods based on deep learning. Chinese Journal of "
        "Computers. 2017;40(6):1229-51. doi:10.9999/zh.2017.12",
        "Wang, W., & Li, F. (2017). Research on image recognition methods based on deep learning (in Chinese). "
        "Chinese Journal of Computers, 40(6), 1229–1251. https://doi.org/10.9999/zh.2017.12",
        "1. Wang W, Li F. Research on image recognition methods based on deep learning (in Chinese). Chinese "
        "Journal of Computers. 2017;40(6):1229-51. doi:10.9999/zh.2017.21",
        "1. Wang W, Li F. Image recognition methods based on deep convolutional learning. Chin J Comput. "
        "2017;40(6):1252-60. doi:10.9999/zh.2017.13",
        "[1] W. Wang and F. Li, “Image recognition methods based on deep convolutional learning,” Chin. J. "
        "Comput., vol. 40, no. 6, pp. 1252–1260, 2017.",
        "1. Yamada T. A study of phonological change in Japanese. Language Studies. 2015;12(2):33-50. "
        "doi:10.9999/ja.2015.3",
        "[1] M. Kim, “A study of phonological change in Korean,” Linguistics, vol. 8, no. 1, pp. 5–20, 2016, "
        "doi: 10.9999/ko.2016.4.",
        "1. Schukin Y, Iudina O. A study of phonology. Voprosy. 2015;3(2):45-60. doi:10.9999/ru.2015.5",
        "Ščukin, J., & Judina, O. (2016). A study of phonological change in northern dialects. Voprosy "
        "Yazykoznaniya, 3(2), 61–70. https://doi.org/10.9999/ru.2016.6",
    ],
)
def test_names_and_titles_in_another_script_are_not_compared(tmp_path: Path, line: str) -> None:
    for record, v in _results(tmp_path, line, _SCRIPTS):
        assert v.verdict not in NEVER, (v.verdict, line)  # type: ignore[attr-defined]
        assert not [c for c in plan_changes(record, v) if c.applied]  # type: ignore[arg-type]


def _run_bib(tmp_path: Path, bib: str, extra: dict[str, Work]) -> list[Verdict]:
    from datetime import UTC, datetime

    from citeproof.adapters.clock import FakeClock
    from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
    from citeproof.model.enums import RunMode
    from citeproof.pipeline.orchestrator import Runtime, run_pipeline

    (tmp_path / "refs.bib").write_text(bib, encoding="utf-8")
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
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), network=_world(extra))
    outcome = run_pipeline(("refs.bib",), config=config, options=options, runtime=runtime)
    return [v.verdict for v in outcome.result.verifications]


@pytest.mark.parametrize(
    ("doi", "authors", "title", "journal"),
    [
        (
            "10.9999/zh.2017.12",
            "Wang, Wei and Li, Fang",
            "Research on image recognition methods based on deep learning",
            "Chinese Journal of Computers",
        ),
        (
            "10.9999/zh.2017.13",
            "Wang, Wei and Li, Fang",
            "Image recognition methods based on deep convolutional learning",
            "Chinese Journal of Computation",
        ),
        ("10.9999/ru.2015.5", "Schukin, Yuri and Iudina, Olga", "A study of phonology", "Voprosy"),
    ],
)
def test_a_bib_entry_in_another_script_is_not_accused(
    tmp_path: Path, doi: str, authors: str, title: str, journal: str
) -> None:
    bib = (
        f"@article{{w,\n  author = {{{authors}}},\n  title = {{{title}}},\n  journal = {{{journal}}},\n"
        f"  year = {{2017}},\n  doi = {{{doi}}}\n}}\n"
    )
    verdicts = _run_bib(tmp_path, bib, _SCRIPTS)
    assert verdicts and not [v for v in verdicts if v in NEVER]


# -- hybrid on an exact title ----------------------------------------------------------------

_SAME_TITLE = {
    "10.9999/o.2003": Work(
        "Climate change and human health risks",
        (("Anthony", "Mercer"), ("Rosalie", "Wood")),
        2003,
        "The Review",
        "362",
        "9",
        "1-9",
    )
}


@pytest.mark.parametrize(
    "line",
    [
        "Smith, J., & Doe, A. (2012). Climate change and human health risks. Journal of Rural Health Studies, "
        "4(2), 33–40.",
        "[1] J. Smith and A. Doe, “Climate change and human health risks,” J. Rural Health Stud., vol. 4, no. "
        "2, pp. 33–40, 2012.",
        "1. Smith J, Doe A. Climate change and human health risks. J Rural Health Stud. 2012;4(2):33-40.",
    ],
)
def test_an_exact_title_by_other_authors_alone_is_no_hybrid(tmp_path: Path, line: str) -> None:
    assert Verdict.HYBRID_SUSPECTED not in _verdicts(tmp_path, line, _SAME_TITLE)


def test_an_exact_title_by_other_authors_in_the_same_venue_is_still_a_hybrid_positive_control(
    tmp_path: Path,
) -> None:
    line = "Smith, J., & Doe, A. (2003). Climate change and human health risks. The Review, 362(9), 1–9."
    assert _verdicts(tmp_path, line, _SAME_TITLE) == [Verdict.HYBRID_SUSPECTED]


# -- forms of venue and names ----------------------------------------------------------------

_FORMS = {
    "10.9999/jt.2008": Work(
        "Delayed bowel ischaemia after emergency splenic repair",
        (("Marten", "Ravelli"), ("Corin", "Kestner")),
        2008,
        "Journal of Wounds: Repair, Recovery & Critical Practice",
        "64",
        "2",
        "280-285",
    ),
    "10.9999/gm.2010": Work(
        "Coastal erosion along the Pacific shelf margins",
        (("Juan", "García Márquez"), ("Ana", "Bonilla Reséndiz")),
        2010,
        "Journal of Coastal Studies",
        "5",
        "1",
        "10-20",
    ),
    "10.9999/dl.2016": Work(
        "Discrepancies between adolescent and parent reports of family conflict",
        (("Andres", "De Los Reyes"), ("Christine", "Ohannessian")),
        2016,
        "Journal of Youth Studies",
        "45",
        "10",
        "1957-1972",
    ),
    "10.9999/t15": Work(
        "Adaptive control of quadrotor drones under wind disturbance",
        (("Wei", "Wang"),),
        2019,
        "Journal of Control Engineering",
        "7",
        "2",
        "10-20",
    ),
    "10.9999/t16": Work(
        "Adaptive control of hexacopter drones under gusty wind disturbance",
        (("Jun", "Zhao"), ("Fang", "Li"), ("Wei", "Wang")),
        2019,
        "Journal of Control Engineering",
        "7",
        "3",
        "21-30",
    ),
}


@pytest.mark.parametrize(
    "line",
    [
        "1. Ravelli MC, Kestner CD. Delayed bowel ischaemia after emergency splenic repair. J Wounds. "
        "2008;64(2):280–5. doi:10.9999/jt.2008",
        "1. García J, Bonilla Reséndiz A. Coastal erosion along the Pacific shelf margins. J Coast Stud. "
        "2010;5(1):10-20. doi:10.9999/gm.2010",
        "1. García J, Reséndiz A. Coastal erosion along the Pacific shelf margins. J Coast Stud. 2010;5(1):10-20. "
        "doi:10.9999/gm.2010",
    ],
)
def test_written_forms_of_venues_and_names_are_no_difference(tmp_path: Path, line: str) -> None:
    assert _verdicts(tmp_path, line, _FORMS) == [Verdict.VERIFIED]


def test_a_record_with_fewer_authors_is_neither_a_mismatch_nor_verified(tmp_path: Path) -> None:
    """``verdict.registry_author_subset@1``: a deposit with the first author only looks like a
    reference that added authors; neither is stated."""
    line = (
        "Wang, W., Li, F., & Zhao, J. (2019). Adaptive control of quadrotor drones under wind disturbance. "
        "Journal of Control Engineering, 7(2), 10–20. https://doi.org/10.9999/t15"
    )
    assert _verdicts(tmp_path, line, _FORMS) == [Verdict.UNVERIFIED]


def test_the_same_authors_in_another_order_stay_a_difference(tmp_path: Path) -> None:
    """An order swap is not withdrawn as no difference (the corpus's ``A-SWAP`` is an identity
    error): the reference is never verified."""
    line = (
        "Wang, W., Li, F., & Zhao, J. (2019). Adaptive control of hexacopter drones under gusty wind "
        "disturbance. Journal of Control Engineering, 7(3), 21–30. https://doi.org/10.9999/t16"
    )
    assert _verdicts(tmp_path, line, _FORMS)[0] in (Verdict.METADATA_MISMATCH, Verdict.UNVERIFIED)


def test_a_family_with_particles_is_not_split_into_parts() -> None:
    """``De Los Reyes`` has particles, not two names: its parts are no keys of their own (a
    printed ``De Los`` stays a family difference); ``García Márquez`` is split."""
    from citeproof.core.matching.comparators import FamilyKeys
    from citeproof.core.verdict.policy import _with_parts
    from citeproof.model.person import Person

    keys = FamilyKeys(("delosreyes",))
    assert (
        _with_parts(keys, Person(raw="De Los Reyes, Andres", family="De Los Reyes", given="Andres")) == keys
    )
    split = _with_parts(
        FamilyKeys(("garciamarquez",)), Person(raw="x", family="García Márquez", given="Juan")
    )
    assert "garcia" in split.family and "marquez" in split.family


def test_another_family_name_is_still_a_difference_positive_control(tmp_path: Path) -> None:
    line = (
        "1. Ortega J, Bonilla Reséndiz A. Coastal erosion along the Pacific shelf margins. J Coast Stud. "
        "2010;5(1):10-20. doi:10.9999/gm.2010"
    )
    assert _verdicts(tmp_path, line, _FORMS) == [Verdict.METADATA_MISMATCH]


# -- a preprint cited, the published version found -------------------------------------------

_PUBLISHED = {
    "10.9999/j.2021.9": Work(
        "Scaling laws for sparse transformers",
        (("Amal", "Haddad"), ("Ben", "Cole")),
        2021,
        "Journal of Machine Learning Studies",
        "22",
        "",
        "1-40",
    )
}


@pytest.mark.parametrize(
    "line",
    [
        "Haddad, A., & Cole, B. (2020). Scaling laws for sparse transformers. arXiv. https://arxiv.org/abs/2001.01234",
        "Haddad, A., & Cole, B. (2020). Scaling laws for sparse transformers. arXiv preprint arXiv:2001.01234.",
    ],
)
def test_a_preprint_matched_to_its_published_version_is_not_corrected(tmp_path: Path, line: str) -> None:
    assert _verdicts(tmp_path, line, _PUBLISHED) == [Verdict.UNVERIFIED]
    assert _applied(tmp_path, line, _PUBLISHED) == []


# -- locators --------------------------------------------------------------------------------

_LOCATORS = {
    "10.9999/nst.2019.0105": Work(
        "Power losses caused by longitudinal modes in a superconducting cryomodule",
        (("Jin", "Guo"), ("Qiang", "Gu"), ("Meng", "Zhang")),
        2019,
        "Nuclear Science and Techniques",
        "30",
        "7",
        "105",
    ),
    "10.9999/qic.2012.0575": Work(
        "Quantum walks on directed graphs with sinks",
        (("Ana", "Gavin"),),
        2012,
        "Quantum Information and Computation",
        "12",
        "",
        "575-588",
    ),
    "10.9999/y10": Work(
        "Seasonal Dynamics of Soil Carbon in Boreal Peatlands",
        (("Kari", "Nord"), ("Elin", "Strand")),
        2020,
        "Journal of Boreal Ecology",
        "2020",
        "45",
        "301-319",
    ),
    "10.9999/jfd2": Work(
        "Sediment transport in braided river channels again",
        (("Klara", "Albrecht"), ("Pablo", "Moreno")),
        2019,
        "Journal of Fluvial Dynamics",
        "12",
        "3",
        "145-175",
    ),
}
_QIC = "Ana Gavin. 2012. Quantum walks on directed graphs with sinks. Quantum Information and Computation 12, {n} (2012), 575–588. https://doi.org/10.9999/qic.2012.0575"
_JFD = "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial Dynamics, {loc}. https://doi.org/10.9999/jfd.2019.0145"


@pytest.mark.parametrize(
    "line",
    [
        "J. Guo, Q. Gu, M. Zhang, Power losses caused by longitudinal modes in a superconducting cryomodule. "
        "Nucl. Sci. Tech. 30, 105 (2019). https://doi.org/10.9999/nst.2019.0105",
        "1. Guo J, Gu Q, Zhang M. Power losses caused by longitudinal modes in a superconducting cryomodule. "
        "Nucl Sci Tech. 2019;30:105. doi:10.9999/nst.2019.0105",
        _QIC.format(n="7&8"),
        _QIC.format(n="7/8"),
        _QIC.format(n="7,8"),
        "Gavin, Ana. 2012. “Quantum Walks on Directed Graphs with Sinks.” Quantum Information and Computation 12, "
        "nos. 7&8: 575–88. https://doi.org/10.9999/qic.2012.0575.",
        _JFD.format(loc="11/13(3), 145–167"),
        _JFD.format(loc="12(3), 146–167+e1"),
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels again. Journal of "
        "Fluvial Dynamics, 12(3), 145–167, 170–175. https://doi.org/10.9999/jfd2",
        "Nord, Kari, and Elin Strand. “Seasonal Dynamics of Soil Carbon in Boreal Peatlands.” Journal of Boreal "
        "Ecology, vol. 45, no. 3, 2020, pp. 301–19, https://doi.org/10.9999/y10.",
        "1. Nord K, Strand E. Seasonal dynamics of soil carbon in boreal peatlands. J Boreal Ecol. "
        "2020;45(3):301-19. doi:10.9999/y10",
    ],
)
def test_a_number_that_may_stand_in_another_slot_is_never_written(tmp_path: Path, line: str) -> None:
    changed = [c for c in _applied(tmp_path, line, _LOCATORS) if c[0] in ("volume", "number", "pages")]
    assert changed == []


@pytest.mark.parametrize(
    ("loc", "expected"),
    [
        ("13(3), 145–167", ("volume", "13", "12")),
        ("12(3), 146–167", ("pages", "146–167", "145–167")),
    ],
)
def test_a_wrong_volume_or_page_range_is_still_written_positive_control(
    tmp_path: Path, loc: str, expected: tuple[str, str, str]
) -> None:
    assert _applied(tmp_path, _JFD.format(loc=loc)) == [expected]


def test_a_single_printed_page_is_never_written(tmp_path: Path) -> None:
    """``reflist.locator_doubt@2``: a single printed page inside the record's range may be a
    pinpoint page the author meant; it is reported, never written (earlier versions wrote it as
    the first page)."""
    line = (
        "1. Albrecht K, Moreno P. Sediment transport in braided river channels. Journal of Fluvial Dynamics. "
        "2019;12(3):146. doi:10.9999/jfd.2019.0145"
    )
    assert _applied(tmp_path, line) == []


_PARTS = {
    "10.9999/vs.2018": Work(
        "Zeltic selection: usually fast and automatic; seldom slow and volitional; a reply to commentaries",
        (("Jan", "Quorvan"),),
        2018,
        "Journal of Zeltic Cognition",
        "1",
        "1",
        "1-12",
    ),
}


def test_a_title_printed_up_to_one_of_its_parts_is_no_mismatch(tmp_path: Path) -> None:
    """``verdict.text_title_part@1``: the list printed the record's title up to an inner ``;``
    and left the last part out: a missing part, not another work."""
    line = (
        "Quorvan, J. (2018). Zeltic selection: Usually fast and automatic; seldom slow and volitional. "
        "Journal of Zeltic Cognition, 1(1), 1–12. https://doi.org/10.9999/vs.2018"
    )
    assert Verdict.METADATA_MISMATCH not in _verdicts(tmp_path, line, _PARTS)


def test_a_title_that_differs_inside_a_part_is_still_a_difference(tmp_path: Path) -> None:
    line = (
        "Quorvan, J. (2018). Zeltic selection: Usually slow and deliberate; seldom fast and automatic. "
        "Journal of Zeltic Cognition, 1(1), 1–12. https://doi.org/10.9999/vs.2018"
    )
    assert _verdicts(tmp_path, line, _PARTS)[0] is not Verdict.VERIFIED
