# ruff: noqa: RUF001
"""The outputs of a plain-text reference list (report.reflist_exports): the change planner
(spans, overrun and formatting-only guards, the user's DOI form and dash, review marks), the
DOI replacement rule both ways, the corrected list (order, untouched text, nothing deleted,
left-out changes), the JSON/CSV/.bib files and their determinism."""

from __future__ import annotations

import json

import pytest

from citeproof.model.enums import Confidence, MatchDecision, ReadTier, Verdict
from citeproof.model.fields import Uncertainty
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.report import reflist_exports as rx
from tests.unit.report_reflist.conftest import entry

# --------------------------------------------------------------------------------- helpers


def _with_field_confidence(record: BibRecord, name: str, confidence: Confidence) -> BibRecord:
    fv = record.fields[name]
    fields = {
        **record.fields,
        name: fv.model_copy(
            update={"uncertainty": Uncertainty(confidence=confidence, reasons=("field_boundary_ambiguous",))}
        ),
    }
    return record.model_copy(update={"fields": fields})


def _with_level(v: VerificationResult, field: str, level: str) -> VerificationResult:
    assert v.best_match is not None
    comps = tuple(
        c.model_copy(update={"level": level}) if c.field == field else c for c in v.best_match.comparisons
    )
    return v.model_copy(update={"best_match": v.best_match.model_copy(update={"comparisons": comps})})


def _doi(changes: tuple[rx.Change, ...]) -> rx.Change:
    return next(c for c in changes if c.field == "doi")


# --------------------------------------------------------------------------------- DOI of another work


def test_even_a_high_match_never_replaces_a_doi_of_another_work(report: Report) -> None:
    # ``reflist.doi_elsewhere@2``: the reference may cite the matching work with a wrong DOI, or
    # mix two works; the text cannot tell, so the matching work's DOI is only reported
    record, v = entry(report, 2)
    assert v is not None and v.verdict is Verdict.ID_POINTS_ELSEWHERE
    assert rx.high_identity_match(v)
    assert rx.printed_doi_names_other_work(v)
    c = _doi(rx.plan_changes(record, v))
    assert not c.applied and c.review
    assert (c.before, c.after) == ("10.9999/jfd.2019.0145", "10.9999/mel.2020.0201")
    assert "may combine two works" in c.note and c.note.endswith("Compare by hand.")
    assert c.evidence, "the reported DOI carries its evidence"


@pytest.mark.parametrize(
    "weaken",
    [
        pytest.param(
            lambda r, v: (r, v.model_copy(update={"identity_fields_high": False})), id="identity-not-high"
        ),
        pytest.param(
            lambda r, v: (
                r,
                v.model_copy(
                    update={
                        "best_match": v.best_match.model_copy(update={"decision": MatchDecision.POSSIBLE})
                    }
                ),
            ),
            id="possible-match",
        ),
        pytest.param(lambda r, v: (r, _with_level(v, "year", "pm1")), id="year-off-by-one"),
        pytest.param(lambda r, v: (r, _with_level(v, "title", "similar")), id="title-similar"),
        pytest.param(lambda r, v: (r, _with_level(v, "authors", "diff")), id="authors-differ"),
        pytest.param(lambda r, v: (r, v.model_copy(update={"best_match": None})), id="no-best-match"),
        pytest.param(lambda r, v: (_with_field_confidence(r, "doi", Confidence.LOW), v), id="low-source-doi"),
    ],
)
def test_anything_less_than_a_high_match_only_reports_the_doi(report: Report, weaken) -> None:  # type: ignore[no-untyped-def]
    record, v = entry(report, 2)
    record, v = weaken(record, v)
    changes = rx.plan_changes(record, v)
    assert changes and not any(c.applied for c in changes)
    c = _doi(changes)
    assert c.review and not c.applied and c.note


def test_low_source_doi_is_review_never_a_correction(report: Report) -> None:
    for number in (2, 3, 4, 5):
        record, v = entry(report, number)
        if "doi" not in record.fields:
            continue
        low = _with_field_confidence(record, "doi", Confidence.LOW)
        changes = rx.plan_changes(low, v)
        assert changes, number
        assert all(not c.applied and c.review for c in changes), number
        assert all("not read reliably" in c.note for c in changes), number


# --------------------------------------------------------------------------------- span patches


def test_pages_are_patched_and_a_year_is_only_reported(report: Report) -> None:
    record, v = entry(report, 3)
    (year,) = rx.plan_changes(record, v)
    # a year one off is only reported: the record the reference's DOI leads to does not agree with
    # it on the year, so the DOI does not anchor a change (preprint, online-first and print years
    # differ legitimately)
    assert not year.applied and year.review and (year.before, year.after) == ("2017", "2018")
    assert "tied to this reference" in year.note
    record, v = entry(report, 4)
    (pages,) = rx.plan_changes(record, v)
    assert (pages.before, pages.after) == ("512\u2013533", "512\u2013530"), "the user's en dash is kept"


def test_a_doi_found_for_a_reference_without_one_is_reported_not_added(report: Report) -> None:
    record, v = entry(report, 5)
    (add,) = rx.plan_changes(record, v)
    # a work can have several DOIs (preprint, reprint, co-published version): never added
    assert add.op == "add" and not add.applied and add.review
    assert add.after == "10.9999/jhe.2016.0033" and "not added" in add.note
    text = rx._patched(record, (add,), "doi:")
    assert text == "5. " + (record.entry_text or "").removeprefix("5. ")
    assert "10.9999/jhe" not in text


def test_formatting_only_difference_is_not_patched(report: Report) -> None:
    record, v = entry(report, 4)
    assert v is not None
    diff = v.field_differences[0]
    same = diff.model_copy(update={"after": "512-533"})  # only the dash differs
    (c,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (same,)}))
    assert not c.applied and "formatting" in c.note


def test_overrun_is_not_patched(report: Report) -> None:
    record, v = entry(report, 4)
    assert v is not None
    diff = v.field_differences[0]
    part = diff.model_copy(update={"after": "512"})  # the registry value is a prefix of the text
    (c,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (part,)}))
    assert not c.applied and "part of your text" in c.note


def test_title_change_is_always_review(report: Report) -> None:
    record, v = entry(report, 4)
    assert v is not None and "title" in record.fields
    diff = v.field_differences[0].model_copy(
        update={
            "field": "title",
            "before": record.fields["title"].value,
            "after": "Grain-boundary diffusion in sintered oxide ceramics",
        }
    )
    (c,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (diff,)}))
    assert c.applied and c.review


def test_title_in_another_case_convention_is_only_reported(report: Report) -> None:
    record, v = entry(report, 4)
    assert v is not None
    diff = v.field_differences[0].model_copy(
        update={
            "field": "title",
            "before": record.fields["title"].value,
            "after": "Grain-Boundary Diffusion in Sintered Oxide Ceramics",
        }
    )
    (c,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (diff,)}))
    assert not c.applied and c.review and "capitalisation" in c.note


def test_uncertain_field_is_only_reported(report: Report) -> None:
    record, v = entry(report, 4)
    low = _with_field_confidence(record, "pages", Confidence.MEDIUM)
    (c,) = rx.plan_changes(low, v)
    assert not c.applied and "not read reliably" in c.note


@pytest.mark.parametrize(
    "verdict", [Verdict.LIKELY_FABRICATED, Verdict.UNVERIFIED, Verdict.NOT_CHECKED, Verdict.VERIFIED]
)
def test_no_change_without_a_correcting_verdict(report: Report, verdict: Verdict) -> None:
    record, v = entry(report, 3)
    assert v is not None
    assert rx.plan_changes(record, v.model_copy(update={"verdict": verdict})) == ()


def test_unreadable_reference_is_never_changed(report: Report) -> None:
    record, v = entry(report, 7)
    assert record.read_tier is ReadTier.UNREADABLE
    assert v is not None
    forced = v.model_copy(update={"verdict": Verdict.VERIFIED_WITH_CORRECTIONS})
    assert rx.plan_changes(record, forced) == ()


# --------------------------------------------------------------------------------- the list


def test_list_items_in_order_with_plain_labels(report: Report) -> None:
    (rl,) = rx.reference_lists(report)
    assert [i.number for i in rl.items] == list(range(1, 8))
    assert [i.label for i in rl.items] == [
        "Verified",
        "Identifier points elsewhere",
        "Verified with corrections",
        "Verified with corrections",
        "Verified with corrections",
        "Likely fabricated",
        rx.UNREADABLE_LABEL,
    ]
    # a printed DOI of another work is reported, not written in
    assert not rl.items[1].review and rl.items[1].corrected is None and rl.items[1].reported
    assert rl.items[6].corrected is None and rl.items[5].corrected is None
    assert rl.style == "apa" and rl.style_confidence == "high"


def test_corrected_list_deletes_nothing_and_keeps_user_text(report: Report) -> None:
    (rl,) = rx.reference_lists(report)
    text = rx.corrected_text(rl)
    lines = text.split("\n")
    assert text.endswith("\n") and not text.endswith("\n\n")
    assert len(lines) - 1 == len(rl.items)
    for item, line in zip(rl.items, lines, strict=False):
        if item.corrected is None:
            assert line == item.text


def test_left_out_change_keeps_the_users_text(report: Report) -> None:
    (rl,) = rx.reference_lists(report)
    brennan = rl.items[1]
    text = rx.corrected_text(rl, skip=[brennan.record.record_id])
    assert text.split("\n")[1] == brennan.text
    assert "10.9999/mel.2020.0201" not in text.split("\n")[1]
    assert (
        rx.corrected_text(rl, skip=[i.record.record_id for i in rl.items])
        == "\n".join(i.text for i in rl.items) + "\n"
    )


def test_problems_text_lists_only_references_needing_attention(report: Report) -> None:
    (rl,) = rx.reference_lists(report)
    text = rx.problems_text(rl)
    assert "Albrecht" not in text
    for name in ("Brennan", "Castellanos", "Dvorak", "Haddad", "Kowalczyk", "see also the notes"):
        assert name in text


# --------------------------------------------------------------------------------- files


def test_export_files_are_deterministic(report: Report) -> None:
    first = rx.export_files(report)
    assert sorted(first) == sorted(
        [rx.CORRECTED_FILE, rx.ANNOTATED_FILE, rx.JSON_FILE, rx.CSV_FILE, rx.BIB_FILE]
    )
    assert rx.export_files(report) == first


def test_json_export_is_stable_and_complete(report: Report) -> None:
    data = json.loads(rx.export_files(report)[rx.JSON_FILE])
    (lst,) = data["lists"]
    assert [e["verdict"] for e in lst["references"]][:2] == ["VERIFIED", "ID_POINTS_ELSEWHERE"]
    doi = next(c for c in lst["references"][1]["changes"] if c["field"] == "doi")
    assert doi["applied"] is False and doi["after"] == "10.9999/mel.2020.0201"


def test_bib_keys_are_deterministic_and_cover_readable_references(report: Report) -> None:
    bib = rx.export_files(report)[rx.BIB_FILE].decode("utf-8")
    keys = [line.split("{", 1)[1].rstrip(",") for line in bib.splitlines() if line.startswith("@")]
    assert len(keys) == len(set(keys)) and keys
    assert any(k.startswith("albrecht2019") for k in keys)
    # the printed DOI, as in the corrected list: a DOI of another work is not replaced
    assert "10.9999/jfd.2019.0145" in bib and "10.9999/mel.2020.0201" not in bib


def test_no_files_without_a_reference_list(outcome: RunOutcome) -> None:
    from citeproof.report.json_report import parse_json_report

    report = parse_json_report(outcome.outputs["report.json"])
    empty = report.model_copy(
        update={"result": report.result.model_copy(update={"records": (), "verifications": ()})}
    )
    assert rx.reference_lists(empty) == ()
    assert rx.export_files(empty) == {}


# --------------------------------------------------------------------------------- wording


def test_every_verdict_has_a_plain_label_and_tone() -> None:
    for verdict in Verdict:
        assert rx.PLAIN_LABEL[verdict]
        assert rx.PLAIN_TONE[verdict]


_ACCUSING = ("fake", "hallucinated", "invalid", "fabricated", "wrong", "error")


def test_unreadable_and_not_found_sentences_never_accuse(report: Report) -> None:
    (rl,) = rx.reference_lists(report)
    texts = [rl.items[6].sentence, rl.items[6].label, *(text for _code, text in rx._UNREADABLE_REASONS)]
    record, v = entry(report, 3)
    assert v is not None
    for verdict in (Verdict.UNVERIFIED, Verdict.UNRESOLVED, Verdict.NOT_CHECKED):
        texts.append(rx._sentence(record, v.model_copy(update={"verdict": verdict}), ()))
        texts.append(rx.PLAIN_LABEL[verdict])
    doi_only = record.model_copy(update={"read_tier": ReadTier.IDENTIFIER_ONLY})
    texts.append(rx._sentence(doi_only, v.model_copy(update={"verdict": Verdict.UNVERIFIED}), ()))
    for text in texts:
        low = text.casefold()
        for word in _ACCUSING:
            assert word not in low, (word, text)


# --------------------------------------------------------------------------------- the page around it


def test_an_unreadable_reference_is_not_said_to_have_no_registry_answer(report: Report) -> None:
    from citeproof.report.html_report import NOT_CHECKED_WITH_UNREADABLE, build_view

    view = build_view(report)
    assert view.unreadable == 1
    words = f"{view.headline.key} {view.headline.rest}"
    assert "1 could not be read, so it was not looked up" in words
    assert "no answer from any registry" not in words
    meanings = {code: meaning for _label, _tone, meaning, code in view.verdict_meanings}
    assert meanings["NOT_CHECKED"] == NOT_CHECKED_WITH_UNREADABLE


def test_the_list_uses_the_verdict_names_of_every_other_page(report: Report) -> None:
    from citeproof.report.html_report import VERDICT_LABEL

    assert rx.PLAIN_LABEL is VERDICT_LABEL
    (rl,) = rx.reference_lists(report)
    fabricated = rl.items[5]
    assert fabricated.label == "Likely fabricated"
    assert fabricated.kept_note is not None and "Kept as given" in fabricated.kept_note
    assert rl.items[0].kept_note is None


def test_the_sentence_does_not_repeat_the_change(report: Report) -> None:
    (rl,) = rx.reference_lists(report)
    for item in rl.items:
        assert "Changed:" not in item.sentence and "->" not in item.sentence


def test_the_pasted_name_is_the_canonical_one() -> None:
    from citeproof.formats.detect import PASTED_NAME
    from citeproof.formats.reflist.canonical import PASTED_FILE_NAME

    assert rx.PASTED_NAME == PASTED_FILE_NAME == PASTED_NAME


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (
            "Heavy quarkonium production at collider energies",
            "Heavy quarkonium production at collider energies: Factorization and evolution",
            "Heavy quarkonium production at collider energies: Factorization and evolution",
        ),
        (
            "COVID-19 and the economy",
            "COVID-19 and the economy of Germany",
            "COVID-19 and the economy of Germany",
        ),
        (
            "Coastal erosion under storm surges",
            "Coastal erosion under storm surges: A monitoring study",
            "Coastal erosion under storm surges: A monitoring study",
        ),
        (
            "The economy of germany in 1800-1923.",
            "The economy of Germany in 1800-1930",
            "The economy of germany in 1800-1930.",
        ),
        ("Why we sleep?", "Why We Sleep: The New Science", None),
        (
            "Heavy Quarkonium Production at Collider Energies",
            "Heavy quarkonium production at collider energies: Factorization and evolution",
            None,
        ),
    ],
    ids=[
        "subtitle-colon",
        "proper-noun",
        "subtitle-article",
        "final-period",
        "question-title-case",
        "title-case-user",
    ],
)
def test_a_title_edit_keeps_punctuation_and_case(before: str, after: str, expected: str | None) -> None:
    assert rx._title_like(before, after) == expected


# -- pages that agree (reflist.pages_overlap@1) --------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "registry", "agree"),
    [
        ("40-58", "40-58", True),
        ("40-58", "40-59", True),  # the same first page
        ("40-58", "41-58", True),  # most pages shared
        ("40-58", "57-70", True),  # two pages shared
        ("40-58", "58-59", False),  # touches at the last page: the next item, an erratum
        ("120-140", "100-120", False),  # touches at the first page
        ("40-58", "70-80", False),
        ("40", "40-58", True),
    ],
)
def test_pages_agree_only_on_more_than_a_touching_page(printed: str, registry: str, agree: bool) -> None:
    assert rx._pages_agree(printed, registry) is agree


# -- an abbreviated last page (reflist.page_abbreviation@1) --------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("1307–8", "1299-1308", "1299–1308"),  # the hundreds change: written in full
        ("1307–08", "1299-1308", "1299–1308"),
        ("480–1", "473-481", "473–81"),
        ("441-5", "438-445", "438-45"),
        ("12-5", "10-15", "10-15"),  # one or two digits: written in full
        ("2210–21", "2205-2216", "2205–16"),
        ("40–58", "41-59", "41–59"),
    ],
)
def test_an_abbreviated_last_page_is_never_misread(before: str, after: str, expected: str) -> None:
    assert rx._pages_like(before, after) == expected


# -- a venue printed but not read (reflist.venue_unread@1) ---------------------------------------


def _spanned(record: BibRecord, text: str, spans: dict[str, str]) -> BibRecord:
    fields = {}
    for name, value in spans.items():
        start = text.index(value)
        base = record.fields.get(name) or record.fields["title"]
        fields[name] = base.model_copy(update={"value": value, "text_span": (start, start + len(value))})
    return record.model_copy(update={"entry_text": text, "fields": fields})


def test_a_venue_word_that_no_field_was_read_from_is_unread(report: Report) -> None:
    record, _ = entry(report, 1)
    text = "Orvanto, I. (2011). Fen fever in lowland villages. Euro Fen : Bulletin of Fevers, 16(3), 19–27."
    spanned = _spanned(
        record,
        text,
        {"title": "Fen fever in lowland villages", "volume": "16", "number": "3", "pages": "19–27"},
    )
    assert rx._venue_unread(spanned)


def test_a_reference_with_no_venue_text_has_no_unread_venue(report: Report) -> None:
    record, _ = entry(report, 1)
    text = "Orvanto, I. (2011). Fen fever in lowland villages. 16(3), 19–27. https://doi.org/10.9999/Fen.1"
    spanned = _spanned(
        record,
        text,
        {"title": "Fen fever in lowland villages", "volume": "16", "number": "3", "pages": "19–27"},
    )
    assert not rx._venue_unread(spanned)
