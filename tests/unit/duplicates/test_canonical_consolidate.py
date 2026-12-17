"""Canonical selection order and field-level consolidation (research note 11 section 5)."""

from __future__ import annotations

from citeproof.config.models import DuplicatesConfig
from citeproof.core.duplicates.canonical import CanonicalCandidate, select_canonical
from citeproof.core.duplicates.consolidate import (
    CARRY_CUSTOM,
    FILL_EMPTY,
    IDS_ALIAS,
    KEEP_CANONICAL,
    KEY_REFERENCE,
    LONGEST_AUTHORS,
    consolidate,
    inner_raw,
)
from citeproof.model.enums import DiffBasis, DiffOp, Verdict
from tests.unit.duplicates.helpers import by_key, records, run


def _cand(rid: str, **kw: object) -> CanonicalCandidate:
    base: dict[str, object] = {
        "record_id": rid,
        "key": rid,
        "citation_count": 0,
        "verified_doi": False,
        "published": True,
        "completeness": 5,
        "file_order": ("refs.bib", int(rid[-1])),
    }
    base.update(kw)
    return CanonicalCandidate(**base)  # type: ignore[arg-type]


def test_most_cited_key_wins_first() -> None:
    cands = [_cand("r1", verified_doi=True, completeness=9), _cand("r2", citation_count=3)]
    assert select_canonical(cands) == ("r2", ("most_cited=decided",))


def test_citations_are_ignored_when_disabled_or_unknown() -> None:
    cands = [_cand("r1", verified_doi=True), _cand("r2", citation_count=3)]
    assert select_canonical(cands, prefer_most_cited=False)[0] == "r1"
    unknown = [_cand("r1", verified_doi=True, citation_count=None), _cand("r2", citation_count=None)]
    assert select_canonical(unknown) == ("r1", ("verified_doi=decided",))


def test_tie_breaks_in_order() -> None:
    assert select_canonical([_cand("r1", published=False), _cand("r2")])[1] == (
        "most_cited=tie",
        "verified_doi=tie",
        "published_version=decided",
    )
    assert select_canonical([_cand("r1"), _cand("r2", completeness=7)])[0] == "r2"
    assert select_canonical([_cand("r2"), _cand("r1")]) == (
        "r1",
        (
            "most_cited=tie",
            "verified_doi=tie",
            "published_version=tie",
            "completeness=tie",
            "file_order=decided",
        ),
    )
    same_place = [_cand("r1", key="zeta", file_order=("a", 0)), _cand("r2", key="alpha", file_order=("a", 0))]
    assert select_canonical(same_place)[0] == "r2"
    assert select_canonical(same_place)[1][-1] == "key=decided"


def test_selection_does_not_depend_on_member_order() -> None:
    cands = [_cand("r1"), _cand("r2", completeness=7), _cand("r3", completeness=7)]
    assert select_canonical(cands) == select_canonical(list(reversed(cands)))


def test_engine_prefers_verified_doi_and_published_version() -> None:
    text = """
@misc{pre, title = {Sparse Attention for Long Documents}, author = {Doe, Jane and Roe, Richard}, year = {2021},
  doi = {10.1000/abc}}
@article{pub, title = {Sparse Attention for Long Documents}, author = {Doe, Jane and Roe, Richard}, year = {2021},
  doi = {10.1000/ABC}, journal = {TACL}}
"""
    result, recs = run(text, verdicts={"pre": Verdict.VERIFIED})
    assert recs[result.groups[0].canonical_record_id].key == "pre"
    result2, recs2 = run(text)
    assert recs2[result2.groups[0].canonical_record_id].key == "pub"


BIB = """
@article{canon, title = {Sparse Attention}, author = {Doe, Jane and others}, year = {2021},
  journal = {TACL}, doi = {10.1000/ABC}, note = {canonical note}, crossref = {proc1}}
@article{other, title = {Sparse attention}, author = {Jane Doe and Richard Roe and Ann Poe}, year = {2021},
  journal = {Trans. ACL}, volume = {9}, pages = {11--29}, doi = {https://doi.org/10.1000/abc},
  note = {other note}, x-reviewed = {yes}, crossref = {proc2}}
@article{third, title = {Sparse Attention}, author = {Doe, J.}, year = {2021}, volume = {10}, publisher = {MIT}}
"""


def test_consolidation_policy() -> None:
    recs = by_key(records(BIB))
    fields, diffs = consolidate(recs["canon"], [recs["other"], recs["third"]], rule_id="CP-DUP-001")
    by_field = {f.field: f for f in fields}
    assert by_field["title"].rule == KEEP_CANONICAL and by_field["title"].conflicts == ()
    assert by_field["doi"].conflicts == ()  # the same DOI in another form is not a conflict
    assert by_field["note"].conflicts == ("other: other note",)
    assert by_field["journal"].conflicts == ("other: Trans. ACL",)
    assert by_field["volume"].rule == FILL_EMPTY and by_field["volume"].value == "9"
    assert by_field["volume"].source == "entry:other" and by_field["volume"].conflicts == ("third: 10",)
    assert by_field["pages"].value == "11--29"
    assert by_field["publisher"].source == "entry:third"
    assert by_field["x-reviewed"].rule == CARRY_CUSTOM
    assert by_field["crossref"].rule == KEY_REFERENCE and by_field["crossref"].value == "proc1"
    assert by_field["author"].rule == LONGEST_AUTHORS
    assert by_field["author"].value == "Jane Doe and Richard Roe and Ann Poe"
    ops = {(d.field, d.op) for d in diffs}
    assert ops == {
        ("author", DiffOp.CHANGE),
        ("pages", DiffOp.ADD),
        ("publisher", DiffOp.ADD),
        ("volume", DiffOp.ADD),
        ("x-reviewed", DiffOp.ADD),
    }
    assert all(d.basis is DiffBasis.CONSOLIDATION and d.rule_id == "CP-DUP-001" for d in diffs)
    assert all(d.record_id == recs["canon"].record_id for d in diffs)
    assert [d.field for d in diffs] == sorted(d.field for d in diffs)
    # nothing is ever removed
    assert not any(d.op is DiffOp.REMOVE for d in diffs)


def test_custom_fields_are_never_dropped() -> None:
    recs = by_key(records(BIB))
    fields, _ = consolidate(recs["third"], [recs["canon"], recs["other"]], rule_id="CP-DUP-002")
    names = {f.field for f in fields}
    every = {n for r in recs.values() for n in r.fields}
    assert every <= names


def test_ids_alias_for_biber_users() -> None:
    recs = by_key(records(BIB))
    fields, diffs = consolidate(
        recs["canon"], [recs["other"], recs["third"]], rule_id="CP-DUP-001", ids_alias=True
    )
    ids = next(f for f in fields if f.field == "ids")
    assert ids.rule == IDS_ALIAS and ids.value == "other,third"
    assert any(d.field == "ids" and d.op is DiffOp.ADD and d.after == "other,third" for d in diffs)
    text = """
@article{a, title = {Sparse Attention}, author = {Doe, Jane}, year = {2021}, doi = {10.1000/abc}}
@article{b, title = {Sparse Attention}, author = {Doe, Jane}, year = {2021}, doi = {10.1000/abc}}
"""
    cfg = DuplicatesConfig(use_biblatex_ids_alias=True)
    biber, _ = run(text, config=cfg, mode="biber_exact")
    assert any(d.field == "ids" for d in biber.groups[0].proposed_diffs)
    bibtex, _ = run(text, config=cfg, mode="bibtex_casefold")
    assert not any(d.field == "ids" for d in bibtex.groups[0].proposed_diffs)


def test_inner_raw_strips_only_outer_delimiters() -> None:
    recs = by_key(
        records(
            '@article{a, title = {{BERT}: Deep}, journal = "J. {X}", year = 2020, month = jan, note = "a" # "b"}'
        )
    )
    f = recs["a"].fields
    assert inner_raw(f["title"]) == "{BERT}: Deep"
    assert inner_raw(f["journal"]) == "J. {X}"
    assert inner_raw(f["year"]) == "2020"
    assert inner_raw(f["month"]) == "January"
    assert inner_raw(f["note"]) == "ab"


def test_inherited_value_is_kept_and_never_shadowed_by_a_donor() -> None:
    """The canonical entry inherits ``booktitle`` through crossref: a donor's different value is
    a conflict, never an ``add`` on the child that would shadow the parent."""
    text = r"""
@inproceedings{child, title = {Gadget networks}, author = {Poe, E.}, year = {2019}, doi = {10.1000/g},
  crossref = {proc}, pages = {5--9}, volume = {2}, publisher = {ACM}}
@inproceedings{child2, title = {Gadget networks}, author = {Poe, E.}, year = {2019}, doi = {10.1000/g},
  booktitle = {Proc. of Something Else}, pages = {5--9}}
@proceedings{proc, booktitle = {Proc. of GADGETS}, year = {2019}}
"""
    result, recs = run(text)
    (group,) = result.groups
    assert recs[group.canonical_record_id].key == "child"
    assert all(d.field != "booktitle" for d in group.proposed_diffs)
    (booktitle,) = [f for f in group.consolidation if f.field == "booktitle"]
    assert booktitle.value == "Proc. of GADGETS"
    assert booktitle.conflicts == ("child2: Proc. of Something Else",)
