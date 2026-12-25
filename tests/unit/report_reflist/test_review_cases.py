# ruff: noqa: RUF001
"""Cases from the review of the reference-list outputs, each run end to end on a small registry
world (:class:`tests.support.paste_world.PasteWorld`, no network):

* the corrected list is the user's text with only the changed details replaced: text the
  parser did not put into a field, the DOI form and the dash of untouched parts are kept;
* a registry record that may be another version of the work (venue differs, year one off
  without pages) does not change year, volume, issue or pages; a year one off is review;
* a DOI of another work is replaced only on a match of title, every author family name and
  year with nothing of venue and pages disagreeing (not an editorial by another author, not an
  erratum with other pages), and the sentence does not assert it;
* fields written in from a registry carry the registry evidence, not the parser's provenance;
* the sentences name the real reason (one field "differs"; a matched work without a
  registered DOI; a DOI-only reference whose DOI leads to a record);
* checking the corrected list again changes nothing (idempotence).
"""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.model.enums import ProvenanceKind, ReadTier, RunMode, Verdict
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.report import reflist_exports as rx
from citeproof.report.json_report import parse_json_report
from tests.support.paste_world import PASTE_LIST, WORKS, PasteWorld, Work

ALBRECHT = (("Klara", "Albrecht"), ("Pablo", "Moreno"))
BRENNAN = (("Laura T.", "Brennan"), ("Rafael", "Ochoa"))
LIMPETS = "Thermal tolerance of intertidal limpets under repeated heat waves"
CASTELLANOS = Work(
    "Phonological drift in isolated island dialects",
    (("Diego", "Castellanos"),),
    2018,
    "Journal of Language Variation",
    "30",
    "1",
    "77-98",
)
CASTELLANOS_REF = (
    "Castellanos, D. (2018). Phonological drift in isolated island dialects. Journal of Language "
    "Variation, 30(1), 77–98. https://doi.org/10.9999/jlv.2018.0077"
)


def _run(text: str, works: dict[str, Work]) -> rx.ReferenceList:
    root = Path(tempfile.mkdtemp(prefix="reflist-case-"))
    (root / "refs.txt").write_text(text, encoding="utf-8")
    base = CiteProofConfig()
    config = base.model_copy(
        update={
            "providers": {
                n: ProviderConfig(enabled=n in {"crossref", "openalex", "doi_ra"}) for n in base.providers
            },
            "report": ReportConfig(formats=("json", "reflist"), output_dir="out"),
        }
    )
    clock = FakeClock(datetime(2026, 12, 12, 9, 0, tzinfo=UTC))
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of="2026-12-12", dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(root), network=PasteWorld(works))
    outcome = run_pipeline(("refs.txt",), config=config, options=options, runtime=runtime)
    (rl,) = rx.reference_lists(parse_json_report(outcome.outputs["report.json"]))
    return rl


# A DOI suffix of four characters: a shorter one at the end of a reference reads as cut short
# (identifier_cut_short), and such a reference is never corrected.
def _journal(i: int, title: str, authors: tuple[tuple[str, str], ...], year: int) -> tuple[str, Work]:
    return f"10.9999/x.000{i}", Work(
        title, authors, year, "Journal of Fluvial Dynamics", "12", "3", "145-167"
    )


# --------------------------------------------------------------------------------- lossless


def test_corrected_reference_keeps_every_part_the_parser_did_not_read() -> None:
    works = dict(
        [
            _journal(1, "Sediment transport in braided river channels", ALBRECHT, 2019),
            _journal(2, "Thermal tolerance of intertidal limpets", (("Laura", "Brennan"),), 2020),
            _journal(4, "Grain boundary diffusion in sintered ceramics", (("Marek", "Dvorak"),), 2021),
            _journal(5, "Groundwater recharge beneath irrigated orchards", (("Fatima", "Haddad"),), 2016),
        ]
    )
    refs = [
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels (J. Doe, Trans.). "
        "Journal of Fluvial Dynamics, 12(3), 145–160. https://doi.org/10.9999/x.0001 (Original work published 1950)",
        "Brennan, L. (2020). Thermal tolerance of intertidal limpets. Journal of Fluvial Dynamics, 12(3), "
        "145–160. PMID: 31234567. https://doi.org/10.9999/x.0002",
        "Dvorak, M. (2021). Grain boundary diffusion in sintered ceramics. Journal of Fluvial Dynamics, 12(3), "
        "145–160. Retrieved from https://repository.example.org/item/42 https://doi.org/10.9999/x.0004",
        "Haddad, F. (2016). Groundwater recharge beneath irrigated orchards. Journal of Fluvial Dynamics, "
        "12(3), 145–160. https://doi.org/10.9999/x.0005 (Cited in Smith, 2020)",
    ]
    rl = _run("\n".join(refs) + "\n", works)
    changed = [item for item in rl.items if item.corrected is not None]
    # the first title is read with its translator note, so it does not agree with the record its
    # DOI leads to: the DOI does not anchor the pages change, which is only reported
    assert len(changed) == 3
    first, *rest = rl.items
    assert first.corrected is None and not first.applied
    assert [(c.field, c.applied) for c in first.changes] == [("pages", False)]
    for item, ref in zip(rest, refs[1:], strict=True):
        assert [c.describe() for c in item.applied] == ["pages: 145–160 -> 145–167"]
        assert item.corrected == ref.replace("145–160", "145–167")
    expected = [refs[0], *(r.replace("145–160", "145–167") for r in refs[1:])]
    assert rx.corrected_text(rl) == "\n".join(expected) + "\n"


def test_corrected_reference_keeps_the_doi_form_and_the_dash_of_the_list() -> None:
    works = dict([_journal(1, "Sediment transport in braided river channels", ALBRECHT, 2019)])
    ref = (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. "
        "Journal of Fluvial Dynamics, 12(3), 145-160. doi:10.9999/x.0001"
    )
    (item,) = _run(ref + "\n", works).items
    assert item.corrected == ref.replace("145-160", "145-167")


def test_names_and_notes_of_a_changed_reference_are_kept() -> None:
    old = "4. Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics."
    new = "4. Dvorak, Marek and Anna Lindqvist (2021). Grain boundary diffusion in sintered ceramics."
    text = PASTE_LIST.replace(old, new).replace(
        "45(4), 512–533.", "45(4), 512–533. Special issue on interfaces."
    )
    assert text != PASTE_LIST
    rl = _run(text, dict(WORKS))
    dvorak = next(i for i in rl.items if i.text.startswith("4. Dvorak"))
    assert dvorak.corrected == dvorak.text.replace("512–533", "512–530")
    assert "Special issue on interfaces." in dvorak.corrected and "Marek and Anna" in dvorak.corrected


# --------------------------------------------------------------------------------- other versions


def test_a_record_of_another_version_changes_no_year() -> None:
    works = {
        "10.9999/eartharxiv.x7k2": Work(
            "Sediment transport in braided river channels", ALBRECHT, 2019, "EarthArXiv", "", "", ""
        ),
        "10.9999/jfd.2020.0145": Work(
            "Sediment transport in braided river channels",
            ALBRECHT,
            2020,
            "Journal of Fluvial Dynamics",
            "12",
            "3",
            "145-167",
        ),
    }
    ref = (
        "1. Albrecht, K., & Moreno, P. (2020). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–167. https://doi.org/10.9999/eartharxiv.x7k2"
    )
    (item,) = _run(ref + "\n", works).items
    assert item.corrected is None
    (year,) = [c for c in item.changes if c.field == "year"]
    assert not year.applied and "another version" in year.note


# --------------------------------------------------------------------------------- DOI of another work


def _elsewhere(case_works: dict[str, Work], ref: str) -> rx.ListItem:
    works = {"10.9999/jlv.2018.0077": CASTELLANOS, **case_works}
    rl = _run(ref + "\n" + CASTELLANOS_REF + "\n", works)
    return rl.items[0]


def test_an_editorial_by_another_author_does_not_replace_the_doi() -> None:
    item = _elsewhere(
        {
            "10.9999/mel.2020.ed4": Work(
                "Editorial: Advances in marine ecology",
                (("Hui", "Wang"),),
                2020,
                "Marine Ecology Letters",
                "8",
                "4",
                "301-302",
            )
        },
        "Wang, L., & Chen, Y. (2020). Editorial: Advances in marine ecology. Marine Ecology Letters, 8(2), 1–3. "
        "https://doi.org/10.9999/jlv.2018.0077",
    )
    assert item.verification is not None and item.verification.verdict is Verdict.ID_POINTS_ELSEWHERE
    assert item.corrected is None and not item.applied
    assert "probably" not in item.sentence and "10.9999/mel.2020.ed4" not in item.sentence


def test_an_erratum_with_other_pages_does_not_replace_the_doi() -> None:
    item = _elsewhere(
        {"10.9999/mel.2020.0999": Work(LIMPETS, BRENNAN, 2020, "Marine Ecology Letters", "8", "4", "450")},
        f"Brennan, L. T., & Ochoa, R. (2020). {LIMPETS}. Marine Ecology Letters, 8(2), 201–219. "
        "https://doi.org/10.9999/jlv.2018.0077",
    )
    assert item.corrected is None and not item.applied


def test_the_right_work_is_named_but_its_doi_is_not_written_in() -> None:
    item = _elsewhere(
        {
            "10.9999/mel.2020.0201": Work(
                LIMPETS, BRENNAN, 2020, "Marine Ecology Letters", "8", "2", "201-219"
            )
        },
        f"Brennan, L. T., & Ochoa, R. (2020). {LIMPETS}. Marine Ecology Letters, 8(2), 201–219. "
        "https://doi.org/10.9999/jlv.2018.0077",
    )
    assert not item.applied and item.corrected is None
    (doi,) = [c for c in item.changes if c.field == "doi"]
    assert doi.review and not doi.applied and doi.after == "10.9999/mel.2020.0201"
    assert {r.provider for r in doi.refs} & {"crossref", "datacite", "doi_ra"}
    assert "has the DOI 10.9999/mel.2020.0201" in item.sentence
    assert "compare by hand" in item.sentence


# --------------------------------------------------------------------------------- provenance, wording


def test_a_field_from_a_registry_carries_its_evidence() -> None:
    rl = _run(PASTE_LIST, dict(WORKS))
    dvorak = next(i for i in rl.items if i.text.startswith("4. Dvorak"))
    (changed,) = dvorak.applied
    assert changed.op == "change" and changed.field == "pages"
    record = rx._with_changes(dvorak.record, dvorak.applied)
    pages = record.fields["pages"]
    assert pages.provenance.kind is ProvenanceKind.PROVIDER and pages.provenance.evidence
    title = record.fields["title"]
    assert title.provenance.kind is not ProvenanceKind.PROVIDER
    # a DOI found for a reference that prints none is reported, never added
    haddad = next(i for i in rl.items if i.text.startswith("5. Haddad"))
    assert haddad.applied == () and [(c.field, c.op) for c in haddad.changes] == [("doi", "add")]
    assert "doi" not in rx._with_changes(haddad.record, haddad.applied).fields
    bib = rx.export_files(_report(PASTE_LIST))[rx.BIB_FILE].decode("utf-8")
    assert "changed pages: 512\u2013533 -> 512\u2013530 (value from Crossref)" in bib
    assert "@article{haddad2016groundwater," in bib and "10.9999/jhe.2016.0033" not in bib


def _report(text: str):  # type: ignore[no-untyped-def]
    root = Path(tempfile.mkdtemp(prefix="reflist-case-"))
    (root / "refs.txt").write_text(text, encoding="utf-8")
    base = CiteProofConfig()
    config = base.model_copy(
        update={
            "providers": {
                n: ProviderConfig(enabled=n in {"crossref", "openalex", "doi_ra"}) for n in base.providers
            },
            "report": ReportConfig(formats=("json",), output_dir="out"),
        }
    )
    clock = FakeClock(datetime(2026, 12, 12, 9, 0, tzinfo=UTC))
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of="2026-12-12", dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(root), network=PasteWorld(dict(WORKS)))
    outcome = run_pipeline(("refs.txt",), config=config, options=options, runtime=runtime)
    return parse_json_report(outcome.outputs["report.json"])


def test_one_differing_field_differs() -> None:
    works = {
        "10.9999/jfd.2019.0145": WORKS["10.9999/jfd.2019.0145"],
        "10.9999/jlv.2018.0077": CASTELLANOS,
    }
    ref = (
        "1. Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–167. https://doi.org/10.9999/jfd.2019.0154"
    )
    rl = _run(ref + "\n2. " + CASTELLANOS_REF + "\n", works)
    item = rl.items[0]
    assert item.verification is not None and item.verification.verdict is Verdict.METADATA_MISMATCH
    assert "its DOI differs." in item.sentence


def test_a_doi_only_reference_whose_doi_resolves_is_not_called_not_found() -> None:
    works = {
        "10.9999/jlv.2018.0077": CASTELLANOS,
        "10.9999/mel.2020.0201": Work(LIMPETS, BRENNAN, 2020, "Marine Ecology Letters", "8", "2", "201-219"),
    }
    ref = (
        f"2. Brennan, L. T., & Ochoa, R. (2020). {LIMPETS}. In M. Ruiz (Ed.), Coastal ecology handbook "
        "(pp. 33–58). Springer. https://doi.org/10.9999/jlv.2018.0077"
    )
    rl = _run("1. " + CASTELLANOS_REF + "\n" + ref + "\n", works)
    item = rl.items[1]
    if item.read_tier is not ReadTier.IDENTIFIER_ONLY:  # pragma: no cover - depends on the grammar
        pytest.skip("read as a full reference")
    assert "Not found" not in item.sentence
    assert "DOI leads to a registry record" in item.sentence


# --------------------------------------------------------------------------------- idempotence


def test_checking_the_corrected_list_again_changes_nothing() -> None:
    first = _run(PASTE_LIST, dict(WORKS))
    corrected = rx.corrected_text(first)
    assert first.counts["changed"] >= 1
    second = _run(corrected, dict(WORKS))
    assert [c.describe() for i in second.items for c in i.applied] == []
    assert rx.corrected_text(second) == corrected
