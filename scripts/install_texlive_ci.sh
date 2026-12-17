#!/usr/bin/env bash
# Install bibtex, kpsewhich and the BibTeX styles CiteProof knows by name from the official
# TeX Live distribution, for the GitHub Actions runners.
#
# Ubuntu's texlive packages carry an older release (bibtex 0.99d of TeX Live 2023). The
# committed snapshots were recorded with bibtex 0.99e of TeX Live 2026, and a strict replay
# refuses a different bibtex release, so CI installs the same release as the Docker image
# (same installer, same profile, same packages; see Dockerfile, stage "tex").
#
# Usage: scripts/install_texlive_ci.sh [install-dir]   (default: $RUNNER_TEMP/texlive)
# Appends the binary folder to $GITHUB_PATH when it is set.
set -euo pipefail

TEXDIR="${1:-${RUNNER_TEMP:-/tmp}/texlive}"
REPOSITORY="${TEXLIVE_REPOSITORY:-https://mirror.ctan.org/systems/texlive/tlnet}"
PACKAGES="${TEXLIVE_PACKAGES:-bibtex natbib ieeetran acmart llncs elsarticle revtex apacite harvard chicago}"

# Mirrors are sometimes slow or briefly unreachable: retry every download.
CURL=(curl -fsSL --retry 5 --retry-delay 10 --retry-all-errors --connect-timeout 30 --max-time 600)

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"

# Resolve the mirror once, so every download comes from the same one.
repo="$("${CURL[@]}" -I -o /dev/null -w '%{url_effective}' "${REPOSITORY%/}/")"
repo="${repo%/}"
"${CURL[@]}" -O "$repo/install-tl-unx.tar.gz"
"${CURL[@]}" -O "$repo/install-tl-unx.tar.gz.sha512"
sha512sum -c install-tl-unx.tar.gz.sha512
tar -xzf install-tl-unx.tar.gz --strip-components=1

printf '%s\n' \
    'selected_scheme scheme-infraonly' \
    "TEXDIR $TEXDIR" \
    "TEXMFLOCAL $TEXDIR/texmf-local" \
    "TEXMFSYSCONFIG $TEXDIR/texmf-config" \
    "TEXMFSYSVAR $TEXDIR/texmf-var" \
    'TEXMFHOME ~/texmf' \
    'instopt_adjustpath 0' \
    'instopt_adjustrepo 0' \
    'tlpdbopt_autobackup 0' \
    'tlpdbopt_install_docfiles 0' \
    'tlpdbopt_install_srcfiles 0' > texlive.profile

perl ./install-tl --no-interaction --profile=texlive.profile --repository="$repo" > install-tl.log 2>&1 \
    || { tail -50 install-tl.log >&2; exit 1; }

bin="$(echo "$TEXDIR"/bin/*)"
# shellcheck disable=SC2086  # the package list is space-separated on purpose
"$bin/tlmgr" install $PACKAGES > tlmgr.log 2>&1 || { tail -50 tlmgr.log >&2; exit 1; }

"$bin/bibtex" --version | head -1
"$bin/kpsewhich" IEEEtran.bst
if [ -n "${GITHUB_PATH:-}" ]; then
    echo "$bin" >> "$GITHUB_PATH"
fi
