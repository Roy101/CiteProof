"""The safe set (core/corrections/safe.py), ``select_applicable`` and the review reasons of fills
(VERIFICATION_PROTOCOL.md 14.7)."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.corrections.planner import correction_review_reasons, select_applicable
from citeproof.core.corrections.safe import SafeSet, safe_digest, safe_set
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.enums import ApprovalState, CorrectionKind, CorrectionMode, DiffOp
from tests.unit.corrections.helpers import by_key, read, registry_diff

BIB = r"""@article{a,
  title = {A},
  journal = {J},
  year = {2020},
  doi = {10.1000/a}
}

@article{b,
  title = {B},
  year = {2020},
  doi = {10.1000/b}
}

@article{c,
  title = {C},
  volume = {1},
  year = {2020},
  doi = {10.1000/c}
}
"""


def _records() -> dict[str, Any]:
    return by_key(read(BIB))


def _correction(diff: FieldDiff, **kw: Any) -> Correction:
    diffs = (diff,)
    return Correction(
        correction_id=Correction.compute_id(diffs), record_id=diff.record_id, key=diff.key, diffs=diffs, **kw
    )


def _fill(key: str, name: str, value: str, *, safe: bool = True, **kw: Any) -> Correction:
    r = _records()[key]
    d = registry_diff(r, name, value, op=DiffOp.ADD)
    return _correction(d, mode=CorrectionMode.SUGGEST, kind=CorrectionKind.FILL, safe=safe, **kw)


def _fix(
    key: str, name: str, value: str, *, mode: CorrectionMode, safe: bool = False, **kw: Any
) -> Correction:
    r = _records()[key]
    return _correction(registry_diff(r, name, value), mode=mode, safe=safe, **kw)


def _corrections() -> tuple[Correction, ...]:
    return (
        _fill("b", "pages", "{1--9}"),
        _fill("b", "volume", "{4}"),
        _fix("c", "volume", "{2}", mode=CorrectionMode.AUTOFIX, safe=True),
        _fix("a", "journal", "{K}", mode=CorrectionMode.AUTOFIX),  # autofix, not safe
        _fix("a", "title", "{Other}", mode=CorrectionMode.SUGGEST),  # a suggestion
        _fill("b", "number", "{2}", safe=False),  # a fill that failed a gate
    )


# -- the digest ----------------------------------------------------------------------------------


def test_the_digest_names_the_set_not_its_order() -> None:
    assert safe_digest(["b", "a"]) == safe_digest(["a", "b", "a"])
    assert safe_digest(["a"]) != safe_digest(["a", "b"])
    assert safe_digest([]) != safe_digest(["a"])
    assert len(safe_digest(["a"])) == 64


@given(st.lists(st.text(alphabet="0123456789abcdef", min_size=1, max_size=8), max_size=12), st.randoms())
def test_the_digest_is_independent_of_order_and_repetition(ids: list[str], rnd: Any) -> None:
    shuffled = list(ids) + list(ids)
    rnd.shuffle(shuffled)
    assert safe_digest(ids) == safe_digest(shuffled)


# -- the set -------------------------------------------------------------------------------------


def test_the_set_is_the_safe_corrections_not_rejected() -> None:
    cs = _corrections()
    s = safe_set(cs, {})
    assert {c.correction_id for c in s.corrections} == {c.correction_id for c in cs if c.safe}
    assert s.count == 3 and s.approved == ()
    assert s.by_kind == {"fix": 1, "fill": 2}
    assert s.rows == (("fill", "pages", 1), ("fill", "volume", 1), ("fix", "volume", 1))
    assert s.by_field == {"pages": 1, "volume": 2}
    assert s.digest == safe_digest(s.correction_ids)


def test_a_rejection_leaves_the_set_and_an_approval_stays_in_it() -> None:
    cs = _corrections()
    pages, volume, fix = cs[0], cs[1], cs[2]
    s = safe_set(
        cs, {pages.correction_id: ApprovalState.REJECTED, volume.correction_id: ApprovalState.APPROVED}
    )
    assert s.correction_ids == tuple(sorted((volume.correction_id, fix.correction_id)))
    assert [c.correction_id for c in s.approved] == [volume.correction_id]
    assert [c.correction_id for c in s.pending] == [fix.correction_id]
    # approving what is pending does not change the digest: accepting twice names the same set
    after = safe_set(
        cs,
        {
            pages.correction_id: ApprovalState.REJECTED,
            **dict.fromkeys(s.correction_ids, ApprovalState.APPROVED),
        },
    )
    assert after.digest == s.digest and after.count == 0


def test_a_stored_decision_overrides_the_state_of_the_run() -> None:
    approved = _fill("b", "pages", "{1--9}", state=ApprovalState.APPROVED)
    assert safe_set([approved], {}).approved == (approved,)
    assert safe_set([approved], {approved.correction_id: ApprovalState.PROPOSED}).pending == (approved,)


def test_an_empty_run_has_an_empty_set() -> None:
    s = safe_set([], {})
    assert s == SafeSet((), (), ()) and s.count == 0 and s.rows == () and s.by_kind == {"fix": 0, "fill": 0}


@given(st.lists(st.sampled_from(list(ApprovalState)), min_size=6, max_size=6))
def test_the_set_never_holds_an_unsafe_or_rejected_correction(states: list[ApprovalState]) -> None:
    cs = _corrections()
    decisions = {c.correction_id: s for c, s in zip(cs, states, strict=True)}
    s = safe_set(cs, decisions)
    for c in s.corrections:
        assert c.safe and decisions[c.correction_id] is not ApprovalState.REJECTED
    assert len(s.pending) + len(s.approved) == len(s.corrections)


# -- select_applicable ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("approve_autofix", "accept_safe", "expected"),
    [
        (False, False, set()),
        (True, False, {2, 3}),  # every autofix correction, safe or not
        (False, True, {0, 1, 2}),  # every safe correction
        (True, True, {0, 1, 2, 3}),
    ],
)
def test_what_is_written_for_each_consent(
    approve_autofix: bool, accept_safe: bool, expected: set[int]
) -> None:
    cs = _corrections()
    got = select_applicable(cs, approve_autofix=approve_autofix, accept_safe=accept_safe)
    assert {c.correction_id for c in got} == {cs[i].correction_id for i in expected}
    assert [c.correction_id for c in got] == sorted(c.correction_id for c in got)


def test_a_rejected_correction_is_never_written_and_an_approved_one_always() -> None:
    rejected = _fill("b", "pages", "{1--9}", state=ApprovalState.REJECTED)
    approved = _fix("a", "title", "{Other}", mode=CorrectionMode.SUGGEST, state=ApprovalState.APPROVED)
    assert select_applicable([rejected, approved], approve_autofix=True, accept_safe=True) == (approved,)
    assert select_applicable([rejected, approved]) == (approved,)


# -- review reasons ------------------------------------------------------------------------------


def test_review_reasons_of_fills_and_fixes() -> None:
    cs = _corrections()
    pairs = set(correction_review_reasons(cs))
    b, a = _records()["b"].record_id, _records()["a"].record_id
    assert (b, "fill:pending") in pairs and (a, "correction:pending") in pairs
    assert all(reason != "fill:added" for _, reason in pairs)
    approved = _fill("b", "pages", "{1--9}", state=ApprovalState.APPROVED)
    assert correction_review_reasons([approved]) == ((b, "fill:added"),)
    # an approved fix needs no review; a rejected fill neither
    fix = _fix("a", "title", "{Other}", mode=CorrectionMode.SUGGEST, state=ApprovalState.APPROVED)
    rejected = _fill("b", "pages", "{1--9}", state=ApprovalState.REJECTED)
    assert correction_review_reasons([fix, rejected]) == ()
