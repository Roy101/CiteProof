"""Suite E (PDF extraction) results in the report.

The extraction evaluation (:mod:`citeproof_bench.score.extraction`) writes ``metrics.csv``
with the shared columns. This module reads that file into metric rows. Micro-averaged
proportions that the acceptance targets use get their exact Clopper-Pearson interval; F1 and
macro averages keep the value computed by the extraction scorer.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Final

from citeproof_bench.score.common import MetricRow, ratio_row

__all__ = ["load_suite_e"]

#: Metric names (regular expressions) whose micro rows get an exact interval.
INTERVAL_METRICS: Final = re.compile(
    r"^(E2\.(strict|lenient)\.(precision|recall)|E4\.conditional\.(title|authors|year)\.precision|"
    r"E5\.[a-z-]+\.(precision|recall)|E7\.silent_error_rate)$"
)
INTERVAL_STRATA: Final = frozenset(
    {"all", "all-real", "arxiv", "publisher", "humanities", "synthetic", "generated"}
)


def load_suite_e(path: Path) -> list[MetricRow]:
    """Rows of ``metrics.csv`` (suite E); missing file -> no rows."""
    if not path.is_file():
        return []
    rows: list[MetricRow] = []
    with path.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            num = int(r["numerator"]) if r["numerator"] not in ("", "None") else None
            den = int(r["denominator"]) if r["denominator"] not in ("", "None") else None
            value = r["value"] if r["value"] not in ("", "None") else None
            metric = f"{r['metric']}"
            if (
                r["method"] == "micro"
                and num is not None
                and den is not None
                and INTERVAL_METRICS.match(r["metric"])
                and r["stratum"] in INTERVAL_STRATA
            ):
                row = ratio_row("E", r["split"], r["stratum"], r["variant"], metric, num, den, unit=r["unit"])
                rows.append(row)
                continue
            rows.append(
                MetricRow(
                    "E",
                    r["split"],
                    r["stratum"],
                    r["variant"],
                    f"{metric}" + ("" if r["method"] == "micro" else f"[{r['method']}]"),
                    r["unit"],
                    num,
                    den,
                    value,
                    (None, None),
                    r["method"],
                )
            )
    return rows
