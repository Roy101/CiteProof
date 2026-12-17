"""citeproof-bench: the reproducible benchmark of CiteProof (EVALUATION.md).

The package builds the benchmark corpus from frozen pools with deterministic, seeded
generators, records and replays evidence snapshots, scores the replays and writes the
benchmark report. It drives ``citeproof`` through its command line in fresh processes and is
never imported by ``citeproof``.
"""

from __future__ import annotations

__version__ = "0.1.0.dev0"

__all__ = ["__version__"]
