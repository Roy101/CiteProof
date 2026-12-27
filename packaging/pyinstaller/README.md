# Standalone programs

These files build CiteProof as a standalone program that needs no Python installation:
a folder with the program `citeproof` (`citeproof.exe` on Windows), the bundled Python and
libraries in `_internal/`, `QUICKSTART.txt` and `LICENSE.txt`, packed as

| Target         | Archive                                  | Built on (GitHub Actions) |
| -------------- | ---------------------------------------- | ------------------------- |
| `windows-x64`  | `citeproof-<version>-windows-x64.zip`    | `windows-2025`            |
| `macos-arm64`  | `citeproof-<version>-macos-arm64.zip`    | `macos-15`                |
| `macos-x86_64` | `citeproof-<version>-macos-x86_64.zip`   | `macos-15-intel`          |
| `linux-x64`    | `citeproof-<version>-linux-x64.tar.gz`   | `ubuntu-22.04`            |

Double-clicking the program starts the web UI on `127.0.0.1` with a free port, waits until
`/api/v1/health` answers, opens the default browser and shows the address and how to stop it
(`citeproof.cli.launcher`). With arguments the program is the normal command line
(`citeproof check refs.bib`, `citeproof serve`, ...). `CITEPROOF_NO_BROWSER=1` prints the
address without opening a browser.

The program gives the same `result_hash` as every other edition for the same inputs,
configuration and evidence snapshot; the release workflow checks this on every target with
`scripts/smoke_install.py` (the `full_check` golden scenario).

## Files

- `citeproof.spec`: the PyInstaller build description (onedir, console program). Rules,
  schemas, the CSL snapshot, templates, static assets, word lists and venue lists are collected
  from the installed package and read through `importlib.resources`.
- `entry.py`: the program's entry script; it calls `citeproof.cli.launcher.frozen_main`.
- `build.py`: checks the environment, runs PyInstaller, removes build-machine details from
  the bundled metadata, adds the quick start and licence, and writes a deterministic archive.
  `build.py checksums DIR` writes `SHA256SUMS`.
- `smoke.py`: tests a built program: the double-click start (health, web UI, clean stop on
  Ctrl+C or Ctrl+Break) and the bundled interpreter used by the CSL renderer.
- `requirements-build.txt`: PyInstaller and its hooks, exact versions with hashes. They are
  build tools only, never runtime dependencies of CiteProof.
- `QUICKSTART.txt`: the plain-text quick start shipped in every archive.

## Building locally

Use a separate virtual environment; CiteProof must be installed from its wheel (not in
editable mode) with the locked runtime dependencies:

```bash
uv venv --python 3.12 /tmp/citeproof-build
uv export --locked --no-dev --no-emit-project --format requirements-txt -o /tmp/runtime.txt
uv pip install --python /tmp/citeproof-build --require-hashes -r /tmp/runtime.txt
uv build --wheel --out-dir /tmp/citeproof-wheel
uv pip install --python /tmp/citeproof-build --no-deps /tmp/citeproof-wheel/*.whl
uv pip install --python /tmp/citeproof-build --require-hashes -r packaging/pyinstaller/requirements-build.txt
/tmp/citeproof-build/bin/python -I packaging/pyinstaller/build.py --out /tmp/citeproof-dist --work /tmp/citeproof-work
```

Then unpack the archive and test it:

```bash
tar -xzf /tmp/citeproof-dist/citeproof-*-linux-x64.tar.gz -C /tmp
python scripts/smoke_install.py /tmp/citeproof-*-linux-x64/citeproof
python packaging/pyinstaller/smoke.py /tmp/citeproof-*-linux-x64/citeproof
```

PyInstaller builds only for the system it runs on; the Windows and macOS programs are built
by `.github/workflows/release.yml`.

## Releasing

Push a tag `v<version>` equal to `__version__` in `src/citeproof/__init__.py`. The release
workflow builds all four targets, smoke-tests each unpacked archive, writes `SHA256SUMS` and
creates a draft GitHub release with the archives and `SHA256SUMS` attached. Review the draft
and publish it. "Run workflow" on the Actions page builds and tests without releasing.

The GitHub Action of the tag (`uses: Roy101/CiteProof@v<version>`) installs that version from
PyPI, so it works only once PyPI serves the release. Approve the `pypi` deployment first, wait
for the "Action with the published release" jobs to pass, and only then publish the GitHub
release and announce the new `uses:` line.

## Signing

The programs are not code-signed or notarised. On first start Windows SmartScreen and macOS
Gatekeeper ask the user to confirm; `QUICKSTART.txt` explains how. Signing needs a Windows
code-signing certificate and an Apple Developer ID; it can be added to the workflow later as
secrets without changing the build.

## Not bundled

pandoc (GPL, an optional extra of the Python package) and TeX Live are not bundled. The
program uses TeX Live when it is installed and reports BibTeX style checks as unavailable
otherwise; CSL styles render with the bundled citeproc-py in the same sandbox as in a Python
installation.
