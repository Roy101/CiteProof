"""Direction controls and control characters in a pasted reference (a right-to-left override
copied from a web page, say) are shown as visible codes by every renderer, never written raw:
HTML, CSV, SARIF, report JSON, the annotated list, the problems list and the reference list
JSON/CSV. The corrected list keeps the user's text as it is (it is their text to paste back)."""

from __future__ import annotations

import json

import pytest

from citeproof.adapters.templates import load_stylesheet, template_environment
from citeproof.model.manifest import Report
from citeproof.report import reflist_exports as rx
from citeproof.report.csv_report import csv_reports
from citeproof.report.html_report import render_html
from citeproof.report.json_report import json_report, parse_json_report
from citeproof.report.sarif import to_sarif
from citeproof.report.textsafe import DIRECTION_CONTROLS, escape_controls, escape_json_bytes, has_controls
from tests.unit.report_reflist.conftest import entry

RLO = "‮"
TAIL = "fdp.exe"


@pytest.fixture(scope="module")
def tainted(report: Report) -> Report:
    """The paste_check report with a right-to-left override in the first reference."""
    record, _v = entry(report, 1)
    assert record.entry_text is not None
    text = record.entry_text.replace("Sediment transport", f"Sediment {RLO}{TAIL} transport")
    raw = record.raw_text.replace("Sediment transport", f"Sediment {RLO}{TAIL} transport")
    title = record.fields["title"]
    fields = {**record.fields, "title": title.model_copy(update={"value": f"{title.value} {RLO}{TAIL}"})}
    changed = record.model_copy(update={"entry_text": text, "raw_text": raw, "fields": fields})
    records = tuple(changed if r.record_id == record.record_id else r for r in report.result.records)
    result = report.result.model_copy(update={"records": records})
    manifest = report.manifest.model_copy(update={"result_hash": result.content_hash()})
    return report.model_copy(update={"result": result, "manifest": manifest})


def test_escape_controls() -> None:
    assert escape_controls("plain text\twith tab\n") == "plain text\twith tab\n"
    assert escape_controls(f"a{RLO}b⁦c\x07d‏") == "a[U+202E]b[U+2066]c[U+0007]d[U+200F]"
    assert all(has_controls(ch) for ch in DIRECTION_CONTROLS)
    assert not has_controls("Müller, Ø. — «Ελληνικά» עברית العربية")


def test_escape_json_bytes_round_trips() -> None:
    raw = json.dumps({"t": f"x{RLO}y"}, ensure_ascii=False).encode("utf-8")
    escaped = escape_json_bytes(raw)
    assert RLO.encode("utf-8") not in escaped and b"\\u202e" in escaped
    assert json.loads(escaped) == {"t": f"x{RLO}y"}
    assert escape_json_bytes(raw, visible=True) == b'{"t": "x[U+202E]y"}'
    clean = b'{"t": "plain"}'
    assert escape_json_bytes(clean) is clean


def _no_raw_override(data: bytes) -> None:
    assert RLO.encode("utf-8") not in data


def test_html_report_shows_the_code(tainted: Report) -> None:
    html = render_html(tainted, template_environment(), stylesheet=load_stylesheet())
    _no_raw_override(html)
    assert b"[U+202E]" + TAIL.encode() in html


def test_csv_reports_show_the_code(tainted: Report) -> None:
    files = csv_reports(tainted)
    for data in files.values():
        _no_raw_override(data)
    assert any(b"[U+202E]" in data for data in files.values())


def test_sarif_shows_the_code(tainted: Report) -> None:
    _no_raw_override(to_sarif(tainted))


def test_report_json_escapes_and_reads_back(tainted: Report) -> None:
    data = json_report(tainted)
    _no_raw_override(data)
    assert b"\\u202e" in data
    back = parse_json_report(data)
    first = next(r for r in back.result.records if r.entry_text and TAIL in r.entry_text)
    assert RLO in (first.entry_text or "")


def test_reference_list_files(tainted: Report) -> None:
    files = rx.export_files(tainted)
    for name in (rx.ANNOTATED_FILE, rx.JSON_FILE, rx.CSV_FILE):
        _no_raw_override(files[name])
    assert b"[U+202E]" in files[rx.ANNOTATED_FILE]
    assert b"[U+202E]" in files[rx.CSV_FILE]
    # the corrected list is the user's own text: kept as given, to paste back
    assert RLO.encode("utf-8") in files[rx.CORRECTED_FILE]
