"""Conversion of a synthetic dataset: integrity checks, escaping, gold, baseline, determinism."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from citeproof_bench.external.badalova_mayr import (
    BASELINE_FILE,
    GOLD_FILE,
    MANIFEST_FILE,
    NOTICE_FILE,
    IntegrityError,
    baseline,
    baseline_differences,
    baseline_markdown,
    check_counts,
    check_file,
    check_record,
    convert,
    escape_reference,
    load_gold,
    parse_csv,
    rate,
    sha256_hex,
)
from citeproof_bench.external.pins import PinnedRecord

from citeproof.formats.bbl.thebibliography import parse_thebibliography

Synthetic = tuple[PinnedRecord, dict[str, bytes]]


# -- integrity --------------------------------------------------------------------------------


def test_record_matching_the_pin_has_no_problems(
    synthetic: Synthetic, record_factory: Callable[..., dict[str, object]]
) -> None:
    pin, _ = synthetic
    assert check_record(record_factory(pin), pin) == []


def test_record_differences_are_all_listed(
    synthetic: Synthetic, record_factory: Callable[..., dict[str, object]]
) -> None:
    pin, _ = synthetic
    record = record_factory(
        pin,
        id=2,
        metadata={
            "version": "0.0.2",
            "publication_date": pin.publication_date,
            "title": pin.title,
            "license": {"id": "cc-by-nc-4.0"},
        },
        files=[{"key": "data.csv", "size": 1}, {"key": "extra.bin", "size": 3}],
    )
    problems = check_record(record, pin)
    assert "record id is 2, expected 1" in problems
    assert "version is '0.0.2', expected '0.0.1'" in problems
    assert "licence id is 'cc-by-nc-4.0', expected 'cc-by-4.0'" in problems
    assert any("not on the allow-list" in p for p in problems)
    assert any(p.startswith("file list is") for p in problems)
    assert any(p.startswith("size of data.csv is 1") for p in problems)


def test_missing_metadata_is_a_difference(synthetic: Synthetic) -> None:
    pin, _ = synthetic
    problems = check_record({}, pin)
    assert any(p.startswith("licence id is None") for p in problems)
    assert any(p.startswith("record id is None") for p in problems)


def test_check_file(synthetic: Synthetic) -> None:
    pin, files = synthetic
    assert check_file("data.csv", files["data.csv"], pin) == []
    tampered = files["data.csv"].replace(b"Doe", b"Dob")
    problems = check_file("data.csv", tampered, pin)
    assert len(problems) == 1 and "SHA-256" in problems[0]
    assert any("bytes, expected" in p for p in check_file("data.csv", tampered + b"x", pin))
    assert check_file("other.csv", b"", pin) == ["other.csv is not a pinned file of record 1"]


def test_convert_refuses_tampered_or_missing_files(synthetic: Synthetic) -> None:
    pin, files = synthetic
    with pytest.raises(IntegrityError) as err:
        convert({**files, "data.csv": files["data.csv"].replace(b"Doe", b"Dob")}, pin)
    assert any("SHA-256" in p for p in err.value.problems)
    with pytest.raises(IntegrityError) as err:
        convert({"data.csv": files["data.csv"]}, pin)
    assert err.value.problems == ("README.md is missing",)


def test_convert_refuses_wrong_counts_and_baseline(
    synthetic: Synthetic, pin_factory: Callable[..., PinnedRecord]
) -> None:
    pin, files = synthetic
    from dataclasses import replace

    from citeproof_bench.external.pins import BaselinePin, DocumentPin

    wrong = replace(
        pin,
        documents=(DocumentPin("P1", 2, 2, 0), pin.documents[1]),
        baseline=(BaselinePin("CheckIfExist", "checkifexist", 9, 1, 1, 0, "1.00", "0.50"), *pin.baseline[1:]),
    )
    with pytest.raises(IntegrityError) as err:
        convert(files, wrong)
    problems = err.value.problems
    assert any(p.startswith("P1 has (references, verified, problematic) = (2, 1, 1)") for p in problems)
    assert any(p.startswith("baseline of CheckIfExist is") for p in problems)


# -- parsing ----------------------------------------------------------------------------------


def test_parse_csv_rows(csv_factory: Callable[..., bytes]) -> None:
    rows = parse_csv(csv_factory())
    assert [r.key for r in rows] == ["P1_R1", "P1_R2", "P2_R1"]
    assert [r.row for r in rows] == [1, 2, 3]
    assert rows[0].document_title == "Doc one"
    assert rows[0].reference.endswith("https://example.org/a_b.")  # trailing whitespace stripped
    assert rows[2].reference.startswith(" Müller")  # leading whitespace kept in the gold string
    assert dict(rows[1].flags)["hallucitechecker"] is True
    assert rows[1].problematic and not rows[0].problematic


def test_parse_csv_sorts_numerically(csv_factory: Callable[..., bytes]) -> None:
    base = "P1,T,U,V,2026,R{n},Ref {n},verified,flagged,flagged,flagged,flagged,flagged,flagged"
    rows = parse_csv(csv_factory(tuple(base.format(n=n) for n in (10, 2, 1))))
    assert [r.reference_number for r in rows] == [1, 2, 10]


def test_parse_csv_requires_bom(csv_factory: Callable[..., bytes]) -> None:
    with pytest.raises(IntegrityError, match="BOM"):
        parse_csv(csv_factory(bom=False))


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("P1,T,U,V,2026,R1,Ref,unknown,flagged,flagged,flagged,flagged,flagged,flagged", "manual_label"),
        ("P1,T,U,V,2026,R1,Ref,verified,yes,flagged,flagged,flagged,flagged,flagged", "checkifexist"),
        ("X1,T,U,V,2026,R1,Ref,verified,flagged,flagged,flagged,flagged,flagged,flagged", "document_id"),
        ("P1,T,U,V,2026,7,Ref,verified,flagged,flagged,flagged,flagged,flagged,flagged", "reference_number"),
        ("P1,T,U,V,2026,R1,  ,verified,flagged,flagged,flagged,flagged,flagged,flagged", "empty reference"),
        ("P1,T,U,V,2026,R1,Ref,verified", "cells"),
    ],
)
def test_parse_csv_rejects_bad_rows(csv_factory: Callable[..., bytes], row: str, message: str) -> None:
    with pytest.raises(IntegrityError) as err:
        parse_csv(csv_factory((row,)))
    assert any(message in p for p in err.value.problems)


def test_parse_csv_rejects_duplicates_and_bad_header(csv_factory: Callable[..., bytes]) -> None:
    row = "P1,T,U,V,2026,R1,Ref,verified,flagged,flagged,flagged,flagged,flagged,flagged"
    with pytest.raises(IntegrityError, match="repeats P1 R1"):
        parse_csv(csv_factory((row, row)))
    data = csv_factory().replace(b"bibcheck", b"bibchecker")
    with pytest.raises(IntegrityError, match="header"):
        parse_csv(data)
    with pytest.raises(IntegrityError, match="UTF-8"):
        parse_csv(b"\xef\xbb\xbf\xff\xfe")
    with pytest.raises(IntegrityError, match="empty"):
        parse_csv(b"\xef\xbb\xbf")


def test_check_counts(synthetic: Synthetic) -> None:
    pin, files = synthetic
    rows = parse_csv(files["data.csv"])
    assert check_counts(rows, pin) == []
    problems = check_counts(rows[:2], pin)
    assert "documents are ['P1'], expected ['P1', 'P2']" in problems


# -- LaTeX ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "latex"),
    [
        ("Smith & Jones, 50% #1", r"Smith \& Jones, 50\% \#1"),
        ("a_b ^ ~ $x$", r"a\_b \textasciicircum{} \textasciitilde{} \$x\$"),
        ("{x} \\y", r"\{x\} \textbackslash{}y"),
        ("Müller", r"M{\"u}ller"),
        ("see https://ex.org/a_b%20c.", r"see \url{https://ex.org/a_b%20c}."),
        ("(https://ex.org/x)", r"(\url{https://ex.org/x})"),
        ("https://ex.org/f(1)", r"\url{https://ex.org/f(1)}"),
        ("http://dl.acm.org/ doi/1", r"\url{http://dl.acm.org/} doi/1"),
        ("https://ex.org/{x}", r"https://ex.org/\{x\}"),
        ("Plain text, 2020. pp. 1?2", "Plain text, 2020. pp. 1?2"),
    ],
)
def test_escape_reference(text: str, latex: str) -> None:
    assert escape_reference(text) == latex


def test_bbl_round_trips_through_the_reader(synthetic: Synthetic) -> None:
    pin, files = synthetic
    conversion = convert(files, pin)
    gold = {g.key: g for g in conversion.gold}
    seen: list[str] = []
    for doc in ("P1", "P2"):
        text = conversion.files[f"{doc}.bbl"].decode("utf-8")
        parsed = parse_thebibliography(text)
        assert parsed.found
        for item in parsed.items:
            seen.append(item.key)
            # The reader decodes \textasciicircum{} to U+02C6 (modifier letter circumflex).
            decoded = item.text.replace("\u02c6", "^")
            assert " ".join(decoded.split()) == " ".join(gold[item.key].reference.split())
    assert seen == ["P1_R1", "P1_R2", "P2_R1"]


def test_bbl_does_not_contain_labels(synthetic: Synthetic) -> None:
    pin, files = synthetic
    conversion = convert(files, pin)
    for name in ("P1.bbl", "P2.bbl"):
        text = conversion.files[name].decode("utf-8")
        for word in ("verified", "problematic", "flagged"):
            assert word not in text


# -- gold, baseline and outputs ---------------------------------------------------------------


def test_gold_records(synthetic: Synthetic) -> None:
    pin, files = synthetic
    conversion = convert(files, pin)
    first, second, third = conversion.gold
    assert (first.key, first.logical_key, first.case_id) == ("P1_R1", "key:p1_r1", "X-P1")
    assert (first.authors_label, first.gold_class, first.in_gen) == ("verified", "bm_verified", True)
    assert first.unsafe_verdicts == ("LIKELY_FABRICATED",)
    assert (second.gold_class, second.in_gen, second.unsafe_verdicts) == ("bm_problematic", False, ())
    assert third.case_id == "X-P2" and third.split == "test" and third.suite == "X"
    assert first.provenance.source_sha256 == sha256_hex(files["data.csv"])
    assert first.provenance.licence_id == "cc-by-4.0"
    assert load_gold(conversion.files[GOLD_FILE]) == conversion.gold


def test_gold_validation_rejects_inconsistent_items(synthetic: Synthetic) -> None:
    pin, files = synthetic
    line = convert(files, pin).files[GOLD_FILE].decode("utf-8").splitlines()[0]
    item = json.loads(line)
    changes: tuple[dict[str, object], ...] = (
        {"gold_class": "bm_problematic"},
        {"in_gen": False},
        {"key": "P2_R1"},
        {"logical_key": "key:P1_R1"},
        {"unsafe_verdicts": []},
        {"tool_flags": {"bibcheck": True}},
        {"corruptions": ["C-YEAR"]},
        {"reference": "x "},
        {"case_id": "X-P9"},
    )
    for change in changes:
        with pytest.raises(ValueError):
            load_gold((json.dumps({**item, **change}) + "\n").encode())


def test_baseline_equals_pins_and_file(synthetic: Synthetic) -> None:
    pin, files = synthetic
    conversion = convert(files, pin)
    assert baseline_differences(conversion.baseline, pin) == []
    from_gold = baseline((not g.in_gen, g.tool_flags) for g in conversion.gold)
    assert from_gold == conversion.baseline
    stored = json.loads(conversion.files[BASELINE_FILE])
    assert stored["verified"] == 2 and stored["problematic"] == 1
    assert [t["tool"] for t in stored["tools"]] == [b.tool for b in pin.baseline]
    assert stored["tools"][0]["fp_rate"] == {"numerator": 1, "denominator": 2, "value": "0.500000"}
    table = baseline_markdown(conversion.baseline)
    assert "| CheckIfExist | 1 | 1 | 1 | 0 | 1.00 | 0.50 |" in table


def test_baseline_with_no_positives_reports_null() -> None:
    rows = baseline([(False, {c: False for c in _COLUMNS})])
    assert rows[0].recall.value is None and rows[0].recall.denominator == 0
    assert "n/a" in baseline_markdown(rows)


_COLUMNS = ("checkifexist", "hallucitechecker", "hallucinator", "halref", "refchecker", "bibcheck")


@pytest.mark.parametrize(
    ("num", "den", "value"),
    [(1, 2, "0.500000"), (1, 3, "0.333333"), (2, 3, "0.666667"), (0, 5, "0.000000"), (5, 5, "1.000000")],
)
def test_rate(num: int, den: int, value: str) -> None:
    assert rate(num, den).value == value


def test_two_decimal_rounding_is_half_even(synthetic: Synthetic) -> None:
    from citeproof_bench.external.badalova_mayr import _round_half_even

    assert _round_half_even(1, 8, 2) == "0.12"  # 0.125 -> 0.12
    assert _round_half_even(3, 8, 2) == "0.38"  # 0.375 -> 0.38
    assert _round_half_even(31, 36, 2) == "0.86"
    assert _round_half_even(20, 68, 2) == "0.29"


def test_manifest_and_notice(synthetic: Synthetic) -> None:
    pin, files = synthetic
    conversion = convert(files, pin)
    manifest = json.loads(conversion.files[MANIFEST_FILE])
    outputs = {o["name"]: o["sha256"] for o in manifest["outputs"]}
    assert set(outputs) == set(conversion.files) - {MANIFEST_FILE}
    for name, digest in outputs.items():
        assert sha256_hex(conversion.files[name]) == digest
    assert manifest["source"]["licence_id"] == "cc-by-4.0"
    assert [d["document_id"] for d in manifest["documents"]] == ["P1", "P2"]
    notice = conversion.files[NOTICE_FILE].decode()
    assert "Badalova, F. and Mayr, P." in notice and "Changes made to the source" in notice


def test_conversion_is_deterministic(synthetic: Synthetic) -> None:
    pin, files = synthetic
    assert convert(files, pin).files == convert(dict(reversed(files.items())), pin).files
