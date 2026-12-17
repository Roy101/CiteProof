"""CP-META-001..015 end to end with the packaged ``metadata-accuracy.yaml``.

Each rule has a positive and a negative fixture built through the production chain (real
reader, records normalizer, :func:`evidence_view`, :func:`entry_facts`, engine). Every rule
is also run with an unreachable provider: it must be *not evaluable* (or not applicable),
never a finding and never a pass.
"""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.context import provider_facts
from citeproof.core.rules.engine import EntrySubject
from citeproof.model.enums import (
    CorrectionMode,
    MatchDecision,
    Outcome,
    Severity,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.rules_context import ProviderFacts
from tests.unit.rulepack_metadata_status.helpers import (
    counts,
    ctx,
    issues,
    record,
    rule_set,
    run,
    run_scenario,
    scenario,
    subject,
)

META_IDS = tuple(f"CP-META-{n:03d}" for n in range(1, 16))

BASE_FIELDS: dict[str, str] = {
    "author": "Smith, John and Doe, Jane",
    "title": "A Study of Things",
    "journal": "Journal of Testing Science",
    "year": "2020",
    "volume": "6",
    "number": "2",
    "pages": "1--10",
    "publisher": "Elsevier",
    "doi": "10.1000/xyz",
}


def entry(type_: str = "article", **changes: str | None) -> str:
    """A ``.bib`` entry: the base fields with ``changes`` applied (``None`` removes a field)."""
    fields = dict(BASE_FIELDS)
    for name, value in changes.items():
        if value is None:
            fields.pop(name, None)
        else:
            fields[name] = value
    body = ",\n  ".join(
        f"{k} = {v}" if v.isdigit() and k == "year" else f"{k} = {{{v}}}" for k, v in fields.items()
    )
    return f"@{type_}{{smith2020,\n  {body}\n}}\n"


def crossref(**changes: Any) -> Any:
    kw: dict[str, Any] = {
        "title": "A Study of Things",
        "authors": "John Smith;Jane Doe",
        "year": 2020,
        "container": "Journal of Testing Science",
        "short_containers": ("J. Test. Sci.",),
        "volume": "6",
        "issue": "2",
        "pages": "1-10",
        "publisher": "Elsevier BV",
        "kind": WorkKind.JOURNAL_ARTICLE,
    }
    kw.update(changes)
    return record("crossref", **kw)


def run_case(bib: str, rec: Any = None, verdict: Verdict = Verdict.METADATA_MISMATCH, **kw: Any) -> Any:
    return run_scenario(scenario(bib, rec if rec is not None else crossref(), verdict=verdict), **kw)


# --------------------------------------------------------------------------- baseline
def test_agreeing_entry_has_no_metadata_findings() -> None:
    res = run_case(entry(), verdict=Verdict.VERIFIED)
    assert [i.rule_id for i in res.issues] == []
    for rule_id in META_IDS:
        c = counts(res, rule_id)
        assert c["findings"] == 0 and c["not_evaluable"] == 0, rule_id
        assert c["unknown"] == 0, rule_id


def test_cosmetic_differences_are_not_findings() -> None:
    bib = entry(
        title=r"A {S}tudy of {Things}.",
        author=r"Smith, J. and Do{\'e}, Jane",
        volume="06",
        number="02",
        pages="pp. 1\u201310",
        publisher="Elsevier B.V.",
    )
    res = run_case(bib, verdict=Verdict.VERIFIED)
    assert [i.rule_id for i in res.issues] == []


# --------------------------------------------------------------------------- one rule at a time
# rule id -> (positive bib, positive record, negative bib, negative record, expected (field, expected))
CASES: dict[str, tuple[str, Any, str, Any, tuple[str | None, str | None]]] = {
    "CP-META-002": (
        entry(title="A Study of Other Things"),
        None,
        entry(title="A study of THINGS"),
        None,
        ("title", "A Study of Things"),
    ),
    "CP-META-003": (
        entry(author="Smith, John and Roe, Jane"),
        None,
        entry(author="Smith, J. and Doe, J."),
        None,
        ("author", "Doe"),
    ),
    "CP-META-004": (entry(year="2019"), None, entry(), None, ("year", "2020")),
    "CP-META-005": (
        entry(journal="J. Test. Sci."),
        None,
        entry(),
        None,
        ("journal", "Journal of Testing Science"),
    ),
    "CP-META-006": (entry(volume="7"), None, entry(volume="006"), None, ("volume", "6")),
    "CP-META-007": (entry(doi=None), None, entry(), None, ("doi", "10.1000/xyz")),
    "CP-META-008": (
        entry("misc", journal=None, howpublished="Online"),
        None,
        entry(),
        None,
        ("@type", None),
    ),
    "CP-META-010": (
        entry(journal="Journal of Other Studies"),
        None,
        entry(journal="J. Test. Sci."),
        None,
        ("journal", "Journal of Testing Science"),
    ),
    "CP-META-011": (
        entry("inproceedings", journal=None, booktitle="Proc. Workshop on Gardening"),
        crossref(container="International Conference on Software Testing", kind=WorkKind.PROCEEDINGS_ARTICLE),
        entry("inproceedings", journal=None, booktitle="Proceedings of the Conference on Software Testing"),
        crossref(container="International Conference on Software Testing", kind=WorkKind.PROCEEDINGS_ARTICLE),
        ("booktitle", "International Conference on Software Testing"),
    ),
    "CP-META-012": (entry(number="3"), None, entry(number="2"), None, ("number", "2")),
    "CP-META-013": (entry(pages="1--11"), None, entry(pages="1\u201310"), None, ("pages", "1-10")),
    "CP-META-014": (
        entry(author="Smith, John and Doe, Jane and Roe, Richard"),
        None,
        entry(author="Smith, John and others"),
        None,
        ("author", "2"),
    ),
    "CP-META-015": (entry(publisher="Springer"), None, entry(), None, ("publisher", "Elsevier BV")),
}


@pytest.mark.parametrize("rule_id", sorted(CASES))
def test_rule_positive_and_negative(rule_id: str) -> None:
    pos_bib, pos_rec, neg_bib, neg_rec, (field, expected) = CASES[rule_id]
    pos = run_case(pos_bib, pos_rec)
    found = issues(pos, rule_id)
    assert len(found) == 1, [i.message for i in pos.issues]
    (issue,) = found
    assert issue.key == "smith2020"
    assert issue.field == field
    assert issue.expected == expected
    assert issue.evidence, "a metadata finding must cite the record's evidence"
    assert all(ref.provider == "crossref" for ref in issue.evidence)
    neg = run_case(neg_bib, neg_rec)
    assert issues(neg, rule_id) == []
    assert counts(neg, rule_id)["passed"] == 1


def test_missing_volume_issue_and_pages_count() -> None:
    res = run_case(entry(volume=None, number=None, pages=None))
    assert {(i.rule_id, i.field, i.expected) for i in res.issues if i.rule_id != "CP-META-001"} == {
        ("CP-META-006", "volume", "6"),
        ("CP-META-012", "number", "2"),
        ("CP-META-013", "pages", "1-10"),
    }


def test_missing_title_is_not_a_title_difference() -> None:
    # without missing_counts an absent field is not applicable (precondition), never a finding
    res = run_case(entry(title=None))
    assert issues(res, "CP-META-002") == []
    assert counts(res, "CP-META-002")["not_applicable"] == 1


def test_author_mismatch_reports_each_author() -> None:
    res = run_case(entry(author="Doe, Jane and Smith, John"))  # reordered
    found = issues(res, "CP-META-003")
    assert sorted(i.message for i in found) == [
        "Author 'Doe' of 'smith2020' does not agree with crossref.",
        "Author 'Smith' of 'smith2020' does not agree with crossref.",
    ]
    assert sorted((i.original, i.expected) for i in found) == [("Doe", "Smith"), ("Smith", "Doe")]
    assert len({i.fingerprints.identity for i in found}) == 2
    assert issues(res, "CP-META-014") == []  # same count


def test_author_count_message_and_truncation() -> None:
    res = run_case(entry(author="Smith, John and Doe, Jane and Roe, Richard"))
    (issue,) = issues(res, "CP-META-014")
    assert issue.message == "'smith2020' lists 3 author(s); crossref lists 2."
    # an explicit truncation that still lists too many authors is a finding
    res = run_case(entry(author="Smith, John and Doe, Jane and Roe, Richard and others"))
    assert len(issues(res, "CP-META-014")) == 1


def test_messages() -> None:
    res = run_case(entry(year="2019", journal="J. Test. Sci.", volume="7", publisher="Springer"))
    by_id = {i.rule_id: i.message for i in res.issues}
    assert by_id["CP-META-001"] == (
        "'smith2020' was identified, but identity-relevant metadata differs from the registry record."
    )
    assert by_id["CP-META-004"] == "year 2019 of 'smith2020' differs from crossref (2020)."
    assert by_id["CP-META-005"] == (
        "Venue of 'smith2020' is written as '{J. Test. Sci.}'; the registry form is 'Journal of Testing Science'."
    )
    assert by_id["CP-META-006"] == "volume of 'smith2020' is '{7}'; crossref has '6'."
    assert by_id["CP-META-015"] == "publisher of 'smith2020' is '{Springer}'; crossref has 'Elsevier BV'."
    res = run_case(entry("misc", journal=None, howpublished="Online"))
    (issue,) = issues(res, "CP-META-008")
    assert issue.message == "@misc 'smith2020' is a journal article according to crossref."


def test_metadata_mismatch_rule_reads_only_the_verdict() -> None:
    pos = run_case(entry(), verdict=Verdict.METADATA_MISMATCH)
    (issue,) = issues(pos, "CP-META-001")
    assert issue.severity is Severity.WARNING and issue.evidence
    neg = run_case(entry(), verdict=Verdict.VERIFIED)
    assert issues(neg, "CP-META-001") == [] and counts(neg, "CP-META-001")["passed"] == 1
    # no verification result at all: unknown, never a silent pass
    s = scenario(entry(), crossref())
    bare = subject(s).facts.model_copy(update={"verdict": None})
    res = run([EntrySubject(record_id=s.record.record_id, facts=bare)])
    assert counts(res, "CP-META-001")["unknown"] == 1


def test_year_after_reference_date_uses_the_run_date_only() -> None:
    res = run_case(entry(year="2027"), crossref(year=2027), context=ctx(as_of_year=2026))
    (issue,) = issues(res, "CP-META-009")
    assert issue.message == "year 2027 of 'smith2020' is later than the reference date of this run."
    assert (
        issues(run_case(entry(year="2027"), crossref(year=2027), context=ctx(as_of_year=2027)), "CP-META-009")
        == []
    )
    assert issues(run_case(entry(year="2026"), crossref(year=2026)), "CP-META-009") == []


def test_comparisons_need_a_match() -> None:
    s = scenario(
        entry(title="Something Else Entirely", year="1999"),
        crossref(),
        verdict=Verdict.UNVERIFIED,
        decision=MatchDecision.POSSIBLE,
    )
    res = run_scenario(s)
    for rule_id in ("CP-META-002", "CP-META-003", "CP-META-004", "CP-META-010"):
        assert issues(res, rule_id) == []
        assert counts(res, rule_id)["not_applicable"] == 1


# --------------------------------------------------------------------------- unreachable providers
#: Rules that compare with a record, and the ProviderFacts attributes they need.
EVIDENCE_RULES: dict[str, tuple[str, ...]] = {
    "CP-META-002": ("title",),
    "CP-META-003": ("author_families",),
    "CP-META-004": ("year",),
    "CP-META-005": ("container_title",),
    "CP-META-006": ("volume",),
    "CP-META-007": ("doi",),
    "CP-META-008": ("work_kind",),
    "CP-META-010": ("container_title",),
    "CP-META-011": ("container_title",),
    "CP-META-012": ("issue",),
    "CP-META-013": ("pages",),
    "CP-META-014": ("author_families",),
    "CP-META-015": ("publisher",),
}


def _full_facts(rec: Any) -> ProviderFacts:
    return provider_facts(rec, MatchDecision.MATCH)


@pytest.mark.parametrize("rule_id", sorted(EVIDENCE_RULES))
def test_unavailable_provider_makes_rule_not_evaluable(rule_id: str) -> None:
    pos_bib, pos_rec, _, _, _ = CASES[rule_id]
    rec = pos_rec if pos_rec is not None else crossref()
    s = scenario(pos_bib, rec)
    full = _full_facts(rec)
    # control: with the registry reachable the rule fires
    control = run([subject(s, evidence={"crossref": full, "best": full})])
    assert len(issues(control, rule_id)) == 1
    # the registry that carries the attribute is unreachable; the matched record of a second
    # source lacks it
    sparse = full.model_copy(update=dict.fromkeys(EVIDENCE_RULES[rule_id]))
    if "author_families" in EVIDENCE_RULES[rule_id]:
        sparse = sparse.model_copy(update={"author_families": ()})
    for reason in (UnavailableReason.RATE_LIMITED, UnavailableReason.SERVER_ERROR, UnavailableReason.TIMEOUT):
        evidence = {
            "crossref": ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=reason),
            "dblp": sparse.model_copy(update={"decision": None}),
            "best": sparse,
        }
        res = run([subject(s, evidence=evidence)])
        assert issues(res, rule_id) == []
        c = counts(res, rule_id)
        assert c["not_evaluable"] == 1 and c["passed"] == 0 and c["findings"] == 0, (rule_id, reason, c)


def test_no_provider_reachable_gives_no_metadata_finding() -> None:
    bib = entry(title="Other", author="Roe, Richard", year="2019", journal="Other Journal", volume="9")
    s = scenario(
        bib,
        None,
        verdict=Verdict.NOT_CHECKED,
        unavailable={"crossref": UnavailableReason.RATE_LIMITED, "openalex": UnavailableReason.SERVER_ERROR},
    )
    res = run_scenario(s)
    assert [i.rule_id for i in res.issues if i.rule_id.startswith("CP-META")] == []
    for rule_id in EVIDENCE_RULES:
        c = counts(res, rule_id)
        assert c["passed"] == 0 and c["findings"] == 0, (rule_id, c)
        assert c["not_applicable"] + c["not_evaluable"] == 1, (rule_id, c)
    # the verdict rule cannot see METADATA_MISMATCH: the verdict validator forbids it without a match
    assert counts(res, "CP-META-001")["findings"] == 0


def test_year_after_reference_date_does_not_depend_on_providers() -> None:
    # CP-META-009 reads only the entry and the run date: reachability changes nothing
    bib = entry(year="2027")
    reachable = run_case(bib, crossref(year=2027))
    unreachable = run_scenario(
        scenario(bib, None, verdict=Verdict.NOT_CHECKED, unavailable={"crossref": UnavailableReason.TIMEOUT})
    )
    assert [i.fingerprints for i in issues(reachable, "CP-META-009")] == [
        i.fingerprints for i in issues(unreachable, "CP-META-009")
    ]


def test_not_found_provider_does_not_satisfy_required_evidence() -> None:
    s = scenario(entry(volume="7"), crossref())
    full = _full_facts(crossref())
    sparse = full.model_copy(update={"volume": None})
    evidence = {"crossref": ProviderFacts(outcome=Outcome.NOT_FOUND), "dblp": sparse, "best": sparse}
    res = run([subject(s, evidence=evidence)])
    assert issues(res, "CP-META-006") == [] and counts(res, "CP-META-006")["not_evaluable"] == 1


# --------------------------------------------------------------------------- correction policies
def test_correction_policies() -> None:
    rules = {r.id: r for r in rule_set().rules if r.id.startswith("CP-META")}
    assert sorted(rules) == list(META_IDS)
    identity = {"doi", "title", "author", "year", "date", "@type", "eprint", "isbn", "pmid"}
    autofix = {rid for rid, r in rules.items() if r.correction_policy.mode is CorrectionMode.AUTOFIX}
    assert autofix == {"CP-META-006", "CP-META-012", "CP-META-013"}
    for rid in autofix:
        pol = rules[rid].correction_policy
        assert pol.field not in identity
        assert pol.basis == "identifier_lookup"
        assert pol.from_ref is not None and pol.from_ref.startswith("evidence.best.")
    for rid, r in rules.items():
        if r.correction_policy.field in identity:
            assert r.correction_policy.mode is not CorrectionMode.AUTOFIX, rid
        if rid not in ("CP-META-001", "CP-META-009"):
            assert r.required_evidence, f"{rid} compares with a record and must require evidence"
            assert all(req.source == "any" for req in r.required_evidence)


def test_issue_carries_the_correction_mode() -> None:
    res = run_case(entry(volume="7", title="Other Things Entirely"))
    (vol,) = issues(res, "CP-META-006")
    (title,) = issues(res, "CP-META-002")
    assert vol.correction_policy is CorrectionMode.AUTOFIX
    assert title.correction_policy is CorrectionMode.SUGGEST


def test_results_are_deterministic() -> None:
    bib = entry(author="Doe, Jane and Smith, John and Roe, R.", journal="J. Test. Sci.", pages="2--3")
    first = run_case(bib)
    second = run_case(bib)
    assert [i.model_dump() for i in first.issues] == [i.model_dump() for i in second.issues]


@pytest.mark.parametrize("verdict", [Verdict.AMBIGUOUS, Verdict.IDENTIFIER_CONFLICT])
def test_no_field_comparison_against_one_of_several_competing_works(verdict: Verdict) -> None:
    """Under AMBIGUOUS or IDENTIFIER_CONFLICT the best match is one of several works: no
    CP-META rule compares the entry with it or proposes its values (never substitute another
    publication), even when the entry agrees exactly with the other candidate."""
    from citeproof.core.rules.context import evidence_view
    from citeproof.model.verdict import VerificationResult
    from tests.unit.rulepack_metadata_status.helpers import (
        Scenario,
        bib_record,
        candidate,
        coverage,
        match_result,
    )

    rec = bib_record(
        "@article{k, title={A Study of Things}, author={Smith, John and Doe, Jane},"
        " journal={J. Things}, year={2019}, volume={3}}"
    )
    a = record(
        "crossref", doi="10.1000/aaa", year=2020, volume="7", container="J. Things", title="A Study of Things"
    )
    b = record(
        "openalex",
        doi="10.1000/bbb",
        year=2019,
        volume="3",
        container="J. Things",
        title="A Study of Things",
        record_id="W1",
    )
    ca, cb = candidate(rec, a), candidate(rec, b)
    result = VerificationResult(
        record_id=rec.record_id,
        verdict=verdict,
        policy_version="1",
        work_kind=WorkKind.JOURNAL_ARTICLE,
        coverage=(coverage("crossref", Outcome.FOUND), coverage("openalex", Outcome.FOUND)),
        best_match=match_result(rec, ca),
        alternatives=(match_result(rec, cb),),
    )
    view = evidence_view(result, (ca, cb))
    assert "best" not in view.facts and view.best_provider is None
    found = run_scenario(Scenario(rec, (ca, cb), result))
    assert not [i for i in found.issues if i.rule_id.startswith("CP-META-")]
    # the same evidence under a single-work verdict does compare (the rules are live)
    single = VerificationResult.model_validate({**result.model_dump(), "verdict": Verdict.METADATA_MISMATCH})
    compared = run_scenario(Scenario(rec, (ca, cb), single))
    assert {i.rule_id for i in compared.issues} >= {"CP-META-004", "CP-META-006"}


def test_arxiv_doi_is_proposed_only_for_a_preprint() -> None:
    """A registry that files a published paper under its arXiv DOI (OpenAlex does) must not
    make CP-META-007 propose that DOI for the proceedings or journal entry."""
    arxiv_doi = "10.48550/arxiv.1706.03762"
    published = run_scenario(
        scenario(
            entry(doi=None),
            crossref(doi=arxiv_doi),
            verdict=Verdict.VERIFIED,
            work_kind=WorkKind.PROCEEDINGS_ARTICLE,
        )
    )
    assert "CP-META-007" not in {i.rule_id for i in published.issues}
    preprint = run_scenario(
        scenario(
            entry(doi=None),
            crossref(doi=arxiv_doi, kind=WorkKind.PREPRINT),
            verdict=Verdict.VERIFIED,
            work_kind=WorkKind.PREPRINT,
        )
    )
    (issue,) = [i for i in preprint.issues if i.rule_id == "CP-META-007"]
    assert issue.expected == arxiv_doi


# --------------------------------------------------------------------------- series chapters
UNET_BOOKTITLE = "Medical Image Computing and Computer-Assisted Intervention -- MICCAI 2015"
LNCS = "Lecture Notes in Computer Science"


def _unet_entry(**changes: str | None) -> str:
    fields: dict[str, str | None] = {
        "journal": None,
        "booktitle": UNET_BOOKTITLE,
        "series": LNCS,
        "volume": "9351",
        "number": None,
        "pages": "234--241",
        "publisher": "Springer International Publishing",
    }
    fields.update(changes)
    return entry("incollection", **fields)


def _unet_record(container: str, **kw: Any) -> Any:
    return crossref(
        container=container,
        short_containers=(),
        volume="9351",
        issue=None,
        pages="234-241",
        publisher="Springer International Publishing",
        kind=WorkKind.BOOK_CHAPTER,
        **kw,
    )


def test_the_entrys_own_series_is_not_a_different_booktitle() -> None:
    """ronneberger2015doi (U-Net): a registry record whose container is the book series the
    entry names in ``series`` gave "booktitle ... crossref has 'Lecture Notes in Computer
    Science'" (CP-META-011) and a proposal to replace the booktitle by the series."""
    res = run_case(_unet_entry(), _unet_record(LNCS), verdict=Verdict.VERIFIED)
    assert issues(res, "CP-META-011") == [] and issues(res, "CP-META-005") == []
    # control: without the series field, the same container is still compared
    res = run_case(_unet_entry(series=None), _unet_record(LNCS), verdict=Verdict.VERIFIED)
    assert len(issues(res, "CP-META-011")) == 1


def _series_volume(volume: str, series: str) -> Any:
    # the Crossref mapping of a chapter whose container-title lists the series and the volume
    return crossref(
        container=volume,
        short_containers=(series,),
        volume="7700",
        issue=None,
        pages="234-241",
        publisher="Springer International Publishing",
        kind=WorkKind.BOOK_CHAPTER,
        flags=("crossref.series_container",),
    )


def test_a_booktitle_naming_the_series_of_a_series_volume_is_no_difference() -> None:
    """hinton2012practical (LNCS 7700): a booktitle that names the series, or the volume, of a
    chapter in a series volume is right; neither CP-META-011 nor an abbreviation claim."""
    flagged = _series_volume("Neural Networks: Tricks of the Trade", LNCS)
    for booktitle in (LNCS, "Neural Networks: Tricks of the Trade"):
        res = run_case(_unet_entry(booktitle=booktitle, series=None), flagged, verdict=Verdict.VERIFIED)
        assert issues(res, "CP-META-011") == [] and issues(res, "CP-META-005") == [], booktitle


def test_a_booktitle_naming_another_series_is_reported() -> None:
    """bugayenko2009nhux (validation, V-SWAP): the booktitle names another series ("Lecture
    Notes in Social Networks") than the record's (LNBIP), and not the volume either."""
    flagged = _series_volume(
        "Product-Focused Software Process Improvement", "Lecture Notes in Business Information Processing"
    )
    other = _unet_entry(booktitle="Lecture Notes in Social Networks", series=None)
    assert len(issues(run_case(other, flagged), "CP-META-011")) == 1
    res = run_case(
        _unet_entry(), _unet_record(UNET_BOOKTITLE.replace("--", "\u2013")), verdict=Verdict.VERIFIED
    )
    assert issues(res, "CP-META-011") == []


def test_a_collaboration_against_its_members_gives_no_author_findings() -> None:
    """ligo2016: 937 CP-META-003 warnings naming members absent from the entry, and CP-META-014
    "lists 1 author(s); crossref lists 1012", for a collaboration cited by its name."""
    bib = entry(author="{LIGO Scientific Collaboration and Virgo Collaboration}")
    members = crossref(authors="B. P. Abbott;R. Abbott;T. D. Abbott;M. R. Abernathy;F. Acernese")
    res = run_case(bib, members, verdict=Verdict.VERIFIED)
    assert issues(res, "CP-META-003") == [] and issues(res, "CP-META-014") == []
    # control: a person list against the same members is compared
    res = run_case(entry(author="Smith, John"), members, verdict=Verdict.VERIFIED)
    assert issues(res, "CP-META-003") and issues(res, "CP-META-014")


def test_the_print_year_of_an_article_published_online_earlier_is_right() -> None:
    """zhou2018 (NSR 5(1), 2018): Crossref issued 2017-08-25 (online), published-print 2018.
    Before: "year {2018} of 'zhou2018' differs from crossref (2017)" (CP-META-004)."""
    online_first = crossref(year=2017, year_set=(2017, 2018))
    assert issues(run_case(entry(year="2018"), online_first, verdict=Verdict.VERIFIED), "CP-META-004") == []
    # control: a year outside the record's years is reported, with the issued year proposed
    found = issues(run_case(entry(year="2016"), online_first), "CP-META-004")
    assert len(found) == 1 and "(2017)" in found[0].message


def test_an_aggregators_issue_alone_is_no_number_finding() -> None:
    """srivastava2014 (JMLR 15, number 56): OpenAlex gives issue "1" to a journal that numbers
    its articles. Before: "number of 'srivastava2014' is '56'; openalex has issue '1'"."""
    jmlr = record(
        "openalex", doi=None, container="Journal of Machine Learning Research", volume="15", issue="1"
    )
    s = scenario(entry(number="56", doi=None), jmlr, verdict=Verdict.VERIFIED)
    assert issues(run_scenario(s), "CP-META-012") == []
    # control: a registry's own issue is compared
    s = scenario(entry(number="56"), crossref(issue="1"), verdict=Verdict.VERIFIED)
    assert len(issues(run_scenario(s), "CP-META-012")) == 1
