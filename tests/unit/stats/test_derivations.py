"""Shared derivations (docs/STATISTICS.md sections 2 and 3) and applicability edge cases."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.normalize.venues import VenueIndex, parse_aliases
from citeproof.core.stats.compute import (
    build_populations,
    citation_data_available,
    counted_occurrences,
    family_key,
    fold,
    has_doi,
    initials,
    match_person,
    presence,
    projection,
    self_citation,
    venue_bucket,
)
from citeproof.errors import InternalError
from citeproof.model.base import sha256_hex
from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    Confidence,
    Population,
    ProvenanceKind,
    RecordSourceFormat,
    RenderStatus,
    Severity,
    TriState,
    Verdict,
)
from citeproof.model.fields import FieldValue, Provenance, Uncertainty
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import AnalysisResult
from citeproof.model.metrics import MetricDefinition
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from tests.unit.stats import helpers as h
from tests.unit.stats.helpers import E, U, summary, value

PDF_ARTIFACT = sha256_hex(b"stats-test paper.pdf")
BBL_ARTIFACT = sha256_hex(b"stats-test paper.bbl")

SMALL = r"""
@article{doe20, author = {Doe, Jane}, title = {One}, journal = {Nature}, year = {2020}, doi = {10.5555/one}}
@article{roe21, author = {Roe, Richard}, title = {Two}, journal = {Science}, year = {2021}}
@misc{web, title = {Three}, url = {https://doi.org/10.5555/three}}
"""


def changed(record: BibRecord, **changes: Any) -> BibRecord:
    return BibRecord.model_validate({**dict(record), **changes})


def unknown_field(name: str, value: str | None) -> FieldValue:
    return FieldValue(
        name=name,
        raw=value,
        value=value,
        provenance=Provenance(kind=ProvenanceKind.EXTRACTED),
        uncertainty=Uncertainty(confidence=Confidence.UNKNOWN, reasons=("field_boundary_ambiguous",)),
    )


def pdf_record(ordinal: int, artifact: str = PDF_ARTIFACT, **extra: Any) -> BibRecord:
    fields = extra.pop("fields", {})
    return BibRecord(
        record_id=f"{artifact[:16]}:{ordinal}",
        artifact_id=artifact,
        ordinal=ordinal,
        source_format=RecordSourceFormat.PDF_REFERENCE,
        label=f"[{ordinal + 1}]",
        logical_key=f"label:[{ordinal + 1}]",
        entry_type=extra.pop("entry_type", "article"),
        original_entry_type="",
        fields=fields,
        raw_text=f"[{ordinal + 1}] reference",
        location=SourceLocation(artifact_id=artifact, path="paper.pdf", pdf_page=9),
        **extra,
    )


# =============================================================================== projection (2.1)
def test_projection_follows_chains_and_keeps_ambiguous_records() -> None:
    bib = h.records(SMALL)
    bbl = pdf_record(0, BBL_ARTIFACT)
    pdf = pdf_record(0)
    lone = pdf_record(1)
    ambiguous = pdf_record(2)
    links = [
        h.link(bib[0], bbl),
        h.link(bbl, pdf),
        h.link(bib[0], ambiguous),
        h.link(bib[1], ambiguous),
    ]
    pi = projection([*bib, bbl, pdf, lone, ambiguous], links)
    assert pi[pdf.record_id] == bib[0].record_id  # PDF -> .bbl -> .bib
    assert pi[bbl.record_id] == bib[0].record_id
    assert pi[lone.record_id] == lone.record_id
    assert pi[ambiguous.record_id] == ambiguous.record_id
    assert all(pi[r.record_id] == r.record_id for r in bib)


def test_projection_of_a_reference_linked_to_an_entry_and_to_its_rendering() -> None:
    # a PDF reference aligned both to a .bib entry and to that entry's .bbl item renders the
    # entry; linked to a .bbl item of another entry it stays ambiguous
    bib = h.records(SMALL)
    bbl0 = pdf_record(0, BBL_ARTIFACT)
    bbl1 = pdf_record(1, BBL_ARTIFACT)
    both, split = pdf_record(0), pdf_record(1)
    links = [
        h.link(bib[0], bbl0),
        h.link(bib[1], bbl1),
        h.link(bib[0], both),
        h.link(bbl0, both),
        h.link(bib[0], split),
        h.link(bbl1, split),
    ]
    pi = projection([*bib, bbl0, bbl1, both, split], links)
    assert pi[both.record_id] == bib[0].record_id
    assert pi[split.record_id] == split.record_id


def test_projection_cycle_is_an_internal_error() -> None:
    a, b = pdf_record(0), pdf_record(1)
    with pytest.raises(InternalError, match="cycle"):
        projection([a, b], [h.link(a, b), h.link(b, a)])


def test_rendered_records_are_not_original_entries_and_their_citations_count() -> None:
    bib = h.records(SMALL)
    aligned, unaligned = pdf_record(0), pdf_record(1, fields={})
    occ = h.cite(0, [aligned], via=CitationVia.PDF_TEXT, command=None, keys=[])
    result = AnalysisResult.canonical(
        records=[*bib, aligned, unaligned],
        record_links=[h.link(bib[0], aligned)],
        citations=[occ],
    )
    pops = build_populations(result)
    assert {s.record.record_id for s in pops.entries} == {*(r.record_id for r in bib), unaligned.record_id}
    m = h.compute(result).metrics
    assert value(m, "bibliography_size").numerator == 4
    assert value(m, "citation_frequency").breakdown == {"0": 3, "1": 1}


def test_groups_projecting_to_one_entry_are_ignored() -> None:
    bib = h.records(SMALL)
    p0, p1 = pdf_record(0), pdf_record(1)
    group = h.group("probable", [p0, p1], p0)
    result = AnalysisResult.canonical(
        records=[*bib, p0, p1],
        record_links=[h.link(bib[0], p0), h.link(bib[0], p1)],
        duplicate_groups=[group],
    )
    m = h.compute(result).metrics
    assert value(m, "duplicate_groups").numerator == 0
    assert value(m, "unique_publications", U).numerator == 3


def test_unique_publications_use_the_canonical_record() -> None:
    bib = h.records(SMALL)
    result = AnalysisResult.canonical(
        records=bib, duplicate_groups=[h.group("confirmed", [bib[0], bib[1]], bib[1])]
    )
    m = h.compute(result).metrics
    assert value(m, "year_distribution", U).breakdown == {"2021": 1}
    assert value(m, "duplicate_groups", E, "confirmed").numerator == 1
    assert not [x for x in m if x.key == "duplicate_groups" and x.stratum == "probable"]


# =============================================================================== names (3.2, 3.3)
@pytest.mark.parametrize(
    ("text", "expected"),
    [("Müller", "muller"), ("van Beethoven", "vanbeethoven"), ("O'Neil", "oneil"), ("王 小明", "王小明"),
     ("ﬁsh", "fish"), ("Ödön-Ágnes", "odonagnes")],
)  # fmt: skip
def test_fold(text: str, expected: str) -> None:
    assert fold(text) == expected


@pytest.mark.parametrize(
    ("given", "expected"),
    [("Jean-Pierre", "jp"), ("J.-P.", "jp"), ("Jane M.", "jm"), (None, ""), ("Émile", "e")],
)
def test_initials(given: str | None, expected: str) -> None:
    assert initials(h.person("Doe", given)) == expected


def test_family_key_includes_particles_and_literals() -> None:
    assert family_key(h.person("Beethoven", "Ludwig", von="van")) == "vanbeethoven"
    assert (
        family_key(Person(raw="{ATLAS Collaboration}", literal="ATLAS Collaboration")) == "atlascollaboration"
    )
    assert family_key(Person(raw="others", is_others=True)) == ""


@pytest.mark.parametrize(
    ("a", "m", "expected"),
    [
        (h.person("Doe", "J.", orcid="0000-0002-1825-0097"), h.person("Roe", "R.", orcid="0000-0002-1825-0097"),
         TriState.TRUE),  # M1 decisive even when the names differ
        (h.person("Doe", "Jane", orcid="0000-0002-1825-0097"), h.person("Doe", "Jane", orcid="0000-0001-5109-3700"),
         TriState.FALSE),  # M1 decisive both ways
        (h.person("Doe", "Jane"), h.person("Roe", "Jane"), TriState.FALSE),  # M2
        (h.person("Doe", "J."), h.person("Doe", "Jane Mary"), TriState.TRUE),  # M3 prefix
        (h.person("Doe", "J. M."), h.person("Doe", "J. K."), TriState.FALSE),  # M3 conflict
        (Person(raw="{WHO}", literal="WHO"), Person(raw="{WHO}", literal="WHO"), TriState.TRUE),  # M4
        (h.person("Doe"), h.person("Doe", "Jane"), TriState.UNKNOWN),  # M5
    ],
)  # fmt: skip
def test_match_person_rules(a: Person, m: Person, expected: TriState) -> None:
    assert match_person(a, m) is expected


def _rec(**changes: Any) -> BibRecord:
    return changed(h.records(SMALL)[0], **changes)


def test_self_citation_decision_order() -> None:
    me = (h.person("Doe", "Jane"),)
    others = Person(raw="others", is_others=True)
    assert self_citation(_rec(authors=(h.person("Doe", "J."),)), me) is TriState.TRUE
    assert self_citation(_rec(authors=(h.person("Doe", "J."), others)), me) is TriState.TRUE
    assert self_citation(_rec(authors=(h.person("Poe", "A."), others)), me) is TriState.UNKNOWN
    assert self_citation(_rec(authors=(h.person("Poe", "A."),)), me) is TriState.FALSE
    low = {"authors": Uncertainty(confidence=Confidence.LOW, reasons=("name_split_ambiguous",))}
    assert (
        self_citation(_rec(authors=(h.person("Doe", "Jane"),), view_uncertainty=low), me) is TriState.UNKNOWN
    )
    assert self_citation(_rec(authors=(), editors=(h.person("Doe", "Jane"),)), me) is TriState.TRUE
    assert self_citation(_rec(authors=(), editors=()), me) is TriState.UNKNOWN
    unparsed = {"authors": Uncertainty(confidence=Confidence.UNKNOWN, reasons=("name_split_ambiguous",))}
    assert (
        self_citation(_rec(authors=(), editors=(h.person("Doe", "Jane"),), view_uncertainty=unparsed), me)
        is TriState.UNKNOWN
    )


# =============================================================================== citations (3.1)
def test_counting_source_order_and_nocite() -> None:
    bib = h.records(SMALL)
    cites = [
        h.cite(0, [bib[0]], via=CitationVia.AUX, command=None),
        h.cite(1, [bib[0]], via=CitationVia.HYPERREF_LINK, command=None),
        h.cite(2, [bib[1]], via=CitationVia.HYPERREF_LINK, command=None),
    ]
    source, counted = counted_occurrences(cites)
    assert source is CitationVia.HYPERREF_LINK and len(counted) == 2
    tex = [h.cite(3, [bib[0]], command="NoCite"), h.cite(4, [bib[1]], command="citet"), *cites]
    source, counted = counted_occurrences(tex)
    assert source is CitationVia.LATEX_COMMAND and [c.command for c in counted] == ["citet"]
    assert counted_occurrences([]) == (None, ())


def test_citation_data_availability() -> None:
    assert citation_data_available(h.artifacts(), ())
    assert not citation_data_available(h.artifacts(manuscript=False), ())
    assert citation_data_available((), [h.cite(0, [])])
    assert not citation_data_available((), ())


def test_without_citation_data_citation_metrics_are_not_applicable() -> None:
    result = AnalysisResult.canonical(records=h.records(SMALL))
    out = h.compute(result, arts=h.artifacts(manuscript=False))
    assert "citation_occurrence_count" not in h.keys_of(out.metrics)
    assert summary(value(out.metrics, "cited_entry_ratio")) == (0, 0, None, 0, 3)
    assert summary(value(out.metrics, "citation_frequency", U)) == (0, 0, None, 0, 3)
    codes = {(d.code, tuple(sorted(d.args.items()))) for d in out.diagnostics}
    assert ("stats.no_citation_data", (("metric", "citation_occurrence_count"),)) in codes


def test_a_manuscript_without_citations_is_a_valid_fact() -> None:
    result = AnalysisResult.canonical(records=h.records(SMALL))
    m = h.compute(result).metrics
    assert value(m, "citation_occurrence_count").value == "0"
    assert summary(value(m, "cited_entry_ratio")) == (0, 3, "0.000000", 0, 0)
    assert value(m, "citation_frequency").breakdown == {"0": 3}


# =============================================================================== applicability
def test_self_citation_without_manuscript_authors() -> None:
    out = h.compute(AnalysisResult.canonical(records=h.records(SMALL)))
    assert summary(value(out.metrics, "self_citation_ratio")) == (0, 0, None, 0, 3)
    assert summary(value(out.metrics, "self_citation_ratio", U)) == (0, 0, None, 0, 3)
    assert "stats.manuscript_authors_unknown" in {d.code for d in out.diagnostics}
    with_others_only = h.compute(
        AnalysisResult.canonical(records=h.records(SMALL)), authors=[Person(raw="others", is_others=True)]
    )
    assert value(with_others_only.metrics, "self_citation_ratio").denominator == 0


def test_style_metrics_without_a_style() -> None:
    out = h.compute(AnalysisResult.canonical(records=h.records(SMALL)))
    assert "style_violation_count" not in h.keys_of(out.metrics)
    assert summary(value(out.metrics, "style_violation_rate")) == (0, 0, None, 0, 3)
    assert "stats.style_not_evaluated" in {d.code for d in out.diagnostics}


def test_style_metrics_with_an_unavailable_engine() -> None:
    bib = h.records(SMALL)
    result = AnalysisResult.canonical(
        records=bib,
        renders=[h.render_result(RenderStatus.UNAVAILABLE)],
        issues=[h.issue("CP-STYLE-004", None)],
        rule_applicability=[h.applicability("CP-STYLE-001", not_evaluable=3)],
    )
    out = h.compute(result, style_rules={"CP-STYLE-001": "entry", "CP-STYLE-004": "document"})
    assert "style_violation_count" not in h.keys_of(out.metrics)
    assert [summary(x) for x in out.metrics if x.key == "style_violation_rate"] == [(0, 0, None, 3, 0)]


def test_style_issues_with_severity_off_are_not_open() -> None:
    bib = h.records(SMALL)
    result = AnalysisResult.canonical(
        records=bib,
        renders=[h.render_result()],
        issues=[
            h.issue("CP-STYLE-001", bib[0]),
            h.issue("CP-STYLE-001", bib[1], baseline=BaselineState.ABSENT, severity=Severity.OFF),
        ],
        rule_applicability=[h.applicability("CP-STYLE-001", passed=1, findings=2)],
    )
    m = h.compute(result, style_rules={"CP-STYLE-001": "entry"}).metrics
    assert value(m, "style_violation_count", E, "CP-STYLE-001").numerator == 1
    assert summary(value(m, "style_violation_rate", E, "CP-STYLE-001")) == (2, 3, "0.666667", 0, 0)


def test_duplicates_not_run_is_reported() -> None:
    out = h.compute(AnalysisResult.canonical(records=h.records(SMALL)), duplicates_run=False)
    assert value(out.metrics, "unique_publications", U).numerator == 3
    assert "stats.duplicates_not_run" in {d.code for d in out.diagnostics}


def test_missing_verification_results_are_not_applicable() -> None:
    bib = h.records(SMALL)
    result = AnalysisResult.canonical(records=bib, verifications=[h.verification(bib[0], Verdict.VERIFIED)])
    m = h.compute(result).metrics
    assert summary(value(m, "verdict_distribution")) == (1, 1, None, 0, 2)
    assert summary(value(m, "verified_ratio")) == (1, 1, "1.000000", 0, 2)
    assert value(m, "retraction_status_distribution").breakdown == {"not_checked": 1}
    assert not [x for x in m if x.key == "provider_outcome_distribution"]


# =============================================================================== presence (2.5, 3.6)
def test_presence_predicate() -> None:
    present = h.records(SMALL)[0].fields["title"]
    assert presence(present) == "present"
    assert presence(None) == "absent"
    assert presence(unknown_field("title", "x")) == "undetermined"
    blank = FieldValue(name="title", raw="  ", value="  ", provenance=Provenance(kind=ProvenanceKind.INPUT))
    assert presence(blank) == "absent"
    macro = FieldValue(
        name="title", raw="undefmacro", value=None, provenance=Provenance(kind=ProvenanceKind.INPUT)
    )
    assert presence(macro) == "undetermined"


def test_has_doi_only_from_a_valid_doi_field() -> None:
    bib = h.records(SMALL)
    assert has_doi(bib[0].effective_fields())
    assert not has_doi(bib[2].effective_fields())  # DOI only inside url
    assert not has_doi(
        {
            "doi": FieldValue(
                name="doi", raw="10.5555", value="10.5555", provenance=Provenance(kind=ProvenanceKind.INPUT)
            )
        }
    )


def test_undetermined_values_are_unknown_not_zero() -> None:
    bib = h.records(SMALL)
    doe = changed(bib[0], fields={**bib[0].fields, "doi": unknown_field("doi", "10.5555/one")})
    roe = changed(bib[1], fields={**bib[1].fields, "journal": unknown_field("journal", "Science")})
    result = AnalysisResult.canonical(records=[doe, roe, bib[2]])
    m = h.compute(result).metrics
    assert summary(value(m, "doi_coverage")) == (0, 1, "0.000000", 1, 1)
    assert summary(value(m, "field_completeness")) == (7, 7, "1.000000", 1, 1)
    assert summary(value(m, "field_completeness", E, "article/journal")) == (1, 1, "1.000000", 1, 0)
    assert summary(value(m, "entry_completeness")) == (1, 1, "1.000000", 1, 1)
    assert summary(value(m, "venue_distribution")) == (1, 1, None, 1, 1)


def test_undetermined_entry_type_is_unknown() -> None:
    unknown_type = {"entry_type": Uncertainty(confidence=Confidence.UNKNOWN, reasons=("type_unknown",))}
    ref = pdf_record(0, fields={"title": unknown_field("title", "T")}, view_uncertainty=unknown_type)
    result = AnalysisResult.canonical(records=[ref])
    m = h.compute(result).metrics
    for key in ("type_distribution", "venue_distribution", "doi_coverage", "entry_completeness"):
        assert value(m, key).excluded_unknown == 1, key
    assert summary(value(m, "field_completeness")) == (0, 0, None, 1, 0)
    assert value(m, "year_distribution").excluded_unknown == 1


def test_biber_backend_uses_the_biblatex_table() -> None:
    bib = h.records(
        "@article{k, author = {Doe, Jane}, title = {T}, journaltitle = {Nature}, date = {2020-01}}\n"
    )
    result = AnalysisResult.canonical(records=bib)
    biber = h.compute(result, backend="biber").metrics
    assert summary(value(biber, "field_completeness")) == (4, 4, "1.000000", 0, 0)
    assert value(biber, "field_completeness", E, "article/journaltitle|journal").numerator == 1
    assert value(biber, "field_completeness", E, "article/date|year").numerator == 1
    bibtex = h.compute(result, backend="bibtex").metrics
    assert summary(value(bibtex, "field_completeness")) == (2, 4, "0.500000", 0, 0)


# =============================================================================== venues (3.4)
def test_venue_bucket_abbreviations() -> None:
    index = VenueIndex.build(
        parse_aliases(
            '[[venue]]\nnames = ["Journal of Testing", "J. Test."]\n'
            '[[venue]]\nnames = ["Testing", "Test"]\n'
            '[[venue]]\nnames = ["Journal of Tests", "Testing"]\n',
            "aliases.toml",
        )
    )
    assert venue_bucket("J. Test.", index) == "journal of testing"
    assert venue_bucket("J. Test.", None) == "j test"
    assert venue_bucket("Testing", index) == "testing"
    assert venue_bucket("Unlisted Venue", index) == "unlisted venue"


def test_eprint_venues() -> None:
    bib = h.records(
        "@misc{a, title = {A}, archiveprefix = {arXiv}, eprint = {2101.00001}}\n"
        "@misc{b, title = {B}, eprint = {2101.00002}, eprinttype = {bioRxiv}}\n"
        "@misc{c, title = {C}, howpublished = {Web}}\n"
        "@misc{d, title = {D}, journal = {Nature}}\n"
    )
    m = h.compute(AnalysisResult.canonical(records=bib)).metrics
    v = value(m, "venue_distribution")
    assert v.breakdown == {"eprint:arxiv": 1, "eprint:biorxiv": 1}
    assert v.not_applicable == 2


# =============================================================================== guards
def test_unknown_metric_or_population_is_an_internal_error() -> None:
    base = next(d for d in h.definitions() if d.key == "bibliography_size")
    data = base.model_dump(by_alias=True)
    with pytest.raises(InternalError, match="no computation"):
        h.compute(
            AnalysisResult.canonical(records=()), defs=[MetricDefinition.model_validate({**data, "key": "x"})]
        )
    wrong = MetricDefinition.model_validate({**data, "populations": [Population.UNIQUE_PUBLICATIONS]})
    with pytest.raises(InternalError, match="does not support"):
        h.compute(AnalysisResult.canonical(records=()), defs=[wrong])


def test_empty_bibliography() -> None:
    m = h.compute(AnalysisResult.canonical(records=()), arts=()).metrics
    assert value(m, "bibliography_size").value == "0"
    assert summary(value(m, "duplicate_rate")) == (0, 0, None, 0, 0)
    assert summary(value(m, "doi_coverage", U)) == (0, 0, None, 0, 0)
