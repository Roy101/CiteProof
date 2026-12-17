"""Adapters (layer L3): the only code allowed to touch the network, filesystem, subprocesses,
SQLite, the clock and the environment.

See ARCHITECTURE.md for the design. Do not add business logic that bypasses the layering
rules in tests/test_architecture.py.
"""
