"""Build and pack the standalone CiteProof program for the computer this runs on.

Steps (``python packaging/pyinstaller/build.py``):

1. check that CiteProof is installed in this Python environment from a wheel or source
   distribution (an editable install would make the bundle depend on the source tree);
2. run PyInstaller with ``citeproof.spec`` (output in ``--work``);
3. remove build-machine details from the bundled distribution metadata
   (``direct_url.json`` names the folder the wheel was installed from);
4. put the program folder, the plain-text quick start and the licence into
   ``citeproof-<version>-<target>/`` and pack it as ``.zip`` (Windows, macOS) or ``.tar.gz``
   (Linux) in ``--out``. Archives are deterministic: entries are sorted, timestamps fixed,
   owners and permission bits normalised, symbolic links kept.

``python packaging/pyinstaller/build.py checksums DIR`` writes ``DIR/SHA256SUMS`` for the
archives in ``DIR``, in the format ``sha256sum --check`` reads.

Targets: ``windows-x64``, ``macos-arm64``, ``macos-x86_64``, ``linux-x64`` (and
``linux-arm64``, ``windows-arm64`` where the build machine is one).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.metadata
import io
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import zipfile
from collections.abc import Iterator, Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SPEC = HERE / "citeproof.spec"
QUICKSTART = HERE / "QUICKSTART.txt"
LICENSE = REPO / "LICENSE"
NAME = "citeproof"
CHECKSUMS = "SHA256SUMS"

#: 2000-01-01 00:00:00 UTC; used when SOURCE_DATE_EPOCH is not set. Zip cannot store dates
#: before 1980, and a fixed date keeps archives of the same build byte-identical.
DEFAULT_EPOCH = 946684800

#: Distribution metadata files that describe the build machine, not the package.
_MACHINE_METADATA = ("direct_url.json", "uv_cache.json")

_SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}
_MACHINES = {
    "amd64": "x64",
    "x86_64": "x64",
    "x64": "x64",
    "arm64": "arm64",
    "aarch64": "arm64",
}


class BuildError(Exception):
    """The build cannot go on; the message says why."""


def target_name(platform_id: str, machine: str) -> str:
    """The release name of a platform: ``windows-x64``, ``macos-arm64``, ``macos-x86_64``,
    ``linux-x64`` (``platform_id`` is a ``sys.platform`` value, ``machine`` a
    ``platform.machine()`` value)."""
    system = next((name for prefix, name in _SYSTEMS.items() if platform_id.startswith(prefix)), None)
    arch = _MACHINES.get(machine.lower())
    if system is None or arch is None:
        raise BuildError(f"no standalone build for {platform_id} on {machine}")
    if system == "macos" and arch == "x64":
        return "macos-x86_64"  # the name Apple and most projects use for Intel Macs
    return f"{system}-{arch}"


def archive_suffix(target: str) -> str:
    """``.tar.gz`` for Linux (keeps permissions and links for every tool), ``.zip`` elsewhere."""
    return ".tar.gz" if target.startswith("linux-") else ".zip"


def executable_name(target: str) -> str:
    return f"{NAME}.exe" if target.startswith("windows-") else NAME


def source_date_epoch(environ: dict[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw:
        return DEFAULT_EPOCH
    try:
        value = int(raw)
    except ValueError:
        raise BuildError(f"SOURCE_DATE_EPOCH={raw!r} is not a whole number of seconds") from None
    return max(value, 315532800)  # zip timestamps start in 1980


def installed_version() -> str:
    """The version of the installed CiteProof; refuses an editable (source tree) install."""
    try:
        dist = importlib.metadata.distribution(NAME)
    except importlib.metadata.PackageNotFoundError:
        raise BuildError("CiteProof is not installed in this Python environment") from None
    raw = dist.read_text("direct_url.json")
    if raw:
        info = json.loads(raw)
        if info.get("dir_info", {}).get("editable"):
            raise BuildError(
                "CiteProof is installed in editable mode; install the wheel instead "
                "(uv build --wheel, then uv pip install --no-deps dist/*.whl)"
            )
    return str(dist.version)


# -- archives ------------------------------------------------------------------------------------


def _entries(root: Path) -> Iterator[Path]:
    """Every path below ``root`` (without ``root``), sorted by its POSIX relative path."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in dirnames:
            found.append(base / name)
        found.extend(base / name for name in filenames)
    yield from sorted(found, key=lambda p: p.relative_to(root).as_posix())


def _mode(path: Path) -> int:
    """Normalised permission bits: 0755 for folders and executables, 0644 for other files."""
    st = path.lstat()
    if stat.S_ISDIR(st.st_mode) or st.st_mode & stat.S_IXUSR:
        return 0o755
    return 0o644


def pack_tar_gz(folder: Path, archive: Path, epoch: int) -> None:
    """Pack ``folder`` (as its own top-level folder) into a deterministic ``.tar.gz``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in [folder, *_entries(folder)]:
            name = path.relative_to(folder.parent).as_posix()
            info = tar.gettarinfo(str(path), arcname=name)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = epoch
            info.pax_headers = {}
            if info.issym():
                info.mode = 0o777
                tar.addfile(info)
            elif info.isdir():
                info.mode = 0o755
                tar.addfile(info)
            elif info.isfile():
                info.mode = _mode(path)
                with path.open("rb") as fh:
                    tar.addfile(info, fh)
            else:
                raise BuildError(f"unexpected file type in the bundle: {name}")
    with archive.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        gz.write(buffer.getvalue())


def pack_zip(folder: Path, archive: Path, epoch: int) -> None:
    """Pack ``folder`` (as its own top-level folder) into a deterministic ``.zip``.

    Unix permission bits and symbolic links are stored in the entries' external attributes,
    which the macOS Archive Utility and ``unzip`` honour.
    """
    stamp = _zip_time(epoch)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in [folder, *_entries(folder)]:
            name = path.relative_to(folder.parent).as_posix()
            if path.is_symlink():
                info = zipfile.ZipInfo(name, stamp)
                info.create_system = 3  # Unix, so that the mode bits below are read
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, os.readlink(path).replace(os.sep, "/"))
            elif path.is_dir():
                info = zipfile.ZipInfo(name + "/", stamp)
                info.create_system = 3
                info.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
                zf.writestr(info, b"")
            else:
                info = zipfile.ZipInfo(name, stamp)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | _mode(path)) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with path.open("rb") as fh:
                    zf.writestr(info, fh.read())


def _zip_time(epoch: int) -> tuple[int, int, int, int, int, int]:
    t = time.gmtime(epoch)
    return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec - t.tm_sec % 2)


def pack(folder: Path, out_dir: Path, target: str, epoch: int) -> Path:
    suffix = archive_suffix(target)
    archive = out_dir / f"{folder.name}{suffix}"
    if suffix == ".zip":
        pack_zip(folder, archive, epoch)
    else:
        pack_tar_gz(folder, archive, epoch)
    return archive


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_checksums(directory: Path) -> Path:
    """Write ``SHA256SUMS`` for every release archive in ``directory`` (sorted by name)."""
    names = sorted(
        p.name
        for p in directory.iterdir()
        if p.is_file() and p.name != CHECKSUMS and p.name.endswith((".zip", ".tar.gz"))
    )
    if not names:
        raise BuildError(f"no .zip or .tar.gz archives in {directory}")
    lines = [f"{sha256_file(directory / name)}  {name}\n" for name in names]
    target = directory / CHECKSUMS
    target.write_bytes("".join(lines).encode("ascii"))
    return target


# -- the build -----------------------------------------------------------------------------------


def scrub_metadata(bundle: Path) -> list[Path]:
    """Remove build-machine details from the bundled ``*.dist-info`` folders."""
    removed = []
    internal = bundle / "_internal"
    search = internal if internal.is_dir() else bundle
    for info in sorted(search.glob("*.dist-info")):
        for name in _MACHINE_METADATA:
            path = info / name
            if path.is_file():
                path.unlink()
                removed.append(path)
    return removed


def assemble(bundle: Path, staging: Path, version: str, target: str) -> Path:
    """``staging/citeproof-<version>-<target>/`` with the program folder, quick start and licence."""
    folder = staging / f"{NAME}-{version}-{target}"
    if folder.exists():
        shutil.rmtree(folder)
    shutil.copytree(bundle, folder, symlinks=True)
    shutil.copyfile(QUICKSTART, folder / "QUICKSTART.txt")
    shutil.copyfile(LICENSE, folder / "LICENSE.txt")
    exe = folder / executable_name(target)
    if not exe.is_file():
        raise BuildError(f"PyInstaller did not produce {exe.name}")
    return folder


def run_pyinstaller(work: Path, target_arch: str | None) -> Path:
    env = dict(os.environ)
    if target_arch:
        env["CITEPROOF_TARGET_ARCH"] = target_arch
    dist = work / "dist"
    argv = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--log-level",
        "WARN",
        "--distpath",
        str(dist),
        "--workpath",
        str(work / "build"),
        str(SPEC),
    ]
    done = subprocess.run(argv, env=env, check=False)  # noqa: S603 - PyInstaller of this environment
    if done.returncode != 0:
        raise BuildError(f"PyInstaller failed with exit status {done.returncode}")
    return dist / NAME


def build(out_dir: Path, work: Path, target: str | None, target_arch: str | None) -> Path:
    version = installed_version()
    name = target or target_name(sys.platform, platform.machine())
    work.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle = run_pyinstaller(work, target_arch)
    scrub_metadata(bundle)
    folder = assemble(bundle, work / "staging", version, name)
    archive = pack(folder, out_dir, name, source_date_epoch())
    print(f"built {archive}")
    print(f"program folder {folder}")
    return archive


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and pack the standalone CiteProof program.")
    sub = parser.add_subparsers(dest="command")
    b = sub.add_parser("build", help="build the program and pack it (the default)")
    c = sub.add_parser("checksums", help="write SHA256SUMS for the archives in a folder")
    c.add_argument("directory", type=Path)
    for p in (parser, b):
        p.add_argument("--out", type=Path, default=REPO / "dist", help="folder for the archive")
        p.add_argument("--work", type=Path, default=REPO / "build" / "pyinstaller", help="build folder")
        p.add_argument("--target", default=None, help="release name, e.g. linux-x64 (default: detected)")
        p.add_argument("--target-arch", default=None, help="macOS only: x86_64, arm64 or universal2")
    args = parser.parse_args(argv)
    try:
        if args.command == "checksums":
            print(f"wrote {write_checksums(args.directory)}")
            return 0
        build(args.out.resolve(), args.work.resolve(), args.target, args.target_arch)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
