"""crossref/xdata/xref inheritance : the biblatex appendix B tables, bibtex
semantics, provenance, missing parents, cycles and min-crossrefs reporting."""

from __future__ import annotations

import pytest

from citeproof.core.normalize.inheritance import (
    BIBER_NO_INHERIT,
    INHERIT,
    canonical_type,
    crossref_counts,
    field_mapping,
    min_crossrefs_parents,
    parse_parents,
    resolve_inheritance,
)
from citeproof.core.normalize.records import normalize_records
from citeproof.model.enums import ParentKind, ProvenanceKind
from tests.unit.normalize_records.helpers import normalized, read


def _pair(parent_type: str, child_type: str, parent_fields: str, *, backend: str = "biber") -> dict[str, str]:
    text = (
        f"@{child_type}{{child, crossref = {{parent}}, note = {{own}}}}\n"
        f"@{parent_type}{{parent, {parent_fields}}}\n"
    )
    recs = normalized(text, backend=backend)  # type: ignore[arg-type]
    child = recs["key:child"]
    return {name: str(fv.value) for name, fv in child.inherited.items()}


# biblatex manual, appendix B "Default Inheritance Setup" (one row per table line).
APPENDIX_B = [
    # (parent type, child type, parent fields, expected inherited values)
    (
        "proceedings",
        "inproceedings",
        "title = {Proc Title}, subtitle = {Sub}, titleaddon = {Add}, shorttitle = {PT}, "
        "sorttitle = {ST}, indextitle = {IT}, indexsorttitle = {IST}, year = {2020}, editor = {Doe, J.}",
        {
            "booktitle": "Proc Title",
            "booksubtitle": "Sub",
            "booktitleaddon": "Add",
            "year": "2020",
            "editor": "Doe, J.",
        },
    ),
    (
        "book",
        "inbook",
        "title = {Book}, author = {Knuth, D.}, publisher = {AW}",
        {"booktitle": "Book", "author": "Knuth, D.", "bookauthor": "Knuth, D.", "publisher": "AW"},
    ),
    (
        "book",
        "bookinbook",
        "title = {Book}, subtitle = {S}, author = {Knuth, D.}",
        {"booktitle": "Book", "booksubtitle": "S", "author": "Knuth, D.", "bookauthor": "Knuth, D."},
    ),
    (
        "book",
        "suppbook",
        "title = {Book}, author = {Knuth, D.}",
        {"booktitle": "Book", "author": "Knuth, D.", "bookauthor": "Knuth, D."},
    ),
    (
        "mvbook",
        "book",
        "title = {Works}, subtitle = {S}, titleaddon = {A}, shorttitle = {W}, author = {Knuth, D.}",
        {"maintitle": "Works", "mainsubtitle": "S", "maintitleaddon": "A", "author": "Knuth, D."},
    ),
    (
        "mvbook",
        "inbook",
        "title = {Works}, author = {Knuth, D.}",
        {"maintitle": "Works", "author": "Knuth, D.", "bookauthor": "Knuth, D."},
    ),
    (
        "mvcollection",
        "collection",
        "title = {Coll}, editor = {E, F.}",
        {"maintitle": "Coll", "editor": "E, F."},
    ),
    ("mvcollection", "incollection", "title = {Coll}", {"maintitle": "Coll"}),
    ("mvreference", "inreference", "title = {Ref}", {"maintitle": "Ref"}),
    ("mvproceedings", "proceedings", "title = {All Procs}", {"maintitle": "All Procs"}),
    ("mvproceedings", "inproceedings", "title = {All Procs}", {"maintitle": "All Procs"}),
    (
        "collection",
        "incollection",
        "title = {Coll}, subtitle = {S}",
        {"booktitle": "Coll", "booksubtitle": "S"},
    ),
    ("reference", "inreference", "title = {Ref}", {"booktitle": "Ref"}),
    ("collection", "suppcollection", "title = {Coll}", {"booktitle": "Coll"}),
    (
        "periodical",
        "article",
        "title = {J. Stuff}, subtitle = {S}, shorttitle = {JS}, issn = {0028-0836}",
        {"journaltitle": "J. Stuff", "journalsubtitle": "S", "issn": "0028-0836"},
    ),
    # no explicit mapping: every field inherited as is
    ("misc", "misc", "title = {T}, year = {1999}", {"title": "T", "year": "1999"}),
]


@pytest.mark.parametrize(("parent", "child", "fields", "expected"), APPENDIX_B)
def test_biblatex_appendix_b(parent: str, child: str, fields: str, expected: dict[str, str]) -> None:
    assert _pair(parent, child, fields) == expected


def test_booktitle_from_title_wins_over_parent_booktitle() -> None:
    got = _pair("proceedings", "inproceedings", "title = {From Title}, booktitle = {Own Booktitle}")
    assert got == {"booktitle": "From Title"}


def test_biber_no_inherit_fields() -> None:
    fields = ", ".join(f"{name} = {{v}}" for name in sorted(BIBER_NO_INHERIT - {"crossref", "xdata", "xref"}))
    assert _pair("misc", "misc", fields + ", year = {2000}") == {"year": "2000"}


def test_type_aliases_are_resolved_for_biber() -> None:
    assert canonical_type("conference", "biber") == "inproceedings"
    assert canonical_type("Conference", "bibtex") == "conference"
    assert _pair("proceedings", "conference", "title = {P}") == {"booktitle": "P"}
    assert field_mapping("proceedings", "inproceedings", "bibtex") == {}


def test_bibtex_semantics_copy_same_name_only() -> None:
    got = _pair(
        "proceedings", "inproceedings", "title = {P}, booktitle = {BT}, year = {2001}", backend="bibtex"
    )
    # the child's own 'note' wins; no renaming in bibtex, the parent's title is not the child's
    assert got == {"booktitle": "BT", "title": "P", "year": "2001"}


def test_own_fields_win_and_provenance() -> None:
    recs = normalized(
        "@inproceedings{c, title = {Own}, year = {2019}, crossref = {p}}\n"
        "@proceedings{p, title = {Parent}, year = {2020}, publisher = {ACM}}\n"
    )
    child, parent = recs["key:c"], recs["key:p"]
    assert set(child.inherited) == {"booktitle", "publisher"}
    assert child.fields["year"].value == "2019"
    fv = child.inherited["booktitle"]
    assert fv.provenance.kind is ProvenanceKind.INHERITED
    assert fv.provenance.inherited_from == parent.record_id
    assert fv.provenance.transforms[-1] == INHERIT
    assert fv.provenance.location == parent.fields["title"].provenance.location
    assert fv.field_span is None and fv.value_span is None
    assert fv.raw_name is None
    assert child.inherited["publisher"].raw_name == "publisher"
    eff = child.effective_fields()
    assert eff["year"].value == "2019" and eff["booktitle"].value == "Parent"
    assert child.field_value("publisher") == "ACM"
    assert child.parents[0].record_id == parent.record_id
    # the parent is untouched
    assert parent.inherited == {} and parent.parents == ()


def test_issued_view_uses_inherited_year() -> None:
    recs = normalized("@inproceedings{c, crossref = {p}}\n@proceedings{p, year = {2020}, month = {5}}\n")
    child = recs["key:c"]
    assert child.issued is not None and (child.issued.year, child.issued.month) == (2020, 5)


def test_biber_chain_and_origin() -> None:
    recs = normalized(
        "@inbook{ch, title = {Chapter}, crossref = {bk}}\n"
        "@book{bk, title = {Volume}, crossref = {mv}}\n"
        "@mvbook{mv, title = {Collected Works}, author = {Knuth, Donald}, publisher = {AW}}\n"
    )
    ch, bk, mv = recs["key:ch"], recs["key:bk"], recs["key:mv"]
    assert bk.inherited["maintitle"].value == "Collected Works"
    assert ch.inherited["booktitle"].value == "Volume"
    assert ch.inherited["maintitle"].value == "Collected Works"
    assert ch.inherited["bookauthor"].value == "Knuth, Donald"
    # the value lives in mv: the correction target
    assert ch.inherited["maintitle"].provenance.inherited_from == mv.record_id
    assert ch.inherited["publisher"].provenance.inherited_from == mv.record_id
    assert ch.inherited["booktitle"].provenance.inherited_from == bk.record_id
    assert [p.family for p in ch.authors] == ["Knuth"]


def test_bibtex_does_not_follow_chains() -> None:
    recs = normalized(
        "@inbook{ch, crossref = {bk}}\n@book{bk, title = {Volume}, crossref = {mv}}\n@book{mv, publisher = {AW}}\n",
        dialect="bibtex",
    )
    assert set(recs["key:ch"].inherited) == {"title"}
    assert set(recs["key:bk"].inherited) == {"publisher"}


def test_bibtex_keys_are_case_insensitive_biber_exact() -> None:
    text = "@inproceedings{c, crossref = {PARENT}}\n@proceedings{parent, year = {2000}}\n"
    bibtex = normalized(text, dialect="bibtex")
    assert bibtex["key:c"].parents[0].record_id is not None
    assert "year" in bibtex["key:c"].inherited
    biber = normalized(text, dialect="biblatex")
    assert biber["key:c"].parents[0].record_id is None
    assert [d.code for d in biber["key:c"].diagnostics] == ["bib.crossref_missing"]
    assert biber["key:c"].inherited == {}


def test_backend_override() -> None:
    text = "@inproceedings{c, crossref = {p}}\n@proceedings{p, title = {T}}\n"
    assert set(normalized(text, dialect="bibtex", backend="biber")["key:c"].inherited) == {"booktitle"}
    assert set(normalized(text, dialect="biblatex", backend="bibtex")["key:c"].inherited) == {"title"}


def test_xdata_biber() -> None:
    recs = normalized(
        "@xdata{pub1, publisher = {Springer}, location = {Berlin}, year = {1999}}\n"
        "@xdata{pub2, publisher = {Elsevier}, address = {Amsterdam}}\n"
        "@book{b, title = {B}, location = {Own}, xdata = {pub1, pub2}, crossref = {cr}}\n"
        "@book{cr, publisher = {FromCrossref}, edition = {2}}\n"
    )
    b = recs["key:b"]
    assert [(p.kind, p.key) for p in b.parents] == [
        (ParentKind.XDATA, "pub1"),
        (ParentKind.XDATA, "pub2"),
        (ParentKind.CROSSREF, "cr"),
    ]
    got = {k: v.value for k, v in b.inherited.items()}
    # own > first xdata > later xdata > crossref
    assert got == {"publisher": "Springer", "year": "1999", "address": "Amsterdam", "edition": "2"}
    assert b.fields["location"].value == "Own"


def test_nested_xdata() -> None:
    recs = normalized(
        "@xdata{inner, publisher = {P}}\n@xdata{outer, xdata = {inner}, location = {L}}\n@book{b, xdata = {outer}}\n"
    )
    assert {k: v.value for k, v in recs["key:b"].inherited.items()} == {"location": "L", "publisher": "P"}
    assert recs["key:b"].inherited["publisher"].provenance.inherited_from == recs["key:inner"].record_id


def test_xdata_is_a_plain_field_for_bibtex() -> None:
    recs = normalized("@xdata{pub, publisher = {S}}\n@book{b, xdata = {pub}}\n", dialect="bibtex")
    b = recs["key:b"]
    assert b.inherited == {}
    assert b.parents[0].kind is ParentKind.XDATA and b.parents[0].record_id is not None


def test_xref_inherits_nothing() -> None:
    recs = normalized("@inproceedings{c, xref = {p}}\n@proceedings{p, title = {T}, year = {2000}}\n")
    c = recs["key:c"]
    assert c.inherited == {}
    assert c.parents[0].kind is ParentKind.XREF and c.parents[0].record_id == recs["key:p"].record_id


def test_missing_parents_diagnostics() -> None:
    recs = normalized("@book{b, crossref = {nope}, xdata = {gone1,gone2}, xref = {zip}}\n")
    b = recs["key:b"]
    assert all(p.record_id is None for p in b.parents)
    assert [(d.code, d.args["parent"]) for d in b.diagnostics] == [
        ("bib.xdata_missing", "gone1"),
        ("bib.xdata_missing", "gone2"),
        ("bib.crossref_missing", "nope"),
        ("bib.crossref_missing", "zip"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "@book{a, crossref = {b}, title = {A}}\n@book{b, crossref = {a}, year = {2000}}\n",
        "@book{b, crossref = {a}, year = {2000}}\n@book{a, crossref = {b}, title = {A}}\n",
    ],
)
def test_cycles_are_reported_and_not_followed(text: str) -> None:
    recs = normalized(text)
    a, b = recs["key:a"], recs["key:b"]
    assert a.inherited == {} and b.inherited == {}
    assert [d.args["cycle"] for d in a.diagnostics if d.code == "bib.crossref_cycle"] == ["a -> b -> a"]
    assert [d.args["cycle"] for d in b.diagnostics if d.code == "bib.crossref_cycle"] == ["b -> a -> b"]
    assert all(p.record_id is not None for p in a.parents)


def test_self_reference_is_a_cycle_and_outside_children_still_inherit() -> None:
    recs = normalized("@book{self, crossref = {self}, year = {2000}}\n@book{child, crossref = {self}}\n")
    assert [d.args["cycle"] for d in recs["key:self"].diagnostics] == ["self -> self"]
    assert {k: v.value for k, v in recs["key:child"].inherited.items()} == {"year": "2000"}
    assert recs["key:child"].diagnostics == ()


def test_duplicate_parent_key_first_wins() -> None:
    recs = normalized(
        "@inproceedings{c, crossref = {p}}\n@proceedings{p, year = {2001}}\n@proceedings{p, year = {2002}}\n"
    )
    assert recs["key:c"].inherited["year"].value == "2001"


def test_parent_in_another_artifact() -> None:
    from citeproof.formats.bibtex.reader import read_bib

    a = read_bib(b"@inproceedings{c, crossref = {p}}\n", dialect="biblatex")
    b = read_bib(
        b"@string{acm = {ACM Press}}\n@proceedings{p, title = {T}, publisher = acm}\n", dialect="biblatex"
    )
    out = normalize_records([*a.records, *b.records], [a.bib_file, b.bib_file])
    child = out[0]
    assert child.inherited["booktitle"].value == "T"
    assert child.inherited["publisher"].value == "ACM Press"
    assert child.inherited["publisher"].provenance.inherited_from == b.records[0].record_id


def test_parse_parents_and_undecodable_reference() -> None:
    raw = read("@book{b, crossref = undefinedmacro, xdata = {x1, x1 ,, x2}}\n")[0]
    decoded = normalize_records([raw])[0]
    assert [(p.kind.value, p.key) for p in decoded.parents] == [("xdata", "x1"), ("xdata", "x2")]
    assert parse_parents(raw) == ()  # the reader leaves values undecoded


def test_resolve_inheritance_is_idempotent_and_leaves_other_formats() -> None:
    from tests.unit.normalize_records.helpers import pdf_record

    recs = normalize_records(read("@inproceedings{c, crossref = {p}}\n@proceedings{p, title = {T}}\n"))
    pdf = pdf_record(0, {"title": "X", "crossref": "p"})
    again = resolve_inheritance([*recs, pdf])
    assert again[:2] == recs
    assert again[2] is pdf


def test_min_crossrefs_reported() -> None:
    recs = tuple(
        normalized(
            "@inproceedings{a, crossref = {p}}\n@inproceedings{b, crossref = {p}}\n"
            "@inproceedings{c, crossref = {q}}\n@proceedings{p}\n@proceedings{q}\n"
        ).values()
    )
    p = next(r for r in recs if r.key == "p").record_id
    q = next(r for r in recs if r.key == "q").record_id
    assert crossref_counts(recs) == dict(sorted({p: 2, q: 1}.items()))
    assert min_crossrefs_parents(recs) == (p,)
    assert min_crossrefs_parents(recs, 1) == tuple(sorted((p, q)))
    with pytest.raises(ValueError):
        min_crossrefs_parents(recs, 0)
