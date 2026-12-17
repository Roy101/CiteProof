"""The unindexed-registry probe takes only a record of the gold year as the gold work: a later
reissue or edition is another version and leaves the reference ``genuine_unindexed``."""

from __future__ import annotations

from citeproof_bench.adjudicate import PROBE, load_adjudications, qualifying_records
from citeproof_bench.score.common import ADJUDICATIONS_DIR, GoldSet

_GOLD = {
    "gold_fields": {
        "title": "Brain Mechanisms of Cognition",
        "year": 1991,
        "authors": [{"family": "Macmillan", "given": "M."}],
    }
}


def _book(doi: str, year: int) -> dict[str, object]:
    return {
        "DOI": doi,
        "type": "book",
        "title": ["Brain Mechanisms of Cognition"],
        "author": [{"family": "Macmillan", "given": "M."}],
        "issued": {"date-parts": [[year]]},
    }


def test_a_reissue_of_another_year_is_evidence_only() -> None:
    hits = qualifying_records(_GOLD, [_book("10.4324/reissue", 2021)])
    assert [(h["doi"], h["year_equal"]) for h in hits] == [("10.4324/reissue", False)]


def test_a_record_of_the_gold_year_is_marked_year_equal() -> None:
    hits = qualifying_records(_GOLD, [_book("10.4324/reissue", 2021), _book("10.1000/first", 1991)])
    assert {h["doi"]: h["year_equal"] for h in hits} == {"10.1000/first": True, "10.4324/reissue": False}


def test_every_probe_entry_has_a_gold_work_of_the_gold_year() -> None:
    entries = [e for e in load_adjudications(ADJUDICATIONS_DIR) if e["procedure"] == PROBE]
    assert entries
    for entry in entries:
        same_year = {h["doi"] for h in entry["evidence"] if h["year_equal"]}
        assert entry["changes"]["gold_work"]["doi"] in same_year, entry["key"]
        assert set(entry["changes"]["alternate_dois"]) <= same_year, entry["key"]


def test_references_found_only_as_a_later_reissue_stay_unindexed() -> None:
    gold = GoldSet.load()
    for case, key in [
        ("R-dev-009", "macmillan1991a6az"),
        ("R-validation-009", "prothero2007u5ev"),
    ]:
        row = gold.references[(case, key)]
        assert row["gold_class"] == "genuine_unindexed", key
