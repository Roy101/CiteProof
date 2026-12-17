"""Subprocess sandbox for TeX, pandoc and the citeproc-py subprocess: engine probes
(``probe``) and the bubblewrap + rlimits runner (``runner``).

See ARCHITECTURE.md section 12 for the design. Do not add business logic that bypasses the
layering rules in tests/test_architecture.py.
"""
