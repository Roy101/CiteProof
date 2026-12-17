"""External metadata providers (layer L2): request building and response mapping, deterministic
given a Transport. No direct network, storage or clock access.

See ARCHITECTURE.md for the design. Do not add business logic that bypasses the layering
rules in tests/test_architecture.py.
"""
