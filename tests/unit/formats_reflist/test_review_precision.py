# The typographic quotes and dashes of the styles are part of the fixtures.
"""Pasted references the plain-text rules must never make accusable with a wrong reading.

Each case was read with a wrong author, title or year at HIGH by an earlier form of a rule
(one name word as the author, ``. Part N`` continuing a title, a year inside a name, a direct
reading of written-out names in an inverted style, stacked Vancouver initials, a bracket read as
a translated title, a two-letter acronym read as an initial). Here each must stay unaccusable
(``identity_fields_high`` false); where a reading is right, the right one is checked too."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from citeproof.formats.reflist import read_reference_list
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import words


def _entry(text: str, style: str) -> Any:
    reading = read_reference_list(text, words=words(), style=style)
    assert len(reading.entries) == 1, [e.raw_text for e in reading.entries]
    return reading.entries[0]


def _never_accused(text: str, style: str) -> Any:
    entry = _entry(text, style)
    assert not entry.identity_fields_high, (entry.tier, entry.parsed.value("title"))
    return entry


# -- one name word as the author ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "style"),
    [
        ("Beowulf. Translated by Seamus Heaney. New York: Farrar, Straus and Giroux, 2000.", "chicago"),
        ("Beowulf. Translated by Seamus Heaney, Farrar, Straus and Giroux, 2000.", "mla"),
        ("Gilgamesh. A New English Version. Free Press, 2004.", "mla"),
        ("Ulysses. Paris: Shakespeare and Company, 1922.", "chicago"),
        ("1. Aspirin. Drug information handbook. 2019.", "vancouver"),
        ("1. Influenza. Annual surveillance report for the region. 2019.", "vancouver"),
        ("[4] Python, The Python language reference manual. 2019.", "ieee"),
        ("[4] Wikipedia, Cinema of the United States and its global reach. 2020.", "ieee"),
    ],
)
def test_a_word_before_a_full_stop_or_comma_is_never_an_accusable_author(text: str, style: str) -> None:
    entry = _never_accused(text, style)
    author = entry.parsed.field("author")
    if author is not None:
        assert "author_list_shape_irregular" in author.uncertainty.reasons


@pytest.mark.parametrize(
    ("text", "style"),
    [
        ("Anon. (2007). Cinema in the age of streaming. University of Minnesota Press.", "apa"),
        ("Anon (2007) Cinema in the age of streaming. London: Routledge.", "harvard"),
        ("1. Anon. Synthesis of amines. 2019.", "vancouver"),
        ("1. Unknown. Synthesis of amines. 2019.", "vancouver"),
        ("[1] Staff, Synthesis of amines in rats. 2019.", "ieee"),
        ("[1] Editors, Synthesis of amines in rats. 2019.", "ieee"),
    ],
)
def test_a_placeholder_is_never_read_as_an_author(text: str, style: str) -> None:
    entry = _never_accused(text, style)
    assert entry.parsed.authors is None


def test_a_word_right_before_the_date_is_still_the_author() -> None:
    entry = _entry(
        "Nornes. (2007). Cinema Babel: Translating global cinema. University of Minnesota Press.", "apa"
    )
    assert entry.tier is ReadTier.READABLE and entry.identity_fields_high
    assert entry.parsed.authors is not None and entry.parsed.authors.families == ("Nornes",)


# -- ". Part N" ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "style"),
    [
        (
            "Smith, John. Stochastic Methods. Part II, Lecture Notes in Mathematics, vol. 3, Springer, 2019.",
            "mla",
        ),
        ("Smith, John. Stochastic Methods. Part 2 of Collected Papers, MIT Press, 2019.", "mla"),
        ("1. Smith J. Stochastic methods. Part 2 of Collected Works. Boston: MIT Press; 2019.", "vancouver"),
        ("Smith, J. (2019). Stochastic methods. Part 2 of Collected Works. MIT Press.", "apa"),
        ("Smith, John. Stochastic Methods. Part 2 of Collected Works. Boston: MIT Press, 2019.", "chicago"),
    ],
)
def test_a_series_or_collection_after_part_never_joins_the_title(text: str, style: str) -> None:
    entry = _entry(text, style)
    title = entry.parsed.value("title") or ""
    assert ("Lecture Notes" not in title and "Collected" not in title) or not entry.identity_fields_high


def test_a_part_with_its_own_subtitle_continues_the_title() -> None:
    entry = _entry(
        "Wojtowytsch, S. (2020). Kolmogorov widths. Part I: Discrete time analysis. Hogarth.", "apa"
    )
    assert entry.parsed.value("title") == "Kolmogorov widths. Part I: Discrete time analysis"


# -- a year inside a name or after a season -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "style"),
    [
        (
            'Doe, Jane. "Title of the Essay." Victorian Studies, vol. 50, no. 2, Winter 2008, pp. 1-10. '
            "Originally published in Essays, 1998.",
            "mla",
        ),
        ("Doe, Jane. Fuzzing at Scale. Studies (1998), no. 4. Boston: MIT Press 2017.", "chicago"),
    ],
)
def test_a_season_or_publisher_year_is_the_works_own_date(text: str, style: str) -> None:
    entry = _never_accused(text, style)
    year = entry.parsed.field("year")
    assert year is not None and year.uncertainty.confidence is not Confidence.HIGH


def test_a_meeting_year_confirmed_by_its_date_still_leaves_the_works_year() -> None:
    text = (
        "[21] S. Hanley and I. Lockwood, “Revisiting type inference for energy-aware dependency "
        "analysis,” in 26th USENIX Security Symposium, USENIX Security 2017, Vancouver, BC, Canada, "
        "August 16-18, 2017, 2014, pp. 487--508."
    )
    entry = _entry(text, "ieee")
    year = entry.parsed.field("year")
    assert year is not None and year.value == "2014" and year.uncertainty.confidence is Confidence.HIGH


# -- written-out names in a style that prints names inverted --------------------------------------


@pytest.mark.parametrize(
    ("text", "style"),
    [
        ("1. Wang Xiaoming, Li Hua. Deep learning for crops. 2019.", "vancouver"),
        ("1. Kim Min-jun, Park Ji-hoon. Deep learning for crops. 2019.", "vancouver"),
        ("1. Liu Yang, Wang Zhi. Title of work. 2019.", "vancouver"),
        ("1. Liu Yang, Wang Zhi. Title of work. Chin J. 2019;5:1-10.", "vancouver"),
        ("Liu Yang, and Wang Zhi. Title of Work. 2019. Press.", "mla"),
    ],
)
def test_written_out_names_in_an_inverted_style_are_never_accusable(text: str, style: str) -> None:
    _never_accused(text, style)


# -- four capitals in a Vancouver list ------------------------------------------------------------


def test_a_family_name_in_capitals_keeps_its_guard() -> None:
    _never_accused("1. Takao KUKI, Smith AB. Separation and anger. Lancet. 2019;5:1-10.", "vancouver")


@pytest.mark.parametrize("block", ["JFJF", "KCAS"])
def test_stacked_initials_among_shorter_ones_are_initials(block: str) -> None:
    entry = _entry(f"1. Kihlstrom {block}, Smith AB. Separation and anger. Lancet. 2019;5:1-10.", "vancouver")
    assert entry.identity_fields_high
    assert entry.parsed.authors is not None and entry.parsed.authors.families == ("Kihlstrom", "Smith")


# -- a bracket at the end of an APA reference -----------------------------------------------------


@pytest.mark.parametrize(
    "bracket",
    [
        "[Tesis doctoral inedita]",
        "[Habilitationsschrift, LMU Munchen]",
        "[Mensaje en Facebook]",
        "[Keynote address, Lima]",
    ],
)
def test_a_description_in_brackets_never_joins_the_title(bracket: str) -> None:
    entry = _never_accused(f"Garcia, M. (1956). Reducto idiomatico argentino {bracket}.", "apa")
    assert "[" not in (entry.parsed.value("title") or "")


def test_a_translated_title_is_read_without_the_full_stop_and_never_accused() -> None:
    entry = _never_accused(
        "Garcia, M. (1956). Reducto idiomatico argentino [Santiago Quechua: An Argentine linguistic fortress].",
        "apa",
    )
    assert entry.tier is ReadTier.READABLE
    assert entry.parsed.value("title") == (
        "Reducto idiomatico argentino [Santiago Quechua: An Argentine linguistic fortress]"
    )


# -- two capitals that open an organisation's name ------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "[1] UN Habitat. 2019. World cities report 2019. United Nations, Nairobi.",
        "[2] UK Parliament. 2019. Online harms white paper. HMSO, London.",
        "[2] EU Commission. 2020. White paper on artificial intelligence. Brussels.",
        "[2] AI Now. 2019. Disability, bias and AI. AI Now Institute, New York.",
    ],
)
def test_an_acronym_is_never_read_as_initials(text: str) -> None:
    entry = _never_accused(text, "detect")
    authors = entry.parsed.authors
    assert authors is None or not set(authors.families) & {"Habitat", "Parliament", "Commission", "Now"}


def test_an_organisation_after_initialled_names_is_the_title() -> None:
    entry = _entry(
        "[3] A. Smith, B. Jones, UN Women and the global agenda. 2019. Routledge, London.", "detect"
    )
    assert entry.parsed.authors is not None and entry.parsed.authors.families == ("Smith", "Jones")
    assert entry.parsed.value("title") == "UN Women and the global agenda"


# -- the whole check: a title-first work with a correct DOI is never accused ----------------------


def test_a_title_first_work_with_its_doi_is_never_accused(tmp_path: Path) -> None:
    from citeproof.adapters.clock import FakeClock
    from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
    from citeproof.model.enums import RunMode
    from citeproof.model.verdict import ACCUSING_VERDICTS
    from citeproof.pipeline.orchestrator import Runtime, run_pipeline
    from tests.support.paste_world import PasteWorld, Work

    works = {
        "10.9999/bwf.2000.0001": Work(
            "Beowulf: A new verse translation",
            (("Seamus", "Heaney"),),
            2000,
            "Farrar, Straus and Giroux",
            "",
            "",
            "",
        ),
        "10.9999/asp.2019.0001": Work(
            "Aspirin: Drug information handbook",
            (("Mary", "Lane"),),
            2019,
            "Drug Handbooks",
            "1",
            "1",
            "1-20",
        ),
    }
    (tmp_path / "refs.txt").write_text(
        "References\n"
        "1. Beowulf. Translated by Seamus Heaney. New York: Farrar, Straus and Giroux, 2000. "
        "https://doi.org/10.9999/bwf.2000.0001\n"
        "2. Aspirin. Drug information handbook. Drug Handbooks. 2019;1(1):1-20. "
        "https://doi.org/10.9999/asp.2019.0001\n",
        encoding="utf-8",
    )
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
    out = run_pipeline(("refs.txt",), config=config, options=options, runtime=runtime)
    verdicts = [v.verdict for v in out.result.verifications]
    assert len(verdicts) == 2
    assert not set(verdicts) & ACCUSING_VERDICTS, verdicts
    assert all(v.identity_fields_high is False for v in out.result.verifications)


# -- a date right after the one part after the authors (the date_only title rule) ------------------

#: Author lists the name grammar stops reading early (a spaced hyphen inside a given name, two
#: names run together, a name without a capital inside): the rest of the names stands before
#: the date, where the date_only rule would read it as the title.
_NAMES_RUN_ON = (
    "Ming-Tak Chan, Li -Hua Zhou, Pat Brown, and Dan Lee. 2018. Robust estimation of sparse graphs. "
    "J. Mach. Learn. Res. 19, 4 (2018), 1\u201330.",
    "Moore, T., PeterWalters, B. Grant, and Qlmnbrown. 2016. Soil carbon under grazing. Ecology 97 (3): 1\u201310.",
    "Ortega, R., LuisaFerrer, M. Santos, and Bdlkramer. 2019. Water rights in dry valleys. "
    "Cambridge University Press.",
    "Wai-Lun Ho, Mei -Ling Tsang, Ana Ruiz, and Tom Hale. 2021. Graph sampling at scale. In Proceedings "
    "of the Web Conference. 112\u2013120.",
)


@pytest.mark.parametrize("label", ["", "[1] ", "1. "])
@pytest.mark.parametrize("style", ["detect", "apa", "mla", "harvard", "chicago", "ieee", "vancouver"])
@pytest.mark.parametrize("text", _NAMES_RUN_ON)
def test_the_rest_of_a_name_list_before_the_date_is_never_an_accusable_title(
    text: str, style: str, label: str
) -> None:
    for entry in read_reference_list(label + text, words=words(), style=style).entries:
        assert not entry.identity_fields_high, (entry.parsed.value("title"), entry.tier)


@pytest.mark.parametrize("text", _NAMES_RUN_ON)
def test_the_date_only_title_after_an_unfinished_name_list_is_a_guess_in_every_grammar(text: str) -> None:
    from citeproof.core.refparse.author_year import AUTHOR_YEAR_GRAMMARS
    from citeproof.core.refparse.numeric import NUMERIC_GRAMMARS, PlainText, parse_with

    for grammar in (*NUMERIC_GRAMMARS.values(), *AUTHOR_YEAR_GRAMMARS.values()):
        parsed = parse_with(text, grammar, plain=PlainText())
        title = parsed.field("title")
        assert title is not None
        if " and " in (title.value or "") or "," in (title.value or ""):
            # the title holds names: it is never settled
            assert "title_boundary_guessed" in title.uncertainty.reasons, (grammar.style, title.value)


@pytest.mark.parametrize(
    ("text", "style"),
    [
        ("[3] D. A. Mendez, Rural water markets in the Andes. 1987.", "ieee"),
        ("Mendez, D. A. Rural Water Markets in the Andes. 1987, pp. 1\u2013150. Lima University.", "chicago"),
        ("Mendez, Daniel. Rural Water Markets in the Andes. 1987.", "mla"),
        ("1. Mendez DA. Rural water markets in the Andes. 1987.", "vancouver"),
        ("Mendez, D. A., and P. Ortiz. Rural Water Markets in the Andes. 1987.", "chicago"),
        ("Daniel Mendez and Paula Ortiz. Rural water markets in the Andes. 1987.", "detect"),
    ],
)
def test_a_title_between_a_closed_name_list_and_the_date_is_still_read(text: str, style: str) -> None:
    entry = _entry(text, style)
    assert entry.tier is ReadTier.READABLE and entry.identity_fields_high
    assert (entry.parsed.value("title") or "").casefold() == "rural water markets in the andes"
