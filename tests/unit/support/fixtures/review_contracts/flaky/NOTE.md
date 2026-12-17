kind: server_error_then_ok
expect: unavailable
reason: server_error
synthetic: true
recorded: 2026-12-11
source: tests/test_review_contracts.py::_fixtures (the in-memory fixtures of the review-contract tests)

503 then 200 for the same request. Mirrors the toy fixtures of tests/test_review_contracts.py; the test infrastructure checks that this directory reproduces them.
