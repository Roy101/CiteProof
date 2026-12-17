#!/usr/bin/env bash
# CiteProof CI tiers (CONTRIBUTING.md, "Test tiers"). Run from anywhere; uses the repository's .venv.
#
#   scripts/ci.sh            lint, format check, mypy, default pytest tiers with coverage
#   scripts/ci.sh gate       same, with CITEPROOF_REQUIRE_ENGINES=1 (TeX, bwrap, pandoc must exist)
#   scripts/ci.sh noengine   default tiers without tex/sandbox/pandoc tests (machines without engines)
#   scripts/ci.sh live       live registry smoke tests only (CITEPROOF_LIVE=1 -m network)
#   scripts/ci.sh bench      evaluation runs (CITEPROOF_BENCH=1 -m benchmark)
#   scripts/ci.sh lint       ruff check, ruff format --check, mypy only
#
# Extra arguments after the tier are passed to pytest. Exits non-zero on the first failure.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VENV="${CITEPROOF_VENV:-$ROOT/.venv}"
PY="$VENV/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "ci.sh: no virtualenv at $VENV (run: uv sync --all-extras)" >&2
  exit 2
fi

tier="${1:-default}"
[[ $# -gt 0 ]] && shift

step() { printf '\n==> %s\n' "$*"; }

# pytest exit code 5 means "no tests collected": not a failure for opt-in tiers that may be empty.
allow_empty() {
  local rc=0
  "$@" || rc=$?
  if [[ $rc -eq 5 ]]; then
    echo "ci.sh: no tests selected for this tier"
    return 0
  fi
  return $rc
}

lint() {
  step "ruff check"
  "$VENV/bin/ruff" check src tests scripts
  step "ruff format --check"
  "$VENV/bin/ruff" format --check src tests scripts
  step "mypy (strict) src"
  "$VENV/bin/mypy" src
}

coverage_args=(--cov=citeproof --cov-branch --cov-report=term-missing:skip-covered)

case "$tier" in
  default)
    lint
    step "pytest (default tiers) with coverage"
    "$VENV/bin/pytest" "${coverage_args[@]}" "$@"
    ;;
  gate)
    lint
    step "pytest with CITEPROOF_REQUIRE_ENGINES=1"
    CITEPROOF_REQUIRE_ENGINES=1 "$VENV/bin/pytest" "${coverage_args[@]}" "$@"
    ;;
  noengine)
    lint
    step "pytest without engine tests"
    "$VENV/bin/pytest" -m "not tex and not sandbox and not pandoc" "${coverage_args[@]}" "$@"
    ;;
  live)
    step "live smoke tests (talk to real registries)"
    CITEPROOF_LIVE=1 allow_empty "$VENV/bin/pytest" -m network "$@"
    ;;
  bench)
    step "benchmark"
    CITEPROOF_BENCH=1 allow_empty "$VENV/bin/pytest" -m benchmark "$@"
    ;;
  lint)
    lint
    ;;
  -h|--help|help)
    sed -n '2,10p' "$0"
    ;;
  *)
    echo "ci.sh: unknown tier '$tier' (default|gate|noengine|live|bench|lint)" >&2
    exit 2
    ;;
esac
