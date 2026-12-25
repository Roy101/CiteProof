# ruff: noqa: RUF001
"""The safety net of the verdict and correction path for pasted reference lists: whatever the
reader gets wrong, a reading mistake never becomes a false statement or a harmful change.

* Every reason code that means "not read reliably"
  (:data:`~citeproof.core.refparse.reasons.READING_UNRELIABLE_REASONS`, listed in
  :data:`FLAGS`) is put on the reference or on each field a verdict or a change could rest on:
  no reference then receives an accusing verdict or ``METADATA_MISMATCH``, the flagged field is
  never changed, and nothing is changed when the flag is on the reference, on an identity field
  or on the DOI (``verdict.text_basis@1``, ``report.reflist_exports``).
* A DOI that names one version of a work with several (a repository version, a preprint, the
  published article) is reported, never written (``verdict.version_doi@1``).
* Volume, issue and pages are never changed from a record found by a search.
* A nickname in quotation marks among the author names is not read as the title.

Every check runs the real pipeline against the fake registries of
:class:`~tests.support.paste_world.PasteWorld` (no network).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.core.refparse.reasons import (
    IDENTITY_UNRELIABLE_REASONS,
    READING_ENTRY_REASONS,
    READING_FIELD_REASONS,
    READING_UNRELIABLE_REASONS,
)
from citeproof.core.verdict.policy import (
    TEXT_BASIS_FIELDS,
    TEXT_BASIS_RULE,
    TEXT_SEARCH_IDENTITY_RULE,
    TEXT_VERSION_SEARCH_RULE,
    VERSION_DOI_RULE,
)
from citeproof.model.enums import ReadTier, Verdict
from citeproof.pipeline.stages import parse as parse_stage
from citeproof.report.reflist_exports import plan_changes, reference_lists
from tests.integration.paste_safety.test_unreliable_reading import (
    LIST,
    NEVER,
    _pairs,
    _reading_with,
    _run,
)
from tests.support.full_reading import full_reading
from tests.support.paste_world import WORKS, PasteWorld, Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: Every reader flag that means "not read reliably", written out so that a new code must be
#: added here (and so to these tests) on purpose.
FLAGS: tuple[str, ...] = (
    "author_grammar_ambiguous",
    "author_list_shape_irregular",
    "competing_parse",
    "container_role_uncertain",
    "corporate_author_suspected",
    "date_unparseable",
    "dehyphenation_ambiguous",
    "doi_reading_alternatives",
    "entry_boundary_uncertain",
    "entry_merged_suspected",
    "entry_too_long",
    "entry_too_short",
    "field_boundary_ambiguous",
    "field_from_fallback_rule",
    "glued_label",
    "identifier_annotated",
    "identifier_cut_short",
    "identifier_glued_to_text",
    "identifier_unparseable",
    "invisible_control_characters",
    "line_break_in_identifier",
    "line_break_inside_word",
    "locator_role_uncertain",
    "missing_expected_delimiter",
    "name_form_differs",
    "name_unparseable",
    "nested_quotes",
    "no_year_no_identifier",
    "numbers_inside_title",
    "pages_unparseable",
    "parse_unstable",
    "quoted_name_in_authors",
    "running_header_suspected",
    "segmentation_failed",
    "style_checked_by_doi_only",
    "style_detection_weak",
    "style_undetected",
    "text_encoding_damaged",
    "title_boundary_guessed",
    "title_contains_venue",
    "title_internal_abbreviation",
    "title_overlaps_emphasis",
    "title_starts_with_name",
    "title_tail_ambiguous",
    "unparseable",
    "year_ambiguous",
)
#: The fields of a reference read from plain text that a verdict or a change can rest on.
FIELDS: tuple[str, ...] = ("author", "doi", "journal", "number", "pages", "title", "volume", "year")
#: A flag on one of these fields holds back every change of the reference.
WHOLE: frozenset[str] = frozenset({"author", "doi", "title", "year"})


def test_the_flag_list_is_the_registry_list() -> None:
    assert set(FLAGS) == READING_UNRELIABLE_REASONS
    assert IDENTITY_UNRELIABLE_REASONS <= READING_UNRELIABLE_REASONS
    assert READING_ENTRY_REASONS | READING_FIELD_REASONS == READING_UNRELIABLE_REASONS
    assert not READING_ENTRY_REASONS & READING_FIELD_REASONS
    assert set(FIELDS) <= set(TEXT_BASIS_FIELDS)


def _assert_safe(tmp_path: Path, where: str) -> None:
    outcome = _run(tmp_path, LIST)
    for record, v in _pairs(outcome):
        assert v.verdict not in NEVER, (v.verdict, record.raw_text)
        applied = [c for c in plan_changes(record, v) if c.applied]
        assert not [c for c in applied if c.field == where], (where, record.raw_text)
        if where == "entry" or where in WHOLE:
            assert not applied, (where, record.raw_text)


@pytest.mark.parametrize("code", sorted(READING_ENTRY_REASONS))
def test_a_flag_on_the_reference_holds_back_every_accusation_and_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    monkeypatch.setattr(parse_stage, "text_records", _reading_with(code, "entry"))
    _assert_safe(tmp_path, "entry")


@pytest.mark.parametrize("where", FIELDS)
@pytest.mark.parametrize("code", FLAGS)
def test_a_flag_on_any_field_holds_back_every_accusation_and_that_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, where: str
) -> None:
    monkeypatch.setattr(parse_stage, "text_records", _reading_with(code, where))
    _assert_safe(tmp_path, where)


def test_the_text_basis_rule_holds_back_an_accusation_positive_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # unflagged, the list reaches an accusing verdict and a metadata mismatch; a flag on the
    # pages alone (not an identity field) holds both back through verdict.text_basis@1
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    before = {v.verdict for _, v in _pairs(_run(tmp_path / "a", LIST))}
    assert {Verdict.ID_POINTS_ELSEWHERE, Verdict.LIKELY_FABRICATED, Verdict.METADATA_MISMATCH} <= before
    monkeypatch.setattr(parse_stage, "text_records", _reading_with("numbers_inside_title", "pages"))
    pairs = _pairs(_run(tmp_path / "b", LIST))
    held = [v for _, v in pairs if any(t.rule == TEXT_BASIS_RULE for t in v.trace)]
    assert held and all(v.verdict is Verdict.UNVERIFIED and v.identity_fields_high for v in held)


# ----------------------------------------------------------------------------- versions of a work
_LIMPETS = "10.9999/mel.2020.0201"


def _versioned(relation: str) -> dict[str, Work]:
    works = dict(WORKS)
    w = works[_LIMPETS]
    works[_LIMPETS] = Work(
        w.title, w.authors, w.year, w.journal, w.volume, w.issue, w.pages, ((relation, ("10.9999/v.0001",)),)
    )
    return works


@pytest.mark.parametrize("relation", ["has-preprint", "is-preprint-of", "is-version-of", "has-version"])
def test_a_doi_of_another_version_of_the_work_is_never_proposed(tmp_path: Path, relation: str) -> None:
    # reference 2 prints the DOI of another work; the work that matches its title, authors,
    # year, venue and pages has a DOI that names one version of a work with several. Which
    # version the list means is not known, so no DOI is proposed at all
    # (verdict.text_version_search@1; earlier versions reported it for review)
    outcome = _run(tmp_path, LIST, PasteWorld(_versioned(relation)))
    pairs = {r.raw_text[:2]: (r, v) for r, v in _pairs(outcome)}
    record, v = pairs["2."]
    assert v.verdict is Verdict.ID_POINTS_ELSEWHERE
    assert any(t.rule == TEXT_VERSION_SEARCH_RULE for t in v.trace)
    assert not [c for c in plan_changes(record, v) if c.field == "doi" and c.after == _LIMPETS]
    (rl,) = reference_lists(outcome.report)
    item = next(i for i in rl.items if i.record.record_id == record.record_id)
    assert item.corrected is None


def test_a_doi_of_a_work_without_versions_is_still_proposed_positive_control(tmp_path: Path) -> None:
    # without versions the matching work's DOI is named, but only reported: a printed DOI of
    # another work is never replaced (reflist.doi_elsewhere@2)
    pairs = {r.raw_text[:2]: (r, v) for r, v in _pairs(_run(tmp_path, LIST))}
    record, v = pairs["2."]
    assert not any(t.rule == VERSION_DOI_RULE for t in v.trace)
    (change,) = [c for c in plan_changes(record, v) if c.field == "doi"]
    assert not change.applied and change.after == _LIMPETS


# ----------------------------------------------------------------------------- search-found locators
def test_pages_from_a_record_found_by_a_search_are_never_written(tmp_path: Path) -> None:
    text = (
        "References\n"
        "1. Haddad, F., & Pritchard, O. (2016). Groundwater recharge beneath irrigated orchards. Journal of "
        "Hydrological Exchange, 21(2), 33–50.\n"
    )
    [(record, v)] = _pairs(_run(tmp_path, text))
    pages = [c for c in plan_changes(record, v) if c.field == "pages"]
    assert pages and not any(c.applied for c in pages)
    assert "never changed from such a record" in pages[0].note


# ----------------------------------------------------------------------------- nicknames
@pytest.mark.parametrize(
    "line",
    [
        "1. Albrecht K “Klara”, Moreno P. Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics. 2019;12(3):145–167. doi:10.9999/jfd.2019.0145",
        "1. Albrecht K “Klara”. Sediment transport in braided river channels. Journal of Fluvial "
        "Dynamics. 2019;12(3):145–167. doi:10.9999/jca.2022.0001",
        "Albrecht, K. “Klara” . (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–167. https://doi.org/10.9999/jca.2022.0001",
    ],
)
def test_a_quoted_nickname_is_never_read_as_the_title_of_an_accused_reference(
    tmp_path: Path, line: str
) -> None:
    [(record, v)] = _pairs(_run(tmp_path, "References\n" + line + "\n"))
    assert record.read_tier is not ReadTier.READABLE
    assert "quoted_name_in_authors" in record.uncertainty.reasons
    assert v.verdict not in NEVER
    assert not [c for c in plan_changes(record, v) if c.applied]


# ----------------------------------------------------------------------------- identity of a search match
def test_an_identity_difference_with_a_search_found_record_is_not_charged(tmp_path: Path) -> None:
    # no DOI: the record is found by a search and its title differs in a word. It may be another work, or
    # the registry may be wrong, so nothing is charged, linked or changed
    text = (
        "References\n"
        "1. Castellanos, D. (2018). Phonological change in isolated island dialects. Journal of Language "
        "Variation, 30(1), 77–98.\n"
    )
    outcome = _run(tmp_path, text)
    [(record, v)] = _pairs(outcome)
    assert record.read_tier is ReadTier.READABLE and v.identity_fields_high
    assert v.verdict is Verdict.UNVERIFIED and not v.field_differences and v.best_match is None
    assert any(t.rule == TEXT_SEARCH_IDENTITY_RULE for t in v.trace)
    assert not plan_changes(record, v)
    (rl,) = reference_lists(outcome.report)
    (item,) = rl.items
    assert item.sentence.startswith("A similar work was found in Crossref, but its title differs")


def test_the_same_difference_through_the_reference_s_own_doi_is_charged_positive_control(
    tmp_path: Path,
) -> None:
    text = (
        "References\n"
        "1. Marquez, D. (2018). Phonological drift in isolated island dialects. Journal of Language "
        "Variation, 30(1), 77–98. https://doi.org/10.9999/jlv.2018.0077\n"
    )
    [(_, v)] = _pairs(_run(tmp_path, text))
    assert v.verdict is Verdict.METADATA_MISMATCH


# ----------------------------------------------------------------------------- venue read with extra words
@pytest.mark.parametrize(
    "line",
    [
        # Chicago notes and bibliography: an abbreviated journal with its volume glued on
        "Castellanos, D. “Phonological Drift in Isolated Island Dialects.” J. Lang. V. 30, no. 1 "
        "(2018): 77–98. https://doi.org/10.9999/jlv.2018.0077.",
        # Harvard: volume and issue read into the journal after a comma
        "Castellanos, D. (2018) “Phonological drift in isolated island dialects”, J. Lang. Var., 30(1), "
        "pp. 77–98. doi:10.9999/jlv.2018.0077.",
    ],
)
def test_a_venue_read_with_its_volume_is_not_a_venue_difference(tmp_path: Path, line: str) -> None:
    with full_reading():
        [(record, v)] = _pairs(_run(tmp_path, "References\n" + line + "\n"))
    assert record.read_tier is ReadTier.READABLE
    assert v.verdict is not Verdict.METADATA_MISMATCH
    assert not [d for d in v.field_differences if d.field in ("journal", "booktitle")]


def test_another_venue_with_its_volume_is_still_a_difference_positive_control(tmp_path: Path) -> None:
    line = (
        "Castellanos, D. (2018) “Phonological drift in isolated island dialects”, Coastal Geol. Rev., "
        "30(1), pp. 77–98. doi:10.9999/jlv.2018.0077."
    )
    with full_reading():
        [(_, v)] = _pairs(_run(tmp_path, "References\n" + line + "\n"))
    assert v.verdict is Verdict.METADATA_MISMATCH
    assert [d for d in v.field_differences if d.field in ("journal", "booktitle")]


# ----------------------------------------------------------------------------- registry names held whole
def _unsplit_names() -> dict[str, Work]:
    works = dict(WORKS)
    w = works["10.9999/jlv.2018.0077"]
    works["10.9999/jlv.2018.0077"] = Work(
        w.title, (("", "Diego Castellanos"),), w.year, w.journal, w.volume, w.issue, w.pages
    )
    return works


class _CrossrefNamesOnly(PasteWorld):
    """OpenAlex lists no authors, so only the Crossref names are compared."""

    def _openalex(self, doi: str) -> dict[str, object]:
        return {**super()._openalex(doi), "authorships": []}


def test_a_registry_name_held_whole_is_not_another_family(tmp_path: Path) -> None:
    line = (
        "1. Castellanos, D. (2018). Phonological drift in isolated island dialects. Journal of Language "
        "Variation, 30(1), 77–98. https://doi.org/10.9999/jlv.2018.0077"
    )
    with full_reading():
        [(record, v)] = _pairs(
            _run(tmp_path, "References\n" + line + "\n", _CrossrefNamesOnly(_unsplit_names()))
        )
    assert record.read_tier is ReadTier.READABLE
    assert v.verdict is not Verdict.METADATA_MISMATCH
    assert not [d for d in v.field_differences if d.field == "author"]


def test_another_family_against_a_name_held_whole_still_differs_positive_control(tmp_path: Path) -> None:
    line = (
        "1. Marquez, D. (2018). Phonological drift in isolated island dialects. Journal of Language "
        "Variation, 30(1), 77–98. https://doi.org/10.9999/jlv.2018.0077"
    )
    with full_reading():
        [(_, v)] = _pairs(_run(tmp_path, "References\n" + line + "\n", _CrossrefNamesOnly(_unsplit_names())))
    assert v.verdict is Verdict.METADATA_MISMATCH
    assert [d for d in v.field_differences if d.field == "author"]
