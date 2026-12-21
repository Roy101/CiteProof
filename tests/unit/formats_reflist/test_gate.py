"""The read tier: conservative, never raises a confidence, never changes a value."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.refparse.detect import parse_reference
from citeproof.core.verdict.policy import identity_fields_high
from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.gate import GateResult, gate, merged_suspected
from citeproof.formats.reflist.records import text_records
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import APA, IEEE, words


def test_clean_apa_list_is_readable() -> None:
    reading = read_reference_list("\n".join(APA) + "\n", words=words())
    assert reading.style == "apa"
    assert [e.tier for e in reading.entries] == [ReadTier.READABLE] * 3


def test_numbered_ieee_list_reads_a_cut_doi_with_alternatives() -> None:
    reading = read_reference_list(IEEE, words=words())
    assert reading.strategy == "entry_split_by_number"
    second = reading.entries[1]
    doi = second.parsed.field("doi")
    assert doi is not None and doi.value == "10.1109/CVPR.2016.90"
    assert doi.uncertainty.alternatives
    assert doi.uncertainty.confidence.rank < Confidence.HIGH.rank


def test_merged_references_are_detected() -> None:
    assert merged_suspected(APA[1] + " " + APA[2], 200.0, author_date=True)
    assert not merged_suspected(APA[2], 200.0, author_date=True)


def test_merged_text_is_unreadable() -> None:
    reading = read_reference_list(APA[1] + " " + APA[2] + "\n" + APA[0] + "\n", words=words())
    first = reading.entries[0]
    assert first.tier is ReadTier.UNREADABLE
    assert "entry_merged_suspected" in first.reasons
    assert all(f.uncertainty.confidence.rank <= Confidence.LOW.rank for f in first.parsed.fields)


def test_segmentation_failure_is_unreadable() -> None:
    # wrapped references after a line of notes: no strategy accepts the whole text
    parts = [part.strip() for ref in APA for part in (ref[:70], ref[70:])]
    text = "\n".join(["Notes kept while reading, to be sorted later.", *parts]) + "\n"
    reading = read_reference_list(text, words=words())
    assert reading.strategy == "segmentation_failed"
    assert {e.tier for e in reading.entries} == {ReadTier.UNREADABLE}


def test_limits_refuse_long_lists() -> None:
    from citeproof.formats.reflist import ReflistLimits

    reading = read_reference_list("\n".join(APA), words=words(), limits=ReflistLimits(max_references=2))
    assert reading.limit_exceeded is not None and not reading.entries
    reading = read_reference_list("x" * 2000, words=words(), limits=ReflistLimits(max_chars=1000))
    assert reading.limit_exceeded is not None


@settings(max_examples=60, deadline=None)
@given(st.sampled_from(APA), st.sampled_from(list(Confidence)), st.booleans(), st.booleans())
def test_gate_never_changes_a_value_nor_raises_confidence(
    text: str, boundary: Confidence, weak: bool, unstable: bool
) -> None:
    parsed = parse_reference(text, "apa")
    result = gate(
        parsed,
        text,
        boundary=boundary,
        split_reasons=("entry_split_by_line",),
        median_length=float(len(text)),
        author_date=True,
        style_weak=weak,
        parse_unstable=unstable,
    )
    assert [(f.name, f.value) for f in result.parsed.fields] == [(f.name, f.value) for f in parsed.fields]
    for before, after in zip(parsed.fields, result.parsed.fields, strict=True):
        assert after.uncertainty.confidence.rank <= before.uncertainty.confidence.rank
    assert result.parsed.uncertainty.confidence.rank <= parsed.uncertainty.confidence.rank
    if boundary.rank < Confidence.HIGH.rank or weak:
        assert result.tier is not ReadTier.READABLE
    if result.identity_fields_high:
        assert result.tier is ReadTier.READABLE and not unstable


def _gate(text: str, style: str = "apa", **kw: object) -> GateResult:
    args: dict[str, object] = {
        "boundary": Confidence.HIGH,
        "split_reasons": ("entry_split_by_line",),
        "median_length": float(len(text)),
        "author_date": True,
        "style_weak": False,
        "parse_unstable": False,
    }
    args.update(kw)
    return gate(parse_reference(text, style), text, **args)  # type: ignore[arg-type]


def test_clean_reference_is_readable_and_identity_high() -> None:
    result = _gate(APA[2])
    assert result.tier is ReadTier.READABLE
    assert result.identity_fields_high


def test_title_running_on_with_doi_is_checked_by_identifier_only() -> None:
    text = "Shahrampour, S. (2013). Online learning of dynamic parameters. arXiv. https://doi.org/10.48550/arxiv.1301.0001"
    result = _gate(text)
    assert "title_tail_ambiguous" in result.reasons
    assert result.tier is ReadTier.IDENTIFIER_ONLY
    assert not result.identity_fields_high


def test_title_running_on_without_identifier_is_unreadable() -> None:
    result = _gate("Shahrampour, S. (2013). Online learning of dynamic parameters. arXiv.")
    assert result.tier is ReadTier.UNREADABLE
    assert {"title_tail_ambiguous", "unparseable"} <= set(result.reasons)


def test_corporate_author_is_never_readable() -> None:
    result = _gate("World Health Organization. (2020). Global tuberculosis report 2020. Geneva: WHO.")
    assert "corporate_author_suspected" in result.reasons
    assert result.tier is not ReadTier.READABLE and not result.identity_fields_high


def test_unstable_parse_is_readable_but_not_identity_high() -> None:
    # a numbered list (an unstable author-year reading is not read: test_author_year_reader)
    result = _gate(APA[2], parse_unstable=True, author_date=False)
    assert result.tier is ReadTier.READABLE
    assert "parse_unstable" in result.reasons
    assert not result.identity_fields_high


@pytest.mark.parametrize(
    "kw",
    [
        {"boundary": Confidence.MEDIUM},
        {"style_weak": True},
        {"split_reasons": ("segmentation_failed",)},
    ],
)
def test_doubtful_context_is_never_readable(kw: dict[str, object]) -> None:
    result = _gate(APA[2], **kw)
    assert result.tier is not ReadTier.READABLE and not result.identity_fields_high


def test_identity_fields_high_agrees_with_the_policy() -> None:
    """The gate's flag and the verdict policy's test on the record are the same test."""
    texts = [*APA, "World Health Organization. (2020). Global tuberculosis report 2020. Geneva: WHO."]
    texts.append(
        "Saravia, L. (2017). Neutral: a stochastic model. figshare. https://doi.org/10.6084/m9.figshare.9"
    )
    reading = read_reference_list("\n".join(texts) + "\n", words=words())
    records = text_records(reading, "0" * 64, "refs.txt")
    assert len(records) == len(texts)
    for entry, record in zip(reading.entries, records, strict=True):
        assert entry.identity_fields_high == identity_fields_high(record)
    # the first two carry field_from_fallback_rule (volume/pages read by a fallback rule),
    # which the entry-level reasons inherit: not accusable either. The last one ends its title
    # at a repository name ("figshare"), so its title is settled and it is read whole.
    assert [e.identity_fields_high for e in reading.entries] == [False, False, True, False, True]
    assert reading.entries[4].parsed.field("title").value == "Neutral: a stochastic model"
    assert [e.tier for e in reading.entries][:3] == [ReadTier.READABLE] * 3


def test_a_25_entry_unnumbered_paste_is_never_one_readable_entry() -> None:
    body = " ".join(APA * 9)[: 25 * 180]
    reading = read_reference_list(body + "\n", words=words())
    assert all(e.tier is not ReadTier.READABLE for e in reading.entries if len(e.text) > 600)
