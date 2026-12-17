# syntax=docker/dockerfile:1.7
#
# CiteProof container image: the command-line tool and the local web UI, with everything the
# full feature set needs:
#
#   * Python 3.12 (slim Debian) with CiteProof and its locked dependencies (uv.lock), including
#     the pinned pandoc build of pypandoc_binary;
#   * bibtex and kpsewhich from TeX Live with the BibTeX styles CiteProof knows by name (the
#     standard styles, natbib, IEEEtran, ACM, Springer LNCS, Elsevier, APS, APA, Harvard,
#     Chicago), and nothing else of TeX;
#   * bubblewrap for the style sandbox.
#
# Build:   docker build -t citeproof .
# Serve:   docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data citeproof
# Check:   docker run --rm -v "$PWD:/work" citeproof citeproof check paper.tex
#
# See docs/docker.md for the sandbox flags, the token option and file ownership on Linux.

# Base images are pinned by digest (multi-architecture index digests: linux/amd64 and
# linux/arm64). Update both the tag and the digest together.
ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff

FROM ${UV_IMAGE} AS uv

# ---------------------------------------------------------------------------------------------
# Stage 1: build the wheel and install it with the locked dependencies into /opt/citeproof.
# ---------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS python-build

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /src
COPY pyproject.toml uv.lock hatch_build.py README.md LICENSE ./
COPY src ./src

# Exact versions and hashes from uv.lock: the same libraries as every other install, so the
# same inputs, configuration and evidence snapshot give the same result_hash.
RUN uv export --frozen --no-emit-project --extra api --extra pandoc \
        --format requirements-txt --output-file /tmp/requirements.txt \
 && uv build --wheel --out-dir /tmp/dist \
 && uv venv --python /usr/local/bin/python3.12 /opt/citeproof \
 && uv pip install --python /opt/citeproof/bin/python --require-hashes --no-deps \
        -r /tmp/requirements.txt \
 && uv pip install --python /opt/citeproof/bin/python --no-deps /tmp/dist/citeproof-*.whl \
 && /opt/citeproof/bin/citeproof --version

# ---------------------------------------------------------------------------------------------
# Stage 2: bibtex, kpsewhich and BibTeX styles from TeX Live, installed with the official
# installer (the same distribution and binaries as a TeX Live installation on a computer, so a
# snapshot recorded there replays here with the same bibtex). Only the two programs, the
# kpathsea configuration and the .bst files are copied into the final image; fonts, macros,
# documentation and the package manager are left behind.
# ---------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS tex

ARG DEBIAN_FRONTEND=noninteractive
# Any CTAN mirror's tlnet directory; mirror.ctan.org picks a nearby one.
ARG TEXLIVE_REPOSITORY=https://mirror.ctan.org/systems/texlive/tlnet
# TeX Live packages to install. bibtex brings the standard styles (plain, alpha, abbrv, unsrt,
# apalike, ...); the others carry the official styles CiteProof knows by name (IEEEtran,
# ACM-Reference-Format, splncs04, elsarticle-*) and common author-year styles.
ARG TEXLIVE_PACKAGES="bibtex natbib ieeetran acmart llncs elsarticle revtex apacite harvard chicago"

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg perl xz-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/install-tl
# install-tl checks the signature of the package database with gpg and every package's
# checksum; the installer archive itself is checked against the mirror's SHA-512 file.
RUN set -eu; \
    repo="$(curl -fsSLI -o /dev/null -w '%{url_effective}' "${TEXLIVE_REPOSITORY%/}/")"; \
    repo="${repo%/}"; \
    curl -fsSLO "$repo/install-tl-unx.tar.gz"; \
    curl -fsSLO "$repo/install-tl-unx.tar.gz.sha512"; \
    sha512sum -c install-tl-unx.tar.gz.sha512; \
    tar -xzf install-tl-unx.tar.gz --strip-components=1; \
    printf '%s\n' \
        'selected_scheme scheme-infraonly' \
        'TEXDIR /usr/local/texlive/dist' \
        'TEXMFLOCAL /usr/local/texlive/texmf-local' \
        'TEXMFSYSCONFIG /usr/local/texlive/dist/texmf-config' \
        'TEXMFSYSVAR /usr/local/texlive/dist/texmf-var' \
        'TEXMFHOME ~/texmf' \
        'instopt_adjustpath 0' \
        'instopt_adjustrepo 0' \
        'tlpdbopt_autobackup 0' \
        'tlpdbopt_install_docfiles 0' \
        'tlpdbopt_install_srcfiles 0' > texlive.profile; \
    perl ./install-tl --no-interaction --profile=texlive.profile --repository="$repo" >/tmp/install-tl.log 2>&1 \
        || { tail -50 /tmp/install-tl.log >&2; exit 1; }; \
    arch="$(/usr/local/texlive/dist/bin/*/tlmgr print-platform)"; \
    tlbin="/usr/local/texlive/dist/bin/$arch"; \
    "$tlbin/tlmgr" install ${TEXLIVE_PACKAGES} >/tmp/tlmgr.log 2>&1 || { tail -50 /tmp/tlmgr.log >&2; exit 1; }; \
    root=/texroot; \
    dist=/usr/local/texlive/dist; \
    mkdir -p "$root$dist/bin/$arch" "$root$dist/texmf-dist" "$root/usr/local/texlive/texmf-local" \
             "$root$dist/licenses"; \
    cp -L "$tlbin/bibtex" "$tlbin/kpsewhich" "$root$dist/bin/$arch/"; \
    ln -s "dist/bin/$arch" "$root/usr/local/texlive/bin"; \
    cp -a "$dist/texmf.cnf" "$root$dist/texmf.cnf"; \
    cp -a "$dist/texmf-dist/web2c" "$root$dist/texmf-dist/web2c"; \
    cp -a "$dist/texmf-dist/bibtex" "$root$dist/texmf-dist/bibtex"; \
    cp -a "$dist/LICENSE.TL" "$dist/LICENSE.CTAN" "$root$dist/licenses/"; \
    cp -a "$dist/release-texlive.txt" "$root$dist/"; \
    "$tlbin/tlmgr" info --only-installed --data name,localrev,cat-license > "$root$dist/licenses/packages.txt"; \
    "$tlbin/mktexlsr" "$root$dist/texmf-dist" "$root/usr/local/texlive/texmf-local"

# ---------------------------------------------------------------------------------------------
# Final image.
# ---------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}

ARG DEBIAN_FRONTEND=noninteractive
ARG CITEPROOF_UID=10001

# The licences of TeX Live and its packages are in /usr/local/texlive/dist/licenses; those of
# the Python packages are in their *.dist-info folders under /opt/citeproof.
LABEL org.opencontainers.image.title="CiteProof" \
      org.opencontainers.image.description="Deterministic, rule-based bibliography verification and citation auditing (no AI/ML at runtime)."

# bubblewrap: the style sandbox. prlimit (util-linux) is part of the base image.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bubblewrap \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb \
 && groupadd --system --gid "${CITEPROOF_UID}" citeproof \
 && useradd --system --uid "${CITEPROOF_UID}" --gid citeproof --home-dir /data \
        --no-create-home --shell /usr/sbin/nologin citeproof \
 && mkdir -p /data /work \
 && chown citeproof:citeproof /data /work

COPY --from=tex /texroot/ /
COPY --from=python-build /opt/citeproof /opt/citeproof
COPY --chmod=0755 docker/entrypoint.sh /usr/local/bin/citeproof-entrypoint
COPY --chmod=0755 docker/healthcheck.py /usr/local/bin/citeproof-healthcheck

# Per-user configuration, cache and projects live in the /data volume.
ENV PATH=/opt/citeproof/bin:/usr/local/texlive/bin:$PATH \
    HOME=/data \
    XDG_CONFIG_HOME=/data/config \
    XDG_CACHE_HOME=/data/cache \
    XDG_DATA_HOME=/data/share \
    CITEPROOF_DATA_DIR=/data \
    CITEPROOF_IN_CONTAINER=1 \
    CITEPROOF_ALLOWED_HOSTS="localhost,127.0.0.1,[::1]" \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# The image must find every built-in BibTeX style, run bibtex and know its engines.
RUN set -eu; \
    for style in plain alpha abbrv unsrt plainnat unsrtnat abbrvnat IEEEtran \
                 ACM-Reference-Format splncs04 elsarticle-num elsarticle-harv apalike; do \
        kpsewhich "$style.bst" >/dev/null || { echo "missing BibTeX style: $style.bst" >&2; exit 1; }; \
    done; \
    bibtex --version >/dev/null; \
    bwrap --version >/dev/null; \
    citeproof --version

USER citeproof
WORKDIR /work
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=2s --retries=3 \
    CMD ["/opt/citeproof/bin/python", "-I", "/usr/local/bin/citeproof-healthcheck"]

ENTRYPOINT ["/usr/local/bin/citeproof-entrypoint"]
# Inside a container the server must listen on every interface so that the published port
# reaches it; publish the port on 127.0.0.1 only (see compose.yaml) and set a token
# (CITEPROOF_SERVE_TOKEN) when other computers can reach it. Without a token the server answers
# only requests addressed to CITEPROOF_ALLOWED_HOSTS (localhost, 127.0.0.1, [::1]), so a web
# page on another site cannot reach it through a name of its own (DNS rebinding).
CMD ["citeproof", "serve", "--host", "0.0.0.0", "--port", "8000"]
