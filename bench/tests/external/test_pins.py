"""The pins of suite X equal what EVALUATION.md section 2.13 states."""

from __future__ import annotations

import re
from pathlib import Path

from citeproof_bench.external.pins import BADALOVA_MAYR_PINS, LICENCE_ALLOW_LIST, TOOLS, pinned_record

REPO_ROOT = Path(__file__).resolve().parents[3]


def _section() -> str:
    text = (REPO_ROOT / "EVALUATION.md").read_text(encoding="utf-8")
    start = text.index("### 2.13 Suite `X`")
    end = text.index("### 2.14", start)
    return text[start:end]


def _table(section: str, header_start: str) -> list[list[str]]:
    lines = section.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith(header_start))
    rows: list[list[str]] = []
    for line in lines[i + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([c.strip().strip("`") for c in line.strip().strip("|").split("|")])
    return rows


def test_one_pinned_version() -> None:
    assert [p.version for p in BADALOVA_MAYR_PINS] == ["1.3.0"]
    assert pinned_record("1.3.0") is BADALOVA_MAYR_PINS[0]
    assert pinned_record("1.2.0") is None


def test_record_facts_match_evaluation_md() -> None:
    section = _section()
    pin = BADALOVA_MAYR_PINS[0]
    assert f"Zenodo record {pin.record_id}" in section
    assert f"DOI `{pin.doi}`" in section
    assert f"version {pin.version} (published {pin.publication_date})" in section
    assert f"`metadata.license.id = {pin.licence_id}`" in section
    assert pin.licence_id in LICENCE_ALLOW_LIST
    assert f'"{pin.title}"' in section


def test_file_pins_match_evaluation_md() -> None:
    rows = _table(_section(), "| File | Bytes | SHA-256 |")
    documented = {name: (int(size.replace(",", "")), sha) for name, size, sha in rows}
    pinned = {f.name: (f.size, f.sha256) for f in BADALOVA_MAYR_PINS[0].files}
    assert pinned == documented


def test_document_counts_match_evaluation_md() -> None:
    rows = _table(_section(), "| Document | References |")
    documented = [(d, int(n), int(v), int(p)) for d, n, v, p in rows if d != "Total"]
    total = next(r for r in rows if r[0] == "Total")
    pin = BADALOVA_MAYR_PINS[0]
    assert [(d.document_id, d.references, d.verified, d.problematic) for d in pin.documents] == documented
    assert sum(d.references for d in pin.documents) == int(total[1]) == 104
    assert sum(d.verified for d in pin.documents) == int(total[2]) == 68
    assert sum(d.problematic for d in pin.documents) == int(total[3]) == 36


def test_baseline_pins_match_evaluation_md() -> None:
    rows = _table(_section(), "| Tool | TP | TN | FP | FN |")
    documented = [(t, int(tp), int(tn), int(fp), int(fn), rec, fpr) for t, tp, tn, fp, fn, rec, fpr in rows]
    pin = BADALOVA_MAYR_PINS[0]
    assert [(b.tool, b.tp, b.tn, b.fp, b.fn, b.recall, b.fp_rate) for b in pin.baseline] == documented
    assert [(b.tool, b.column) for b in pin.baseline] == list(TOOLS)


def test_tools_are_named_in_evaluation_md() -> None:
    section = _section()
    names = re.search(r"six tools: (.+?)\. The CSV", section)
    assert names is not None
    assert [n.strip() for n in names.group(1).replace(" and ", ", ").split(",")] == [t for t, _ in TOOLS]
