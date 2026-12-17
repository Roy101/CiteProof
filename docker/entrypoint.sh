#!/bin/sh
# Entry point of the CiteProof container image.
#
# * "docker run IMAGE check paper.tex" and "docker run IMAGE citeproof check paper.tex" do the
#   same: a first argument that is an option or not a program on PATH is a citeproof command.
# * Settings, cache and projects live in /data. When the container runs under another user id
#   (docker run --user "$(id -u):$(id -g)", so that reports written to a mounted folder belong
#   to you) and that user cannot write /data, they are kept in a private folder for this run.
set -eu

data="${CITEPROOF_DATA_DIR:-/data}"
if [ ! -w "$data" ]; then
    home="${TMPDIR:-/tmp}/citeproof-home-$(id -u)"
    mkdir -p "$home"
    chmod 700 "$home"
    HOME="$home"
    XDG_CONFIG_HOME="$home/config"
    XDG_CACHE_HOME="$home/cache"
    XDG_DATA_HOME="$home/share"
    export HOME XDG_CONFIG_HOME XDG_CACHE_HOME XDG_DATA_HOME
fi

if [ "$#" -eq 0 ]; then
    set -- citeproof serve --host 0.0.0.0 --port 8000
else
    case "$1" in
        -*) set -- citeproof "$@" ;;
        */*) ;;
        *)
            if ! command -v "$1" >/dev/null 2>&1; then
                set -- citeproof "$@"
            fi
            ;;
    esac
fi

exec "$@"
