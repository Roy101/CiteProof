"""Corrections, entry integrity, issue matching, alignment, normalization and privacy."""

from __future__ import annotations

from typing import Any

from citeproof_bench.score.common import (
    align_records,
    author_key,
    identifier_token,
    norm_doi,
    parse_names,
    tokens_of_ids,
)
from citeproof_bench.score.consistency import match_issues
from citeproof_bench.score.correction import diff_correct, entry_integrity, split_entries
from citeproof_bench.score.privacy import audit_urls, privacy_summary

GOLD = {
    "title": "Deep Residual Learning for Image Recognition",
    "authors": [{"family": "He", "initials": "K."}, {"family": "Zhang", "initials": "X."}],
    "authors_truncated": False,
    "year": 2016,
    "pages": "770--778",
    "container": "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition",
    "doi": "10.1109/CVPR.2016.90",
    "volume": None,
}


def test_diff_correct_gold_equalities() -> None:
    assert diff_correct("title", "{Deep Residual Learning for Image {R}ecognition}", GOLD)
    assert not diff_correct("title", "Deep Residual Learning", GOLD)
    assert diff_correct("author", "He, Kaiming and Zhang, Xiangyu", GOLD)
    assert not diff_correct("author", "Zhang, Xiangyu and He, Kaiming", GOLD)
    assert diff_correct("year", "2016", GOLD)
    assert not diff_correct("year", "2015", GOLD)
    assert diff_correct("pages", "770-778", GOLD)
    assert diff_correct("doi", "https://doi.org/10.1109/cvpr.2016.90", GOLD)
    assert diff_correct("booktitle", "Proc. IEEE Conf. Comput. Vis. Pattern Recognit.", GOLD)
    assert diff_correct("volume", "3", GOLD) is None  # gold value unknown: excluded


def test_parse_names() -> None:
    names = parse_names("{van Veen}, Barry D. and Ludwig van Beethoven and others")
    assert [author_key(f, g) for f, g in names] == [("vanveen", "b"), ("vanbeethoven", "l")]


def test_identifier_tokens() -> None:
    assert norm_doi("doi: 10.1000/ABC") == "10.1000/abc"
    assert identifier_token("doi", "10.48550/arXiv.2101.00001") == "arxiv:2101.00001"
    assert "arxiv:2101.00001" in tokens_of_ids(["arxiv:2101.00001v3"])


BIB = """% comment kept
@article{a,
  title = {One},
  year = {2020},
}

@misc{b,
  title = {Two {B}races},
  note = {x},
}
"""


def test_split_entries() -> None:
    entries = split_entries(BIB)
    assert [(t, k) for t, k, _ in entries] == [("article", "a"), ("misc", "b")]


def test_entry_integrity_clean_and_violations() -> None:
    fixed = BIB.replace("year = {2020}", "year = {2021}")
    assert entry_integrity(BIB, fixed, {"a": {"year"}})["changed_other_field"] == 0
    v = entry_integrity(BIB, fixed, {})
    assert v["changed_untouched"] == 1
    v = entry_integrity(BIB, fixed.replace("title = {One}", "title = {Uno}"), {"a": {"year"}})
    assert v["changed_other_field"] == 1
    v = entry_integrity(BIB, BIB.replace("@misc{b,", "@misc{c,"), {})
    assert v["missing_or_reordered"] >= 1
    v = entry_integrity(BIB, BIB.replace("note = {x}", "note = {x"), {"b": {"note"}})
    assert v["unbalanced"] == 1
    # A malformed input entry written back unchanged is preserved, not a violation.
    broken = BIB.replace("note = {x}", "note = {x")
    assert sum(n for k, n in entry_integrity(broken, broken, {}).items() if k != "entries") == 0


def test_issue_matching_group_keys_and_explained_duplicates() -> None:
    golds = [
        {
            "code": "K-DUP",
            "rule_ids": ["CP-DUP-001", "CP-DUP-004"],
            "logical_key": "key:a",
            "discriminator": None,
            "note": "duplicate of key:b",
            "polarity": "expected",
        },
        {
            "code": "CONTROL-NOCITE",
            "rule_ids": ["CP-COV-002"],
            "logical_key": "key:c",
            "discriminator": None,
            "note": None,
            "polarity": "forbidden",
        },
    ]
    predicted = [
        {"rule_id": "CP-DUP-001", "logical_key": "group:key:a,key:b", "discriminator": ""},
        {"rule_id": "CP-DUP-004", "logical_key": "group:key:a,key:b", "discriminator": ""},
        {"rule_id": "CP-CONS-003", "logical_key": "key:z", "discriminator": "Japan"},
    ]
    rules = {"CP-DUP-001", "CP-DUP-004", "CP-COV-002", "CP-CONS-003"}
    m = match_issues(golds, predicted, rules)
    assert [h for _, h in m.expected()] == [True]
    assert [h for _, h in m.forbidden()] == [False]
    assert m.pred_hit == [True, True, False]
    # the organic finding on an untouched entry is outside the perturbed scope
    assert m.pred_in_scope == [True, True, False]


def test_alignment_is_order_preserving() -> None:
    records: list[dict[str, Any]] = [
        {"record_id": "r1", "ordinal": 1, "title": "Attention is all you need"},
        {"record_id": "r2", "ordinal": 2, "title": "garbled header text"},
        {"record_id": "r3", "ordinal": 3, "title": "Deep residual learning for image recognition"},
    ]
    gold = [
        {"order": 1, "key": "vaswani", "fields": {"title": "Attention Is All You Need"}},
        {"order": 2, "key": "he", "fields": {"title": "Deep Residual Learning for Image Recognition"}},
    ]
    assert align_records(records, gold) == {"r1": "vaswani", "r3": "he"}


def test_privacy_audit() -> None:
    records: list[dict[str, Any]] = [
        {
            "title": "Deep residual learning for image recognition",
            "authors": ["He", "Boudagher-Fadel", "Sæbø"],
            "year": 2016,
            "doi": "10.1109/cvpr.2016.90",
            "arxiv": "1512.03385",
            "raw": "",
            "title_confidence": "high",
        },
        {
            "title": "Unsure title words",
            "authors": [],
            "year": None,
            "doi": None,
            "raw": "",
            "title_confidence": "low",
        },
    ]
    urls = [
        (
            "crossref",
            "https://api.crossref.org/works?query.bibliographic=deep+residual+learning+he+boudagherfadel+2016&rows=10",
        ),
        ("datacite", "https://api.datacite.org/dois/10.48550/arxiv.1512.03385"),
        ("openalex", "https://api.openalex.org/works/doi:10.1109/cvpr.2016.90?select=id"),
    ]
    a = audit_urls(urls, records)
    assert a["violations"] == []
    assert a["canary_hits"] == 0
    assert a["query_fields"]["title"] == 1 and a["query_fields"]["identifier"] == 2
    bad = audit_urls(
        [
            ("crossref", "https://api.crossref.org/works?query.bibliographic=cpcanaryabcdefgh+residual"),
            ("crossref", "https://api.crossref.org/works?query.bibliographic=unsure+title+words"),
            ("crossref", "https://api.crossref.org/works/10.9999/other"),
            ("crossref", "https://api.crossref.org/works?abstract=x"),
        ],
        records,
    )
    kinds = sorted(v["kind"] for v in bad["violations"])
    assert bad["canary_hits"] == 1
    assert [d["value"] for d in bad["derived_identifiers"]] == ["10.9999/other"]
    assert kinds == [
        "text_not_from_record",
        "title_below_min_confidence",
        "unknown_parameter",
    ]
    s = privacy_summary([{**a, "exchanges": 3}, {**bad, "exchanges": 4}])
    assert s["policy_violations"] == 3 and s["canary_hits"] == 1 and s["exchanges"] == 7
    assert s["derived_identifier_lookups"] == 1


def test_privacy_audit_particles_and_marks() -> None:
    records: list[dict[str, Any]] = [
        {
            "title": "Adjectival predication in T\u0142\u0131\u0328ch\u200b\u01eb Yat\u0131\u0300",
            "authors": ["Leone", "Libera", "Ridder"],
            "year": 2015,
            "doi": None,
            "raw": "",
            "title_confidence": "high",
        }
    ]
    urls = [
        (
            "crossref",
            "https://api.crossref.org/works?query.bibliographic="
            "adjectival+predication+t%C5%82%C4%B1cho+deleone+delibera+deridder+2015",
        )
    ]
    assert audit_urls(urls, records)["violations"] == []
    split = [("dblp", "https://dblp.org/search/publ/api?q=predication+t%C5%82%C4%B1+cho&format=json")]
    assert audit_urls(split, records)["violations"] == []
    bad = audit_urls(
        [("crossref", "https://api.crossref.org/works?query.bibliographic=predication+delxyz")], records
    )
    assert [v["value"] for v in bad["violations"]] == ["delxyz"]
