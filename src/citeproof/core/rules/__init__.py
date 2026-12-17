"""Rule engine: YAML rule loading/validation, check registry, Kleene evaluator, issue construction,
fingerprints, suppressions, baselines, severity gating.

See ARCHITECTURE.md for the design. Do not add business logic that bypasses the layering
rules in tests/test_architecture.py.
"""
