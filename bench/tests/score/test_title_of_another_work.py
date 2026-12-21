"""The title-of-another-work procedure reclassifies a genuine reference as a hybrid only when its
printed title is the title of a recorded article by other authors (synthetic records)."""

from __future__ import annotations

from citeproof_bench.adjudicate import (
    OTHER_TITLE,
    _another_title,
    load_adjudications,
    other_work_records,
)
from citeproof_bench.score.common import ADJUDICATIONS_DIR

_ROW = {
    "gold_work": {"doi": "10.9999/own.2013.1"},
    "alternate_dois": [],
    "gold_fields": {
        "title": "Reading speed in a second language",
        "authors": [{"family": "Okonkwo", "given": "A."}, {"family": "Lindqvist", "given": "B."}],
    },
}
_PRINTED = "eye movements of bilingual children during story reading"


def _article(doi: str, families: list[str], kind: str = "journal-article") -> dict[str, object]:
    return {
        "DOI": doi,
        "type": kind,
        "title": ["Eye movements of bilingual children during story reading"],
        "author": [{"family": f, "given": "X."} for f in families],
    }


def test_an_article_by_other_authors_with_the_printed_title_is_evidence() -> None:
    hits = other_work_records(_ROW, _PRINTED, [_article("10.9999/other.2013.2", ["Mbeki", "Tanaka"])])
    assert [h["doi"] for h in hits] == ["10.9999/other.2013.2"]


def test_a_record_sharing_an_author_family_is_not_another_work() -> None:
    assert not other_work_records(_ROW, _PRINTED, [_article("10.9999/other.2013.2", ["Mbeki", "Okonkwo"])])


def test_the_reference_s_own_doi_and_non_articles_are_not_evidence() -> None:
    records = [
        _article("10.9999/own.2013.1", ["Mbeki"]),
        _article("10.9999/chapter.1", ["Mbeki"], kind="book-chapter"),
    ]
    assert not other_work_records(_ROW, _PRINTED, records)


def test_a_reworded_or_shortened_title_is_not_another_title() -> None:
    gold = "reading speed in a second language"
    assert not _another_title("reading speed in a second language a review", gold)
    assert not _another_title("reading speed in second language", gold)
    assert _another_title(_PRINTED, gold)


def test_the_logged_entries_reclassify_as_hybrid_with_evidence() -> None:
    entries = [e for e in load_adjudications(ADJUDICATIONS_DIR) if e["procedure"] == OTHER_TITLE]
    assert entries
    for entry in entries:
        assert entry["changes"]["gold_class"] == "hybrid"
        assert "LIKELY_FABRICATED" in entry["changes"]["unsafe_verdicts"]
        assert entry["evidence"], entry["key"]


def test_an_entry_of_another_corpus_is_neither_applied_nor_stale() -> None:
    from citeproof_bench.adjudicate import apply_adjudications

    refs = {("R-dev-001", "a"): {"case_id": "R-dev-001", "key": "a", "gold_class": "genuine_clean"}}
    entry = {
        "case_id": "R-test-215",
        "key": "b",
        "gold_sha256": "0" * 64,
        "changes": {},
        "procedure": OTHER_TITLE,
    }
    assert apply_adjudications(refs, [entry]) == {"applied": 0, "stale": 0}
    wrong = {**entry, "case_id": "R-dev-001", "key": "a"}
    assert apply_adjudications(refs, [wrong]) == {"applied": 0, "stale": 1}
