"""A list in a style checked by DOI only, through the real pipeline (no network).

In 0.2.0 every grammar but ``chicago`` and ``harvard`` is capped (EVALUATION.md section 13.30).
With the style in ``DOI_ONLY_STYLES`` (a per-style release switch) a reference is looked up by its DOI alone: its title is
never searched, nothing is accused, no detail is changed in the corrected list, and the report
says why in plain words.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.formats import reflist
from citeproof.model.enums import ReadTier, RunMode, Verdict
from citeproof.model.verdict import ACCUSING_VERDICTS
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.report import reflist_exports
from citeproof.report.json_report import parse_json_report
from citeproof.report.reflist_exports import (
    BY_DOI_NOTE,
    DOI_ONLY_NOTE,
    DOI_ONLY_STYLE_NOTE,
    NO_DOI_LABEL,
    UNREADABLE_LABEL,
    problems_text,
    reference_lists,
)
from tests.support.paste_world import PasteWorld

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: APA: a real work with its DOI but a wrong year and volume, an invented work without a DOI,
#: and a real work without its DOI.
_LIST = (
    "Albrecht, K., & Moreno, P. (2018). Sediment transport in braided river channels. Journal of "
    "Fluvial Dynamics, 13(3), 145-167. https://doi.org/10.9999/jfd.2019.0145\n\n"
    "Okonkwo, C., & Lindqvist, M. (2021). Quantum coherence in migratory songbird navigation "
    "circuits. Journal of Avian Neurophysics, 4(2), 33-51.\n\n"
    "Brennan, L. T., Ochoa, R., & Sato, H. (2020). Thermal tolerance of intertidal limpets under "
    "repeated heat waves. Marine Ecology Letters, 8(2), 201-219.\n"
)


def _run(tmp_path: Path, world: PasteWorld | None = None) -> RunOutcome:
    (tmp_path / "refs.txt").write_text(_LIST, encoding="utf-8")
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


def test_shipped_an_apa_list_is_checked_by_doi_only(tmp_path: Path) -> None:
    """The shipped configuration: APA is capped (corpus-v3), so nothing is written in."""
    assert "apa" in reflist.DOI_ONLY_STYLES
    assert reflist.DOI_ONLY_STYLES == reflist_exports.DOI_ONLY_STYLES
    (rl,) = reference_lists(parse_json_report(_run(tmp_path).outputs["report.json"]))
    assert rl.style == "apa"
    assert rl.style_name == "APA"
    assert rl.style_line == f"Read as APA (detected). {DOI_ONLY_STYLE_NOTE}"
    assert [i.read_tier for i in rl.items] == [
        ReadTier.IDENTIFIER_ONLY,
        ReadTier.UNREADABLE,
        ReadTier.UNREADABLE,
    ]
    assert not [c for i in rl.items for c in i.changes if c.applied]


def test_without_the_cap_the_list_is_read_and_corrected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the cap emptied (the development configuration) the list is checked in full."""
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset())
    monkeypatch.setattr(reflist_exports, "DOI_ONLY_STYLES", frozenset())
    (rl,) = reference_lists(parse_json_report(_run(tmp_path).outputs["report.json"]))
    assert rl.style == "apa"
    assert [i.read_tier for i in rl.items] == [ReadTier.READABLE] * 3
    assert rl.items[0].verification is not None
    assert rl.items[0].verification.verdict is Verdict.VERIFIED_WITH_CORRECTIONS


def test_a_capped_style_is_checked_by_doi_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """APA capped to DOI only: looked up by DOI alone, nothing accused, nothing written in."""
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset({"apa"}))
    monkeypatch.setattr(reflist_exports, "DOI_ONLY_STYLES", frozenset({"apa"}))
    world = PasteWorld()
    outcome = _run(tmp_path, world)
    (rl,) = reference_lists(parse_json_report(outcome.outputs["report.json"]))
    assert rl.style == "apa"
    assert rl.style_name == "APA"
    assert rl.style_line == f"Read as APA (detected). {DOI_ONLY_STYLE_NOTE}"
    with_doi, invented, no_doi = rl.items
    assert with_doi.read_tier is ReadTier.IDENTIFIER_ONLY
    assert invented.read_tier is ReadTier.UNREADABLE
    assert no_doi.read_tier is ReadTier.UNREADABLE
    # said once, in the lead; each reference says only what happened to it
    assert with_doi.label.endswith(f"({BY_DOI_NOTE})")
    assert DOI_ONLY_NOTE not in with_doi.label
    for item in (invented, no_doi):
        # readable, but without a DOI: not checked, not "could not be read"
        assert item.label == NO_DOI_LABEL != UNREADABLE_LABEL
        assert item.sentence.startswith("It has no DOI")
    for item in rl.items:
        assert "checked by DOI only" not in item.sentence
    assert rl.summary.startswith("3 references: 1 checked by DOI, 2 not checked (no DOI);")
    assert "could not be read" not in rl.summary and "partly read" not in rl.summary
    assert problems_text(rl).startswith(DOI_ONLY_STYLE_NOTE)
    report = parse_json_report(outcome.outputs["report.json"])
    messages = {
        i.rule_id: i.message for i in report.result.issues if i.rule_id in {"CP-EXT-004", "CP-EXT-005"}
    }
    assert "checked by DOI only" in messages["CP-EXT-004"]
    assert "could not be read" not in messages["CP-EXT-004"]
    assert "checked by DOI only" in messages["CP-EXT-005"]
    assert "could not be read" not in messages["CP-EXT-005"]
    assert [c.field for c in with_doi.changes] == ["volume", "year"]
    for item in rl.items:
        verdict = item.verification.verdict if item.verification is not None else Verdict.NOT_CHECKED
        assert verdict not in ACCUSING_VERDICTS
        assert verdict is not Verdict.METADATA_MISMATCH
        assert not [c for c in item.changes if c.applied]
        assert item.corrected is None
    # no title was searched: every request names a DOI
    assert world.requests
    for request in world.requests:
        assert "10.9999/jfd.2019.0145" in request.url.lower(), request.url
