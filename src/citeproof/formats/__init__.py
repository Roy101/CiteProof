"""Input/output format codecs (layer L1, pure): parse bytes/str into model objects and write
outputs as bytes. No file I/O; callers pass content.

See ARCHITECTURE.md for the design. Do not add business logic that bypasses the layering
rules in tests/test_architecture.py.
"""
