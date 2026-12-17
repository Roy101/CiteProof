"""Provider record fields ``ProviderRecord.year_set`` and
``ProviderRecord.alternate_titles`` (VERIFICATION_PROTOCOL.md sections 8.1 and 8.6)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.core.matching.comparators import record_view
from tests.unit.matching.builders import provider_record


def test_defaults_are_empty_and_backward_compatible() -> None:
    rec = provider_record("crossref", "10.1000/a", title="T", doi="10.1000/a", year=2017)
    assert rec.year_set == () and rec.alternate_titles == ()
    assert record_view(rec).years == (2017,)


def test_year_set_must_be_sorted_and_unique() -> None:
    rec = provider_record("crossref", "10.1000/a", title="T", doi="10.1000/a", years=(2016, 2017))
    assert rec.year_set == (2016, 2017)
    with pytest.raises(ValidationError, match="year_set"):
        rec.model_validate({**rec.model_dump(), "year_set": (2017, 2016)})
    with pytest.raises(ValidationError, match="year_set"):
        rec.model_validate({**rec.model_dump(), "year_set": (2016, 2016)})


def test_alternate_titles_are_title_variants() -> None:
    rec = provider_record(
        "openalex", "W1", title="Deep learning", alternate_titles=("Apprentissage profond",), doi="10.1000/a"
    )
    assert record_view(rec).title_keys == ("deep learning", "apprentissage profond")
