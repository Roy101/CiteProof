"""Pure deterministic core (layer L1). NO I/O: no network, filesystem, subprocess, SQLite, clock,
randomness or environment access. Everything here is a function of its arguments;
tests/test_architecture.py enforces the import whitelist.

See ARCHITECTURE.md for the design. Do not add business logic that bypasses the layering
rules in tests/test_architecture.py.
"""
