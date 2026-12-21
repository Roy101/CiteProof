# ruff: noqa: RUF001
"""Structural reader rules of the full paste check (0.2.0). The works, venues and names are made
up; each rule is structural (a cue word, an ordinal, a joining mark)."""

from __future__ import annotations

from citeproof.formats.reflist import read_reference_list
from citeproof.model.enums import Confidence
from tests.support.full_reading import full_reading
from tests.unit.formats_reflist.helpers import words


def _fields(text: str) -> list[dict[str, tuple[str | None, Confidence]]]:
    with full_reading():
        entries = list(read_reference_list(text, words=words()).entries)
    return [{f.name: (f.value, f.confidence) for f in e.parsed.fields} for e in entries]


def test_a_page_cue_left_after_a_proceedings_name_is_not_part_of_the_venue() -> None:
    text = (
        "1. Rao U, Lin P (2020) Graph sketches for streaming joins. In: 2019 Northfield Conference on "
        "Stream Systems (NCSS). pp 10–19\n"
        "2. Orlov I, Rand I (2018) Hydrogel dressings for chronic wounds. In: Proceedings of the Fourth "
        "Workshop on Wound Care. pp 1–18\n"
    )
    venues = [f["booktitle"][0] for f in _fields(text)]
    assert venues == [
        "2019 Northfield Conference on Stream Systems (NCSS)",
        "Proceedings of the Fourth Workshop on Wound Care",
    ]


def test_an_ordinal_after_a_volume_colon_is_not_read_as_the_pages() -> None:
    text = (
        "[1] Ola Nash. 2010. Sparse sonar codes. In Advances in Sonar Systems 23: 24th Annual Meeting "
        "on Sonar Systems 2010. Held 6-9 December 2010, Tromso, Norway, 2010. 2613–2621.\n"
        "[2] Rita Gomes. 2011. Lagoon mats. In Advances in Sonar Systems 24: 25th Annual Meeting on "
        "Sonar Systems 2011. Held 12-14 December 2011, Bergen, Norway, 2011. 2375–2383.\n"
    )
    for f in _fields(text):
        assert f.get("pages", (None,))[0] not in ("24", "25")


def test_one_number_of_a_joint_volume_or_issue_is_never_read_at_high() -> None:
    text = (
        "12. Quist R, Holt P (2012) Glacier sketches for alpine joins. Arctic Science 187-188:31–51\n"
        "13. Berg O, Holt P (2013) Sonar codes for river beds. Arctic Science 189-190:40–61\n"
    )
    for f in _fields(text):
        if "volume" in f:
            assert f["volume"][1] is not Confidence.HIGH
        if "journal" in f:
            assert f["journal"][1] is not Confidence.HIGH or not f["journal"][0].endswith("-")


def test_a_year_inside_a_venue_with_no_locator_holds_the_title_below_high() -> None:
    # caps.article_venue@2: a book review whose printed title holds sentences and an imprint
    text = (
        "[20] Ola Nash. 2021. Rita Gomes, Histoire des lagunes. Le temps des tapis: Lyon, Orvane, 2021, "
        "310 p. Revue Lagunaire (2021). https://doi.org/10.9999/rl.2378\n"
        "[21] Rita Gomes. 2019. Lagoon mats revisited. Revue Lagunaire 4, 2 (2019), 10-20.\n"
    )
    first = _fields(text)[0]
    assert first["title"][1] is not Confidence.HIGH
