#!/bin/sh
# Start, update or roll back the CiteProof checking server in Docker, behind nginx on this
# machine (deploy/README.md).
#
#   sudo sh deploy/docker-run.sh                       # citeproof.usask.ca, image of this release
#   sudo CITEPROOF_IMAGE=ghcr.io/roy101/citeproof:0.2.1 sh deploy/docker-run.sh   # a given tag
#
# To roll back to an earlier release, check out that release's tag and run its own copy of this
# script (deploy/README.md, "Updating").
#
# The only argument is the public host name (default citeproof.usask.ca), never a version: the
# version is the image above. The release image also carries the public website (guides,
# accuracy, privacy, the browser edition, robots.txt and sitemap.xml), which the server answers
# at the same addresses beside the checker (CITEPROOF_SITE_DIR, the environment form of
# --site-dir: an older image without that option ignores the variable and still starts), so
# this one command updates both.
#
# The container listens on 127.0.0.1:8000 only; nginx (deploy/nginx/citeproof.conf) is the
# way in. Every browser gets a private workspace, deleted about 2 hours after its last visit
# (--session-hours) and at once with "Delete my checks now". Running it again replaces the
# container: the running check is stopped cleanly (its visitor is told to start it again) and
# the data folder stays. The script also writes the hourly cleanup job
# /etc/cron.d/citeproof-cleanup.
#
# Private settings (contact email, API keys) come from /etc/citeproof/citeproof.env, readable
# by root only (deploy/citeproof.env.example); they are never on the command line.
#
# Environment (optional):
#   CITEPROOF_IMAGE   image to run (default: ghcr.io/roy101/citeproof:0.2.1)
#   DATA_DIR          folder for the data (default /srv/citeproof); keep it out of backups
#   SESSION_HOURS     hours a private workspace lasts after its last visit (default 2)
#   CHECKS_PER_ADDRESS  checks one network address may have waiting or running (default 10;
#                     a lab or campus network behind one address shares them)
#   CITEPROOF_PORT    port on 127.0.0.1 that nginx passes requests to (default 8000)
#   MEMORY            memory limit of the container (default 3g)
#   CPUS              processors the container may use (default 2)
#   SANDBOX           1: run the style engines in the bubblewrap sandbox (docs/docker.md)
set -eu

name="${1:-citeproof.usask.ca}"
case "$name" in
    v[0-9]* | [0-9]*)
        echo "error: '$name' looks like a version, but the only argument is the public host name." >&2
        echo "       To update, check out the release tag and run this script with no argument:" >&2
        echo "         git fetch --tags --force origin && git checkout v<version> && sudo sh deploy/docker-run.sh" >&2
        exit 2
        ;;
esac
image="${CITEPROOF_IMAGE:-ghcr.io/roy101/citeproof:0.2.1}"
data="${DATA_DIR:-/srv/citeproof}"
hours="${SESSION_HOURS:-2}"
per_address="${CHECKS_PER_ADDRESS:-10}"
port="${CITEPROOF_PORT:-8000}"
memory="${MEMORY:-3g}"
cpus="${CPUS:-2}"
env_file=/etc/citeproof/citeproof.env

# the data folder belongs to the user the image runs as (uid and gid 10001)
install -d -m 700 -o 10001 -g 10001 "$data" "$data/workspace"

secrets=""
if [ -f "$env_file" ]; then
    secrets="--env-file $env_file"
else
    echo "warning: $env_file is missing: the registries get no contact email and no API key" >&2
    echo "         (install deploy/citeproof.env.example there, mode 600, and fill it in)" >&2
fi
sandbox=""
if [ "${SANDBOX:-0}" = "1" ]; then
    sandbox="--security-opt seccomp=unconfined --security-opt apparmor=unconfined --security-opt systempaths=unconfined"
fi

docker pull "$image"
# a clean stop: the server stops the running check and records it as stopped, then exits
docker stop -t 30 citeproof >/dev/null 2>&1 || true
docker rm citeproof >/dev/null 2>&1 || true
# shellcheck disable=SC2086 # $secrets and $sandbox are lists of options
docker run -d \
    --name citeproof \
    --restart unless-stopped \
    -p "127.0.0.1:${port}:8000" \
    -v "${data}:/data" \
    --read-only \
    --tmpfs /tmp:size=256m,mode=1777 \
    --security-opt no-new-privileges:true \
    --cap-drop ALL \
    --memory "$memory" --memory-swap "$memory" \
    --cpus "$cpus" \
    --pids-limit 256 \
    --stop-timeout 30 \
    --log-driver json-file --log-opt max-size=10m --log-opt max-file=3 \
    -e CITEPROOF_SITE_DIR=/opt/citeproof-site \
    $secrets $sandbox \
    "$image" \
    citeproof serve --host 0.0.0.0 --port 8000 \
        --private-sessions --session-hours "$hours" \
        --checks-per-address "$per_address" \
        --allowed-host "$name" \
        --secure-cookies \
        --workspace /data/workspace

# hourly cleanup of expired workspaces, in a container of its own (it also runs while the
# server is stopped); it uses the lifetime the server recorded in the workspace. What it
# prints goes to the system log (journalctl -t citeproof-cleanup).
if [ -d /etc/cron.d ]; then
    cat > /etc/cron.d/citeproof-cleanup <<CRON
# written by deploy/docker-run.sh: delete private CiteProof workspaces whose lifetime has passed
17 * * * * root docker run --rm --read-only --tmpfs /tmp:size=64m --cap-drop ALL --security-opt no-new-privileges:true --log-driver none -v ${data}:/data ${image} citeproof serve-cleanup --workspace /data/workspace 2>&1 | logger -t citeproof-cleanup
CRON
    chmod 644 /etc/cron.d/citeproof-cleanup
fi

# wait until the server answers (at most a minute)
tries=0
until curl -fsS "http://127.0.0.1:${port}/api/v1/health" >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -ge 30 ]; then
        echo "CiteProof did not answer on 127.0.0.1:${port}: see 'docker logs citeproof'" >&2
        exit 1
    fi
    sleep 2
done
echo "CiteProof $image is running on 127.0.0.1:${port} for https://${name}/"
# the public website comes with the release image; an image built without it serves the
# checker only
if ! curl -fsS -o /dev/null -H "Host: ${name}" "http://127.0.0.1:${port}/robots.txt" 2>/dev/null; then
    echo "warning: this image serves no website (guides, robots.txt, sitemap.xml): only the checker" >&2
    echo "         answers. Use a release image (ghcr.io/roy101/citeproof:<version>); see 'docker logs citeproof'." >&2
fi
