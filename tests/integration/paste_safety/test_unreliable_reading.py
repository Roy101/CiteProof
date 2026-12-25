"""A pasted reference that was not read reliably is never accused, never charged with a metadata
mismatch and never corrected, whatever the registries answer (VERIFICATION_PROTOCOL.md section
7.3).

The checks run the real pipeline against :class:`~tests.support.paste_world.PasteWorld` (no
network). The list holds one reference for each outcome a reliably read reference can have:
verified, a DOI of another work, a wrong year, wrong pages, a missing DOI, a work no registry
knows (likely fabricated) and a wrong author (metadata mismatch). Each reason code that means "not
read reliably" (:data:`~citeproof.core.refparse.reasons.IDENTITY_UNRELIABLE_REASONS`) is then put
on every reference as the reader would put it, on the reference or on one of its identity fields:
no reference may then reach an accusing verdict or ``METADATA_MISMATCH``, and the corrected list
changes nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.core.refparse.reasons import (
    IDENTITY_UNRELIABLE_REASONS,
    READING_ENTRY_REASONS,
    READING_UNRELIABLE_REASONS,
)
from citeproof.formats.reflist import read_reference_list
from citeproof.model.enums import ReadTier, RunMode, Verdict
from citeproof.model.record import BibRecord
from citeproof.model.verdict import ACCUSING_VERDICTS, VerificationResult
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages import parse as parse_stage
from citeproof.report.reflist_exports import corrected_text, plan_changes, reference_lists
from tests.support.paste_world import PASTE_LIST, PasteWorld, Work
from tests.unit.formats_reflist.helpers import words

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: Verdicts a reference that was not read reliably may never receive.
NEVER: frozenset[Verdict] = ACCUSING_VERDICTS | {Verdict.METADATA_MISMATCH}

#: :data:`PASTE_LIST` and a reference whose author is not the work's (a metadata mismatch).
LIST = PASTE_LIST + (
    "8. Marquez, D. (2018). Phonological drift in isolated island dialects. Journal of Language "
    "Variation, 30(1), 77\u201398. https://doi.org/10.9999/jlv.2018.0077\n"
)


def _run(tmp_path: Path, text: str, world: PasteWorld | None = None) -> RunOutcome:
    (tmp_path / "refs.txt").write_text(text, encoding="utf-8")
    base = CiteProofConfig()
    config = base.model_copy(
        update={
            "providers": {
                n: ProviderConfig(enabled=n in {"crossref", "openalex", "doi_ra"}) for n in base.providers
            },
            "report": ReportConfig(formats=("json",), output_dir="citeproof-out"),
        }
    )
    clock = FakeClock(datetime(2026, 12, 12, 9, 0, tzinfo=UTC))
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of="2026-12-12", dry_run=True)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(tmp_path),
        network=PasteWorld() if world is None else world,
    )
    return run_pipeline(("refs.txt",), config=config, options=options, runtime=runtime)


def _pairs(outcome: RunOutcome) -> list[tuple[BibRecord, VerificationResult]]:
    records = {r.record_id: r for r in outcome.result.records}
    return [(records[v.record_id], v) for v in outcome.result.verifications]


def _with_reason(record: BibRecord, code: str, where: str) -> BibRecord:
    """``record`` with ``code`` on the reference (``where == "entry"``) or on one field."""
    if record.read_tier is ReadTier.UNREADABLE:
        return record
    if where == "entry":
        u = record.uncertainty
        return record.model_copy(
            update={"uncertainty": u.model_copy(update={"reasons": tuple(sorted({*u.reasons, code}))})}
        )
    fv = record.fields.get(where)
    if fv is None:
        return record
    u = fv.uncertainty
    fields = dict(record.fields)
    fields[where] = fv.model_copy(
        update={"uncertainty": u.model_copy(update={"reasons": tuple(sorted({*u.reasons, code}))})}
    )
    return record.model_copy(update={"fields": fields})


def _reading_with(code: str, where: str) -> Callable[..., tuple[BibRecord, ...]]:
    real = parse_stage.text_records

    def text_records(*args: object, **kwargs: object) -> tuple[BibRecord, ...]:
        return tuple(_with_reason(r, code, where) for r in real(*args, **kwargs))  # type: ignore[arg-type]

    return text_records


def _assert_held_back(outcome: RunOutcome) -> None:
    for record, v in _pairs(outcome):
        assert v.verdict not in NEVER, (v.verdict, record.raw_text)
        if record.read_tier is ReadTier.READABLE:
            assert v.verdict is not Verdict.VERIFIED_WITH_CORRECTIONS, record.raw_text
            assert not v.field_differences, record.raw_text
        assert not [c for c in plan_changes(record, v) if c.applied], record.raw_text
    for rl in reference_lists(outcome.report):
        for item in rl.items:
            assert item.corrected is None, item.text


def test_the_list_reaches_every_outcome_when_read_reliably_positive_control(tmp_path: Path) -> None:
    verdicts = [v.verdict for _, v in _pairs(_run(tmp_path, LIST))]
    assert {
        Verdict.VERIFIED,
        Verdict.VERIFIED_WITH_CORRECTIONS,
        Verdict.ID_POINTS_ELSEWHERE,
        Verdict.LIKELY_FABRICATED,
        Verdict.METADATA_MISMATCH,
    } <= set(verdicts), verdicts
    changes = [c for r, v in _pairs(_run(tmp_path, LIST)) for c in plan_changes(r, v) if c.applied]
    assert changes


@pytest.mark.parametrize("code", sorted(IDENTITY_UNRELIABLE_REASONS))
def test_a_reason_on_the_reference_holds_every_verdict_and_correction_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    monkeypatch.setattr(parse_stage, "text_records", _reading_with(code, "entry"))
    outcome = _run(tmp_path, LIST)
    assert all(v.identity_fields_high is False for _, v in _pairs(outcome))
    _assert_held_back(outcome)


@pytest.mark.parametrize(
    ("code", "where"),
    [
        ("author_list_shape_irregular", "author"),
        ("author_grammar_ambiguous", "author"),
        ("corporate_author_suspected", "author"),
        ("title_boundary_guessed", "title"),
        ("title_starts_with_name", "title"),
        ("title_contains_venue", "title"),
        ("field_boundary_ambiguous", "title"),
        ("year_ambiguous", "year"),
    ],
)
def test_a_reason_on_an_identity_field_holds_every_verdict_and_correction_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, where: str
) -> None:
    monkeypatch.setattr(parse_stage, "text_records", _reading_with(code, where))
    _assert_held_back(_run(tmp_path, LIST))


#: The fields an accusation, a metadata mismatch or a written change may rest on.
BASIS = ("title", "author", "year", "doi", "journal", "volume", "number", "pages")


def _reading_with_everywhere(code: str, fields: tuple[str, ...]) -> Callable[..., tuple[BibRecord, ...]]:
    real = parse_stage.text_records

    def text_records(*args: object, **kwargs: object) -> tuple[BibRecord, ...]:
        out = []
        for r in real(*args, **kwargs):  # type: ignore[arg-type]
            for name in fields:
                r = _with_reason(r, code, name)
            out.append(r)
        return tuple(out)

    return text_records


def _assert_not_charged(outcome: RunOutcome) -> None:
    for record, v in _pairs(outcome):
        assert v.verdict not in NEVER, (v.verdict, record.raw_text)
        assert not [c for c in plan_changes(record, v) if c.applied], record.raw_text
    for rl in reference_lists(outcome.report):
        for item in rl.items:
            assert item.corrected is None, item.text


@pytest.mark.parametrize("code", sorted(READING_ENTRY_REASONS - IDENTITY_UNRELIABLE_REASONS))
def test_any_other_reason_on_the_reference_holds_every_accusation_and_correction_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    # every code of READING_ENTRY_REASONS, including any added later, on the reference
    monkeypatch.setattr(parse_stage, "text_records", _reading_with(code, "entry"))
    _assert_not_charged(_run(tmp_path, LIST))


@pytest.mark.parametrize("code", sorted(READING_UNRELIABLE_REASONS))
def test_any_reason_on_the_fields_holds_every_accusation_and_correction_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    # every code that means "not read reliably", on every field a verdict or a change rests on
    monkeypatch.setattr(parse_stage, "text_records", _reading_with_everywhere(code, BASIS))
    _assert_not_charged(_run(tmp_path, LIST))


def test_a_mononym_title_word_with_its_doi_is_held_back_with_a_plain_reason(tmp_path: Path) -> None:
    # "Aspirin." is read as one name word, the author, and carries author_list_shape_irregular:
    # its DOI leads to a work whose title and author differ from that reading
    works = {
        "10.9999/asp.2019.0001": Work(
            "Aspirin: Drug information handbook",
            (("Mary", "Lane"),),
            2019,
            "Drug Handbooks",
            "1",
            "1",
            "1-20",
        ),
    }
    text = (
        "References\n"
        "1. Aspirin. Drug information handbook. Drug Handbooks. 2019;1(1):1-20. "
        "https://doi.org/10.9999/asp.2019.0001\n"
    )
    entry = read_reference_list(text, words=words()).entries[0]
    author = entry.parsed.field("author")
    assert author is not None and "author_list_shape_irregular" in author.uncertainty.reasons
    outcome = _run(tmp_path, text, PasteWorld(works))
    [(record, v)] = _pairs(outcome)
    assert record.read_tier is ReadTier.READABLE
    assert v.verdict is Verdict.UNVERIFIED, v.verdict
    assert not v.field_differences and not plan_changes(record, v)
    (rl,) = reference_lists(outcome.report)
    [item] = rl.items
    assert not item.changes and item.corrected is None
    assert corrected_text(rl).strip() == text.splitlines()[1].strip()
    assert "could not be read reliably (the author list has an unusual shape" in item.sentence
    assert "nothing in it was changed" in item.sentence
