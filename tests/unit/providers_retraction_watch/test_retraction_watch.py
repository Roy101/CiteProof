"""Retraction Watch DATASET provider : mapping, tri-state outcomes, evidence, determinism.

Rows are synthetic in the real column layout (``helpers.py``); the real CSV is never shipped.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import relation_sort_key, update_sort_key
from citeproof.model.record import DateParts
from citeproof.providers.base import (
    DatasetAnswer,
    DatasetIndex,
    DatasetProvider,
    ProviderCall,
    ProviderCapabilities,
    ProviderContext,
)
from citeproof.providers.registry import BUILTIN_PROVIDERS
from citeproof.providers.retraction_watch import (
    DATASET,
    NATURE_TYPES,
    NOT_FOUND_RULE,
    NOTICE_SOURCE,
    REQUIRED_COLUMNS,
    RetractionWatchProvider,
    column_path,
    parse_rw_date,
)
from tests.support.factories import T0
from tests.support.golden import assert_golden
from tests.unit.providers_retraction_watch.helpers import DATASET_VERSION, MemoryIndex, answer_for, row

GOLDEN = Path(__file__).resolve().parent / "golden"
CTX = ProviderContext(tool_version="0.1.0")


def doi(v: str) -> Identifier:
    return Identifier(type=IdentifierType.DOI, value=v)


def pmid(v: str) -> Identifier:
    return Identifier(type=IdentifierType.PMID, value=v)


def provider(index: DatasetIndex) -> RetractionWatchProvider:
    return RetractionWatchProvider(index, CTX)


def check_call(call: ProviderCall) -> None:
    """Invariants every call must satisfy (re-validates the models from their JSON)."""
    again = ProviderCall.model_validate_json(call.model_dump_json())
    assert again == call
    for ev in call.evidence:
        assert ev.evidence_id == ev.expected_id()
        assert ev.kind is EvidenceKind.DATASET and ev.provider == DATASET
        assert ev.http_status is None and ev.exchange_id is None
    ids = {e.evidence_id for e in call.evidence}
    for rec in call.result.records:
        assert rec.evidence.evidence_id in ids and rec.evidence.json_paths
        assert list(rec.updates) == sorted(rec.updates, key=update_sort_key)
        assert list(rec.relations) == sorted(rec.relations, key=relation_sort_key)
        for u in rec.updates:
            assert u.evidence.evidence_id in ids and u.evidence.json_paths
        for r in rec.relations:
            assert r.evidence.evidence_id in ids and r.evidence.json_paths
    if call.result.outcome is Outcome.NOT_FOUND:
        assert [e.not_found_rule for e in call.evidence] == [NOT_FOUND_RULE]


# -- capabilities and registry ---------------------------------------------------------------


def test_is_a_dataset_provider_with_valid_capabilities() -> None:
    p = provider(MemoryIndex())
    assert isinstance(p, DatasetProvider)
    caps = p.capabilities()
    assert ProviderCapabilities.model_validate(caps.model_dump()) == caps
    assert caps.name == p.name == DATASET == p.dataset
    assert caps.role is ProviderRole.DATASET and not caps.supports_search and not caps.search_fields
    assert caps.lookup_id_types == (IdentifierType.DOI, IdentifierType.PMID)
    assert caps.provides_retractions and caps.provides_relations and caps.attribution_required
    assert caps.key_requirement == "none" and caps.response_headers_read == ()
    assert caps.adapter_version == p.adapter_version


def test_registry_entry_points_here() -> None:
    entry = next(e for e in BUILTIN_PROVIDERS if e.name == DATASET)
    assert entry.module == RetractionWatchProvider.__module__
    assert entry.role is ProviderRole.DATASET and entry.phase == "1.0"


# -- tri-state ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ident",
    [
        Identifier(type=IdentifierType.ARXIV, value="2301.01234"),
        Identifier(type=IdentifierType.ISBN, value="9780306406157"),
        Identifier(type=IdentifierType.PMCID, value="PMC123"),
    ],
)
def test_unsupported_identifier_types_ask_nothing(ident: Identifier) -> None:
    idx = MemoryIndex()
    call = provider(idx).lookup_by_id(ident)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and idx.calls == []
    assert call.result.query.identifier == ident
    assert call.result.query.mode is RetrievalMode.IDENTIFIER_LOOKUP


def test_not_installed_is_disabled_without_evidence() -> None:
    idx = MemoryIndex(installed=False)
    call = provider(idx).lookup_by_id(doi("10.5555/orig.9001"))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.DISABLED
    assert call.evidence == () and call.result.records == ()
    assert idx.calls == [(DATASET, "doi:10.5555/orig.9001")]
    check_call(call)


def test_no_row_is_not_found_with_dataset_evidence() -> None:
    idx = MemoryIndex()
    call = provider(idx).lookup_by_id(pmid("42"))
    assert idx.calls == [(DATASET, "pmid:42")]
    assert call.result.outcome is Outcome.NOT_FOUND and call.result.records == ()
    (ev,) = call.evidence
    assert ev.not_found_rule == NOT_FOUND_RULE == "retraction_watch.no_row@1"
    answer = answer_for(DATASET, "pmid:42", [])
    assert ev.dataset_lookup_id == answer.lookup.lookup_id
    assert ev.dataset_version == DATASET_VERSION
    assert ev.request_fingerprint == answer.lookup.fingerprint
    assert ev.response_sha256 == answer.lookup.rows_sha256 == sha256_hex(b"[]\n")
    assert ev.response_size == 3 and ev.json_paths_used == ()
    check_call(call)


def test_found_original_paper_by_doi() -> None:
    idx = MemoryIndex({"doi:10.5555/orig.9001": [row()]})
    call = provider(idx).lookup_by_id(doi("10.5555/orig.9001"))
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.provider == DATASET and rec.provider_record_id == "9001"
    assert rec.identifiers.doi == "10.5555/orig.9001" and rec.identifiers.pmid == "31000001"
    assert rec.title == "Synthetic effects of an invented compound on imaginary cells"
    assert [(a.given, a.von, a.family) for a in rec.authors] == [
        ("Jane Q", None, "Doe"),
        ("Richard", None, "Roe"),
        ("Ana", "van der", "Berg"),
    ]
    assert rec.container_title == "Journal of Synthetic Results" and rec.publisher == "Example Press"
    assert rec.issued == DateParts(year=2020, month=3, day=14)
    assert rec.work_kind is WorkKind.UNKNOWN and rec.provider_type == "Research Article;"
    assert rec.relations == () and rec.flags == ()
    (u,) = rec.updates
    assert u.type is UpdateType.RETRACTION and u.notice_doi == "10.5555/retr.9001"
    assert u.source == NOTICE_SOURCE == "retraction-watch" and u.record_id == "9001"
    assert u.date == DateParts(year=2025, month=10, day=9)
    assert column_path("RetractionNature") in u.evidence.json_paths
    (ev,) = call.evidence
    assert ev.outcome is Outcome.FOUND and ev.not_found_rule is None
    assert set(ev.json_paths_used) >= {column_path(c) for c in REQUIRED_COLUMNS}
    assert set(rec.evidence.json_paths) <= set(ev.json_paths_used)
    assert ev.retrieved_at == T0  # from the recorded lookup, never the clock
    check_call(call)


def test_found_original_paper_by_pmid_with_leading_zero_in_csv() -> None:
    r = row(**{"OriginalPaperPubMedID": "031000001", "OriginalPaperDOI": "unavailable"})
    call = provider(MemoryIndex({"pmid:31000001": [r]})).lookup_by_id(pmid("31000001"))
    (rec,) = call.result.records
    assert rec.provider_record_id == "9001" and rec.identifiers.pmid == "31000001"
    assert rec.identifiers.doi is None  # 'unavailable' is not a DOI
    check_call(call)


def test_cited_doi_is_the_notice() -> None:
    r = row(**{"RetractionPubMedID": "33000002"})
    call = provider(MemoryIndex({"doi:10.5555/retr.9001": [r]})).lookup_by_id(doi("10.5555/retr.9001"))
    (rec,) = call.result.records
    assert rec.provider_record_id == "9001#notice"
    assert rec.work_kind is WorkKind.NOTICE and rec.provider_type == "Retraction"
    assert rec.identifiers.doi == "10.5555/retr.9001" and rec.identifiers.pmid == "33000002"
    assert rec.updates == ()  # a notice is not itself retracted
    assert rec.flags == ("notice_type:retraction",)
    assert rec.title is None  # the Title column is the original paper's
    assert [(r.type, r.target.type, r.target.value) for r in rec.relations] == [
        ("OriginalPaperDOI", IdentifierType.DOI, "10.5555/orig.9001"),
        ("OriginalPaperPubMedID", IdentifierType.PMID, "31000001"),
    ]
    assert rec.issued == DateParts(year=2025, month=10, day=9)
    check_call(call)


def test_cited_pmid_is_the_notice() -> None:
    r = row(**{"RetractionPubMedID": "33000002"})
    call = provider(MemoryIndex({"pmid:33000002": [r]})).lookup_by_id(pmid("33000002"))
    (rec,) = call.result.records
    assert rec.work_kind is WorkKind.NOTICE and rec.identifiers.pmid == "33000002"
    check_call(call)


def test_several_rows_for_one_paper_are_sorted_records() -> None:
    rows = [
        row(**{"Record ID": "17269", "RetractionNature": "Correction", "RetractionDOI": "10.5555/corr"}),
        row(**{"Record ID": "4036", "RetractionDOI": "10.5555/retr"}),
    ]
    call = provider(MemoryIndex({"doi:10.5555/orig.9001": rows})).lookup_by_id(doi("10.5555/orig.9001"))
    assert [r.provider_record_id for r in call.result.records] == ["4036", "17269"]  # numeric order
    assert [u.type for r in call.result.records for u in r.updates] == [
        UpdateType.RETRACTION,
        UpdateType.CORRECTION,
    ]
    check_call(call)


def test_row_naming_the_key_on_both_sides_gives_two_records() -> None:
    r = row(**{"RetractionDOI": "10.5555/ORIG.9001"})  # a self-notice (e.g. withdrawal in place)
    call = provider(MemoryIndex({"doi:10.5555/orig.9001": [r]})).lookup_by_id(doi("10.5555/orig.9001"))
    assert [(x.provider_record_id, x.work_kind) for x in call.result.records] == [
        ("9001", WorkKind.UNKNOWN),
        ("9001#notice", WorkKind.NOTICE),
    ]
    check_call(call)


@pytest.mark.parametrize(
    ("nature", "expected", "flags"),
    [
        ("Retraction", UpdateType.RETRACTION, ()),
        ("Correction", UpdateType.CORRECTION, ()),
        ("Expression of concern", UpdateType.EXPRESSION_OF_CONCERN, ()),
        ("Expression of Concern", UpdateType.EXPRESSION_OF_CONCERN, ()),
        ("Reinstatement", UpdateType.REINSTATEMENT, ()),
        (" retraction ", UpdateType.RETRACTION, ()),
        ("Retraction (partial)", UpdateType.OTHER, ("unrecognized_retraction_nature",)),
        ("", UpdateType.OTHER, ("unrecognized_retraction_nature",)),
    ],
)
def test_retraction_nature_mapping(nature: str, expected: UpdateType, flags: tuple[str, ...]) -> None:
    r = row(**{"RetractionNature": nature})
    call = provider(MemoryIndex({"doi:10.5555/orig.9001": [r]})).lookup_by_id(doi("10.5555/orig.9001"))
    (rec,) = call.result.records
    assert [u.type for u in rec.updates] == [expected] and rec.flags == flags
    check_call(call)


def test_nature_table_matches_protocol() -> None:
    assert dict(NATURE_TYPES) == {
        "retraction": UpdateType.RETRACTION,
        "correction": UpdateType.CORRECTION,
        "expression of concern": UpdateType.EXPRESSION_OF_CONCERN,
        "reinstatement": UpdateType.REINSTATEMENT,
    }


def test_list_values_and_missing_markers() -> None:
    r = row(
        **{
            "OriginalPaperDOI": "https://doi.org/10.5555/ORIG.9001;10.5555/orig.9001.b",
            "RetractionDOI": "10.5555/n2;Unavailable;10.5555/N1",
            "RetractionDate": "",
            "OriginalPaperDate": "not a date",
            "Author": "Jane Q Doe;;Richard Roe;",
        }
    )
    call = provider(MemoryIndex({"doi:10.5555/orig.9001.b": [r]})).lookup_by_id(doi("10.5555/orig.9001.b"))
    (rec,) = call.result.records
    assert rec.identifiers.doi == "10.5555/orig.9001.b"  # the DOI that was looked up
    assert [(u.notice_doi, u.date) for u in rec.updates] == [("10.5555/n1", None), ("10.5555/n2", None)]
    assert rec.issued is None and [a.family for a in rec.authors] == ["Doe", "Roe"]
    check_call(call)


def test_no_notice_doi_gives_a_notice_keyed_by_record_id() -> None:
    r = row(**{"RetractionDOI": "unavailable", "Title": "", "Journal": " ", "Author": ""})
    call = provider(MemoryIndex({"doi:10.5555/orig.9001": [r]})).lookup_by_id(doi("10.5555/orig.9001"))
    (rec,) = call.result.records
    (u,) = rec.updates
    assert u.notice_doi is None and u.record_id == "9001"
    assert rec.title is None and rec.container_title is None and rec.authors == ()
    check_call(call)


# -- schema drift and corrupted answers --------------------------------------------------------


def _drift(call: ProviderCall) -> None:
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert call.result.records == ()
    (ev,) = call.evidence  # recorded: the lookup happened
    assert ev.outcome is Outcome.UNAVAILABLE and ev.dataset_lookup_id is not None
    check_call(call)


@pytest.mark.parametrize("column", REQUIRED_COLUMNS)
def test_missing_required_column_is_unexpected_response(column: str) -> None:
    r = row()
    del r[column]
    _drift(provider(MemoryIndex({"doi:10.5555/orig.9001": [r]})).lookup_by_id(doi("10.5555/orig.9001")))


def test_blank_record_id_is_unexpected_response() -> None:
    r = row(**{"Record ID": " "})
    _drift(provider(MemoryIndex({"doi:10.5555/orig.9001": [r]})).lookup_by_id(doi("10.5555/orig.9001")))


def test_row_not_listing_the_key_is_unexpected_response() -> None:
    idx = MemoryIndex({"doi:10.5555/other": [row()]})
    _drift(provider(idx).lookup_by_id(doi("10.5555/other")))
    idx = MemoryIndex({"pmid:7": [row()]})
    _drift(provider(idx).lookup_by_id(pmid("7")))


class _TamperedIndex:
    def __init__(self, answer: DatasetAnswer) -> None:
        self.answer = answer

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        return self.answer


def test_rows_not_matching_their_hash_are_unexpected_response() -> None:
    good = answer_for(DATASET, "doi:10.5555/orig.9001", [row()])
    other = answer_for(DATASET, "doi:10.5555/orig.9001", [row(**{"Title": "changed"})])
    tampered = DatasetAnswer(lookup=good.lookup, rows=other.rows)
    _drift(provider(_TamperedIndex(tampered)).lookup_by_id(doi("10.5555/orig.9001")))


def test_answer_for_another_key_or_dataset_is_unexpected_response() -> None:
    wrong_key = answer_for(DATASET, "doi:10.5555/x", [])
    _drift(provider(_TamperedIndex(wrong_key)).lookup_by_id(doi("10.5555/orig.9001")))
    wrong_ds = answer_for("ltwa", "doi:10.5555/orig.9001", [])
    _drift(provider(_TamperedIndex(wrong_ds)).lookup_by_id(doi("10.5555/orig.9001")))


# -- dates ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10/9/2025 0:00", DateParts(year=2025, month=10, day=9)),
        ("1/31/1999 13:45", DateParts(year=1999, month=1, day=31)),
        ("2/29/2024", DateParts(year=2024, month=2, day=29)),
        (" 12/1/2001 0:00:00 ", DateParts(year=2001, month=12, day=1)),
        ("2/29/2023 0:00", None),
        ("13/1/2020 0:00", None),
        ("0/1/2020 0:00", None),
        ("1/0/2020 0:00", None),
        ("1/1/0000 0:00", None),
        ("2020-01-01", None),
        ("", None),
    ],
)
def test_parse_rw_date(raw: str, expected: DateParts | None) -> None:
    assert parse_rw_date(raw) == expected


# -- determinism, batch, golden ------------------------------------------------------------------


def test_two_invocations_are_byte_identical_and_clock_free() -> None:
    rows = {"doi:10.5555/orig.9001": [row(), row(**{"Record ID": "12", "RetractionNature": "Correction"})]}
    a = provider(MemoryIndex(rows)).lookup_by_id(doi("10.5555/orig.9001"))
    b = provider(MemoryIndex(rows)).lookup_by_id(doi("10.5555/orig.9001"))
    assert canonical_dumps(a.model_dump(mode="json")) == canonical_dumps(b.model_dump(mode="json"))
    later = provider(MemoryIndex(rows, retrieved_at=T0 + timedelta(days=3))).lookup_by_id(
        doi("10.5555/orig.9001")
    )
    # retrieved_at is VOLATILE: the evidence id does not change, the timestamp is the lookup's
    assert later.evidence[0].evidence_id == a.evidence[0].evidence_id
    assert later.evidence[0].retrieved_at == T0 + timedelta(days=3)


def test_dataset_version_changes_the_evidence() -> None:
    rows = {"doi:10.5555/orig.9001": [row()]}
    a = provider(MemoryIndex(rows)).lookup_by_id(doi("10.5555/orig.9001"))
    b = provider(MemoryIndex(rows, version="sha256:" + "b" * 64)).lookup_by_id(doi("10.5555/orig.9001"))
    assert b.evidence[0].dataset_version == "sha256:" + "b" * 64
    assert a.evidence[0].evidence_id != b.evidence[0].evidence_id


def test_lookup_batch_keeps_input_order() -> None:
    idx = MemoryIndex({"doi:10.5555/orig.9001": [row()]})
    ids = (pmid("5"), doi("10.5555/orig.9001"), Identifier(type=IdentifierType.ARXIV, value="2301.01234"))
    calls = provider(idx).lookup_batch(ids)
    assert [c.result.query.identifier for c in calls] == list(ids)
    assert [c.result.outcome for c in calls] == [Outcome.NOT_FOUND, Outcome.FOUND, Outcome.UNAVAILABLE]


GOLDEN_CASES = {
    "found_original": ({"doi:10.5555/orig.9001": [row()]}, doi("10.5555/orig.9001")),
    "found_notice": (
        {"doi:10.5555/retr.9001": [row(**{"RetractionPubMedID": "33000002"})]},
        doi("10.5555/retr.9001"),
    ),
    "found_several": (
        {
            "pmid:31000001": [
                row(**{"Record ID": "17269", "RetractionNature": "Correction", "RetractionDOI": "10.5555/c"}),
                row(**{"Record ID": "4036", "RetractionDOI": "10.5555/r"}),
                row(
                    **{
                        "Record ID": "50000",
                        "RetractionNature": "Reinstatement",
                        "RetractionDOI": "10.5555/re",
                        "RetractionDate": "6/1/2026 0:00",
                    }
                ),
            ]
        },
        pmid("31000001"),
    ),
    "not_found": ({}, doi("10.5555/none")),
    "schema_drift": (
        {"doi:10.5555/orig.9001": [{k: v for k, v in row().items() if k != "RetractionNature"}]},
        doi("10.5555/orig.9001"),
    ),
}


@pytest.mark.golden
@pytest.mark.parametrize("name", sorted(GOLDEN_CASES))
def test_mapping_golden(name: str) -> None:
    answers, ident = GOLDEN_CASES[name]
    call = provider(MemoryIndex(answers)).lookup_by_id(ident)
    check_call(call)
    assert_golden(canonical_dumps(call.model_dump(mode="json")), GOLDEN / f"{name}.json")


# -- property: arbitrary cell contents never break the provider ---------------------------------

_cell = st.text(alphabet=st.characters(exclude_categories=["Cs"]), max_size=40)


@pytest.mark.property
@settings(max_examples=150, deadline=None)
@given(
    cells=st.fixed_dictionaries({c: _cell for c in (*REQUIRED_COLUMNS, "Title", "Author", "Journal")}),
    as_original=st.booleans(),
    by_pmid=st.booleans(),
)
def test_any_row_gives_a_valid_call(cells: dict[str, str], as_original: bool, by_pmid: bool) -> None:
    if by_pmid:
        cells["OriginalPaperPubMedID" if as_original else "RetractionPubMedID"] = "77"
        ident = pmid("77")
    else:
        cells["OriginalPaperDOI" if as_original else "RetractionDOI"] = "10.5555/PROP"
        ident = doi("10.5555/prop")
    key = f"{ident.type.value}:{ident.value}"
    call = provider(MemoryIndex({key: [cells]})).lookup_by_id(ident)
    check_call(call)
    if cells["Record ID"].strip():
        assert call.result.outcome is Outcome.FOUND
        kinds = {r.work_kind for r in call.result.records}
        assert (WorkKind.UNKNOWN if as_original else WorkKind.NOTICE) in kinds
    else:
        assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
