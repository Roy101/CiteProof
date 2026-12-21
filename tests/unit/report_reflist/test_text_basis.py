"""``verdict.text_basis@1`` and ``verdict.version_doi@1`` of the verdict policy, on a reference of
the replayed ``paste_check`` list read reliably (title, authors, year, DOI, venue, volume, issue
and pages all at HIGH)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from citeproof.core.refparse.reasons import (
    READING_ENTRY_REASONS,
    READING_FIELD_REASONS,
    READING_UNRELIABLE_REASONS,
)
from citeproof.core.verdict.policy import TEXT_BASIS_FIELDS, other_version_doi, text_basis_unreliable
from citeproof.model.enums import Confidence
from citeproof.model.fields import Uncertainty
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from tests.unit.report_reflist.conftest import entry


def _reliable(report: Report) -> BibRecord:
    record, _ = entry(report, 4)
    assert text_basis_unreliable(record) is None
    return record


def _field(record: BibRecord, name: str, **update: Any) -> BibRecord:
    fv = record.fields[name]
    return record.model_copy(update={"fields": {**record.fields, name: fv.model_copy(update=update)}})


@pytest.mark.parametrize("code", sorted(READING_ENTRY_REASONS))
def test_a_reference_level_flag_holds_the_accusation_back(report: Report, code: str) -> None:
    record = _reliable(report)
    u = record.uncertainty
    flagged = record.model_copy(update={"uncertainty": u.model_copy(update={"reasons": (*u.reasons, code)})})
    assert text_basis_unreliable(flagged) == f"reference: {code}"


@pytest.mark.parametrize("code", sorted(READING_FIELD_REASONS))
def test_a_field_flag_on_the_reference_alone_is_judged_on_its_field(report: Report, code: str) -> None:
    record = _reliable(report)
    u = record.uncertainty
    flagged = record.model_copy(update={"uncertainty": u.model_copy(update={"reasons": (*u.reasons, code)})})
    assert text_basis_unreliable(flagged) is None


@pytest.mark.parametrize("name", ["author", "doi", "journal", "number", "pages", "title", "volume", "year"])
@pytest.mark.parametrize("code", sorted(READING_UNRELIABLE_REASONS))
def test_a_flag_on_any_basis_field_holds_the_accusation_back(report: Report, code: str, name: str) -> None:
    record = _reliable(report)
    assert name in TEXT_BASIS_FIELDS and name in record.fields
    u = record.fields[name].uncertainty
    flagged = _field(record, name, uncertainty=u.model_copy(update={"reasons": (*u.reasons, code)}))
    why = text_basis_unreliable(flagged)
    assert why is not None and why.startswith(f"{name}: ") and code in why


@pytest.mark.parametrize("name", ["doi", "journal", "number", "pages", "volume"])
def test_a_basis_field_below_high_holds_the_accusation_back(report: Report, name: str) -> None:
    record = _reliable(report)
    low = _field(
        record, name, uncertainty=Uncertainty(confidence=Confidence.MEDIUM, reasons=("year_suffix_letter",))
    )
    assert text_basis_unreliable(low) == f"{name}: confidence medium"


@pytest.mark.parametrize("title", ["Stewart", "Robin.", "“Klara”", "A 2019"])
def test_a_one_word_title_holds_the_accusation_back(report: Report, title: str) -> None:
    record = _field(_reliable(report), "title", value=title, raw=title)
    assert text_basis_unreliable(record) == "title: fewer than two words"


def test_a_two_word_title_is_enough(report: Report) -> None:
    record = _field(_reliable(report), "title", value="Deep learning", raw="Deep learning")
    assert text_basis_unreliable(record) is None


_NO_VERSIONS: Any = SimpleNamespace(version_related_pairs=())


@pytest.mark.parametrize("doi", ["10.48550/arXiv.2101.00001v2", "10.48550/arxiv.1706.03762v7"])
def test_an_arxiv_version_doi_names_one_version(doi: str) -> None:
    assert other_version_doi(doi, {}, _NO_VERSIONS) == "arXiv version DOI"


@pytest.mark.parametrize("doi", ["10.48550/arXiv.2101.00001", "10.9999/jfd.2019.0145"])
def test_a_doi_without_a_version_mark_or_record_is_not_flagged(doi: str) -> None:
    assert other_version_doi(doi, {}, _NO_VERSIONS) is None
