"""HTML validity of the static report: well-formed, unique ids, scoped headers, landmarks,
working in-page links, escaping and the self-contained guarantee (no external resources)."""

from __future__ import annotations

import re
import shutil
from functools import cache
from pathlib import Path

import pytest

from citeproof.branding import TAGLINE_LINKS, tagline_html
from citeproof.model.manifest import Report
from tests.unit.report_html.helpers import check_html, csp_style_hash, render
from tests.unit.report_html.sample import HOSTILE, sample_report


@cache
def _verify_bib_report() -> Report:
    from tests.golden.verify_bib.scenario import run_replay

    return run_replay().report


def _dedupe_report(tmp: Path) -> Report:
    from tests.golden.dedupe.test_dedupe_golden import PATHS, PROJECT
    from tests.integration.style_compare.helpers import pipeline

    for name in PATHS:
        shutil.copy(PROJECT / name, tmp / name)
    return pipeline(tmp, PATHS, command="dedupe").report


def assert_valid(data: bytes) -> None:
    """Every structural requirement of the report, shared by all scenarios."""
    assert data.endswith(b"\n")
    text = data.decode("utf-8")
    assert text.startswith('<!DOCTYPE html>\n<html lang="en">')
    check = check_html(data)
    assert check.errors == []

    # unique ids and working in-page links
    duplicates = sorted({i for i in check.ids if check.ids.count(i) > 1})
    assert duplicates == []
    ids = set(check.ids)
    # the only links out are the names of the footer's closing line
    outside = [h for h in check.hrefs if not h.startswith("#")]
    assert outside == [link.url for link in TAGLINE_LINKS], outside
    for href in check.hrefs:
        if href in outside:
            continue
        assert href.startswith("#"), f"external or relative link in the static report: {href}"
        assert href[1:] in ids, f"link to a missing anchor: {href}"
    for value in check.ids:
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", value), value

    # every table header cell has a scope
    for tag, attrs in check.tags:
        if tag == "th":
            assert attrs.get("scope") in ("col", "row"), attrs

    # landmarks, skip link, one h1 and no skipped heading levels
    names = [t for t, _ in check.tags]
    for landmark in ("header", "nav", "main", "footer"):
        assert names.count(landmark) == 1, landmark
    main = next(a for t, a in check.tags if t == "main")
    assert main.get("id") == "main"
    skip = next(a for t, a in check.tags if t == "a")
    assert skip.get("href") == "#main" and skip.get("class") == "skip-link"
    assert check.headings.count(1) == 1
    for prev, cur in zip(check.headings, check.headings[1:], strict=False):
        assert cur <= prev + 1, f"heading level jumps from h{prev} to h{cur}"

    # self-contained: no scripts, no external stylesheets, images, frames or forms
    for forbidden in ("script", "link", "img", "iframe", "object", "embed", "form", "base"):
        assert forbidden not in names, forbidden
    for _tag, attrs in check.tags:
        assert "style" not in attrs, "inline style attributes are not allowed"
        assert "src" not in attrs
        assert not any(k.startswith("on") for k in attrs), "event handler attribute"
    assert _only_in_text(text.replace(tagline_html(), ""))

    # exactly one embedded stylesheet, allowed by its hash in the CSP and nothing else
    styles = [t for t in names if t == "style"]
    assert len(styles) == 1
    style = "".join(check.style_text)
    csp = next(a for t, a in check.tags if t == "meta" and a.get("http-equiv") == "Content-Security-Policy")
    content = str(csp.get("content"))
    assert f"style-src '{csp_style_hash(style)}'" in content
    assert "default-src 'none'" in content
    assert "script-src 'none'" in content


def _only_in_text(text: str) -> bool:
    """URLs may appear as escaped text (registry values), never as attributes."""
    return not re.search(r"""(?:href|src|action)\s*=\s*["']?https?:""", text)


def test_sample_report_is_valid() -> None:
    assert_valid(render(sample_report()))


def test_untrusted_values_are_escaped() -> None:
    text = render(sample_report()).decode("utf-8")
    assert "<script" not in text
    assert HOSTILE not in text
    assert "&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt; &amp; &#34;quoted&#34;" in text
    # a token of the style diff that looks like markup stays text
    assert "<b>" not in text and "&lt;b&gt;" in text


def test_private_and_volatile_manifest_fields_are_not_shown() -> None:
    report = sample_report()
    from datetime import UTC, datetime

    manifest = report.manifest.model_copy(
        update={
            "started_at": datetime(2026, 12, 11, 9, 0, 1, tzinfo=UTC),
            "finished_at": datetime(2026, 12, 11, 9, 7, 59, tzinfo=UTC),
        }
    )
    text = render(Report(manifest=manifest, result=report.result, rules=report.rules)).decode("utf-8")
    assert "build-host.example" not in text
    assert "09:00:01" not in text and "09:07:59" not in text
    assert render(Report(manifest=manifest, result=report.result, rules=report.rules)) == render(report)


@pytest.mark.integration
def test_verify_bib_report_is_valid() -> None:
    report = _verify_bib_report()
    data = render(report)
    assert_valid(data)
    text = data.decode("utf-8")
    # every reference has a detail section and a verdict, written as text
    for record in report.result.records:
        assert f'id="ref-{record.record_id.replace(":", "-")}"' in text
    assert text.count('data-verdict="LIKELY_FABRICATED"') >= 3
    assert "Likely fabricated" in text
    assert "Duplicate detection did not run for this command." in text


@pytest.mark.integration
def test_dedupe_report_is_valid(tmp_path: Path) -> None:
    report = _dedupe_report(tmp_path)
    assert report.result.duplicate_groups
    data = render(report)
    assert_valid(data)
    text = data.decode("utf-8")
    for group in report.result.duplicate_groups:
        assert f'id="dup-{group.group_id}"' in text
    assert "Key migration map" in text
    assert "is a preprint of" in text
    assert "Verification did not run for this command" in text
