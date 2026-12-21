"""Evaluator: operator semantics of RULE_SPECIFICATION.md section 3.5, Kleene logic, traces."""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from pydantic import TypeAdapter

from citeproof.core.rules.evaluator import (
    NULL,
    UNRESOLVABLE,
    Evaluation,
    Evaluator,
    kleene_all,
    kleene_any,
    kleene_not,
    normalize_text,
    resolve,
    safe_text,
    similarity_score,
)
from citeproof.errors import InternalError
from citeproof.model.base import check_deterministic_text
from citeproof.model.enums import Outcome, RelatedKind, UnavailableReason, Verdict
from citeproof.model.rules import Condition
from citeproof.model.rules_context import CheckInput, FieldFacts, ProviderFacts
from tests.unit.rules_engine.helpers import ctx, entry_facts, fields, found, make_registry

COND: TypeAdapter[Any] = TypeAdapter(Condition)


def subject(evidence: dict[str, ProviderFacts] | None = None, **kw: Any) -> CheckInput:
    return CheckInput(scope="entry", entry=entry_facts("smith2020", **kw), evidence=evidence or {}, ctx=ctx())


def ev(cond: dict[str, Any], s: CheckInput) -> tuple[bool | None, Evaluation]:
    e = Evaluation(phase="condition", rule_label="T-X-001@1.0.0")
    value = Evaluator(make_registry()).evaluate(COND.validate_python(cond), s, e)
    return value, e


def val(cond: dict[str, Any], s: CheckInput) -> bool | None:
    return ev(cond, s)[0]


UNAVAILABLE = ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.RATE_LIMITED)


# --------------------------------------------------------------------------- Kleene logic
@pytest.mark.parametrize("values", list(itertools.product([True, False, None], repeat=3)))
def test_kleene_truth_tables_are_strong_kleene(values: tuple[bool | None, ...]) -> None:
    order = {False: 0, None: 1, True: 2}
    rev = {0: False, 1: None, 2: True}
    assert kleene_all(list(values)) is rev[min(order[v] for v in values)]
    assert kleene_any(list(values)) is rev[max(order[v] for v in values)]


def test_kleene_not() -> None:
    assert kleene_not(True) is False and kleene_not(False) is True and kleene_not(None) is None


def test_no_short_circuit_every_child_is_traced() -> None:
    s = subject(fields=fields(title="X"))
    value, e = ev({"all": [{"exists": "entry.fields.doi"}, {"exists": "entry.fields.title"}]}, s)
    assert value is False
    assert [t.step for t in e.trace] == ["condition.all", "condition.exists", "condition.exists"]
    assert [t.result for t in e.trace] == ["false", "false", "true"]
    value, e = ev({"any": [{"exists": "entry.fields.title"}, {"exists": "entry.fields.doi"}]}, s)
    assert value is True and len(e.trace) == 3


# --------------------------------------------------------------------------- resolution
def test_resolution_value_null_unresolvable() -> None:
    s = subject(
        evidence={"crossref": found(title="T"), "dblp": UNAVAILABLE},
        fields=fields(title="T"),
        signals=(),
    )
    assert resolve(s, "entry.fields.title") == FieldFacts(value="T", raw="T")
    assert resolve(s, "entry.fields.doi") is NULL  # absent field
    assert resolve(s, "entry.signals") is NULL  # empty collection
    assert resolve(s, "entry.year") is NULL
    assert resolve(s, "evidence.crossref.title") == "T"
    assert resolve(s, "evidence.crossref.doi") is NULL
    assert resolve(s, "evidence.openalex.title") is UNRESOLVABLE  # not enabled
    assert resolve(s, "evidence.dblp.title") is UNRESOLVABLE  # unavailable provider
    assert resolve(s, "evidence.dblp.outcome") is Outcome.UNAVAILABLE
    assert resolve(s, "evidence.dblp.unavailable_reason") is UnavailableReason.RATE_LIMITED
    assert isinstance(resolve(s, "evidence.dblp"), ProviderFacts)


def test_unavailable_provider_never_decides() -> None:
    s = subject(evidence={"crossref": UNAVAILABLE})
    for cond in (
        {"exists": "evidence.crossref.doi"},
        {"not": {"exists": "evidence.crossref.doi"}},
        {"equals": {"ref": "evidence.crossref.title", "value": "x"}},
        {"matches": {"ref": "evidence.crossref.title", "pattern": "x"}},
        {"in_list": {"ref": "evidence.crossref.flags", "values": ["x"]}},
        {"compare": {"ref": "evidence.crossref.year", "op": "gt", "value": 1}},
    ):
        assert val(cond, s) is None, cond
    assert val({"equals": {"ref": "evidence.crossref.outcome", "value": "unavailable"}}, s) is True
    assert val({"exists": "evidence.crossref"}, s) is True


# --------------------------------------------------------------------------- operators
def test_exists() -> None:
    s = subject(fields=fields(title="T"))
    assert val({"exists": "entry.fields.title"}, s) is True
    assert val({"exists": "entry.fields.doi"}, s) is False
    assert val({"exists": "evidence.crossref"}, s) is None


def test_equals_semantics() -> None:
    s = subject(fields=fields(title="Deep  Learning", year="2020"), year=2020, verdict=Verdict.VERIFIED)
    assert val({"equals": {"ref": "entry.verdict", "value": "VERIFIED"}}, s) is True  # enum by wire value
    assert val({"equals": {"ref": "entry.fields.title", "value": "deep learning"}}, s) is False
    assert val(
        {"equals": {"ref": "entry.fields.title", "value": "deep learning", "normalize": "casefold"}}, s
    )
    assert val({"equals": {"ref": "entry.year", "value": 2020}}, s) is True
    assert val({"equals": {"ref": "entry.fields.year", "value": 2020}}, s) is True  # int vs string field
    assert val({"equals": {"ref": "entry.authors_truncated", "value": False}}, s) is True
    assert val({"equals": {"ref": "entry.author_count", "value": False}}, s) is False  # 0 != false
    assert val({"equals": {"ref": "entry.fields.doi", "value": "x"}}, s) is None  # null
    assert val({"equals": {"ref": "entry.fields.title", "other": "entry.fields.doi"}}, s) is None
    assert val({"equals": {"ref": "entry.type", "other": "entry.original_type"}}, s) is True


def test_equals_true_is_not_one() -> None:
    s = subject(author_count=1, authors_truncated=True)
    assert val({"equals": {"ref": "entry.authors_truncated", "value": 1}}, s) is False
    assert val({"equals": {"ref": "entry.author_count", "value": True}}, s) is False


def test_matches_semantics() -> None:
    s = subject(fields=fields(url="https://dx.doi.org/10.1/x"), year=2031, authors_truncated=True)
    assert val({"matches": {"ref": "entry.fields.url", "pattern": r"^https?://(dx\.)?doi\.org/"}}, s) is True
    assert val({"matches": {"ref": "entry.fields.url", "pattern": "^doi"}}, s) is False
    assert val({"matches": {"ref": "entry.year", "pattern": "^20[0-9]{2}$"}}, s) is True  # int -> str
    assert val({"matches": {"ref": "entry.authors_truncated", "pattern": "."}}, s) is None  # bool
    assert val({"matches": {"ref": "entry.fields.doi", "pattern": "."}}, s) is None


def test_in_list_scalar_and_collection() -> None:
    s = subject(
        type_="Article",
        signals=("doi.not_registered",),
        related_keys={RelatedKind.ERRATUM: ("x",)},
    )
    assert val({"in_list": {"ref": "entry.type", "values": ["article", "book"]}}, s) is False
    assert val({"in_list": {"ref": "entry.type", "values": ["article"], "normalize": "casefold"}}, s)
    assert val({"in_list": {"ref": "entry.signals", "values": ["doi.not_registered", "x"]}}, s) is True
    assert val({"in_list": {"ref": "entry.signals", "values": ["x"]}}, s) is False
    assert val({"in_list": {"ref": "entry.author_families", "values": ["x"]}}, s) is False  # empty -> false
    assert val({"in_list": {"ref": "entry.related_keys.erratum", "values": ["x"]}}, s) is True
    assert val({"in_list": {"ref": "entry.related_keys.preprint_of", "values": ["x"]}}, s) is False
    assert val({"in_list": {"ref": "entry.fields.doi", "values": ["x"]}}, s) is None  # scalar null


def test_similarity_semantics() -> None:
    s = subject(
        evidence={"crossref": found(title="Attention is All you Need")},
        fields=fields(title="Attention Is All You Nead Today", empty="  ", empty2=""),
    )
    v, e = ev(
        {
            "similarity": {
                "ref": "entry.fields.title",
                "other": "evidence.crossref.title",
                "metric": "levenshtein_ratio",
                "lt": 0.9,
            }
        },
        s,
    )
    assert v is True and "score=0.774194" in e.trace[0].detail  # docs/research/10 section 8.3
    assert val(
        {"similarity": {"ref": "entry.fields.title", "other": "evidence.crossref.title", "gte": 0.5}}, s
    )
    assert (
        val({"similarity": {"ref": "entry.fields.empty", "other": "entry.fields.empty2", "gte": 0.5}}, s)
        is None
    )
    assert (
        val({"similarity": {"ref": "entry.fields.title", "other": "entry.fields.doi", "gte": 0.5}}, s) is None
    )


def test_similarity_metrics() -> None:
    assert similarity_score("abc", "abc", "indel_ratio") == 1.0
    assert similarity_score("abcd", "abce", "indel_ratio") == 0.75
    assert similarity_score("kitten", "sitting", "levenshtein_ratio") == round(1 - 3 / 7, 6)
    assert similarity_score("a b c", "b c d", "token_jaccard") == 0.5
    assert similarity_score("", "", "token_jaccard") == 1.0
    with pytest.raises(ValueError):
        similarity_score("a", "b", "cosine")


def test_compare_semantics() -> None:
    s = subject(year=2031, author_count=3, authors_truncated=True, style_token_ratio=0.1234567)
    assert val({"compare": {"ref": "entry.year", "op": "gt", "other": "ctx.as_of_year"}}, s) is True
    assert val({"compare": {"ref": "entry.year", "op": "le", "value": 2026}}, s) is False
    assert val({"compare": {"ref": "entry.author_count", "op": "eq", "value": 3}}, s) is True
    assert val({"compare": {"ref": "entry.author_count", "op": "ne", "value": 3}}, s) is False
    assert val({"compare": {"ref": "entry.style_token_ratio", "op": "eq", "value": 0.123457}}, s) is True
    assert val({"compare": {"ref": "entry.authors_truncated", "op": "eq", "value": 1}}, s) is None  # bool
    assert val({"compare": {"ref": "entry.citation_count", "op": "ge", "value": 1}}, s) is None  # null
    assert val({"compare": {"ref": "entry.fields.year", "op": "ge", "value": 1}}, s) is None  # string


def test_normalizations() -> None:
    assert normalize_text(" A  B ", "none") == " A  B "
    assert normalize_text(" Straße  X ", "casefold") == "strasse x"
    assert normalize_text("ﬁne Ⅳ", "nfkc_casefold") == "fine iv"
    assert normalize_text("Erdős  École", "ascii_fold") == "erdos ecole"
    with pytest.raises(ValueError):
        normalize_text("x", "upper")


def test_check_node_records_outcome_and_trace() -> None:
    s = subject(fields=fields(title="Use of GPU and CPU"))
    v, e = ev({"check": {"name": "test.tokens"}}, s)
    assert v is True
    assert [c.name for c in e.checks] == ["test.tokens"]
    assert e.trace[0].rule == "test.tokens@1.0.0" and "findings=2" in e.trace[0].detail


def test_failing_check_is_an_internal_error() -> None:
    with pytest.raises(InternalError, match=r"test.boom@1.0.0 raised RuntimeError"):
        ev({"check": {"name": "test.boom"}}, subject())


def test_unregistered_check_is_an_internal_error() -> None:
    with pytest.raises(InternalError, match="not registered"):
        ev({"check": {"name": "acme.nope"}}, subject())


def test_trace_values_are_truncated_and_deterministic_text() -> None:
    long = "/home/user/" + "x" * 400
    s = subject(fields=fields(title=long))
    _, e = ev({"equals": {"ref": "entry.fields.title", "value": "y"}}, s)
    detail = e.trace[0].detail
    assert len(detail) < 300
    check_deterministic_text(detail)


def test_safe_text_neutralizes_paths_and_addresses() -> None:
    raw = "see /home/me/refs.bib at 0x7f3a12bc and https://doi.org/10.1/x"
    out = safe_text(raw)
    check_deterministic_text(out)
    assert "https://doi.org/10.1/x" in out and "./home/me/refs.bib" in out
    with pytest.raises(ValueError):
        check_deterministic_text(raw)
