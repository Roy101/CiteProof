"""Report builders for the JSON, CSV and diff tests.

``base_report`` is the small, fully valid report of the contract tests (two records, one
verification, one issue with a fix, one duplicate group, manifest with a host name).
``with_result`` swaps parts of its analysis result and re-computes the result hash, so the
``Report`` validator still holds.
"""

from __future__ import annotations

from typing import Any

from citeproof.model.manifest import AnalysisResult, Report
from tests.test_contracts import make_report

__all__ = ["base_report", "with_result"]


def base_report() -> Report:
    return make_report()


def with_result(report: Report, **updates: Any) -> Report:
    result = AnalysisResult.canonical(**{**dict(report.result), **updates})
    manifest = report.manifest.model_copy(update={"result_hash": result.content_hash()})
    return Report(manifest=manifest, result=result, rules=report.rules)
