# CiteProof with Docker

The CiteProof image has everything the full feature set needs, on any computer that runs
Docker (Windows, macOS or Linux, on Intel/AMD or ARM processors):

- CiteProof and its libraries, at exactly the versions of every other install;
- `bibtex` and `kpsewhich` from TeX Live 2026 with the official BibTeX styles CiteProof knows
  by name (plain, alpha, abbrv, unsrt, apalike, natbib, IEEEtran, ACM-Reference-Format,
  splncs04, elsarticle, revtex, apacite, harvard, chicago), and nothing else of TeX;
- pandoc for CSL styles;
- bubblewrap, the sandbox for style engines.

Nothing leaves your computer except the registry lookups described in the README (a DOI, or a
title with author surnames and a year). There is no telemetry and no update check.

In the commands below, `IMAGE` is the image name: `ghcr.io/OWNER/citeproof:latest` for the
published image (OWNER is the GitHub account that publishes it), or `citeproof` when you build
it yourself (see "Building the image").

## Quick start: the web UI

1. Install Docker Desktop (Windows, macOS) or Docker Engine (Linux).
2. Run:

   ```sh
   docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data IMAGE
   ```

3. Open <http://localhost:8000> in your browser and choose **New check** to add the files of
   a paper (`.bib`, `.tex`, `.aux`, `.bbl`, `.bcf` or `.pdf`). Stop the server with Ctrl+C.

The volume `citeproof-data` keeps your settings, the evidence cache and the projects you
create in the web UI between runs.

### With Docker Compose

From a copy of this repository (or a folder holding its `compose.yaml`):

```sh
docker compose up          # builds the image the first time, then open http://localhost:8000
docker compose down        # stops it; the data volume is kept
```

To use the published image instead of building it, set `CITEPROOF_IMAGE`:

```sh
CITEPROOF_IMAGE=ghcr.io/OWNER/citeproof:latest docker compose up --no-build
```

`CITEPROOF_PORT=9000` publishes another port. The compose file keeps Docker's default
confinement and runs the container with a read-only file system, no Linux capabilities and
`no-new-privileges`; the full style sandbox is an opt-in override (see "Sandbox").

## Quick start: check a paper from the command line

Run the command in the folder that holds your paper. The folder is mounted at `/work`, the
working directory of the image, and the reports are written to `citeproof-out/` in it.

macOS and Windows (Docker Desktop):

```sh
docker run --rm -v "$PWD:/work" IMAGE citeproof check paper.tex
```

In Windows PowerShell write `-v "${PWD}:/work"`, in the Command Prompt `-v "%cd%:/work"`.

Linux: add your user id, so that CiteProof may write the reports into your folder and they
belong to you:

```sh
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" IMAGE citeproof check paper.tex
```

Paths are paths inside the container: `paper.tex` and `/work/paper.tex` name the same file.
The word `citeproof` after the image name may be left out (`docker run ... IMAGE check
paper.tex`). Every command of the CLI works the same way, for example `citeproof render
refs.bib --style IEEEtran`, `citeproof engines` or `citeproof --help`.

When the container runs under your user id, it cannot write the `citeproof-data` volume (the
volume belongs to the image's own user, id 10001); settings and cache are then kept for that
one run only. To keep them, mount a folder of your own at `/data` as well, for example
`-v "$HOME/.citeproof-docker:/data"`.

## Protecting the server with a token

Inside a container the server has to listen on every interface (`--host 0.0.0.0`) so that the
published port reaches it. The commands above publish the port on `127.0.0.1` only, so only
your own computer can connect. Set a token whenever other computers can reach the port (for
example `-p 8000:8000`, which publishes it on every address), or when you share the computer
with other people:

```sh
export CITEPROOF_SERVE_TOKEN="$(openssl rand -hex 16)"
docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data -e CITEPROOF_SERVE_TOKEN IMAGE
```

`-e CITEPROOF_SERVE_TOKEN` without a value passes the variable from your shell, so the token
does not appear in the command line. The web UI asks for the token once; API clients send it
as `Authorization: Bearer <token>`. With Compose, put `CITEPROOF_SERVE_TOKEN=...` into a file
named `.env` next to `compose.yaml`.

A server on `127.0.0.1` outside a container refuses requests addressed to other host names
(protection against DNS rebinding). Inside a container it listens on `0.0.0.0`; without a token
it then answers only requests addressed to the host names in `CITEPROOF_ALLOWED_HOSTS`
(`localhost`, `127.0.0.1` and `[::1]` by default), so a web page on another site cannot reach it
through a name of its own. To open the server under another name without a token (for example a
host name on your network), add that name to `CITEPROOF_ALLOWED_HOSTS` (comma-separated); with
a token, every name is accepted and the token protects the server.

## Sandbox

CiteProof runs bibtex, pandoc and the citeproc-py renderer in a sandbox. Docker's default
confinement does not let bubblewrap create its namespaces, so by default the image runs the
style engines with resource limits, a time limit and a private temporary folder only
("limits-only"). This is enough for the official styles: they render, and the report records
the sandbox level that was used. A `.bst` file of your own and the citeproc-py renderer are
refused at this level unless you pass `--allow-unsandboxed-styles`.

For the full sandbox (bubblewrap: no network, read-only system, private file system), opt in
with the override file `compose.sandbox.yaml` (attached to every release next to
`compose.yaml`):

```sh
docker compose -f compose.yaml -f compose.sandbox.yaml up
```

or add these three options to `docker run`:

```sh
docker run --rm \
  --security-opt seccomp=unconfined \
  --security-opt apparmor=unconfined \
  --security-opt systempaths=unconfined \
  -v "$PWD:/work" IMAGE citeproof check paper.tex
```

- `seccomp=unconfined` allows the system calls that create user namespaces;
- `apparmor=unconfined` is needed where AppArmor restricts unprivileged user namespaces
  (Ubuntu 23.10 and later); elsewhere it has no effect. On such a host the restriction also
  needs an AppArmor profile for `/usr/bin/bwrap` on the host (newer Ubuntu releases load
  `bwrap-userns-restrict`); without one, as on Ubuntu 24.04, bubblewrap still cannot set up
  its sandbox until the host allows user namespaces
  (`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`);
- `systempaths=unconfined` lets bubblewrap mount a fresh `/proc` inside its sandbox.

These options loosen the container's own confinement so that the inner sandbox can work: the
container then runs with the full system-call surface and without AppArmor's mount and `/proc`
protections, while it parses the files you give it. It still runs as an ordinary user without
Linux capabilities. That is why `compose.yaml` keeps Docker's default confinement and the
options live in the opt-in `compose.sandbox.yaml`. `citeproof engines` shows the level in use:
`bwrap (os-sandbox)` with these options, `rlimits-only (limits-only)` without them.

## Same results as every other install

For the same inputs, configuration and evidence snapshot, the image gives the same
`result_hash` as a `pipx install citeproof` on a computer with the same style engines. The
image installs CiteProof's libraries at exactly the versions of `uv.lock`, and pandoc is the
pinned build every install uses.

A snapshot also records which bibtex rendered its style (name, version and a hash of the
program) and keeps a copy of the official style file it used. A replay takes the style from
the snapshot and compares the local bibtex by name and version: both images carry bibtex
`0.99e (TeX Live 2026)` (x86_64 on amd64, aarch64 on arm64), so a snapshot recorded on any
computer with TeX Live 2026 replays to the same `result_hash` in either image, and the other
way round. A computer or image without TeX gives the same result too. Only a different bibtex
release (another TeX Live year, or MiKTeX) counts as a different engine: a strict replay
(`--strict`) then stops with exit status 5 and says so, and a replay without `--strict`
reports the difference as a finding. Results never differ silently.

To check this yourself, compare `manifest.result_hash` in `citeproof-out/report.json` of both
runs, or run the smoke test of the repository (it replays the committed snapshot of the
`full_check` scenario and also starts the server):

```sh
python3 scripts/docker_smoke.py IMAGE --host-exe "$(command -v citeproof)"
python3 scripts/docker_smoke.py IMAGE --full-sandbox --skip-serve
```

## Files and settings in the container

| Path | Contents |
|---|---|
| `/work` | working directory; mount your paper folder here |
| `/data/config/citeproof/config.toml` | user configuration |
| `/data/cache/citeproof/store.sqlite` | cache, evidence store and snapshots |
| `/data/share/citeproof/projects/` | the projects created in the web UI |

The image runs as user `citeproof` (id 10001). A contact email or API keys for the registries
go into that configuration file (or are passed with `-e` as environment variables); never
build them into an image.

The health check calls `GET /api/v1/health` on port 8000 (it needs no token). If you start the
server on another port (`citeproof serve --host 0.0.0.0 --port 9000`), set
`-e CITEPROOF_HEALTH_PORT=9000` as well.

## Building the image

```sh
docker build -t citeproof .
```

The build downloads Python packages at the versions in `uv.lock` (checked against their
hashes), the TeX Live installer from a CTAN mirror (checked against the mirror's SHA-512
file; the installer checks the signature of the package database) and Debian's bubblewrap.
Build arguments:

| Argument | Default | Purpose |
|---|---|---|
| `TEXLIVE_REPOSITORY` | `https://mirror.ctan.org/systems/texlive/tlnet` | TeX Live repository; after the 2026 release is frozen, its historic `tlnet-final` archive gives the same files for every later build |
| `TEXLIVE_PACKAGES` | the styles listed above | TeX Live packages whose BibTeX styles are installed |
| `CITEPROOF_UID` | `10001` | user and group id of the image's user |

The image is about 600 MB on disk (about 140 MB to download): pandoc accounts for 155 MB of
it, TeX for less than 3 MB.

## Publishing

`.github/workflows/docker.yml` builds and tests the image for linux/amd64 and linux/arm64 on
every pull request that changes it, without pushing. A version tag (`v1.0.0`) also publishes
it as `ghcr.io/OWNER/REPOSITORY` (in lower case) with the tags `1.0.0`, `1.0` and `latest` (pre-release
tags such as `v1.0.0-rc.1` do not move `latest`), and attaches to the draft release a
`compose.yaml` that runs that image, so `docker compose up` works in an empty folder with only
that file. The arm64 test job uses GitHub's `ubuntu-24.04-arm` runners, which are free for
public repositories.
