#!/usr/bin/env bash
# Install bibtex, kpsewhich and the BibTeX styles CiteProof knows by name from the official
# TeX Live distribution, for the GitHub Actions runners and the Docker image (stage "tex").
#
# Ubuntu's texlive packages carry an older release (bibtex 0.99d of TeX Live 2023). The
# committed snapshots were recorded with bibtex 0.99e of TeX Live 2026, and a strict replay
# refuses a different bibtex release, so CI installs the same release as the Docker image
# (same installer, same profile, same packages; see Dockerfile, stage "tex").
#
# Usage: scripts/install_texlive_ci.sh [install-dir]   (default: $RUNNER_TEMP/texlive)
# Set TEXLIVE_REPOSITORY to try a particular tlnet repository first, TEXLIVE_PACKAGES to change
# the package list and TEXLIVE_TEXMFLOCAL to place the local tree elsewhere.
# Appends the binary folder to $GITHUB_PATH when it is set.
set -euo pipefail

TEXDIR="${1:-${RUNNER_TEMP:-/tmp}/texlive}"
# The local tree; the Docker image keeps it outside TEXDIR.
TEXMFLOCAL_DIR="${TEXLIVE_TEXMFLOCAL:-$TEXDIR/texmf-local}"
PACKAGES="${TEXLIVE_PACKAGES:-bibtex natbib ieeetran acmart llncs elsarticle revtex apacite harvard chicago}"

# Candidate repositories, tried in order until one gives a complete installation. The CTAN
# redirector picks a mirror at random, and a single mirror is sometimes unreachable for
# minutes, so several fixed mirrors follow it. TEXLIVE_REPOSITORY, when set, is tried first.
MIRRORS=(
    ${TEXLIVE_REPOSITORY:+"$TEXLIVE_REPOSITORY"}
    https://mirror.ctan.org/systems/texlive/tlnet
    https://mirrors.rit.edu/CTAN/systems/texlive/tlnet
    https://ctan.math.illinois.edu/systems/texlive/tlnet
    https://ftp.math.utah.edu/pub/ctan/tex-archive/systems/texlive/tlnet
    https://mirror.math.princeton.edu/pub/CTAN/systems/texlive/tlnet
    https://mirror.las.iastate.edu/tex-archive/systems/texlive/tlnet
    https://mirrors.mit.edu/CTAN/systems/texlive/tlnet
    https://ftp.fau.de/ctan/systems/texlive/tlnet
    https://ctan.mirror.garr.it/mirrors/ctan/systems/texlive/tlnet
)

# Fail fast on a dead mirror (short connect timeout, few retries) and move on to the next.
CURL=(curl -fsSL --retry 2 --retry-delay 5 --retry-all-errors --connect-timeout 20 --max-time 600)

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

printf '%s\n' \
    'selected_scheme scheme-infraonly' \
    "TEXDIR $TEXDIR" \
    "TEXMFLOCAL $TEXMFLOCAL_DIR" \
    "TEXMFSYSCONFIG $TEXDIR/texmf-config" \
    "TEXMFSYSVAR $TEXDIR/texmf-var" \
    'TEXMFHOME ~/texmf' \
    'instopt_adjustpath 0' \
    'instopt_adjustrepo 0' \
    'tlpdbopt_autobackup 0' \
    'tlpdbopt_install_docfiles 0' \
    'tlpdbopt_install_srcfiles 0' > "$work/texlive.profile"

# One complete attempt from one repository: download and verify the installer, install the
# infrastructure, then the BibTeX packages, all from that repository so they are consistent.
install_from() {
    local repo="$1" dir="$work/attempt"
    rm -rf "$dir" "$TEXDIR"
    mkdir -p "$dir"
    (
        # errexit does not apply inside a function called from "if": every step exits itself.
        cd "$dir" || exit 1
        # The redirector answers with a mirror: resolve it once so every file comes from it.
        repo="$("${CURL[@]}" -I -o /dev/null -w '%{url_effective}' "${repo%/}/")" || exit 1
        repo="${repo%/}"
        echo "Trying $repo" >&2
        "${CURL[@]}" -O "$repo/install-tl-unx.tar.gz" || exit 1
        "${CURL[@]}" -O "$repo/install-tl-unx.tar.gz.sha512" || exit 1
        sha512sum -c install-tl-unx.tar.gz.sha512 >&2 || exit 1
        tar -xzf install-tl-unx.tar.gz --strip-components=1 || exit 1
        perl ./install-tl --no-interaction --profile="$work/texlive.profile" --repository="$repo" \
            > install-tl.log 2>&1 || { tail -30 install-tl.log >&2; exit 1; }
        bin="$(echo "$TEXDIR"/bin/*)"
        [ -x "$bin/tlmgr" ] || exit 1
        # shellcheck disable=SC2086  # the package list is space-separated on purpose
        "$bin/tlmgr" install $PACKAGES > tlmgr.log 2>&1 || { tail -30 tlmgr.log >&2; exit 1; }
    )
}

installed=""
for repo in "${MIRRORS[@]}"; do
    if install_from "$repo"; then
        installed="$repo"
        break
    fi
    echo "Could not install from $repo; trying the next mirror." >&2
done
if [ -z "$installed" ]; then
    echo "TeX Live could not be installed from any mirror." >&2
    exit 1
fi

bin="$(echo "$TEXDIR"/bin/*)"
"$bin/bibtex" --version | head -1
"$bin/kpsewhich" IEEEtran.bst
if [ -n "${GITHUB_PATH:-}" ]; then
    echo "$bin" >> "$GITHUB_PATH"
fi
