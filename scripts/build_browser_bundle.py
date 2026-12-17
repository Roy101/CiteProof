"""Build the browser edition: one self-contained static folder for GitHub Pages or any static host.

Usage::

    python scripts/build_browser_bundle.py --out dist/site/app
    python scripts/build_browser_bundle.py --out dist/site/app --site-domain citeproof.example.org

The folder holds the page (``site/browser``), the shared stylesheets of the web UI, a pinned
Pyodide runtime and every Python package the analysis needs, as wheels. The page loads all of
it with relative URLs from the same folder: no CDN, no server-side code, nothing fetched at run
time except the registry lookups the user starts. Serve ``.wasm`` files as ``application/wasm``
(GitHub Pages does).

Where every file comes from, and how it is checked:

* **Pyodide** :data:`PYODIDE_VERSION`: the ``pyodide-core`` release archive from GitHub,
  checked against the SHA-256 the release publishes (:data:`PYODIDE_CORE_SHA256`).
* **WebAssembly builds of native packages** (lxml, MarkupSafe, rpds-py, cryptography, cffi,
  PyYAML, six): the files of the same Pyodide release, each checked against the SHA-256 in
  that release's ``pyodide-lock.json`` (itself inside the checked archive). They are
  downloaded from the release's public package mirror at build time only.
* **Everything else** at the exact versions of ``uv.lock``, checked against its hashes:
  pure-Python wheels, and the ``pyemscripten`` wheels that ``pydantic-core`` and
  ``pypdfium2`` publish.
* **rapidfuzz** publishes no WebAssembly wheel; its pure-Python implementation (same release,
  same results) is packed into a wheel from the ``uv.lock`` source archive.
* **CiteProof** itself: the wheel built from this checkout (``uv build``), or ``--wheel``.
* **BibTeX styles** (:data:`TEX_STYLES`): unmodified copies of the official ``.bst`` files of
  the TeX installation on the build machine (found with ``kpsewhich``), under ``texmf/``. A
  browser cannot run bibtex, but it can read the style to check which fields the style uses,
  and a replayed snapshot needs the style's exact bytes to find its recorded renderings. Their
  SHA-256 sums are listed in ``bundle.json``; results match a local installation that has the
  same TeX distribution. ``--no-tex-styles`` leaves them out (styles are then reported
  unavailable, as on a computer without TeX).

Not shipped: google-re2 (no WebAssembly build; ``citeproof.model.re2_fallback`` takes over
with the same syntax and semantics), httpx (the browser has its own transport), and the
command-line and server packages. ``bundle.json`` lists every file with its SHA-256 and the
reason for each package left out.

Downloads are cached (``--cache``, default ``~/.cache/citeproof-build``) and re-verified on
every use. The script needs network access the first time; it never publishes anything.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Final

REPO: Final = Path(__file__).resolve().parents[1]
SITE_SOURCE: Final = REPO / "site" / "browser"
WEB_CSS: Final = REPO / "src" / "citeproof" / "web" / "static" / "css"
#: The packaged web fonts with their SIL OFL texts and provenance; ``css/fonts.css`` points at
#: them as ``../fonts/<file>``.
WEB_FONTS: Final = REPO / "src" / "citeproof" / "web" / "static" / "fonts"

PYODIDE_VERSION: Final = "314.0.8"
PYODIDE_CORE_URL: Final = f"https://github.com/pyodide/pyodide/releases/download/{PYODIDE_VERSION}/pyodide-core-{PYODIDE_VERSION}.tar.bz2"
#: Published with the release (GitHub release asset digest).
PYODIDE_CORE_SHA256: Final = "ff3e5f9d9bc8e98ff30b99515535fc24d375994f47a978c61975d653e162ca37"
#: Public mirror of the release's package files, used at build time only; every file is
#: checked against the release's own lock file.
PYODIDE_PACKAGES_URL: Final = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/"
#: Runtime files of the core archive the page needs.
PYODIDE_RUNTIME_FILES: Final = (
    "pyodide.mjs",
    "pyodide.asm.mjs",
    "pyodide.asm.wasm",
    "python_stdlib.zip",
)
#: Wheel tag of the Pyodide ABI of :data:`PYODIDE_VERSION`.
EMSCRIPTEN_PLATFORM: Final = "pyemscripten_2026_0_wasm32"
PYTHON_TAG: Final = "cp314"

#: Packages taken from the Pyodide release (native builds, and what they need).
FROM_PYODIDE: Final = ("cffi", "cryptography", "lxml", "markupsafe", "pyyaml", "rpds-py", "six")
#: Packages taken from uv.lock (exact versions and hashes).
FROM_UV_LOCK: Final = (
    "annotated-types",
    "anyascii",
    "attrs",
    "bibtexparser",
    "charset-normalizer",
    "citeproc-py",
    "jinja2",
    "jsonschema",
    "jsonschema-specifications",
    "latexcodec",
    "pdfminer-six",
    "pdfplumber",
    "pybtex",
    "pycparser",
    "pydantic",
    "pydantic-core",
    "pylatexenc",
    "pypdfium2",
    "referencing",
    "ruamel-yaml",
    "tenacity",
    "typing-extensions",
    "typing-inspection",
)
#: Exact pins of output-affecting packages that the Pyodide release ships in another version,
#: and why the difference is accepted. A difference not listed here stops the build, so a new
#: Pyodide release (or a new pin) can never change a version unnoticed.
ACCEPTED_PIN_DIFFERENCES: Final[dict[str, tuple[str, str, str]]] = {
    # name: (version pinned in pyproject.toml, version in the Pyodide release, reason)
    "lxml": (
        "6.2.1",
        "6.1.3",
        "no WebAssembly build of 6.2.1 exists; in the browser lxml parses registry XML (DBLP) "
        "and CSL styles for citeproc-py, and a replay uses the renderings recorded in the snapshot",
    ),
}
#: Packed from the uv.lock source archive as pure Python.
PURE_REPACK: Final = ("rapidfuzz",)
#: Runtime dependencies of CiteProof that the browser edition does not ship, and why.
NOT_SHIPPED: Final[dict[str, str]] = {
    "google-re2": "no WebAssembly build exists; rule patterns use the pure-Python RE2 fallback "
    "(citeproof.model.re2_fallback), which accepts, rejects and matches like RE2",
    "httpx": "the browser edition sends registry requests through the browser (FetchTransport)",
    "fastapi": "the local web server is not needed in the browser",
    "uvicorn": "the local web server is not needed in the browser",
    "python-multipart": "the local web server is not needed in the browser",
    "typer": "the command line is not needed in the browser",
}

#: Official BibTeX styles copied from the build machine's TeX distribution (when installed there).
#: Their licences allow unmodified redistribution (Knuth/Patashnik notice, LPPL, public domain).
TEX_STYLES: Final = (
    "abbrv",
    "abbrvnat",
    "acm",
    "ACM-Reference-Format",
    "alpha",
    "apalike",
    "ieeetr",
    "IEEEtran",
    "plain",
    "plainnat",
    "siam",
    "splncs04",
    "unsrt",
    "unsrtnat",
)
#: Folder of the copied styles inside the bundle (a TeX tree: ``texmf/bibtex/bst/<package>/``).
TEX_TREE: Final = "texmf"

_WHEEL_RE: Final = re.compile(
    r"^(?P<name>[^-]+)-(?P<version>[^-]+)(-\d[^-]*)?-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>.+)\.whl$"
)
_FIXED_ZIP_TIME: Final = (1980, 1, 1, 0, 0, 0)
#: Private top-level modules that still count as importable names of a wheel.
_PRIVATE_IMPORTS: Final = frozenset({"_cffi_backend", "_yaml"})


@dataclass(frozen=True, slots=True)
class Artifact:
    """One downloadable file and its expected SHA-256."""

    url: str
    sha256: str

    @property
    def file_name(self) -> str:
        return self.url.rsplit("/", 1)[-1]


@dataclass(frozen=True, slots=True)
class Package:
    """A package of the bundle: lock entry fields plus where its wheel came from."""

    name: str
    version: str
    file_name: str
    sha256: str
    imports: tuple[str, ...]
    depends: tuple[str, ...]
    source: str


# ----------------------------------------------------------------------------- downloads
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(artifact: Artifact, cache: Path) -> Path:
    """The file of ``artifact`` in ``cache``, downloaded when missing; always hash-checked."""
    target = cache / artifact.sha256[:2] / artifact.file_name
    if target.is_file() and sha256_file(target) == artifact.sha256:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    if not artifact.url.startswith("https://"):
        raise SystemExit(f"refusing a non-https download: {artifact.url}")
    tmp = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(artifact.url, headers={"User-Agent": "citeproof-build"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=300) as resp, tmp.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(resp, out)
    got = sha256_file(tmp)
    if got != artifact.sha256:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"checksum mismatch for {artifact.url}: expected {artifact.sha256}, got {got}")
    tmp.replace(target)
    return target


# ----------------------------------------------------------------------------- sources
def read_uv_lock(path: Path) -> dict[str, dict[str, Any]]:
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return {str(p["name"]): p for p in data["package"]}


def _wheel_rank(file_name: str) -> int | None:
    """Preference of a wheel for the browser (lower is better); ``None``: not usable."""
    m = _WHEEL_RE.match(file_name)
    if m is None:
        return None
    py, abi, plat = m.group("py"), m.group("abi"), m.group("plat")
    if plat == EMSCRIPTEN_PLATFORM and (abi in (PYTHON_TAG, "abi3", "none")):
        return 0
    if (
        plat == "any"
        and abi == "none"
        and any(t in ("py3", "py2.py3") or t.startswith("py3") for t in py.split("."))
    ):
        return 1
    return None


def lock_wheel(entry: dict[str, Any]) -> Artifact:
    """The best browser wheel of a uv.lock package entry."""
    best: tuple[int, str, Artifact] | None = None
    for wheel in entry.get("wheels", []):
        url = str(wheel["url"])
        name = url.rsplit("/", 1)[-1]
        rank = _wheel_rank(name)
        if rank is None:
            continue
        algo, _, digest = str(wheel["hash"]).partition(":")
        if algo != "sha256":
            continue
        cand = (rank, name, Artifact(url=url, sha256=digest))
        if best is None or cand[:2] < best[:2]:
            best = cand
    if best is None:
        raise SystemExit(f"uv.lock has no browser wheel for {entry['name']} {entry['version']}")
    return best[2]


def lock_sdist(entry: dict[str, Any]) -> Artifact:
    sdist = entry.get("sdist")
    if not sdist:
        raise SystemExit(f"uv.lock has no source archive for {entry['name']}")
    algo, _, digest = str(sdist["hash"]).partition(":")
    if algo != "sha256":
        raise SystemExit(f"unexpected hash type for {entry['name']}")
    return Artifact(url=str(sdist["url"]), sha256=digest)


def wheel_imports(path: Path) -> tuple[str, ...]:
    """Top-level import names of a wheel (``top_level.txt``, else its top-level entries)."""
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        top = [n for n in names if n.endswith(".dist-info/top_level.txt")]
        if top:
            text = zf.read(top[0]).decode("utf-8")
            found = {line.strip() for line in text.splitlines() if line.strip()}
        else:
            found = set()
            for n in names:
                head = n.split("/", 1)[0]
                if head.endswith((".dist-info", ".data")):
                    continue
                found.add(head[:-3] if head.endswith(".py") else head)
    return tuple(sorted(i for i in found if i and (not i.startswith("_") or i in _PRIVATE_IMPORTS)))


# ----------------------------------------------------------------------------- wheels we make
def _record_line(name: str, data: bytes) -> list[str]:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return [name, f"sha256={digest}", str(len(data))]


def write_wheel(path: Path, members: dict[str, bytes], dist_info: str) -> None:
    """A deterministic wheel: sorted members, fixed timestamps and modes, plus its RECORD."""
    record_name = f"{dist_info}/RECORD"
    rows = [_record_line(n, members[n]) for n in sorted(members)]
    rows.append([record_name, "", ""])
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    everything = {**members, record_name: buf.getvalue().encode("utf-8")}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in sorted(everything):
            info = zipfile.ZipInfo(name, date_time=_FIXED_ZIP_TIME)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, everything[name])


def repack_pure(sdist: Path, name: str, version: str, out_dir: Path) -> Path:
    """A ``py3-none-any`` wheel of the pure-Python modules of a source archive."""
    members: dict[str, bytes] = {}
    license_text: bytes | None = None
    prefix = f"{name}-{version}/"
    with tarfile.open(sdist, "r:gz") as tf:
        for info in tf.getmembers():
            if not info.isfile() or not info.name.startswith(prefix):
                continue
            rel = info.name[len(prefix) :]
            fh = tf.extractfile(info)
            if fh is None:
                continue
            if rel == "LICENSE":
                license_text = fh.read()
                continue
            src_prefix = f"src/{name}/"
            if not rel.startswith(src_prefix):
                continue
            inner = rel[len("src/") :]
            if "/__pyinstaller/" in f"/{inner}" or not inner.endswith((".py", ".pyi", "py.typed")):
                continue
            members[inner] = fh.read()
    if not members:
        raise SystemExit(f"no Python modules found in {sdist.name}")
    dist_info = f"{name}-{version}.dist-info"
    members[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        "Summary: pure-Python build of the same release (repacked for WebAssembly)\n"
    ).encode()
    members[f"{dist_info}/WHEEL"] = (
        b"Wheel-Version: 1.0\nGenerator: citeproof-build\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    members[f"{dist_info}/top_level.txt"] = f"{name}\n".encode()
    if license_text is not None:
        members[f"{dist_info}/LICENSE"] = license_text
    path = out_dir / f"{name}-{version}-py3-none-any.whl"
    write_wheel(path, members, dist_info)
    return path


def build_citeproof_wheel(work: Path) -> Path:
    """The CiteProof wheel of this checkout (``uv build``; reproducible timestamps)."""
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is needed to build the CiteProof wheel (or pass --wheel PATH)")
    env = {**os.environ, "SOURCE_DATE_EPOCH": "315532800"}
    subprocess.run(  # noqa: S603 - fixed arguments
        [uv, "build", "--wheel", "--out-dir", str(work), str(REPO)],
        check=True,
        env=env,
        stdout=subprocess.DEVNULL,
    )
    wheels = sorted(work.glob("citeproof-*.whl"))
    if len(wheels) != 1:
        raise SystemExit("the CiteProof build did not produce exactly one wheel")
    return wheels[0]


def copy_tex_styles(out: Path, names: Sequence[str] = TEX_STYLES, kpsewhich: str | None = None) -> list[str]:
    """Copy the official ``.bst`` files of the local TeX distribution into ``out/texmf``.

    Returns the copied paths relative to ``out``; styles the distribution lacks are skipped.
    """
    exe = kpsewhich if kpsewhich is not None else shutil.which("kpsewhich")
    if exe is None:
        raise SystemExit("kpsewhich was not found: install TeX Live, or build with --no-tex-styles")
    copied: list[str] = []
    for name in names:
        proc = subprocess.run(  # noqa: S603 - fixed arguments
            [exe, f"{name}.bst"], capture_output=True, text=True, check=False, timeout=30
        )
        found = proc.stdout.strip().splitlines()
        if proc.returncode != 0 or not found:
            continue
        src = Path(found[0])
        parts = src.parts
        if "bst" not in parts:
            raise SystemExit(f"{src} is not inside a bibtex/bst folder of the TeX distribution")
        last_bst = max(i for i, part in enumerate(parts) if part == "bst")
        rel = PurePosixPath(TEX_TREE, "bibtex", "bst", *parts[last_bst + 1 :])
        dst = out.joinpath(*rel.parts)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied.append(rel.as_posix())
    if "plain" in names and not any(c.endswith("/plain.bst") for c in copied):
        raise SystemExit(
            "the TeX installation has no plain.bst: install TeX Live, or build with --no-tex-styles"
        )
    return sorted(copied)


# ----------------------------------------------------------------------------- assembling
def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def pyodide_packages(lock: dict[str, Any], names: Iterable[str], skip: set[str]) -> list[str]:
    """``names`` and their dependencies in the Pyodide lock, minus ``skip`` (sorted)."""
    packages = {_canonical(k): v for k, v in lock["packages"].items()}
    todo = [_canonical(n) for n in names]
    seen: set[str] = set()
    while todo:
        n = todo.pop()
        if n in seen or n in skip:
            continue
        if n not in packages:
            raise SystemExit(f"Pyodide {PYODIDE_VERSION} has no package {n}")
        seen.add(n)
        todo.extend(_canonical(d) for d in packages[n].get("depends", []))
    return sorted(seen)


def copy_site(out: Path) -> list[str]:
    """The page files, the shared stylesheets and the web fonts."""
    copied: list[str] = []
    for src in sorted(SITE_SOURCE.rglob("*")):
        if src.is_dir() or src.name.startswith(".") or "__pycache__" in src.parts or src.suffix == ".md":
            continue
        rel = src.relative_to(SITE_SOURCE)
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        copied.append(rel.as_posix())
    for css in ("citeproof.css", "fonts.css", "app.css"):
        dst = out / "css" / css
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(WEB_CSS / css, dst)
        copied.append(f"css/{css}")
    for font in sorted(WEB_FONTS.iterdir()):
        if font.is_file() and font.suffix in {".woff2", ".txt", ".md"}:
            dst = out / "fonts" / font.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(font, dst)
            copied.append(f"fonts/{font.name}")
    return copied


def exact_pins(pyproject: Path) -> dict[str, str]:
    """``name -> version`` of the exact (``==``) runtime pins of ``pyproject.toml``."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    pins: dict[str, str] = {}
    for spec in data["project"]["dependencies"]:
        m = re.fullmatch(r"\s*([A-Za-z0-9_.\-]+)\s*==\s*([^\s;,]+)\s*", spec)
        if m is not None:
            pins[_canonical(m.group(1))] = m.group(2)
    return pins


def pin_differences(pyodide_lock: dict[str, Any], pins: dict[str, str]) -> list[dict[str, str]]:
    """Packages taken from the Pyodide release whose version differs from their exact pin.

    Every difference must be listed in :data:`ACCEPTED_PIN_DIFFERENCES` with the same two
    versions; otherwise the build stops. The accepted ones are returned for ``bundle.json``.
    """
    entries = {_canonical(k): v for k, v in pyodide_lock["packages"].items()}
    found: list[dict[str, str]] = []
    for name in sorted(_canonical(n) for n in FROM_PYODIDE):
        pinned = pins.get(name)
        if pinned is None or name not in entries:
            continue
        bundled = str(entries[name]["version"])
        if bundled == pinned:
            continue
        accepted = ACCEPTED_PIN_DIFFERENCES.get(name)
        if accepted is None or accepted[:2] != (pinned, bundled):
            raise SystemExit(
                f"{name}: pyproject.toml pins {pinned}, but Pyodide {PYODIDE_VERSION} ships {bundled}; "
                "the browser edition would compute with another version (see ACCEPTED_PIN_DIFFERENCES)"
            )
        found.append({"name": name, "pinned": pinned, "bundled": bundled, "reason": accepted[2]})
    return found


def build(
    out: Path,
    *,
    cache: Path,
    wheel: Path | None = None,
    site_domain: str | None = None,
    uv_lock: Path = REPO / "uv.lock",
    tex_styles: bool = True,
) -> dict[str, Any]:
    """Build the bundle into ``out`` (emptied first); returns the ``bundle.json`` data."""
    if out.resolve().is_relative_to((REPO / "src").resolve()):
        raise SystemExit("the output folder must not be inside src/")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    pyo = out / "pyodide"
    pyo.mkdir()

    # 1. Pyodide runtime.
    core = fetch(Artifact(PYODIDE_CORE_URL, PYODIDE_CORE_SHA256), cache)
    with tarfile.open(core, "r:bz2") as tf:
        lock_member = tf.extractfile("pyodide/pyodide-lock.json")
        if lock_member is None:
            raise SystemExit("the Pyodide archive has no pyodide-lock.json")
        pyodide_lock: dict[str, Any] = json.loads(lock_member.read())
        for name in PYODIDE_RUNTIME_FILES:
            member = tf.extractfile(f"pyodide/{name}")
            if member is None:
                raise SystemExit(f"the Pyodide archive has no {name}")
            (pyo / name).write_bytes(member.read())

    # 2. Packages.
    uvlock = read_uv_lock(uv_lock)
    differences = pin_differences(pyodide_lock, exact_pins(REPO / "pyproject.toml"))
    packages: list[Package] = []
    lock_entries = {_canonical(k): v for k, v in pyodide_lock["packages"].items()}
    from_lock = {_canonical(n) for n in FROM_UV_LOCK}
    for name in pyodide_packages(pyodide_lock, FROM_PYODIDE, skip=from_lock):
        entry = lock_entries[name]
        art = Artifact(PYODIDE_PACKAGES_URL + str(entry["file_name"]), str(entry["sha256"]))
        path = fetch(art, cache)
        shutil.copyfile(path, pyo / art.file_name)
        packages.append(
            Package(
                name=name,
                version=str(entry["version"]),
                file_name=art.file_name,
                sha256=art.sha256,
                imports=tuple(entry.get("imports", ())),
                depends=tuple(sorted(_canonical(d) for d in entry.get("depends", ()))),
                source=f"pyodide {PYODIDE_VERSION}",
            )
        )
    for name in FROM_UV_LOCK:
        entry = uvlock.get(name)
        if entry is None:
            raise SystemExit(f"uv.lock has no package {name}")
        art = lock_wheel(entry)
        path = fetch(art, cache)
        shutil.copyfile(path, pyo / art.file_name)
        packages.append(
            Package(
                name=name,
                version=str(entry["version"]),
                file_name=art.file_name,
                sha256=art.sha256,
                imports=wheel_imports(path),
                depends=(),
                source="uv.lock",
            )
        )
    with tempfile.TemporaryDirectory(prefix="citeproof-bundle-") as tmp:
        work = Path(tmp)
        for name in PURE_REPACK:
            entry = uvlock[name]
            sdist = fetch(lock_sdist(entry), cache)
            built = repack_pure(sdist, name, str(entry["version"]), work)
            shutil.copyfile(built, pyo / built.name)
            packages.append(
                Package(
                    name=name,
                    version=str(entry["version"]),
                    file_name=built.name,
                    sha256=sha256_file(built),
                    imports=(name,),
                    depends=(),
                    source="uv.lock source archive, pure-Python modules",
                )
            )
        own = wheel if wheel is not None else build_citeproof_wheel(work)
        m = _WHEEL_RE.match(own.name)
        if m is None or _canonical(m.group("name")) != "citeproof":
            raise SystemExit(f"{own.name} is not a CiteProof wheel")
        shutil.copyfile(own, pyo / own.name)
        packages.append(
            Package(
                name="citeproof",
                version=m.group("version"),
                file_name=own.name,
                sha256=sha256_file(own),
                imports=("citeproof",),
                depends=tuple(sorted(p.name for p in packages)),
                source="this checkout",
            )
        )

    # 3. The lock file the page loads (only the packages of this bundle).
    lock_out = {
        "info": pyodide_lock["info"],
        "packages": {
            p.name: {
                "name": p.name,
                "version": p.version,
                "file_name": p.file_name,
                "install_dir": "site",
                "sha256": p.sha256,
                "package_type": "package",
                "imports": list(p.imports),
                "depends": list(p.depends),
                "unvendored_tests": False,
                "tool": {},
            }
            for p in sorted(packages, key=lambda p: p.name)
        },
    }
    (pyo / "pyodide-lock.json").write_text(
        json.dumps(lock_out, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )

    # 4. Page, styles, notices, host files.
    copy_site(out)
    styles = copy_tex_styles(out) if tex_styles else []
    (out / "NOTICE.txt").write_text(notice_text(packages, styles), encoding="utf-8")
    (out / ".nojekyll").write_bytes(b"")
    if site_domain:
        (out / "CNAME").write_text(site_domain.strip() + "\n", encoding="ascii")

    files = {p.relative_to(out).as_posix(): sha256_file(p) for p in sorted(out.rglob("*")) if p.is_file()}
    manifest = {
        "format": 1,
        "citeproof": next(p.version for p in packages if p.name == "citeproof"),
        "pyodide": PYODIDE_VERSION,
        "python": pyodide_lock["info"].get("python"),
        "load": ["citeproof"],
        "packages": [
            {"name": p.name, "version": p.version, "file": p.file_name, "source": p.source}
            for p in sorted(packages, key=lambda p: p.name)
        ],
        "not_shipped": NOT_SHIPPED,
        "pin_differences": differences,
        "tex_styles": styles,
        "files": files,
        "size_bytes": sum((out / f).stat().st_size for f in files),
    }
    (out / "bundle.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def notice_text(packages: Sequence[Package], styles: Sequence[str] = ()) -> str:
    lines = [
        "CiteProof browser edition: third-party software in this folder",
        "",
        f"Pyodide {PYODIDE_VERSION} (Mozilla Public License 2.0), with CPython (PSF License):",
        "  pyodide/pyodide.mjs, pyodide.asm.mjs, pyodide.asm.wasm, python_stdlib.zip.",
        "  Source: https://github.com/pyodide/pyodide",
        "",
        "Python packages (pyodide/*.whl; each wheel carries its own licence in its .dist-info):",
    ]
    lines.extend(f"  {p.name} {p.version}  ({p.source})" for p in sorted(packages, key=lambda p: p.name))
    lines += [
        "",
        "Fonts (fonts/*.woff2; SIL Open Font License 1.1, texts in fonts/OFL-*.txt; sources and",
        "SHA-256 in fonts/FONTS.md):",
        "  Archivo (Omnibus-Type), JetBrains Mono (JetBrains).",
    ]
    if styles:
        lines += [
            "",
            "BibTeX styles of the TeX distribution (texmf/), unmodified; each file states its own",
            "terms (unlimited copying of unmodified files, LaTeX Project Public License, or public domain):",
        ]
        lines.extend(f"  {s}" for s in styles)
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--out", type=Path, required=True, help="output folder (emptied first)")
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path(os.environ.get("CITEPROOF_BUILD_CACHE", Path.home() / ".cache" / "citeproof-build")),
        help="download cache (default: ~/.cache/citeproof-build or $CITEPROOF_BUILD_CACHE)",
    )
    parser.add_argument(
        "--wheel", type=Path, default=None, help="use this CiteProof wheel instead of building one"
    )
    parser.add_argument(
        "--site-domain",
        default=os.environ.get("CITEPROOF_SITE_DOMAIN") or None,
        help="custom domain for GitHub Pages (writes a CNAME file; default: $CITEPROOF_SITE_DOMAIN, none)",
    )
    parser.add_argument(
        "--no-tex-styles",
        action="store_true",
        help="do not copy the BibTeX styles of the local TeX installation",
    )
    args = parser.parse_args(argv)
    if args.site_domain and not re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}", args.site_domain.strip()):
        parser.error(f"--site-domain {args.site_domain!r} is not a domain name")
    started = time.monotonic()
    manifest = build(
        args.out,
        cache=args.cache,
        wheel=args.wheel,
        site_domain=args.site_domain,
        tex_styles=not args.no_tex_styles,
    )
    size = manifest["size_bytes"]
    print(f"browser edition {manifest['citeproof']} built in {args.out}")
    print(f"  {len(manifest['files'])} files, {size / 1_000_000:.1f} MB, {time.monotonic() - started:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
