"""CP-SYN-001..016 end to end: fixture .bib text -> reader -> rule context -> engine with the
packaged ``bibtex-syntax.yaml``. Every rule has positive and negative fixtures."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.loader import RuleSource, load_rules
from citeproof.model.enums import CorrectionMode, ParentKind, RecordSourceFormat, Severity
from citeproof.model.rules_context import SubFinding
from tests.unit.rulepack_syntax_integrity.helpers import (
    FIXTURES,
    PACKS,
    RULES_DIR,
    counts,
    ctx,
    issues,
    read,
    records,
    registry,
    rule_set,
    run,
    run_bib,
    subjects,
)

BIBLATEX = ctx(backend="biber", input_formats=("biblatex",))
OK_ARTICLE = "author = {Smith, John}, title = {A Title}, journal = {J. Test}, year = 2020"

# (rule id, positive .bib, negative .bib, ctx or None, expected (key, field) of the positive issues)
CASES: list[tuple[str, str, str, Any, list[tuple[str, str | None]]]] = [
    (
        "CP-SYN-003",
        f"@article{{a, {OK_ARTICLE}, month = jan, month = feb}}",
        f"@article{{a, {OK_ARTICLE}, month = jan}}",
        None,
        [("a", None)],
    ),
    (
        "CP-SYN-004",
        "@book{b, title = {Only a Title}, year = 1999}",
        "@book{b, editor = {Doe, J.}, title = {T}, publisher = {P}, year = 1999}",
        None,
        [("b", "author"), ("b", "publisher")],
    ),
    (
        "CP-SYN-005",
        f"@article{{c, {OK_ARTICLE}, note = {{a \\}} b}}}}",
        f"@article{{c, {OK_ARTICLE}, note = {{a \\{{b\\}} c}}}}",
        None,
        [("c", "note")],
    ),
    (
        "CP-SYN-006",
        "@article{d, author = {Smith, J.}, title = {T}, journal = tpami, year = 2020}",
        '@string{tpami = "IEEE TPAMI"}\n@article{d, author = {Smith, J.}, title = {T}, '
        "journal = tpami, year = 2020}",
        None,
        [("d", "journal")],
    ),
    (
        "CP-SYN-008",
        f"@article{{e, {OK_ARTICLE}, month = {{March}}}}",
        f"@article{{e, {OK_ARTICLE}, month = mar}}",
        None,
        [("e", "month")],
    ),
    (
        "CP-SYN-009",
        f"@article{{f, {OK_ARTICLE}, pages = {{125--110}}}}",
        f"@article{{f, {OK_ARTICLE}, pages = {{110--125}}}}",
        None,
        [("f", "pages")],
    ),
    (
        "CP-SYN-010",
        "@foo{g, title = {T}}",
        "@misc{g, title = {T}}",
        None,
        [("g", "@type")],
    ),
    (
        "CP-SYN-011",
        "@article{h, author = {A}, title = {T}, journal = {J}, year = {in press}}",
        f"@article{{h, {OK_ARTICLE}}}",
        None,
        [("h", "year")],
    ),
    (
        "CP-SYN-012",
        f"@article{{müller2020, {OK_ARTICLE}}}",
        f"@article{{mueller2020, {OK_ARTICLE}}}",
        None,
        [("müller2020", None)],
    ),
    (
        "CP-SYN-013",
        "@article{i, author = {Müller, Jan}, title = {T}, journal = {J}, year = 2020}",
        '@article{i, author = {M{\\"u}ller, Jan}, title = {T}, journal = {J}, year = 2020}',
        None,
        [("i", "author")],
    ),
    (
        "CP-SYN-014",
        "@article{j, author = {Smith, J., Doe, K.}, title = {T}, journal = {J}, year = 2020}",
        "@article{j, author = {Smith, J. and Doe, K.}, title = {T}, journal = {J}, year = 2020}",
        None,
        [("j", "author")],
    ),
    (
        "CP-SYN-015",
        f"@article{{k, {OK_ARTICLE}, note = {{}}}}",
        f"@article{{k, {OK_ARTICLE}, note = {{x}}}}",
        None,
        [("k", "note")],
    ),
    (
        "CP-SYN-016",
        "@article{l, author = {A}, title = {Profit & Loss}, journal = {J}, year = 2020}",
        "@article{l, author = {A}, title = {Profit \\& Loss}, journal = {J}, year = 2020, "
        "url = {https://x.org/?a=1&b=2#top}}",
        None,
        [("l", "title")],
    ),
]


def _keyfields(result: Any, rule_id: str) -> list[tuple[str | None, str | None]]:
    return sorted((i.key, i.field) for i in issues(result, rule_id))


@pytest.mark.parametrize(
    ("rule_id", "positive", "negative", "context", "expected"), CASES, ids=[c[0] for c in CASES]
)
def test_rule_positive_and_negative(
    rule_id: str, positive: str, negative: str, context: Any, expected: list[tuple[str, str | None]]
) -> None:
    pos = run_bib(positive, context=context)
    assert _keyfields(pos, rule_id) == sorted(expected)
    neg = run_bib(negative, context=context)
    assert issues(neg, rule_id) == [], [i.message for i in issues(neg, rule_id)]
    assert counts(neg, rule_id)["unknown"] == 0


def test_syn_001_failed_block_projects_the_stage_finding() -> None:
    bad = read('@article{x, title = "broken { value}\n@article{y, title = {ok}}')
    (d,) = [d for d in bad.diagnostics if d.code == "bib.block_failed"]
    sf = SubFinding(
        discriminator=f"line:{d.location.line if d.location else 0}",
        location=d.location,
        message_args={"detail": f"block at line {d.location.line if d.location else 0}: {d.args['reason']}"},
    )
    pos = run([], stage_findings={"bibtex.failed_block": (sf,)})
    (issue,) = issues(pos, "CP-SYN-001")
    assert (
        issue.message
        == f"A block of the bibliography could not be parsed: block at line 1: {d.args['reason']}."
    )
    assert issue.severity is Severity.ERROR and issue.location == d.location
    neg = run([], stage_findings={})
    assert issues(neg, "CP-SYN-001") == []


def test_syn_002_duplicate_key_uses_the_logical_key_suffix() -> None:
    text = f"@article{{dup, {OK_ARTICLE}}}\n@article{{Dup, {OK_ARTICLE}}}"
    assert [d.code for d in read(text).diagnostics] == ["bib.duplicate_key"]
    # the records stage numbers repeated keys key:<casefold>#n (RULE_SPECIFICATION.md section 4)
    pos = run_bib(text, Dup={"logical_key": "key:dup#2"})
    (issue,) = issues(pos, "CP-SYN-002")
    assert issue.key == "Dup" and issue.correction_policy is CorrectionMode.SUGGEST
    assert issues(run_bib(f"@article{{dup, {OK_ARTICLE}}}"), "CP-SYN-002") == []


def test_syn_007_missing_crossref_target() -> None:
    text = "@inproceedings{child, author = {A}, title = {T}, crossref = {proc2020}, year = 2020}"
    missing = {"parents": [{"kind": ParentKind.CROSSREF, "key": "proc2020"}]}
    pos = run_bib(text, child=missing)
    (issue,) = issues(pos, "CP-SYN-007")
    assert issue.key == "child"
    resolved = {"parents": [{"kind": ParentKind.CROSSREF, "key": "proc2020", "record_id": "ab" * 8 + ":9"}]}
    assert issues(run_bib(text, child=resolved), "CP-SYN-007") == []


def test_syn_008_expected_value_feeds_the_message_and_correction_policy() -> None:
    (issue,) = issues(run_bib(f'@article{{e, {OK_ARTICLE}, month = "September"}}'), "CP-SYN-008")
    assert issue.expected == "sep" and issue.original == '"September"'
    assert issue.message == "month of 'e' is '\"September\"'; expected 'sep'."
    assert issue.correction_policy is CorrectionMode.SUGGEST
    # not applicable without a month, unknown for a user macro
    res = run_bib(f"@article{{e, {OK_ARTICLE}}}\n@article{{f, {OK_ARTICLE}, month = mymonth}}")
    assert counts(res, "CP-SYN-008")["not_applicable"] == 1 and counts(res, "CP-SYN-008")["findings"] == 0


def test_syn_010_depends_on_the_backend_data_model() -> None:
    text = "@online{o, author = {A}, title = {T}, date = {2020}, url = {https://x.org}}"
    assert len(issues(run_bib(text), "CP-SYN-010")) == 1
    assert issues(run_bib(text, context=BIBLATEX), "CP-SYN-010") == []
    blx = run_bib(text, context=BIBLATEX)
    assert issues(blx, "CP-SYN-004") == []  # complete for biblatex
    (issue,) = issues(run_bib("@foo{g, title = {T}}"), "CP-SYN-010")
    assert issue.message == "@foo ('g') is not a known entry type for bibtex." and issue.original == "foo"


def test_syn_013_only_with_classic_bibtex() -> None:
    text = "@article{i, author = {Müller, Jan}, title = {T}, journal = {J}, year = 2020}"
    res = run_bib(text, context=BIBLATEX)
    assert issues(res, "CP-SYN-013") == []
    res = run_bib(text, context=ctx(backend="biber", input_formats=("bibtex",)))
    assert counts(res, "CP-SYN-013")["not_applicable"] == 1
    (issue,) = issues(run_bib(text), "CP-SYN-013")
    assert issue.expected == '{M{\\"u}ller, Jan}' and "(ü)" in issue.message


def test_syn_004_and_014_messages_and_one_issue_per_sub_finding() -> None:
    res = run_bib("@book{b, title = {Only a Title}, year = 1999}")
    msgs = sorted(i.message for i in issues(res, "CP-SYN-004"))
    assert msgs == [
        "@book 'b' lacks required field 'author or editor'.",
        "@book 'b' lacks required field 'publisher'.",
    ]
    assert len({i.fingerprints.identity for i in issues(res, "CP-SYN-004")}) == 2
    res = run_bib("@article{j, author = {Smith, J.; Doe, K. and}, title = {T}, journal = {J}, year = 2020}")
    assert sorted(i.message for i in issues(res, "CP-SYN-014")) == [
        "Name list 'author' of 'j' is malformed: names are separated by semicolons instead of 'and'.",
        "Name list 'author' of 'j' is malformed: the list starts or ends with 'and'.",
    ]


def test_dirty_fixture_file_reports_exactly_the_expected_findings() -> None:
    res = run(subjects(records((FIXTURES / "dirty.bib").read_text(encoding="utf-8"))))
    got = sorted(
        (i.rule_id, i.key or "", i.field or "")
        for i in res.issues
        if i.rule_id.startswith(("CP-SYN", "CP-INT"))
    )
    expected = sorted(
        tuple(line.split("\t"))
        for line in (FIXTURES / "dirty.expected.tsv").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
    assert got == expected


def test_clean_fixture_file_has_no_syntax_or_identifier_findings_and_no_unknowns() -> None:
    res = run(subjects(records((FIXTURES / "clean.bib").read_text(encoding="utf-8"))))
    syntax = [i for i in res.issues if i.rule_id.startswith(("CP-SYN", "CP-INT"))]
    assert syntax == [], [i.message for i in syntax]
    for a in res.applicability:
        if a.rule_id.startswith("CP-SYN") or a.rule_id in (
            "CP-INT-008",
            "CP-INT-009",
            "CP-INT-010",
            "CP-INT-013",
        ):
            assert a.unknown == 0, a.rule_id


def test_packs_load_with_zero_errors_and_cover_the_catalogue() -> None:
    rules = rule_set().rules
    ids = [r.id for r in rules]
    assert ids == [f"CP-INT-{n:03d}" for n in range(1, 16)] + [f"CP-SYN-{n:03d}" for n in range(1, 17)]
    # every check the two packs call is registered by the syntax and integrity check modules
    reg = registry()
    for name in PACKS:
        text = (RULES_DIR / name).read_text(encoding="utf-8")
        load_rules([RuleSource(name=name, text=text, builtin=True)], reg)
    assert {"bibtex", "identifiers", "common", "facts"} >= {n.split(".")[0] for n in _called_checks()}


def _called_checks() -> set[str]:
    from citeproof.model.rules import Check, iter_condition_nodes

    out: set[str] = set()
    for r in rule_set().rules:
        for tree in (r.preconditions, r.conditions):
            if tree is not None:
                out |= {n.check.name for n in iter_condition_nodes(tree) if isinstance(n, Check)}
    return out


def test_results_are_deterministic() -> None:
    text = (FIXTURES / "dirty.bib").read_text(encoding="utf-8")
    first = run(subjects(records(text)))
    second = run(subjects(records(text)))
    assert [i.model_dump(mode="json") for i in first.issues] == [
        i.model_dump(mode="json") for i in second.issues
    ]


def test_biblatex_source_format_is_evaluated_by_the_biblatex_formats() -> None:
    text = "@article{a, author = {A}, title = {T}, journaltitle = {J}, date = {2020-04}}"
    res = run_bib(text, context=BIBLATEX, a={"source_format": RecordSourceFormat.BIBLATEX_ENTRY})
    assert issues(res, "CP-SYN-004") == []
    assert counts(res, "CP-SYN-004")["passed"] == 1
