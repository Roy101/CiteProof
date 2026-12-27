"""Fills and safe corrections (``corrections.fill@1``, VERIFICATION_PROTOCOL.md section 14.7).

One test per gate of :func:`fill_gate`, each wrong-value category measured on the development
replays as a regression case, the page-range conflict check (A1), the ``pages_form`` autofix gate
(A2), the venue split, field names (BibTeX and biblatex), escaping, ``safe`` and ``kind`` on the
planned corrections and their model invariants."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.corrections.planner import (
    FILL_GATES,
    FillContext,
    autofix_gate,
    fill_gate,
    is_fill,
    record_gate,
)
from citeproof.core.normalize.venues import PLATFORM_VENUE_FLAG, SERIES_CONTAINER_FLAG
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.enums import (
    ApprovalState,
    Confidence,
    CorrectionKind,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    RecordSourceFormat,
    RetractionStatus,
    RetrievalMode,
    Verdict,
    WorkKind,
)
from citeproof.model.fields import Uncertainty
from citeproof.model.identifiers import IdentifierSet
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord
from citeproof.model.rules import CorrectionPolicy
from citeproof.model.verdict import RetractionReport, VerificationResult
from tests.unit.corrections.helpers import (
    by_key,
    evidence,
    issue,
    looked_up,
    plan,
    provider_record,
    read,
    registry_diff,
    verification,
)

BIB = r"""@article{art,
  author  = {Doe, Jane},
  title   = {A paper},
  journal = {Journal of Tests},
  year    = {2020},
  doi     = {10.1000/x}
}

@article{novenue,
  author = {Doe, Jane},
  title  = {Another paper},
  year   = {2020},
  doi    = {10.1000/x}
}

@article{withissue,
  author  = {Doe, Jane},
  title   = {A paper},
  journal = {Journal of Tests},
  issue   = {3},
  pages   = {},
  year    = {2020},
  doi     = {10.1000/x}
}

@inproceedings{conf,
  author = {Doe, Jane},
  title  = {A talk},
  year   = {2020},
  doi    = {10.1000/x}
}

@misc{pre,
  author = {Doe, Jane},
  title  = {A preprint},
  year   = {2020},
  eprint = {2001.00001},
  archiveprefix = {arXiv}
}

@book{wholebook,
  author    = {Doe, Jane},
  title     = {A book},
  publisher = {Press},
  year      = {2020},
  doi       = {10.1000/x}
}

@article{child,
  author   = {Doe, Jane},
  title    = {Inherits},
  year     = {2020},
  doi      = {10.1000/x},
  crossref = {parent}
}

@article{xchild,
  author = {Doe, Jane},
  title  = {Inherits by xdata},
  year   = {2020},
  doi    = {10.1000/x},
  xdata  = {parent}
}

@proceedings{parent,
  title     = {Proceedings of Tests},
  booktitle = {Proceedings of Tests},
  pages     = {1--99},
  year      = {2020}
}
"""

ARTICLE = WorkKind.JOURNAL_ARTICLE


def records() -> dict[str, BibRecord]:
    return by_key(read(BIB))


def article_record(**values: Any) -> ProviderRecord:
    fields: dict[str, Any] = {
        "work_kind": ARTICLE,
        "identifiers": IdentifierSet(doi="10.1000/x"),
        "volume": "5",
        "issue": "2",
        "pages": "11-20",
        "container_title": "Journal of Tests",
    }
    fields.update(values)
    return provider_record(**fields)


def add(record: BibRecord, name: str, after: str, **kw: Any) -> FieldDiff:
    """A fill diff as the planner writes it (``after`` is the raw BibTeX value)."""
    kw.setdefault("op", DiffOp.ADD)
    return registry_diff(record, name, after, **kw)


def ctx(
    record: BibRecord,
    cluster: Sequence[ProviderRecord] = (),
    *,
    verdict: Verdict = Verdict.VERIFIED_WITH_CORRECTIONS,
    kind: WorkKind = ARTICLE,
    retrieval: RetrievalMode = RetrievalMode.IDENTIFIER_LOOKUP,
    **kw: Any,
) -> FillContext:
    cluster = tuple(cluster) or (article_record(),)
    # the gates read the verdict, the retraction status and the work kind only
    v = VerificationResult.model_construct(
        record_id=record.record_id,
        verdict=verdict,
        work_kind=kind,
        retraction=RetractionReport(status=RetractionStatus.NOT_CHECKED),
    )
    retrievals = {r.evidence.evidence_id: retrieval for r in cluster}
    return FillContext(record=record, verification=v, cluster=cluster, retrievals=retrievals, **kw)


# -- the gates, one by one -----------------------------------------------------------------------


def test_gate_names_are_the_documented_ones() -> None:
    assert FILL_GATES[0] == "verdict" and FILL_GATES[-1] == "unique"
    assert len(set(FILL_GATES)) == len(FILL_GATES)


@pytest.mark.parametrize(
    ("name", "after", "kind"),
    [("pages", "{11--20}", ARTICLE), ("volume", "{5}", ARTICLE), ("number", "{2}", ARTICLE)],
)
def test_a_missing_field_from_the_record_of_the_entrys_own_doi_is_safe(
    name: str, after: str, kind: WorkKind
) -> None:
    r = records()["novenue"]
    assert fill_gate(add(r, name, after), ctx(r, kind=kind)) is None


def test_a_venue_from_the_registry_of_record_is_safe() -> None:
    r = records()["novenue"]
    assert fill_gate(add(r, "journal", "{Journal of Tests}"), ctx(r)) is None


def test_an_arxiv_doi_looked_up_by_the_entrys_own_arxiv_id_is_safe() -> None:
    r = records()["pre"]
    rec = provider_record(
        provider="datacite",
        work_kind=WorkKind.PREPRINT,
        identifiers=IdentifierSet(doi="10.48550/arxiv.2001.00001"),
        evidence=evidence("datacite", 7),
    )
    d = add(r, "doi", "{10.48550/arxiv.2001.00001}", provider="datacite", evidence_n=7)
    assert fill_gate(d, ctx(r, [rec], kind=WorkKind.PREPRINT)) is None


@pytest.mark.parametrize(
    "verdict",
    [
        Verdict.METADATA_MISMATCH,
        Verdict.UNVERIFIED,
        Verdict.HYBRID_SUSPECTED,
        Verdict.AMBIGUOUS,
        Verdict.LIKELY_FABRICATED,
        Verdict.ID_POINTS_ELSEWHERE,
    ],
)
def test_g1_only_a_verified_reference_gets_a_fill(verdict: Verdict) -> None:
    r = records()["novenue"]
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r, verdict=verdict)) == "verdict"


@pytest.mark.parametrize(
    "status",
    [RetractionStatus.RETRACTED, RetractionStatus.EXPRESSION_OF_CONCERN, RetractionStatus.WITHDRAWN],
)
def test_g1_never_on_a_retracted_or_flagged_publication(status: RetractionStatus) -> None:
    r = records()["novenue"]
    c = ctx(r)
    assert c.verification is not None
    flagged = c.verification.model_copy(update={"retraction": RetractionReport(status=status)})
    c = FillContext(record=r, verification=flagged, cluster=c.cluster, retrievals=c.retrievals)
    assert fill_gate(add(r, "pages", "{11--20}"), c) == "retraction"


def test_g1_never_on_a_low_confidence_extraction_or_an_entry_under_review() -> None:
    r = records()["novenue"]
    low = r.model_copy(
        update={"uncertainty": Uncertainty(confidence=Confidence.LOW, reasons=("field_boundary_ambiguous",))}
    )
    assert fill_gate(add(low, "pages", "{11--20}"), ctx(low)) == "extraction"
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r, in_review=True)) == "review"
    assert record_gate(r, None) == "verdict"


@pytest.mark.parametrize(
    ("name", "after"),
    [
        ("number", "{3}"),  # the entry has 'issue'
        ("pages", "{11--20}"),  # an empty 'pages' counts as present
        ("journal", "{Journal of Tests}"),  # the entry has a journal already
    ],
)
def test_g2_never_a_field_the_entry_has_under_any_name(name: str, after: str) -> None:
    r = records()["withissue"]
    assert fill_gate(add(r, name, after), ctx(r)) == "absent"


def test_g2_a_biblatex_journaltitle_counts_as_the_journal() -> None:
    (r,) = read(
        "@article{bl,\n  title = {A paper},\n  journaltitle = {Journal of Tests},\n  doi = {10.1000/x}\n}\n"
    )
    assert fill_gate(add(r, "journal", "{Journal of Tests}"), ctx(r)) == "absent"


def test_g2_only_additions() -> None:
    r = records()["art"]
    change = registry_diff(r, "journal", "{Journal of Other Tests}")
    assert change.op is DiffOp.CHANGE
    assert fill_gate(change, ctx(r)) == "absent"


@pytest.mark.parametrize("key", ["child", "xchild"])
def test_g3_no_container_field_on_an_entry_with_a_parent(key: str) -> None:
    r = records()[key]
    for name, after in (("journal", "{Journal of Tests}"), ("volume", "{5}"), ("number", "{2}")):
        assert fill_gate(add(r, name, after), ctx(r)) == "inherited"


@pytest.mark.parametrize("key", ["child", "xchild"])
def test_g3_a_value_inherited_from_the_parent_is_never_filled(key: str) -> None:
    r = records()[key]
    assert "pages" in r.inherited  # the parent has pages
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r)) == "inherited"


def test_g3_a_doi_absent_from_the_whole_chain_may_be_filled_on_the_child() -> None:
    r = records()["child"]
    rec = article_record(identifiers=IdentifierSet(doi="10.1000/x"))
    assert "doi" in r.fields  # this child has its own doi: absent
    assert fill_gate(add(r, "doi", "{10.1000/x}"), ctx(r, [rec])) == "absent"


@pytest.mark.parametrize(
    ("key", "name", "after"),
    [
        ("pre", "journal", "{CoRR}"),  # DBLP's CoRR journal on a @misc preprint
        ("pre", "volume", "{abs/2001.00001}"),  # DBLP's abs/... volume
        ("pre", "pages", "{1--10}"),
        ("wholebook", "booktitle", "{Lecture Notes in Computer Science}"),  # a book's series
        ("wholebook", "pages", "{1--300}"),
        ("conf", "volume", "{5}"),
        ("conf", "journal", "{Journal of Tests}"),
    ],
)
def test_g4_only_fields_the_entry_type_prints(key: str, name: str, after: str) -> None:
    r = records()[key]
    assert fill_gate(add(r, name, after), ctx(r)) == "entry_type"


def test_g4_g5_a_publisher_is_never_filled() -> None:
    # Crossref member names and DataCite's "arXiv" are not the imprint a reference prints
    for key in ("wholebook", "art", "conf"):
        r = records()[key]
        assert fill_gate(add(r, "publisher", "{Springer Science and Business Media LLC}"), ctx(r)) in (
            "absent",
            "entry_type",
            "source",
        )


def test_g5_never_from_an_aggregator_alone() -> None:
    r = records()["novenue"]
    agg = article_record(provider="openalex", evidence=evidence("openalex", 3))
    d = add(r, "pages", "{11--20}", provider="openalex", evidence_n=3)
    assert fill_gate(d, ctx(r, [agg])) == "source"
    assert not is_fill((d,))


def test_g5_the_source_must_be_in_the_cluster() -> None:
    r = records()["novenue"]
    d = add(r, "pages", "{11--20}", evidence_n=9)  # evidence of a record not retrieved
    assert fill_gate(d, ctx(r)) == "source"


def test_g5_no_venue_from_dblp() -> None:
    # DBLP short names ("ICML", "ICLR") are not the proceedings title
    r = records()["conf"]
    rec = provider_record(
        provider="dblp",
        work_kind=WorkKind.PROCEEDINGS_ARTICLE,
        container_title="ICML",
        evidence=evidence("dblp", 4),
    )
    d = add(r, "booktitle", "{ICML}", provider="dblp", evidence_n=4)
    assert fill_gate(d, ctx(r, [rec], kind=WorkKind.PROCEEDINGS_ARTICLE)) == "source"


def test_g6_never_a_preprint_value_for_a_published_citation() -> None:
    r = records()["novenue"]
    pre = provider_record(
        provider="arxiv", work_kind=WorkKind.PREPRINT, pages="1-10", evidence=evidence("arxiv", 5)
    )
    d = add(r, "pages", "{1--10}", provider="arxiv", evidence_n=5)
    assert fill_gate(d, ctx(r, [pre])) == "version"


def test_g6_never_a_published_value_for_a_preprint_citation() -> None:
    r = records()["pre"]
    rec = article_record(identifiers=IdentifierSet(doi="10.1000/x"))
    assert fill_gate(add(r, "doi", "{10.1000/x}"), ctx(r, [rec], kind=WorkKind.PREPRINT)) == "version"


def test_g6_never_when_the_cluster_mixes_versions() -> None:
    r = records()["novenue"]
    pre = provider_record(provider="arxiv", work_kind=WorkKind.PREPRINT, evidence=evidence("arxiv", 5))
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r, [article_record(), pre])) == "version"


def test_g6_a_zenodo_version_doi_is_not_the_concept_doi_cited() -> None:
    (r,) = read("@misc{z,\n  title = {A dataset},\n  year = {2024},\n  url = {https://zenodo.org/x}\n}\n")
    rec = provider_record(
        provider="datacite",
        work_kind=WorkKind.DATASET,
        identifiers=IdentifierSet(doi="10.5281/zenodo.13921157"),
        evidence=evidence("datacite", 6),
    )
    d = add(r, "doi", "{10.5281/zenodo.13921157}", provider="datacite", evidence_n=6)
    assert fill_gate(d, ctx(r, [rec], kind=WorkKind.UNKNOWN)) == "version"
    # cited as a dataset: same version class, but a versioned kind never gets a DOI fill
    assert fill_gate(d, ctx(r, [rec], kind=WorkKind.DATASET)) == "form"


def test_g7_no_fill_when_another_retrieved_record_of_the_work_disagrees() -> None:
    r = records()["novenue"]
    other = article_record(provider="openalex", pages="11-21", evidence=evidence("openalex", 2))
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r, [article_record(), other])) == "agreement"


def test_g7_a_chapter_of_a_series_with_two_container_titles_is_not_filled() -> None:
    (r,) = read(
        "@incollection{ch,\n  title = {Cellulose hydrogels},\n  year = {2019},\n  doi = {10.1000/x}\n}\n"
    )
    chapter = article_record(
        work_kind=WorkKind.BOOK_CHAPTER, container_title="Cellulose-Based Superabsorbent Hydrogels"
    )
    series = article_record(
        provider="openalex",
        work_kind=WorkKind.BOOK_CHAPTER,
        container_title="Polymers and Polymeric Composites: A Reference Series",
        evidence=evidence("openalex", 2),
    )
    d = add(r, "booktitle", "{Cellulose-Based Superabsorbent Hydrogels}")
    assert fill_gate(d, ctx(r, [chapter, series], kind=WorkKind.BOOK_CHAPTER)) == "agreement"


def test_g7_agreeing_records_keep_the_fill_safe() -> None:
    r = records()["novenue"]
    other = article_record(provider="openalex", pages="11--20", evidence=evidence("openalex", 2))
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r, [article_record(), other])) is None


def test_g8_a_doi_found_by_search_is_never_filled() -> None:
    # Curran 10.52202 re-deposits of NeurIPS papers, JSTOR 10.2307 second DOIs, other editions
    for doi in ("10.52202/068431-0436", "10.2307/1234567", "10.1007/978-3-030-00000-0"):
        entry = (
            "@inproceedings{n,\n  title = {A talk},\n  booktitle = {B},\n  year = {2020}\n}\n"
            if doi.startswith("10.52202")
            else "@article{n,\n  title = {A paper},\n  journal = {J},\n  year = {2020}\n}\n"
        )
        (r,) = read(entry)
        kind = WorkKind.PROCEEDINGS_ARTICLE if r.entry_type == "inproceedings" else ARTICLE
        rec = article_record(identifiers=IdentifierSet(doi=doi), work_kind=kind)
        d = add(r, "doi", "{" + doi + "}", basis=DiffBasis.SEARCH_MATCH, agreeing=("crossref", "dblp"))
        assert fill_gate(d, ctx(r, [rec], kind=kind, retrieval=RetrievalMode.SEARCH)) == "basis"


def test_g8_a_search_match_needs_two_independent_lineages() -> None:
    r = records()["novenue"]
    one = add(r, "pages", "{11--20}", basis=DiffBasis.SEARCH_MATCH, agreeing=("crossref",))
    two = add(r, "pages", "{11--20}", basis=DiffBasis.SEARCH_MATCH, agreeing=("crossref", "dblp"))
    assert fill_gate(one, ctx(r, retrieval=RetrievalMode.SEARCH)) == "basis"
    assert fill_gate(two, ctx(r, retrieval=RetrievalMode.SEARCH)) is None


def test_g8_the_source_record_itself_must_come_from_the_lookup() -> None:
    r = records()["novenue"]
    d = add(r, "pages", "{11--20}")  # the match came from a lookup, this record from a search
    assert fill_gate(d, ctx(r, retrieval=RetrievalMode.SEARCH)) == "basis"
    assert fill_gate(d, ctx(r, retrieval=RetrievalMode.RELATION)) == "basis"


@pytest.mark.parametrize(
    ("after", "src"),
    [
        ("{e1000403}", {"pages": None, "article_number": "e1000403"}),  # an article number
        ("{40}", {"pages": None, "article_number": "40"}),
        ("{1750100}", {"pages": "1750100"}),  # a page field holding an article number
        ("{1}", {"pages": "1"}),  # a single start page
        ("{50--40}", {"pages": "50-40"}),  # a descending range
        ("{1--2,5--9}", {"pages": "1-2, 5-9"}),  # a list of ranges
    ],
)
def test_g9_pages_only_as_one_ascending_range(after: str, src: dict[str, Any]) -> None:
    r = records()["novenue"]
    rec = article_record(**src)
    assert fill_gate(add(r, "pages", after), ctx(r, [rec])) == "form"


@pytest.mark.parametrize("flag", [SERIES_CONTAINER_FLAG, PLATFORM_VENUE_FLAG])
def test_g9_no_venue_from_a_series_container_or_a_platform(flag: str) -> None:
    (r,) = read("@incollection{ch,\n  title = {A chapter},\n  year = {2019},\n  doi = {10.1000/x}\n}\n")
    rec = article_record(work_kind=WorkKind.BOOK_CHAPTER, container_title="A Series", flags=(flag,))
    d = add(r, "booktitle", "{A Series}")
    assert fill_gate(d, ctx(r, [rec], kind=WorkKind.BOOK_CHAPTER)) == "form"


def test_g9_no_venue_from_a_whole_book_record() -> None:
    (r,) = read("@inbook{ib,\n  title = {A part},\n  year = {2019},\n  doi = {10.1000/x}\n}\n")
    rec = article_record(work_kind=WorkKind.BOOK, container_title="Open Book Classics")
    d = add(r, "booktitle", "{Open Book Classics}")
    assert fill_gate(d, ctx(r, [rec], kind=WorkKind.BOOK)) == "form"


def test_g9_volume_and_number_only_from_a_journal_article_record() -> None:
    r = records()["novenue"]
    rec = article_record(work_kind=WorkKind.PROCEEDINGS_ARTICLE)
    for name, after in (("volume", "{5}"), ("number", "{2}")):
        assert fill_gate(add(r, name, after), ctx(r, [rec], kind=ARTICLE)) == "form"


def test_g9_a_doi_is_the_records_own_doi_from_its_registry() -> None:
    (r,) = read("@article{n,\n  title = {A paper},\n  journal = {J},\n  year = {2020}\n}\n")
    other = add(r, "doi", "{10.1000/other}")
    no_doi = article_record(identifiers=IdentifierSet())
    assert fill_gate(other, ctx(r, [no_doi])) == "form"  # not the record's DOI
    assert fill_gate(other, ctx(r)) == "agreement"  # the record has another DOI
    dblp = provider_record(
        provider="dblp",
        work_kind=ARTICLE,
        identifiers=IdentifierSet(doi="10.1000/x"),
        evidence=evidence("dblp", 4),
    )
    d = add(r, "doi", "{10.1000/x}", provider="dblp", evidence_n=4)
    assert fill_gate(d, ctx(r, [dblp])) == "form"  # DBLP is not a DOI registration agency
    arxiv_doi = article_record(identifiers=IdentifierSet(doi="10.48550/arxiv.2001.00001"))
    d = add(r, "doi", "{10.48550/arxiv.2001.00001}")
    assert fill_gate(d, ctx(r, [arxiv_doi])) == "form"  # a preprint DOI for a published article


def test_g10_a_value_that_would_lose_its_brace_protection_is_not_safe() -> None:
    r = records()["novenue"]
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r, protection_dropped=True)) == "writable"


def test_g11_no_fill_when_another_correction_proposes_another_value() -> None:
    r = records()["novenue"]
    d = add(r, "pages", "{11--20}")
    assert fill_gate(d, ctx(r, competing=frozenset({"11--20"}))) is None
    assert fill_gate(d, ctx(r, competing=frozenset({"11--20", "11--21"}))) == "unique"


# -- A1: page ranges pass the conflict check; A2: pages_form ------------------------------------


POLICY = CorrectionPolicy(
    mode=CorrectionMode.AUTOFIX, field="pages", from_ref="evidence.best.pages", basis="identifier_lookup"
)


def test_a1_a_range_agreeing_in_crossref_and_openalex_is_autofix() -> None:
    r = records()["novenue"]
    adopted = [article_record(pages="725-737"), article_record(provider="openalex", pages="725--737")]
    for after in ("{725--737}", "{725-737}"):
        d = add(r, "pages", after, agreeing=("crossref",))
        gate = autofix_gate(
            d,
            POLICY,
            verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
            source_format=r.source_format,
            adopted=adopted,
        )
        assert gate is None


def test_a1_a_real_disagreement_stays_a_conflict() -> None:
    r = records()["novenue"]
    adopted = [article_record(pages="186-191"), article_record(provider="openalex", pages="186")]
    d = add(r, "pages", "{186--191}")
    gate = autofix_gate(
        d, POLICY, verdict=Verdict.VERIFIED_WITH_CORRECTIONS, source_format=r.source_format, adopted=adopted
    )
    assert gate == "conflict"


@pytest.mark.parametrize("after", ["{40}", "{e1000403}", "{1}", "{1750100}"])
def test_a2_an_article_number_or_single_page_is_never_automatic(after: str) -> None:
    r = records()["novenue"]
    pages = after.strip("{}")
    adopted = [article_record(pages=pages)]
    gate = autofix_gate(
        add(r, "pages", after),
        POLICY,
        verdict=Verdict.VERIFIED_WITH_CORRECTIONS,
        source_format=r.source_format,
        adopted=adopted,
    )
    assert gate == "pages_form"


def test_a1_a2_planned_page_range_is_a_safe_autofix_fill_and_an_article_number_is_not() -> None:
    recs = read(BIB)
    r = by_key(recs)["novenue"]
    for value, mode, safe, reason in (
        ("725--737", CorrectionMode.AUTOFIX, True, "rule:CP-META-013"),
        ("e1000403", CorrectionMode.SUGGEST, False, "downgraded:pages_form; fill:form"),
    ):
        adopted = {r.record_id: [article_record(pages=value)]}
        v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [add(r, "pages", value)], work_kind=ARTICLE)
        out = plan(
            recs, [issue("CP-META-013", r)], verifications=[v], adopted=adopted, retrievals=looked_up(adopted)
        )
        (c,) = out.corrections
        assert (c.mode, c.safe, c.reason, c.kind) == (mode, safe, reason, CorrectionKind.FILL)


# -- the planner: kind, safe, the venue split, field names, escaping ---------------------------


def _venue_plan(text: str, bib: str = BIB, key: str = "novenue", **kw: Any) -> tuple[Correction, ...]:
    recs = read(bib)
    r = by_key(recs)[key]
    adopted = {r.record_id: [article_record(container_title=kw.pop("container", "Journal of Tests"))]}
    diffs = [
        add(r, "journal", text),
        registry_diff(r, "author", "Doe, Jane and Roe, Rick"),
    ]
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, diffs, work_kind=ARTICLE)
    return plan(recs, verifications=[v], adopted=adopted, retrievals=looked_up(adopted), **kw).corrections


def test_a_venue_fill_leaves_the_verdict_correction_and_gets_its_own_id() -> None:
    corrections = _venue_plan("Journal of Tests")
    by_field = {c.diffs[0].field: c for c in corrections}
    assert sorted(by_field) == ["author", "journal"]
    venue, rest = by_field["journal"], by_field["author"]
    assert venue.kind is CorrectionKind.FILL and venue.safe and venue.mode is CorrectionMode.SUGGEST
    assert venue.diffs[0].after == "{Journal of Tests}"
    assert rest.kind is CorrectionKind.FIX and not rest.safe and len(rest.diffs) == 1
    assert venue.reason == rest.reason == "verdict:VERIFIED_WITH_CORRECTIONS"
    assert venue.correction_id == Correction.compute_id(venue.diffs)


def test_a_venue_fill_that_is_not_safe_stays_in_the_verdict_correction() -> None:
    corrections = _venue_plan("Journal of Tests", container="Journal of Tests")
    recs = read(BIB)
    r = by_key(recs)["novenue"]
    # the same plan without a lookup: the venue is not safe and stays with the author change
    adopted = {r.record_id: [article_record()]}
    diffs = [add(r, "journal", "Journal of Tests"), registry_diff(r, "author", "Doe, Jane and Roe, Rick")]
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, diffs, work_kind=ARTICLE)
    (bundle,) = plan(recs, verifications=[v], adopted=adopted).corrections
    assert sorted(d.field for d in bundle.diffs) == ["author", "journal"]
    assert bundle.kind is CorrectionKind.FIX and not bundle.safe
    assert len(corrections) == 2


def test_a_venue_fill_is_escaped_for_an_ascii_file() -> None:
    corrections = _venue_plan("Journal of Science & Technology", container="Journal of Science & Technology")
    venue = next(c for c in corrections if c.diffs[0].field == "journal")
    assert venue.diffs[0].after == r"{Journal of Science \& Technology}"
    assert venue.safe


_NOVENUE = "@article{novenue,\n  author = {Doe, Jane},\n  title = {Another paper},\n  year = {2020},\n  doi = {10.1000/x}\n}\n"
_BIBLATEX = "@article{bl,\n  title = {Other},\n  journaltitle = {J},\n  doi = {10.1000/y}\n}\n"


def test_a_venue_fill_follows_a_file_that_names_the_journal_journaltitle() -> None:
    corrections = _venue_plan("Journal of Tests", bib=_NOVENUE + _BIBLATEX)
    fields = sorted(c.diffs[0].field for c in corrections)
    assert fields == ["author", "journaltitle"]
    assert all(d.field not in ("issue", "eid") for c in corrections for d in c.diffs)


@pytest.mark.parametrize(
    "bib",
    [
        _NOVENUE,  # no journal named at all: the standard name
        _NOVENUE + _BIBLATEX + "@article{bt,\n  title = {T},\n  journal = {J},\n  doi = {10.1000/z}\n}\n",
        BIB,  # a file with biblatex-only fields (xdata) that still names journals 'journal'
    ],
)
def test_a_venue_fill_is_written_as_journal_otherwise(bib: str) -> None:
    corrections = _venue_plan("Journal of Tests", bib=bib)
    assert sorted(c.diffs[0].field for c in corrections) == ["author", "journal"]


def test_a_fill_kind_needs_one_addition_from_a_registry_of_record() -> None:
    r = records()["novenue"]
    assert is_fill((add(r, "pages", "{1--2}"),))
    assert not is_fill((add(r, "pages", "{1--2}"), add(r, "volume", "{5}")))
    assert not is_fill((add(r, "title", "{T}"),))  # identity fields are corrections
    assert not is_fill((add(r, "pages", "{1--2}", provider="semanticscholar"),))


def test_an_autofix_correction_of_a_retracted_entry_is_not_safe() -> None:
    recs = read(BIB)
    r = by_key(recs)["novenue"]
    adopted = {r.record_id: [article_record()]}
    v = verification(
        r,
        Verdict.VERIFIED_WITH_CORRECTIONS,
        [add(r, "volume", "5")],
        work_kind=ARTICLE,
        retraction=RetractionReport(status=RetractionStatus.RETRACTED),
    )
    out = plan(
        recs, [issue("CP-META-006", r)], verifications=[v], adopted=adopted, retrievals=looked_up(adopted)
    )
    (c,) = out.corrections
    assert c.mode is CorrectionMode.AUTOFIX and not c.safe and c.reason.endswith("fill:retraction")


def test_an_autofix_fix_of_a_verified_entry_is_safe() -> None:
    recs = read(BIB)
    r = by_key(recs)["art"]
    adopted = {r.record_id: [article_record(volume="6")]}
    (r_vol,) = read("@article{art2,\n  title = {T},\n  volume = {5},\n  doi = {10.1000/x}\n}\n")
    del r_vol
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [add(r, "volume", "6")], work_kind=ARTICLE)
    out = plan(
        recs, [issue("CP-META-006", r)], verifications=[v], adopted=adopted, retrievals=looked_up(adopted)
    )
    (c,) = out.corrections
    assert c.mode is CorrectionMode.AUTOFIX and c.safe


def test_a_suggested_fill_is_pending_and_an_approved_one_is_listed_as_added() -> None:
    recs = read(BIB)
    r = by_key(recs)["pre"]
    rec = provider_record(
        provider="datacite",
        work_kind=WorkKind.PREPRINT,
        identifiers=IdentifierSet(doi="10.48550/arxiv.2001.00001"),
        evidence=evidence("datacite", 7),
    )
    adopted = {r.record_id: [rec]}
    d = add(r, "doi", "10.48550/arxiv.2001.00001", provider="datacite", evidence_n=7)
    v = verification(r, Verdict.VERIFIED_WITH_CORRECTIONS, [d], work_kind=WorkKind.PREPRINT)
    i = issue("CP-META-007", r)
    first = plan(recs, [i], verifications=[v], adopted=adopted, retrievals=looked_up(adopted))
    (c,) = first.corrections
    assert c.kind is CorrectionKind.FILL and c.safe and c.mode is CorrectionMode.SUGGEST
    assert c.added_from == "datacite"
    assert [x.reasons for x in first.review_required] == [("fill:pending",)]
    again = plan(
        recs,
        [i],
        verifications=[v],
        adopted=adopted,
        retrievals=looked_up(adopted),
        approvals={c.correction_id: ApprovalState.APPROVED.value},
    )
    assert [x.reasons for x in again.review_required] == [("fill:added",)]


# -- model invariants ----------------------------------------------------------------------------


def _correction(diffs: tuple[FieldDiff, ...], **kw: Any) -> Correction:
    r = diffs[0].record_id
    return Correction(
        correction_id=Correction.compute_id(diffs), record_id=r, key=diffs[0].key, diffs=diffs, **kw
    )


def test_model_a_fill_adds_exactly_one_field_from_a_registry_of_record() -> None:
    r = records()["novenue"]
    ok = _correction((add(r, "pages", "{1--2}"),), mode=CorrectionMode.SUGGEST, kind=CorrectionKind.FILL)
    assert ok.added_from == "crossref"
    with pytest.raises(ValueError, match="exactly one field"):
        _correction(
            (add(r, "pages", "{1--2}"), add(r, "volume", "{5}")),
            mode=CorrectionMode.SUGGEST,
            kind=CorrectionKind.FILL,
        )
    with pytest.raises(ValueError, match="only adds"):
        _correction(
            (registry_diff(records()["art"], "journal", "{J}"),),
            mode=CorrectionMode.SUGGEST,
            kind=CorrectionKind.FILL,
        )
    with pytest.raises(ValueError, match="aggregator"):
        _correction(
            (add(r, "pages", "{1--2}", provider="openalex"),),
            mode=CorrectionMode.SUGGEST,
            kind=CorrectionKind.FILL,
        )


def test_model_a_safe_correction_is_an_autofix_one_or_a_fill() -> None:
    r = records()["novenue"]
    d = add(r, "pages", "{1--2}")
    assert _correction((d,), mode=CorrectionMode.AUTOFIX, safe=True).safe
    assert _correction((d,), mode=CorrectionMode.SUGGEST, kind=CorrectionKind.FILL, safe=True).safe
    with pytest.raises(ValueError, match="autofix correction or a fill"):
        _correction((d,), mode=CorrectionMode.SUGGEST, safe=True)
    title = add(r, "title", "{T}", basis=DiffBasis.SEARCH_MATCH)
    with pytest.raises(ValueError, match="identity field"):
        _correction((title,), mode=CorrectionMode.AUTOFIX, kind=CorrectionKind.FIX, safe=True)
    rule = FieldDiff(
        record_id=r.record_id,
        logical_key="k",
        key=r.key,
        field="month",
        op=DiffOp.ADD,
        before=None,
        after="jan",
        basis=DiffBasis.RULE,
        rule_id="CP-SYN-008",
    )
    with pytest.raises(ValueError, match="registry evidence"):
        _correction((rule,), mode=CorrectionMode.AUTOFIX, safe=True)


def test_model_defaults_keep_older_reports_readable() -> None:
    r = records()["novenue"]
    d = add(r, "pages", "{1--2}")
    data = _correction((d,), mode=CorrectionMode.SUGGEST).model_dump(mode="json")
    data.pop("kind")
    data.pop("safe")
    old = Correction.model_validate(data)
    assert old.kind is CorrectionKind.FIX and not old.safe and old.added_from is None


# -- labels: an "added from" value only on a verified .bib entry ---------------------------------


@pytest.mark.parametrize("verdict", [Verdict.METADATA_MISMATCH, Verdict.HYBRID_SUSPECTED])
def test_an_addition_on_an_entry_that_is_not_verified_is_a_plain_correction(verdict: Verdict) -> None:
    recs = read(BIB)
    r = by_key(recs)["novenue"]
    adopted = {r.record_id: [article_record()]}
    v = verification(r, verdict, [add(r, "pages", "11--20")], work_kind=ARTICLE)
    out = plan(
        recs, [issue("CP-META-013", r)], verifications=[v], adopted=adopted, retrievals=looked_up(adopted)
    )
    for c in out.corrections:
        assert c.kind is CorrectionKind.FIX and not c.safe and c.added_from is None
        assert "fill:pending" not in {x for row in out.review_required for x in row.reasons}


def test_a_reference_list_item_is_never_a_fill() -> None:
    recs = read(BIB)
    r = by_key(recs)["novenue"].model_copy(update={"source_format": RecordSourceFormat.TEXT_REFERENCE})
    c = ctx(r)
    assert record_gate(r, c.verification) == "source_format"
    assert fill_gate(add(r, "pages", "{11--20}"), ctx(r)) == "source_format"


# -- properties ----------------------------------------------------------------------------------

_PRESENT = {"art": ("journal", "doi"), "withissue": ("journal", "number", "pages", "doi")}


@given(
    st.sampled_from(sorted(_PRESENT)),
    st.sampled_from(["journal", "journaltitle", "booktitle", "number", "issue", "pages", "volume", "doi"]),
    st.sampled_from(list(Verdict)),
    st.sampled_from(list(RetrievalMode)),
)
def test_no_fill_is_ever_safe_for_a_present_field_or_an_unverified_entry(
    key: str, name: str, verdict: Verdict, retrieval: RetrievalMode
) -> None:
    r = records()[key]
    d = add(r, name, "{11--20}")
    gate = fill_gate(d, ctx(r, verdict=verdict, retrieval=retrieval))
    if verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS):
        assert gate == "verdict"
    present = (
        {"journal", "journaltitle", "booktitle"}
        if name in ("journal", "journaltitle", "booktitle")
        else ({"number", "issue"} if name in ("number", "issue") else {name})
    )
    if present & set(_PRESENT[key]) or present & set(r.fields):
        assert gate is not None


@given(st.sampled_from(list(Verdict)), st.booleans(), st.sampled_from(["pages", "volume", "number", "doi"]))
def test_the_gate_is_deterministic(verdict: Verdict, in_review: bool, name: str) -> None:
    r = records()["novenue"]
    d = add(r, name, "{11--20}")
    first = fill_gate(d, ctx(r, verdict=verdict, in_review=in_review))
    assert all(fill_gate(d, ctx(r, verdict=verdict, in_review=in_review)) == first for _ in range(3))
    assert first is None or first in FILL_GATES
