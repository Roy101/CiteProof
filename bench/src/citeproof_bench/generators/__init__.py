"""Deterministic corpus generators (EVALUATION.md sections 2 and 3).

Every generator draws only from the frozen pools and a per-item SHA-256 seed
(:mod:`citeproof_bench.seeds`), so a rebuild reproduces the corpus byte for byte. Sourcing
modules (:mod:`citeproof_bench.generators.sources`) are the only code that talks to the
network; they write the pools and are never run by ``build``.
"""
