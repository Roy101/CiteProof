"""Duplicate detection and consolidation compare authors with the matching comparators' family
keys (``authors.family_sequence@2``): two entries whose authors share only their given names are
other people, so they are not duplicates and one never lends the other its author list."""

from __future__ import annotations

from citeproof.core.duplicates.consolidate import KEEP_CANONICAL, LONGEST_AUTHORS, consolidate
from citeproof.model.enums import DuplicateClass
from tests.unit.duplicates.helpers import by_key, pair, records

BIB = """
@inproceedings{given_family, title = {Attention Is All You Need},
  author = {Ashish Vaswani and Noam Shazeer and Niki Parmar}, booktitle = {NeurIPS}, year = {2017}}
@inproceedings{family_given, title = {Attention Is All You Need},
  author = {Vaswani, Ashish and Shazeer, Noam and Parmar, Niki}, booktitle = {NeurIPS}, year = {2017}}
@inproceedings{other_families, title = {Attention Is All You Need},
  author = {Ashish Smith and Noam Brown and Niki Taylor}, booktitle = {NeurIPS}, year = {2017}}
@article{zhang, title = {Graph Contrastive Learning for Sparse Traffic Forecasting},
  author = {Wei Zhang and Ming Li}, journal = {TKDE}, year = {2020}}
@article{wang, title = {Graph Contrastive Learning for Sparse Traffic Forecasting},
  author = {Wei Wang and Ming Liu}, journal = {TKDE}, year = {2020}}
"""

TRUNCATED = """
@article{canon, title = {Sparse Attention}, author = {Jane Doe and others}, year = {2021}, journal = {TACL}}
@article{same_people, title = {Sparse Attention}, author = {Doe, Jane and Richard Roe and Ann Poe}, year = {2021},
  journal = {TACL}}
@article{other_people, title = {Sparse Attention}, author = {Jane Smith and Richard Roe and Ann Poe}, year = {2021},
  journal = {TACL}}
@article{other_ff, title = {Sparse Attention}, author = {Smith Jane and Roe Richard and Poe Ann}, year = {2021},
  journal = {TACL}}
@article{same_ff, title = {Sparse Attention}, author = {Doe Jane and Roe Richard and Poe Ann}, year = {2021},
  journal = {TACL}}
"""


def test_the_same_people_written_two_ways_are_a_probable_duplicate() -> None:
    assert pair(BIB, "given_family", "family_given").decision.cls is DuplicateClass.PROBABLE


def test_equal_given_names_with_other_families_are_not_a_duplicate() -> None:
    """Under ``@1`` both pairs were PROBABLE duplicates through the given names alone."""
    assert pair(BIB, "given_family", "other_families").decision.cls is DuplicateClass.UNRELATED
    assert pair(BIB, "zhang", "wang").decision.cls is DuplicateClass.UNRELATED


def test_a_longer_author_list_of_other_people_is_not_consolidated() -> None:
    recs = by_key(records(TRUNCATED))
    fields, _ = consolidate(recs["canon"], [recs["other_people"]], rule_id="CP-DUP-001")
    author = next(f for f in fields if f.field == "author")
    assert author.rule == KEEP_CANONICAL and author.value == "Jane Doe and others"
    fields, _ = consolidate(recs["canon"], [recs["other_people"], recs["same_people"]], rule_id="CP-DUP-001")
    author = next(f for f in fields if f.field == "author")
    assert author.rule == LONGEST_AUTHORS and author.value == "Doe, Jane and Richard Roe and Ann Poe"


def test_other_people_written_family_first_do_not_lend_their_author_list() -> None:
    """``Smith Jane`` without a comma is parsed with family ``Jane``, the canonical's given
    name: that alone never makes the two lists one author list."""
    recs = by_key(records(TRUNCATED))
    fields, _ = consolidate(recs["canon"], [recs["other_ff"]], rule_id="CP-DUP-001")
    author = next(f for f in fields if f.field == "author")
    assert author.rule == KEEP_CANONICAL and author.value == "Jane Doe and others"
    fields, _ = consolidate(recs["canon"], [recs["same_ff"]], rule_id="CP-DUP-001")
    author = next(f for f in fields if f.field == "author")
    assert author.rule == LONGEST_AUTHORS and author.value == "Doe Jane and Roe Richard and Poe Ann"
