"""Writing accepted corrections into a ``.bib`` file: byte preservation outside the edited spans,
stale and conflicting corrections, consent for autofix (golden-style and property tests)."""

from __future__ import annotations

import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.enums import ApprovalState, CorrectionMode, DiffBasis, DiffOp
from citeproof.model.evidence import EvidenceRef
from citeproof.model.record import BibRecord
from citeproof.pipeline.stages.corrections import apply_corrections
from tests.unit.corrections.helpers import ARTIFACT, by_key, evidence, read

BIB = r"""% Bibliography with everything a writer could break.
@string{nat = "Nature"}
@preamble{"\newcommand{\noop}[1]{}"}

@article{lecun2015,
  author   = {LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey},
  title    = {Deep learning for {DNA} and {ImageNet}},
  journal  = nat,
  year     = 2015,
  pages    = {436--444},
  doi      = {10.1038/nature14539},
  x-note   = {custom field, kept},
}

@comment{a comment block}

@Article{Silver16,
  Author  = "Silver, David and Huang, Aja",
  Title   = "Mastering the game of {Go}",
  Journal = nat # " (London)",
  Year    = "2016"
}

@inproceedings{child, title = {A paper}, crossref = {proc}, year = {2020}}
@proceedings{proc, title = {Proc. of {ACM} Conf.}, booktitle = {Proc. of {ACM} Conf.}, publisher = {ACM}, year = {2020}}
"""


def correction(
    *diffs: FieldDiff,
    state: ApprovalState = ApprovalState.APPROVED,
    mode: CorrectionMode = CorrectionMode.SUGGEST,
) -> Correction:
    return Correction(
        correction_id=Correction.compute_id(diffs),
        record_id=diffs[0].record_id,
        key=diffs[0].key,
        diffs=diffs,
        mode=mode,
        state=state,
    )


def diff(
    record: BibRecord,
    field: str,
    after: str | None,
    *,
    op: DiffOp | None = None,
    target: BibRecord | None = None,
    basis: DiffBasis = DiffBasis.RULE,
    evidence_refs: tuple[EvidenceRef, ...] = (),
) -> FieldDiff:
    tgt = target if target is not None else record
    fv = tgt.fields.get(field)
    before = tgt.original_entry_type if field == "@type" else (fv.raw if fv is not None else None)
    if op is None:
        op = DiffOp.ADD if before is None else DiffOp.CHANGE if after is not None else DiffOp.REMOVE
    return FieldDiff(
        record_id=record.record_id,
        target_record_id=None if tgt is record else tgt.record_id,
        logical_key=tgt.logical_key or "",
        key=record.key,
        field=field,
        op=op,
        before=before if op is not DiffOp.ADD else None,
        after=after,
        basis=basis,
        evidence=evidence_refs,
        rule_id="CP-TEST-001",
    )


def records() -> dict[str, BibRecord]:
    return by_key(read(BIB))


def apply(*cs: Correction, approve_autofix: bool = False, data: str = BIB) -> tuple[bytes, object]:
    out = apply_corrections(
        data.encode(), cs, artifact_id=ARTIFACT, path="refs.bib", approve_autofix=approve_autofix
    )
    return out.data, out


def blocks(data: bytes) -> dict[str, str]:
    """Raw text of every entry by key, plus the non-entry blocks by position."""
    read_result = read_bib(data, artifact_id=ARTIFACT)
    assert not [b for b in read_result.bib_file.blocks if b.kind == "failed"]
    out = {r.key or "": r.raw_text for r in read_result.records}
    text = data.decode()
    for i, b in enumerate(b for b in read_result.bib_file.blocks if b.record_id is None):
        out[f"#{i}"] = text.encode()[b.span.start : b.span.end].decode()
    return out


def test_change_add_and_type_edit_preserve_everything_else() -> None:
    r = records()
    lecun, silver = r["lecun2015"], r["Silver16"]
    c1 = correction(diff(lecun, "volume", "{521}"), diff(lecun, "number", "{7553}"))
    c2 = correction(diff(silver, "title", '"Mastering the game of {Go} with deep neural networks"'))
    c3 = correction(diff(silver, "@type", "inproceedings", op=DiffOp.CHANGE))
    data, res = apply(c1, c2, c3)
    assert res.skipped == ()  # type: ignore[attr-defined]
    before, after = blocks(BIB.encode()), blocks(data)
    changed = {"lecun2015", "Silver16"}
    assert {k: v for k, v in before.items() if k not in changed} == {
        k: v for k, v in after.items() if k not in changed
    }
    new = by_key(read(data.decode()))
    assert new["lecun2015"].fields["volume"].raw == "{521}"
    assert new["lecun2015"].fields["number"].raw == "{7553}"
    # untouched fields of an edited entry keep their bytes (macro, custom field, protection)
    for name in ("author", "title", "journal", "year", "pages", "doi", "x-note"):
        assert new["lecun2015"].fields[name].raw == lecun.fields[name].raw
    assert new["Silver16"].original_entry_type == "inproceedings"
    assert new["Silver16"].fields["journal"].raw == 'nat # " (London)"'


def test_inherited_value_is_corrected_on_the_parent_only() -> None:
    r = records()
    child, proc = r["child"], r["proc"]
    c = correction(diff(child, "publisher", "{ACM Press}", target=proc))
    data, res = apply(c)
    assert res.applied == (c.correction_id,)  # type: ignore[attr-defined]
    new = by_key(read(data.decode()))
    assert new["proc"].fields["publisher"].raw == "{ACM Press}"
    assert "publisher" not in new["child"].fields  # never materialized in the child
    assert new["child"].raw_text == child.raw_text


def test_unapproved_and_rejected_corrections_are_not_written() -> None:
    r = records()
    proposed = correction(diff(r["lecun2015"], "volume", "{521}"), state=ApprovalState.PROPOSED)
    rejected = correction(diff(r["lecun2015"], "number", "{1}"), state=ApprovalState.REJECTED)
    data, res = apply(proposed, rejected)
    assert data == BIB.encode()
    assert res.applied == ()  # type: ignore[attr-defined]


def test_autofix_needs_per_run_consent() -> None:
    r = records()
    auto = correction(
        diff(
            r["lecun2015"], "volume", "{521}", basis=DiffBasis.IDENTIFIER_LOOKUP, evidence_refs=(evidence(),)
        ),
        state=ApprovalState.PROPOSED,
        mode=CorrectionMode.AUTOFIX,
    )
    assert apply(auto)[0] == BIB.encode()
    data, _ = apply(auto, approve_autofix=True)
    assert b"volume   = {521}" in data or b"volume = {521}" in data


def test_stale_and_competing_corrections_are_skipped() -> None:
    r = records()
    lecun = r["lecun2015"]
    first = correction(diff(lecun, "pages", "{436--445}"))
    second = correction(diff(lecun, "pages", "{436--446}"))
    stale = diff(lecun, "pages", "{1--2}").model_copy(update={"before": "{9--9}"})
    third = correction(stale)
    data, res = apply(first, second, third)
    applied = res.applied  # type: ignore[attr-defined]
    skipped = dict(res.skipped)  # type: ignore[attr-defined]
    assert len(applied) == 1
    assert set(skipped.values()) == {"stale"} and len(skipped) == 2
    assert data.count(b"pages    = {436--44") == 1


def test_whole_correction_or_nothing() -> None:
    r = records()
    lecun = r["lecun2015"]
    good = diff(lecun, "volume", "{521}")
    bad = diff(lecun, "pages", "{1--2}").model_copy(update={"before": "{nope}"})
    data, res = apply(correction(good, bad))
    assert data == BIB.encode()
    assert [reason for _, reason in res.skipped] == ["stale"]  # type: ignore[attr-defined]


def test_corrections_of_other_files_are_ignored() -> None:
    r = records()
    other = diff(r["lecun2015"], "volume", "{521}").model_copy(
        update={"record_id": "ef" * 8 + ":0", "logical_key": "key:x"}
    )
    data, res = apply(correction(other))
    assert data == BIB.encode() and res.applied == () and res.skipped == ()  # type: ignore[attr-defined]


def test_removal_of_an_identifier() -> None:
    r = records()
    lecun = r["lecun2015"]
    removal = diff(
        lecun, "doi", None, op=DiffOp.REMOVE, basis=DiffBasis.IDENTIFIER_LOOKUP, evidence_refs=(evidence(),)
    )
    data, _ = apply(correction(removal))
    new = by_key(read(data.decode()))
    assert "doi" not in new["lecun2015"].fields
    assert "x-note" in new["lecun2015"].fields
    assert re.search(rb"x-note   = \{custom field, kept\}", data)


# -- property: any accepted subset keeps every other byte -------------------------------------

_EDITS = [
    ("lecun2015", "volume", "{521}"),
    ("lecun2015", "number", "{7553}"),
    ("lecun2015", "pages", "{436--445}"),
    ("lecun2015", "title", "{Deep learning for {DNA} and {ImageNet}: a review}"),
    ("Silver16", "volume", "{529}"),
    ("Silver16", "year", "{2016}"),
    ("Silver16", "pages", '"484--489"'),
    ("proc", "publisher", "{ACM Press}"),
    ("child", "pages", "{1--10}"),
]


@pytest.mark.property
@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.sampled_from(range(len(_EDITS))), unique=True, max_size=len(_EDITS)))
def test_accepted_subsets_preserve_untouched_bytes(chosen: list[int]) -> None:
    r = records()
    cs = []
    for i in chosen:
        key, name, value = _EDITS[i]
        d = diff(r[key], name, value)
        if d.op is DiffOp.CHANGE and d.before == d.after:
            continue
        cs.append(correction(d))
    data, res = apply(*cs)
    assert res.skipped == ()  # type: ignore[attr-defined]
    before, after = blocks(BIB.encode()), blocks(data)
    touched = {_EDITS[i][0] for i in chosen}
    assert set(before) == set(after)  # no entry or block is lost or added
    for k in before:
        if k not in touched:
            assert before[k] == after[k]
    new = by_key(read(data.decode()))
    for key in touched:
        edited = {_EDITS[i][1] for i in chosen if _EDITS[i][0] == key}
        for name, fv in r[key].fields.items():
            if name not in edited:
                assert new[key].fields[name].raw == fv.raw
        for i in chosen:
            if _EDITS[i][0] == key:
                assert new[key].fields[_EDITS[i][1]].raw == _EDITS[i][2]
    # applying nothing is the identity
    assert apply()[0] == BIB.encode()


def test_correction_spanning_two_files_is_skipped_whole() -> None:
    r = records()
    here = diff(r["lecun2015"], "volume", "{521}")
    # An inherited value whose parent lies in another .bib file.
    elsewhere = FieldDiff.model_validate(
        {
            **diff(r["lecun2015"], "number", "{7553}").model_dump(),
            "target_record_id": "ef" * 8 + ":0",
            "logical_key": "key:x",
        }
    )
    data, res = apply(correction(here, elsewhere))
    assert data == BIB.encode()
    assert res.applied == ()  # type: ignore[attr-defined]
    assert [reason for _, reason in res.skipped] == ["other_file"]  # type: ignore[attr-defined]


DUPLICATE_FIELD = BIB + "@article{twice, title = {T}, year = {2019}, year = {2020}}\n"


def test_field_present_twice_is_skipped() -> None:
    twice = by_key(read(DUPLICATE_FIELD))["twice"]
    data, res = apply(correction(diff(twice, "year", "{2021}")), data=DUPLICATE_FIELD)
    assert data == DUPLICATE_FIELD.encode()
    assert [reason for _, reason in res.skipped] == ["duplicate_field"]  # type: ignore[attr-defined]


def test_value_that_cannot_be_written_is_skipped() -> None:
    lecun = records()["lecun2015"]
    bad_type = diff(lecun, "@type", "book", op=DiffOp.ADD)
    data, res = apply(correction(bad_type))
    assert data == BIB.encode()
    assert [reason for _, reason in res.skipped] == ["invalid"]  # type: ignore[attr-defined]
