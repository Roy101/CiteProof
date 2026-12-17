"""Property tests (acceptance criteria): Kleene semantics, permutation invariance of
``all``/``any``, fingerprint stability and ``RuleApplicability`` sums."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter

from citeproof.core.rules.engine import EngineInput, EngineResult, EntrySubject, run_rules
from citeproof.core.rules.evaluator import Evaluation, Evaluator, kleene_all, kleene_any, kleene_not
from citeproof.model.base import sha256_hex
from citeproof.model.enums import Outcome, RecordSourceFormat, UnavailableReason
from citeproof.model.location import SourceLocation
from citeproof.model.rules import AllOf, AnyOf, Condition, NotOp, Rule
from citeproof.model.rules_context import CheckInput, ProviderFacts
from tests.unit.rules_engine.helpers import (
    AS_OF,
    ctx,
    document,
    entry,
    entry_facts,
    fields,
    found,
    full_registry,
    rule,
)

pytestmark = pytest.mark.property

ConditionAdapter: TypeAdapter[Any] = TypeAdapter(Condition)

PROPS = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# --------------------------------------------------------------------------- condition trees
#: Leaves with a known truth value on SUBJECT below.
LEAVES: dict[bool | None, list[dict[str, Any]]] = {
    True: [
        {"exists": "entry.fields.title"},
        {"equals": {"ref": "entry.type", "value": "article"}},
        {"compare": {"ref": "entry.year", "op": "ge", "value": 2000}},
        {"matches": {"ref": "entry.fields.title", "pattern": "^Deep"}},
        {"in_list": {"ref": "entry.signals", "values": ["doi.not_registered"]}},
    ],
    False: [
        {"exists": "entry.fields.doi"},
        {"equals": {"ref": "entry.type", "value": "book"}},
        {"compare": {"ref": "entry.year", "op": "lt", "value": 2000}},
        {"in_list": {"ref": "entry.author_families", "values": ["Nobody"]}},
    ],
    None: [
        {"exists": "evidence.crossref.title"},  # unavailable provider
        {"exists": "evidence.dblp.title"},  # absent provider
        {"equals": {"ref": "entry.fields.doi", "value": "10.1/x"}},  # null operand
        {"similarity": {"ref": "entry.fields.title", "other": "evidence.crossref.title", "gte": 0.5}},
    ],
}

SUBJECT = CheckInput(
    scope="entry",
    entry=entry_facts(
        "k",
        year=2016,
        fields=fields(title="Deep Learning"),
        author_families=("He",),
        signals=("doi.not_registered",),
    ),
    evidence={
        "crossref": ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.TIMEOUT)
    },
    ctx=ctx(),
)


@st.composite
def leaf(draw: st.DrawFn) -> tuple[dict[str, Any], bool | None]:
    truth = draw(st.sampled_from([True, False, None]))
    return draw(st.sampled_from(LEAVES[truth])), truth


def tree(max_leaves: int = 12) -> st.SearchStrategy[tuple[dict[str, Any], bool | None]]:
    def extend(children: st.SearchStrategy[tuple[dict[str, Any], bool | None]]) -> Any:
        listed = st.lists(children, min_size=1, max_size=4)
        return st.one_of(
            listed.map(lambda cs: ({"all": [c for c, _ in cs]}, kleene_all([v for _, v in cs]))),
            listed.map(lambda cs: ({"any": [c for c, _ in cs]}, kleene_any([v for _, v in cs]))),
            children.map(lambda c: ({"not": c[0]}, kleene_not(c[1]))),
        )

    return st.recursive(leaf(), extend, max_leaves=max_leaves)


def evaluate(cond: Any) -> tuple[bool | None, Evaluation]:
    ev = Evaluation(phase="condition", rule_label="P@1")
    value = Evaluator(full_registry()).evaluate(ConditionAdapter.validate_python(cond), SUBJECT, ev)
    return value, ev


def count_nodes(cond: dict[str, Any]) -> int:
    op, arg = next(iter(cond.items()))
    if op in ("all", "any"):
        return 1 + sum(count_nodes(c) for c in arg)
    if op == "not":
        return 1 + count_nodes(arg)
    return 1


@pytest.mark.parametrize("truth", [True, False, None])
def test_every_leaf_has_its_documented_truth_value(truth: bool | None) -> None:
    for cond in LEAVES[truth]:
        assert evaluate(cond)[0] is truth, cond


@PROPS
@given(tree())
def test_evaluator_is_strong_kleene_and_traces_every_node(t: tuple[dict[str, Any], bool | None]) -> None:
    cond, expected = t
    value, ev = evaluate(cond)
    assert value is expected
    assert len(ev.trace) == count_nodes(cond)  # no short-circuit: every node is traced


def _shuffle(cond: dict[str, Any], data: st.DataObject) -> dict[str, Any]:
    op, arg = next(iter(cond.items()))
    if op in ("all", "any"):
        kids = [_shuffle(c, data) for c in arg]
        return {op: data.draw(st.permutations(kids))}
    if op == "not":
        return {"not": _shuffle(arg, data)}
    return cond


def _trace_set(ev: Evaluation) -> Counter[tuple[str, str, str, str]]:
    return Counter((t.step, t.rule, t.result, t.detail) for t in ev.trace)


@PROPS
@given(tree(), st.data())
def test_value_and_trace_set_are_invariant_under_child_permutation(
    t: tuple[dict[str, Any], bool | None], data: st.DataObject
) -> None:
    cond, _ = t
    shuffled = _shuffle(cond, data)
    v1, ev1 = evaluate(cond)
    v2, ev2 = evaluate(shuffled)
    assert v1 is v2
    assert _trace_set(ev1) == _trace_set(ev2)


def test_permutation_changes_order_but_not_the_trace_set() -> None:
    a = {"all": [LEAVES[True][0], LEAVES[False][0], LEAVES[None][0]]}
    b = {"all": [LEAVES[None][0], LEAVES[True][0], LEAVES[False][0]]}
    (va, eva), (vb, evb) = evaluate(a), evaluate(b)
    assert va is vb is False
    assert [x.detail for x in eva.trace] != [x.detail for x in evb.trace]
    assert _trace_set(eva) == _trace_set(evb)
    assert eva.trace[0].detail == "children: true=1 false=1 unknown=1"
    assert isinstance(ConditionAdapter.validate_python(a), AllOf)
    assert isinstance(ConditionAdapter.validate_python({"any": [a]}), AnyOf)
    assert isinstance(ConditionAdapter.validate_python({"not": a}), NotOp)


# --------------------------------------------------------------------------- fingerprints
FP_RULES: list[Rule] = [
    rule(field="title", message="${key}"),  # one issue per entry with a title
    rule(
        id="TEST-SYN-001",
        name="upper-tokens",
        category="syntax",
        field="title",
        message="${token}",
        conditions={"check": {"name": "test.tokens"}},
    ),
]

TITLES = st.lists(
    st.text(alphabet=st.sampled_from("ABCdef GHI"), min_size=1, max_size=20).filter(lambda s: s.strip()),
    min_size=1,
    max_size=6,
    unique_by=lambda s: " ".join(s.split()),
)


def _bib(titles: list[str]) -> list[EntrySubject]:
    return [
        entry(f"k{n}", fields=fields(title=t), line=n * 10 + 1, record_id=f"{'a' * 16}:{n}")
        for n, t in enumerate(titles)
    ]


def _pdf(titles: list[str], numbers: list[int]) -> list[EntrySubject]:
    """PDF references: identity is the content-based ``pdf:`` key, never the printed label."""
    out = []
    for n, (t, label) in enumerate(zip(titles, numbers, strict=True)):
        facts = entry_facts(
            f"r{n}",
            fmt=RecordSourceFormat.PDF_REFERENCE,
            logical_key="pdf:" + sha256_hex(t.encode("utf-8"))[:16],
            fields=fields(title=t),
        ).model_copy(update={"key": None})
        out.append(
            EntrySubject(
                record_id=f"{'b' * 16}:{label}",
                facts=facts,
                label=f"[{label}]",
                location=SourceLocation(path="paper.pdf", pdf_page=label),
            )
        )
    return out


def _identities(subjects: list[EntrySubject]) -> dict[tuple[str, str | None], set[tuple[str, str]]]:
    res: EngineResult = run_rules(
        FP_RULES,
        full_registry(),
        EngineInput(ctx=ctx(input_formats=("bibtex", "pdf")), document=document(), entries=tuple(subjects)),
        as_of_date=AS_OF,
    )
    out: dict[tuple[str, str | None], set[tuple[str, str]]] = {}
    for i in res.issues:
        out.setdefault((i.rule_id, i.logical_key), set()).add((i.fingerprints.identity, i.fingerprints.value))
    return out


@PROPS
@given(TITLES, st.data())
def test_fingerprints_survive_reordering_and_unrelated_insertions(
    titles: list[str], data: st.DataObject
) -> None:
    subjects = _bib(titles)
    base = _identities(subjects)
    shuffled = data.draw(st.permutations(subjects))
    moved = [
        EntrySubject(
            record_id=s.record_id,
            facts=s.facts,
            location=SourceLocation(path="refs.bib", line=500 + i),
        )
        for i, s in enumerate(shuffled)
    ]
    assert _identities(moved) == base
    extra = entry("zz_unrelated", fields=fields(title="UNRELATED X"), record_id=f"{'c' * 16}:0")
    pos = data.draw(st.integers(min_value=0, max_value=len(moved)))
    inserted = _identities([*moved[:pos], extra, *moved[pos:]])
    assert {k: v for k, v in inserted.items() if k[1] != "key:zz_unrelated"} == base


@PROPS
@given(TITLES, st.data())
def test_fingerprints_survive_pdf_renumbering(titles: list[str], data: st.DataObject) -> None:
    first = list(range(1, len(titles) + 1))
    renumbered = data.draw(st.permutations([n + 7 for n in first]))
    assert _identities(_pdf(titles, first)) == _identities(_pdf(titles, list(renumbered)))


# --------------------------------------------------------------------------- applicability sums
FORMATS = ["bibtex", "biblatex", "bbl", "latex", "pdf"]
REFS_BY_TRUTH = [c for cs in LEAVES.values() for c in cs]

PROVIDER_FACTS = st.sampled_from(
    [
        found(title="T", year=2016, doi="10.1/x"),
        found(title=None, year=2016),
        ProviderFacts(outcome=Outcome.NOT_FOUND),
        ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.RATE_LIMITED),
    ]
)


@st.composite
def random_rule(draw: st.DrawFn, n: int) -> Rule:
    kw: dict[str, Any] = {
        "id": f"TEST-META-{n:03d}",
        "name": f"r{n}",
        "conditions": draw(tree(6))[0],
        "applicable_formats": draw(st.lists(st.sampled_from(FORMATS), min_size=1, max_size=3, unique=True)),
        "applicable_styles": draw(st.sampled_from([["*"], ["plain"], ["IEEEtran", "plain"]])),
    }
    if draw(st.booleans()):
        kw["preconditions"] = draw(tree(4))[0]
    reqs = draw(
        st.lists(
            st.sampled_from(
                [
                    {"source": "crossref", "fields": ["title"]},
                    {"source": "dblp"},
                    {"source": "any", "fields": ["year"], "min_sources": 2},
                ]
            ),
            max_size=2,
            unique_by=lambda r: r["source"],
        )
    )
    if reqs:
        kw["required_evidence"] = reqs
    return rule(**kw)


@st.composite
def random_entry(draw: st.DrawFn, n: int) -> EntrySubject:
    ev = draw(
        st.dictionaries(
            st.sampled_from(["crossref", "datacite", "dblp", "openalex"]), PROVIDER_FACTS, max_size=4
        )
    )
    fmt = draw(st.sampled_from(list(RecordSourceFormat)))
    return entry(
        f"e{n}",
        draw(st.sampled_from(["article", "book", "misc"])),
        fmt=fmt,
        evidence=ev,
        record_id=f"{'d' * 16}:{n}",
        year=draw(st.one_of(st.none(), st.integers(1900, 2030))),
        fields=fields(
            **draw(
                st.dictionaries(
                    st.sampled_from(["title", "doi", "pages"]),
                    st.sampled_from(["Deep x", "10.1/x", "1--2"]),
                    max_size=3,
                )
            )
        ),
        signals=tuple(sorted(draw(st.sets(st.sampled_from(["doi.not_registered", "search.no_candidate"]))))),
    )


@PROPS
@given(st.data())
def test_rule_applicability_sums_hold_for_random_rules_and_facts(data: st.DataObject) -> None:
    rules = [data.draw(random_rule(n)) for n in range(1, data.draw(st.integers(1, 4)) + 1)]
    entries = tuple(data.draw(random_entry(n)) for n in range(data.draw(st.integers(0, 6))))
    style = data.draw(st.sampled_from([None, "plain", "IEEEtran", "apa"]))
    res = run_rules(
        rules,
        full_registry(),
        EngineInput(ctx=ctx(style=style), document=document(record_count=len(entries)), entries=entries),
        as_of_date=AS_OF,
    )
    from citeproof.core.rules.engine import SOURCE_FORMAT

    by_id = {a.rule_id: a for a in res.applicability}
    assert set(by_id) == {r.id for r in rules}
    for r in rules:
        a = by_id[r.id]
        assert a.evaluated == a.not_applicable + a.not_evaluable + a.passed + a.findings + a.unknown
        style_ok = "*" in r.applicable_styles or style in r.applicable_styles
        expected = (
            sum(1 for e in entries if SOURCE_FORMAT[e.facts.source_format] in r.applicable_formats)
            if style_ok
            else 0
        )
        assert a.evaluated == expected
        assert a.findings == len({i.record_id for i in res.issues if i.rule_id == r.id})
