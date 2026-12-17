#!/usr/bin/env bash
# Build the PDF fixture corpus from tests/fixtures/pdf/src with TeX Live.
#
# Usage: scripts/build_pdf_fixtures.sh [OUT_DIR] [NAME ...]
#
# Every src/<name>.tex is compiled in its own temporary directory with pdflatex, then bibtex
# or biber (biber when the source loads biblatex), then pdflatex until cross-references are
# settled. <name>.pdf, <name>.aux and, when produced, <name>.bbl and <name>.bcf are copied to
# OUT_DIR (default: tests/fixtures/pdf), and OUT_DIR/MANIFEST.sha256 lists their SHA-256.
#
# The build is reproducible: SOURCE_DATE_EPOCH=0 and FORCE_SOURCE_DATE=1 fix every date and
# the PDF /ID, and the temporary directory name never reaches the output. The tex-marked test
# tests/integration/pdf_adapters/test_fixture_rebuild.py rebuilds into a temporary directory
# and compares the result with the committed MANIFEST.sha256.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/tests/fixtures/pdf/src"
OUT="${1:-$ROOT/tests/fixtures/pdf}"
shift || true

for tool in pdflatex bibtex biber; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "build_pdf_fixtures: $tool not found on PATH" >&2
        exit 2
    fi
done

mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"

export SOURCE_DATE_EPOCH=0
export FORCE_SOURCE_DATE=1
export TZ=UTC
export LC_ALL=C
export openout_any=p
export shell_escape=f

if [ "$#" -gt 0 ]; then
    names=("$@")
else
    names=()
    for tex in "$SRC"/*.tex; do
        names+=("$(basename "$tex" .tex)")
    done
fi

latex() {
    pdflatex -interaction=nonstopmode -halt-on-error -no-shell-escape "$1.tex" >"$1.stdout" 2>&1 || {
        echo "build_pdf_fixtures: pdflatex failed for $1 (see log below)" >&2
        tail -n 40 "$1.log" >&2 || true
        return 1
    }
}

build_one() {
    local name="$1"
    local work
    work="$(mktemp -d)"
    # shellcheck disable=SC2064
    trap "rm -rf '$work'" RETURN
    cp "$SRC/$name.tex" "$work/"
    cp "$SRC"/*.bib "$work/"
    (
        cd "$work"
        latex "$name"
        if grep -q '{biblatex}' "$name.tex"; then
            biber --quiet "$name" >"$name.biber.stdout" 2>&1 || {
                echo "build_pdf_fixtures: biber failed for $name" >&2
                cat "$name.biber.stdout" >&2
                exit 1
            }
        elif grep -q '\\bibdata' "$name.aux"; then
            bibtex "$name" >"$name.bibtex.stdout" 2>&1 || {
                echo "build_pdf_fixtures: bibtex failed for $name" >&2
                cat "$name.bibtex.stdout" >&2
                exit 1
            }
        fi
        latex "$name"
        latex "$name"
        latex "$name"
    )
    rm -f "$OUT/$name.pdf" "$OUT/$name.aux" "$OUT/$name.bbl" "$OUT/$name.bcf"
    for ext in pdf aux bbl bcf; do
        if [ -f "$work/$name.$ext" ]; then
            cp "$work/$name.$ext" "$OUT/$name.$ext"
        fi
    done
    echo "built $name"
}

for name in "${names[@]}"; do
    if [ ! -f "$SRC/$name.tex" ]; then
        echo "build_pdf_fixtures: no source $SRC/$name.tex" >&2
        exit 2
    fi
    build_one "$name"
done

# The manifest always covers every built artifact present in OUT_DIR, sorted by name.
(
    cd "$OUT"
    shopt -s nullglob
    files=()
    for f in *.pdf *.aux *.bbl *.bcf; do
        files+=("$f")
    done
    if [ "${#files[@]}" -gt 0 ]; then
        printf '%s\n' "${files[@]}" | LC_ALL=C sort | xargs sha256sum >MANIFEST.sha256
    fi
)
echo "wrote $OUT/MANIFEST.sha256"
