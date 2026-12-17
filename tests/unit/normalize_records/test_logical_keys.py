"""Logical keys (ARCHITECTURE.md section 5.1), including the property test:
logical keys are unchanged under reordering."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.normalize.names import family_key
from citeproof.core.normalize.records import (
    assign_logical_keys,
    keyed_logical_keys,
    keyless_logical_key,
    normalize_records,
    pdf_logical_key,
)
from citeproof.core.normalize.titles import TitleSource, title_key
from citeproof.core.rules import fingerprints
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.record import BibRecord
from tests.unit.normalize_records.helpers import normalized, pdf_record


def test_keyed_logical_keys_with_repeats() -> None:
    recs = normalized("@misc{Smith20, title={a}}\n@misc{smith20, title={b}}\n@misc{Other}\n@misc{SMITH20}\n")
    assert list(recs) == ["key:smith20", "key:smith20#1", "key:other", "key:smith20#2"]
    assert keyed_logical_keys(["A", "a", "b"]) == fingerprints.keyed_logical_keys(["A", "a", "b"])


def test_keys_repeat_per_artifact_only() -> None:
    a = read_bib(b"@misc{k}\n", dialect="bibtex")
    b = read_bib(b"@misc{K}\n% other file\n", dialect="bibtex")
    out = normalize_records([*a.records, *b.records], [a.bib_file, b.bib_file])
    assert [r.logical_key for r in out] == ["key:k", "key:k"]


def test_pdf_logical_key_matches_fingerprints_formula() -> None:
    rec = pdf_record(
        3, {"title": "Deep Residual Learning", "author": "He, Kaiming and Zhang, X.", "year": "2016"}
    )
    out = normalize_records([rec])[0]
    expected = fingerprints.pdf_logical_key(
        title_key("Deep Residual Learning", TitleSource.PLAIN), family_key(out.authors[0]), 2016
    )
    assert out.logical_key == expected
    assert pdf_logical_key("x", None, None) == fingerprints.pdf_logical_key("x", None, None)
    assert "label_only_identity" not in out.uncertainty.reasons


def test_label_fallback_only_without_title() -> None:
    rec = pdf_record(0, {"author": "He, K."}, label="[12]")
    out = normalize_records([rec])[0]
    assert out.logical_key == "label:[12]"
    assert out.uncertainty.reasons == ("label_only_identity",)
    # once a title is known the label is no longer the identity, and the reason goes away
    titled = out.model_copy(update={"fields": {**out.fields, **pdf_record(0, {"title": "T"}).fields}})
    again = normalize_records([titled])[0]
    assert again.logical_key is not None and again.logical_key.startswith("pdf:")
    assert again.uncertainty.reasons == ()


def test_no_title_no_label_hashes_the_reference_text() -> None:
    a = pdf_record(0, {"author": "He, K."}, raw_text="He, K. Some   unlabelled reference.")
    b = pdf_record(1, {"author": "He, K."}, raw_text="He, K. Some unlabelled reference.")
    out = normalize_records([a, b])
    assert out[0].logical_key == out[1].logical_key
    assert out[0].logical_key is not None and out[0].logical_key.startswith("pdf:")
    key, label_only = keyless_logical_key(out[0])
    assert key == out[0].logical_key and not label_only


def test_pdf_keys_ignore_renumbering() -> None:
    a = pdf_record(0, {"title": "Attention Is All You Need", "year": "2017"}, label="[1]")
    b = pdf_record(7, {"title": "Attention is all you need.", "year": "2017"}, label="[8]")
    assert normalize_records([a])[0].logical_key == normalize_records([b])[0].logical_key


def test_assign_logical_keys_is_idempotent() -> None:
    recs = normalize_records([pdf_record(0, {"author": "X, Y."}, label="Smith 2020")])
    assert assign_logical_keys(recs) == recs


# -- property: logical keys are unchanged under reordering --------------------------------------

_keys = st.text(alphabet="abcXYZ019_-:", min_size=1, max_size=6)


def _bib(keys: list[str], order: list[int]) -> bytes:
    return "".join(f"@misc{{{keys[i]}, title = {{Title {i}}}, note = {{n{i}}}}}\n" for i in order).encode()


@settings(max_examples=150, deadline=None)
@given(st.lists(_keys, min_size=1, max_size=8, unique_by=str.casefold), st.randoms(use_true_random=False))
def test_keyed_logical_keys_unchanged_under_reordering(keys: list[str], rnd: object) -> None:
    order = list(range(len(keys)))
    shuffled = order[:]
    rnd.shuffle(shuffled)  # type: ignore[attr-defined]

    def by_note(data: bytes) -> dict[str, str]:
        result = read_bib(data, dialect="bibtex")
        out = normalize_records(result.records, [result.bib_file])
        return {str(r.fields["note"].value): str(r.logical_key) for r in out}

    assert by_note(_bib(keys, order)) == by_note(_bib(keys, shuffled))


_titles = st.text(alphabet="abc XYZ-:é", min_size=1, max_size=20).filter(lambda t: t.strip(" -:"))


@settings(max_examples=150, deadline=None)
@given(
    st.lists(st.tuples(_titles, st.integers(1900, 2030)), min_size=1, max_size=8),
    st.randoms(use_true_random=False),
)
def test_pdf_logical_keys_unchanged_under_reordering(items: list[tuple[str, int]], rnd: object) -> None:
    def build(order: list[int]) -> dict[int, str]:
        records = [
            pdf_record(
                pos,
                {"title": items[i][0], "author": f"Author{i}, A.", "year": str(items[i][1])},
                label=f"[{pos + 1}]",
            )
            for pos, i in enumerate(order)
        ]
        out = normalize_records(records)
        return {i: str(r.logical_key) for i, r in zip(order, out, strict=True)}

    order = list(range(len(items)))
    shuffled = order[:]
    rnd.shuffle(shuffled)  # type: ignore[attr-defined]
    assert build(order) == build(shuffled)


def test_duplicate_keys_number_by_file_order() -> None:
    first = normalized("@misc{k, note = {A}}\n@misc{k, note = {B}}\n")
    assert {r.fields["note"].value: lk for lk, r in first.items()} == {"A": "key:k", "B": "key:k#1"}


@pytest.mark.parametrize("label", ["", "   "])
def test_blank_label_is_not_an_identity(label: str) -> None:
    out: BibRecord = normalize_records([pdf_record(0, {"author": "He, K."}, label=label or None)])[0]
    assert out.logical_key is not None and out.logical_key.startswith("pdf:")
