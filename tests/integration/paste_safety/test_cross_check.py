# ruff: noqa: RUF001
"""An accusation against a pasted reference needs more than one comparison that disagrees
(``verdict.text_cross_check@1``, ``hybrid.one_work@1``, ``hybrid.text_names@1``,
``reflist.doi_elsewhere@2``).

The checks run the real pipeline against :class:`~tests.support.paste_world.PasteWorld` (no
network) over made-up works under the unassigned prefix 10.9999. Each case comes with a positive
control: the same shape with a difference that is real still reaches the verdict.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.model.enums import RunMode, Verdict
from citeproof.model.record import BibRecord
from citeproof.model.verdict import ACCUSING_VERDICTS, VerificationResult
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.report.reflist_exports import plan_changes, reference_lists
from tests.support.paste_world import PasteWorld, Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

NEVER: frozenset[Verdict] = ACCUSING_VERDICTS | {Verdict.METADATA_MISMATCH}

EROSION = "Erosion of quiet river banks under repeated spring floods"
LETTERS = "Quiet River Letters"


def _run(tmp_path: Path, text: str, works: dict[str, Work]) -> RunOutcome:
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
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), network=PasteWorld(works))
    return run_pipeline(("refs.txt",), config=config, options=options, runtime=runtime)


def _first(outcome: RunOutcome) -> tuple[BibRecord, VerificationResult]:
    records = {r.record_id: r for r in outcome.result.records}
    v = outcome.result.verifications[0]
    return records[v.record_id], v


def _nothing_written(outcome: RunOutcome) -> None:
    for record_id, record in {r.record_id: r for r in outcome.result.records}.items():
        v = next((x for x in outcome.result.verifications if x.record_id == record_id), None)
        assert not [c for c in plan_changes(record, v) if c.applied], record.raw_text
    for rl in reference_lists(outcome.report):
        for item in rl.items:
            assert item.corrected is None, item.text


# -- a wrong DOI that lands on another paper of the same issue -------------------------------------

SAME_ISSUE: dict[str, Work] = {
    "10.9999/qrl.2021.0010": Work(EROSION, (("Ilse", "Orvanto"),), 2021, LETTERS, "7", "2", "10-24"),
    # the same author's other paper of the same issue, which the printed DOI names
    "10.9999/qrl.2021.0030": Work(
        "Sediment colour in shallow lowland lakes", (("Ilse", "Orvanto"),), 2021, LETTERS, "7", "2", "30-41"
    ),
    # a work of the same title by someone else (the book the paper discusses)
    "10.9999/lbk.2020.0001": Work(
        EROSION, (("Tobias", "Belquist"),), 2020, "Lowland Book Series", "", "", ""
    ),
}


def test_a_wrong_doi_into_the_same_issue_is_no_hybrid_and_the_doi_is_not_replaced(tmp_path: Path) -> None:
    text = (
        f"Orvanto, I. (2021). {EROSION}. {LETTERS}, 7(2), 10\u201324. https://doi.org/10.9999/qrl.2021.0030\n"
    )
    outcome = _run(tmp_path, text, SAME_ISSUE)
    _, v = _first(outcome)
    # one work explains every printed detail but the DOI: no second work was mixed in
    assert v.verdict is not Verdict.HYBRID_SUSPECTED, v.verdict
    assert v.verdict in (Verdict.ID_POINTS_ELSEWHERE, Verdict.UNVERIFIED, Verdict.UNRESOLVED), v.verdict
    _nothing_written(outcome)


HYBRID: dict[str, Work] = {
    "10.9999/qrl.2021.0010": SAME_ISSUE["10.9999/qrl.2021.0010"],
    "10.9999/msr.2022.0005": Work(
        "Peat formation beneath floating mats", (("Kei", "Teague"), ("Ann", "Ruhl")), 2022, "Marsh Science Review",
        "3", "1", "5-9",
    ),
}  # fmt: skip


def test_a_reference_that_takes_title_and_authors_from_one_work_and_the_rest_from_another_positive_control(
    tmp_path: Path,
) -> None:
    text = (
        f"Orvanto, I. (2022). {EROSION}. Marsh Science Review, 3(1), 5\u20139. "
        "https://doi.org/10.9999/msr.2022.0005\n"
    )
    outcome = _run(tmp_path, text, HYBRID)
    record, v = _first(outcome)
    assert v.verdict in (Verdict.HYBRID_SUSPECTED, Verdict.ID_POINTS_ELSEWHERE), v.verdict
    # whichever the verdict, the DOI is never replaced: the reference may mix two works
    _nothing_written(outcome)
    doi = [c for c in plan_changes(record, v) if c.field == "doi"]
    assert all(not c.applied for c in doi)


# -- names in another of their forms -------------------------------------------------------------

DRIFT = "Drift of fine sediment in quiet lowland rivers"
SLIPS: dict[str, Work] = {
    "10.9999/qrl.2019.0001": Work(
        DRIFT, (("Imre", "Palvorszky"), ("Lou", "Tremaine")), 2019, LETTERS, "5", "1", "1-12"
    ),
    "10.9999/qrl.2019.0099": Work(
        "Bank vegetation and lowland flood peaks", (("Imre", "Palvorsky"), ("Lou", "Termaine")), 2018,
        "Lowland Book Series", "", "", "",
    ),
}  # fmt: skip


def test_names_one_letter_apart_are_no_second_work(tmp_path: Path) -> None:
    text = f"Palvorsky, I., & Termaine, L. (2019). {DRIFT}. {LETTERS}, 5(1), 1\u201312.\n"
    outcome = _run(tmp_path, text, SLIPS)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.verdict
    _nothing_written(outcome)


def test_names_one_letter_apart_with_the_doi_are_no_metadata_mismatch(tmp_path: Path) -> None:
    text = (
        f"Palvorsky, I., & Termaine, L. (2019). {DRIFT}. {LETTERS}, 5(1), 1\u201312. "
        "https://doi.org/10.9999/qrl.2019.0001\n"
    )
    outcome = _run(tmp_path, text, SLIPS)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.verdict
    assert any(t.rule == "verdict.text_cross_check@1" for t in v.trace), [t.rule for t in v.trace]


def test_another_author_is_still_a_metadata_mismatch_positive_control(tmp_path: Path) -> None:
    text = (
        f"Halberd, I., & Termaine, L. (2019). {DRIFT}. {LETTERS}, 5(1), 1\u201312. "
        "https://doi.org/10.9999/qrl.2019.0001\n"
    )
    _, v = _first(_run(tmp_path, text, SLIPS))
    assert v.verdict is Verdict.METADATA_MISMATCH, v.verdict


def test_a_registry_author_list_holding_an_affiliation_states_no_mismatch(tmp_path: Path) -> None:
    works = {
        "10.9999/qrl.2019.0001": Work(
            DRIFT,
            (("Imre", "Palvorszky"), ("", "4 Department of Quiet Waters, Lowland University, Avalon")),
            2019,
            LETTERS,
            "5",
            "1",
            "1-12",
        )
    }
    text = (
        f"Palvorszky, I. (2019). {DRIFT}. {LETTERS}, 5(1), 1\u201312. https://doi.org/10.9999/qrl.2019.0001\n"
    )
    outcome = _run(tmp_path, text, works)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.verdict
    _nothing_written(outcome)


# -- an abbreviated venue ------------------------------------------------------------------------

STUDIES = "Quiet Rivers: Studies of the Lowland Society"


@pytest.mark.parametrize(
    ("printed", "charged"),
    [
        ("Quiet Riv Stud", False),  # an abbreviation that leaves words out
        ("Annals of Marsh Geography", True),  # another venue (positive control)
    ],
)
def test_an_abbreviated_venue_is_no_mismatch_and_another_venue_is_one(
    tmp_path: Path, printed: str, charged: bool
) -> None:
    works = {
        "10.9999/qrs.2017.0042": Work(DRIFT, (("Imre", "Palvorszky"),), 2017, STUDIES, "11", "4", "42-58")
    }
    text = (
        f"Palvorszky, I. (2017). {DRIFT}. {printed}, 11(4), 42\u201358. "
        "https://doi.org/10.9999/qrs.2017.0042\n"
    )
    _, v = _first(_run(tmp_path, text, works))
    if charged:
        assert v.verdict is Verdict.METADATA_MISMATCH, v.verdict
    else:
        assert v.verdict not in NEVER, v.verdict


# -- short names in another romanisation, and names in another order -------------------------------

BASIN = "Sediment budgets of braided channels in the Quorvan basin"
SHORT: dict[str, Work] = {
    "10.9999/qrl.2019.0200": Work(BASIN, (("Hye", "Woo"), ("Min", "Ree")), 2019, LETTERS, "6", "2", "45-67"),
}
SHORT_FORMS = {
    "apa": f"Wu, H., & Ri, M. (2019). {BASIN}. {LETTERS}, 6(2), 45–67.",
    "harvard": f"Wu, H. and Ri, M. (2019) ‘{BASIN}’, {LETTERS}, 6(2), pp. 45–67.",
}


@pytest.mark.parametrize("style", sorted(SHORT_FORMS))
@pytest.mark.parametrize("doi", [False, True])
def test_short_names_in_another_romanisation_are_no_second_work_and_no_mismatch(
    tmp_path: Path, style: str, doi: bool
) -> None:
    text = SHORT_FORMS[style] + (" https://doi.org/10.9999/qrl.2019.0200" if doi else "") + "\n"
    outcome = _run(tmp_path, text, SHORT)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.verdict
    _nothing_written(outcome)


ORDER: dict[str, Work] = {
    "10.9999/qrl.2020.0300": Work(
        DRIFT, (("Ilse", "Orvanto"), ("Klara", "Belquist"), ("Pablo", "Teague"), ("Tobias", "Halberd")), 2020,
        LETTERS, "6", "3", "145-167",
    ),
}  # fmt: skip


@pytest.mark.parametrize(
    "names",
    [
        "Belquist K, Teague P, Halberd T, Orvanto I",  # the record's first name printed last
        "Orvanto I, Teague P, Belquist K, Halberd T",  # two names swapped
    ],
)
def test_the_record_names_in_another_order_are_no_metadata_mismatch(tmp_path: Path, names: str) -> None:
    text = f"1. {names}. {DRIFT}. Quiet Riv Lett. 2020;6(3):145-67. doi:10.9999/qrl.2020.0300\n"
    outcome = _run(tmp_path, text, ORDER)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.verdict
    _nothing_written(outcome)


def test_one_work_with_other_authors_is_no_second_work_positive_control(tmp_path: Path) -> None:
    # every detail but the names is the record's: one work with another author list, charged
    # as an author difference, never as two works mixed
    text = (
        f"Kesh, A., & Dorrance, M. (2020). {DRIFT}. {LETTERS}, 6(3), 145–167. "
        "https://doi.org/10.9999/qrl.2020.0300\n"
    )
    _, v = _first(_run(tmp_path, text, ORDER))
    assert v.verdict is Verdict.METADATA_MISMATCH, v.verdict


# -- written forms of a venue --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("container", "kind", "printed"),
    [
        (
            "2019 Zeltic Conference on Quiet Rivers and Lowland Studies (ZQRL)",
            "proceedings-article",
            "in Proc. Zelt. Conf. Quiet Riv. Lowl. Stud. (ZQRL), 2019, pp. 45–67",
        ),
        (
            "Lecture Notes in Quiet Science",
            "proceedings-article",
            "in Proc. Lowland Conf. River Studies (LCRS), 2019, pp. 45–67",
        ),
        (
            "Zeltic Transactions on Quiet Rivers and Lowlands",
            "journal-article",
            "ZT QRL, vol. 6, no. 2, pp. 45–67, 2019",
        ),
    ],
)
def test_ieee_written_forms_of_a_venue_are_no_metadata_mismatch(
    tmp_path: Path, container: str, kind: str, printed: str
) -> None:
    works = {
        "10.9999/zq.2019.0045": Work(
            DRIFT, (("Klara", "Albrecht"), ("Pablo", "Moreno")), 2019, container,
            "6" if kind == "journal-article" else "", "2" if kind == "journal-article" else "", "45-67", kind=kind,
        )
    }  # fmt: skip
    text = f"[1] K. Albrecht and P. Moreno, “{DRIFT},” {printed}, doi: 10.9999/zq.2019.0045.\n"
    outcome = _run(tmp_path, text, works)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.verdict
    _nothing_written(outcome)


def test_an_ampersand_acronym_of_the_venue_is_no_metadata_mismatch(tmp_path: Path) -> None:
    works = {
        "10.9999/ql.2019.0045": Work(
            DRIFT, (("Klara", "Albrecht"),), 2019, "Quiet & Lowland", "6", "2", "45-67"
        )
    }
    text = f"Albrecht, K. (2019). {DRIFT}. Q&L, 6(2), 45–67. https://doi.org/10.9999/ql.2019.0045\n"
    _, v = _first(_run(tmp_path, text, works))
    assert v.verdict not in NEVER, v.verdict


# -- how the registry punctuates a title part ---------------------------------------------------


@pytest.mark.parametrize(
    "record_title",
    [
        f"{DRIFT}. A reply",
        f"{DRIFT} – a reply to Orvanto",
        f"{DRIFT} (Extended abstract)",
        f"{DRIFT}: A reply",
    ],
)
def test_a_title_part_the_reference_left_out_is_no_mismatch_whatever_its_separator(
    tmp_path: Path, record_title: str
) -> None:
    works = {
        "10.9999/qrl.2019.0001": Work(
            record_title, (("Imre", "Palvorszky"),), 2019, LETTERS, "5", "1", "1-12"
        )
    }
    text = f"Palvorszky, I. (2019). {DRIFT}. {LETTERS}, 5(1), 1–12. https://doi.org/10.9999/qrl.2019.0001\n"
    _, v = _first(_run(tmp_path, text, works))
    assert v.verdict is Verdict.VERIFIED, v.verdict


@pytest.mark.parametrize(
    ("printed", "record_title"),
    [(DRIFT, f"{DRIFT}, part I"), (f"{DRIFT}. Part 2", DRIFT)],
)
def test_a_part_number_difference_is_reported_never_charged(
    tmp_path: Path, printed: str, record_title: str
) -> None:
    works = {
        "10.9999/qrl.2019.0001": Work(
            record_title, (("Imre", "Palvorszky"),), 2019, LETTERS, "5", "1", "1-12"
        )
    }
    text = f"Palvorszky, I. (2019). {printed}. {LETTERS}, 5(1), 1–12. https://doi.org/10.9999/qrl.2019.0001\n"
    _, v = _first(_run(tmp_path, text, works))
    assert v.verdict not in NEVER, v.verdict
    assert v.verdict is not Verdict.VERIFIED, v.verdict


# -- forms that differ only in how they are written ---------------------------------------------


def test_a_number_written_as_a_word_and_a_registry_placeholder_year_are_no_mismatch(tmp_path: Path) -> None:
    works = {
        "10.9999/qrl.2019.0001": Work(
            "Drift of fine sediment in 3 quiet lowland rivers", (("Imre", "Palvorszky"),), 1900, LETTERS, "5", "1",
            "1-12",
        )
    }  # fmt: skip
    text = (
        "Palvorszky, I. (2019). Drift of fine sediment in three quiet lowland rivers. "
        f"{LETTERS}, 5(1), 1–12. https://doi.org/10.9999/qrl.2019.0001\n"
    )
    _, v = _first(_run(tmp_path, text, works))
    assert v.verdict not in NEVER, v.verdict


# -- a dead DOI on a work printed under another title -------------------------------------------

SEDIMENT = "Sediment transport in braided river channels"
TRANSLATED: dict[str, Work] = {
    "10.9999/jfd.2019.0145": Work(SEDIMENT, (("Klara", "Albrecht"), ("Pablo", "Moreno")), 2019,
                                  "Journal of Fluvial Dynamics", "12", "3", "145-167"),
}  # fmt: skip


def test_a_work_found_by_its_names_and_locators_blocks_likely_fabricated(tmp_path: Path) -> None:
    # the title is printed half translated, the DOI has a slip: the registry holds a work with
    # the same authors, year, volume and first page, so the work is not shown not to exist
    text = (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in verflochtenen Flussgerinnen. "
        "Zeitschrift für Flussdynamik, 12(3), 145–167. https://doi.org/10.9999/jfd.2019.0146\n"
    )
    outcome = _run(tmp_path, text, TRANSLATED)
    _, v = _first(outcome)
    assert v.verdict is not Verdict.LIKELY_FABRICATED, v.verdict
    assert any(t.rule == "verdict.text_fabrication_basis@1" for t in v.trace), [t.rule for t in v.trace]
    _nothing_written(outcome)


def test_a_dead_doi_and_no_matching_work_stay_likely_fabricated_positive_control(tmp_path: Path) -> None:
    text = (
        "Albrecht, K., & Moreno, P. (2019). Verflochtene Flussgerinne im quorvanischen Vorland. "
        "Zeitschrift für Flussdynamik, 31(1), 5–17. https://doi.org/10.9999/jfd.2019.0146\n"
    )
    _, v = _first(_run(tmp_path, text, TRANSLATED))
    assert v.verdict is Verdict.LIKELY_FABRICATED, v.verdict
