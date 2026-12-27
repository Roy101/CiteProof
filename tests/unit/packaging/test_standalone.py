"""The standalone programs: build script, archives, checksums, spec, quick start and release workflow."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[3]
PACKAGING = ROOT / "packaging" / "pyinstaller"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
TARGETS = {"windows-x64", "macos-arm64", "macos-x86_64", "linux-x64"}


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"citeproof_packaging_{name}", PACKAGING / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def build() -> ModuleType:
    return _load("build")


@pytest.fixture(scope="module")
def smoke() -> ModuleType:
    return _load("smoke")


# -- target names --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("platform_id", "machine", "expected"),
    [
        ("win32", "AMD64", "windows-x64"),
        ("win32", "ARM64", "windows-arm64"),
        ("darwin", "arm64", "macos-arm64"),
        ("darwin", "x86_64", "macos-x86_64"),
        ("linux", "x86_64", "linux-x64"),
        ("linux", "aarch64", "linux-arm64"),
    ],
)
def test_target_names(build: ModuleType, platform_id: str, machine: str, expected: str) -> None:
    assert build.target_name(platform_id, machine) == expected


@pytest.mark.parametrize(("platform_id", "machine"), [("freebsd14", "amd64"), ("linux", "riscv64")])
def test_unknown_targets_are_refused(build: ModuleType, platform_id: str, machine: str) -> None:
    with pytest.raises(build.BuildError, match="no standalone build"):
        build.target_name(platform_id, machine)


def test_archive_kind_and_program_name_per_target(build: ModuleType) -> None:
    assert build.archive_suffix("linux-x64") == ".tar.gz"
    assert build.archive_suffix("windows-x64") == ".zip"
    assert build.archive_suffix("macos-arm64") == ".zip"
    assert build.executable_name("windows-x64") == "citeproof.exe"
    assert build.executable_name("macos-x86_64") == "citeproof"


def test_source_date_epoch(build: ModuleType) -> None:
    assert build.source_date_epoch({}) == build.DEFAULT_EPOCH
    assert build.source_date_epoch({"SOURCE_DATE_EPOCH": "1700000000"}) == 1700000000
    assert build.source_date_epoch({"SOURCE_DATE_EPOCH": "5"}) == 315532800  # zip starts in 1980
    with pytest.raises(build.BuildError, match="whole number"):
        build.source_date_epoch({"SOURCE_DATE_EPOCH": "yesterday"})


# -- archives --------------------------------------------------------------------------------------


def _bundle(root: Path, *, links: bool) -> Path:
    folder = root / "citeproof-1.0.0-linux-x64"
    (folder / "_internal" / "pkg").mkdir(parents=True)
    exe = folder / "citeproof"
    exe.write_bytes(b"\x7fELF program")
    exe.chmod(0o700)
    data = folder / "_internal" / "pkg" / "data.txt"
    data.write_bytes(b"data\r\n")
    data.chmod(0o600)
    (folder / "QUICKSTART.txt").write_bytes(b"read me\n")
    if links:
        (folder / "_internal" / "libx.so.1").write_bytes(b"lib")
        os.symlink("libx.so.1", folder / "_internal" / "libx.so")
    return folder


def _touch_all(folder: Path, when: int) -> None:
    for path in [folder, *folder.rglob("*")]:
        os.utime(path, (when, when), follow_symlinks=False)


@pytest.mark.posix
@pytest.mark.parametrize("suffix", [".tar.gz", ".zip"])
def test_archives_are_deterministic(build: ModuleType, tmp_path: Path, suffix: str) -> None:
    folder = _bundle(tmp_path / "a", links=True)
    target = "linux-x64" if suffix == ".tar.gz" else "macos-arm64"
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    out1.mkdir()
    out2.mkdir()
    _touch_all(folder, 1_600_000_000)
    first = build.pack(folder, out1, target, build.DEFAULT_EPOCH)
    _touch_all(folder, 1_700_000_000)
    second = build.pack(folder, out2, target, build.DEFAULT_EPOCH)
    assert first.name == f"citeproof-1.0.0-linux-x64{suffix}"
    assert first.read_bytes() == second.read_bytes()
    third = build.pack(folder, tmp_path, target, build.DEFAULT_EPOCH + 86400)
    assert third.read_bytes() != first.read_bytes()


@pytest.mark.posix
def test_tar_gz_keeps_links_and_normalises_permissions(build: ModuleType, tmp_path: Path) -> None:
    folder = _bundle(tmp_path / "a", links=True)
    archive = build.pack(folder, tmp_path, "linux-x64", build.DEFAULT_EPOCH)
    with tarfile.open(archive) as tar:
        members = {m.name: m for m in tar.getmembers()}
        names = list(members)
        assert names[0] == folder.name
        assert names[1:] == sorted(names[1:])
        exe = members[f"{folder.name}/citeproof"]
        assert exe.mode == 0o755 and exe.uid == 0 and exe.uname == ""
        assert exe.mtime == build.DEFAULT_EPOCH
        assert members[f"{folder.name}/_internal/pkg/data.txt"].mode == 0o644
        link = members[f"{folder.name}/_internal/libx.so"]
        assert link.issym() and link.linkname == "libx.so.1"
        out = tmp_path / "x"
        tar.extractall(out, filter="tar")
    assert (out / folder.name / "_internal" / "pkg" / "data.txt").read_bytes() == b"data\r\n"
    assert (out / folder.name / "_internal" / "libx.so").is_symlink()
    assert os.access(out / folder.name / "citeproof", os.X_OK)


@pytest.mark.posix
def test_zip_keeps_links_and_permissions(build: ModuleType, tmp_path: Path) -> None:
    folder = _bundle(tmp_path / "a", links=True)
    archive = build.pack(folder, tmp_path, "macos-arm64", build.DEFAULT_EPOCH)
    with zipfile.ZipFile(archive) as zf:
        infos = {i.filename: i for i in zf.infolist()}
        assert next(iter(infos)) == f"{folder.name}/"
        exe = infos[f"{folder.name}/citeproof"]
        assert stat.S_IMODE(exe.external_attr >> 16) == 0o755
        assert stat.S_ISREG(exe.external_attr >> 16)
        assert exe.date_time == (2000, 1, 1, 0, 0, 0)
        assert stat.S_IMODE(infos[f"{folder.name}/_internal/pkg/data.txt"].external_attr >> 16) == 0o644
        link = infos[f"{folder.name}/_internal/libx.so"]
        assert stat.S_ISLNK(link.external_attr >> 16)
        assert zf.read(link) == b"libx.so.1"
        assert zf.read(f"{folder.name}/_internal/pkg/data.txt") == b"data\r\n"
        assert zf.testzip() is None
    if shutil.which("unzip") is not None:
        out = tmp_path / "x"
        subprocess.run(["unzip", "-q", str(archive), "-d", str(out)], check=True)  # noqa: S607
        assert (out / folder.name / "_internal" / "libx.so").is_symlink()
        assert os.access(out / folder.name / "citeproof", os.X_OK)


def test_zip_without_links_works_everywhere(build: ModuleType, tmp_path: Path) -> None:
    folder = _bundle(tmp_path / "a", links=False)
    archive = build.pack(folder, tmp_path, "windows-x64", build.DEFAULT_EPOCH)
    with zipfile.ZipFile(archive) as zf:
        assert sorted(zf.namelist()) == [
            f"{folder.name}/",
            f"{folder.name}/QUICKSTART.txt",
            f"{folder.name}/_internal/",
            f"{folder.name}/_internal/pkg/",
            f"{folder.name}/_internal/pkg/data.txt",
            f"{folder.name}/citeproof",
        ]


def test_checksums_cover_the_archives_only(build: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "citeproof-1-linux-x64.tar.gz").write_bytes(b"tar")
    (tmp_path / "citeproof-1-windows-x64.zip").write_bytes(b"zip")
    (tmp_path / "notes.txt").write_bytes(b"not an archive")
    (tmp_path / "SHA256SUMS").write_bytes(b"old")
    path = build.write_checksums(tmp_path)
    lines = path.read_text(encoding="ascii").splitlines()
    assert lines == [
        f"{hashlib.sha256(b'tar').hexdigest()}  citeproof-1-linux-x64.tar.gz",
        f"{hashlib.sha256(b'zip').hexdigest()}  citeproof-1-windows-x64.zip",
    ]
    assert path.read_bytes().endswith(b"\n")


@pytest.mark.posix
def test_checksums_are_readable_by_sha256sum(build: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "citeproof-1-macos-arm64.zip").write_bytes(b"\x00\x01")
    build.write_checksums(tmp_path)
    try:
        done = subprocess.run(
            ["sha256sum", "--check", "SHA256SUMS"],  # noqa: S607
            cwd=tmp_path,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        pytest.skip("sha256sum is not installed")
    assert done.returncode == 0, done.stdout + done.stderr


def test_checksums_need_an_archive(build: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(build.BuildError, match=r"no \.zip or \.tar\.gz"):
        build.write_checksums(tmp_path)


# -- build steps -------------------------------------------------------------------------------------


def test_build_machine_metadata_is_removed(build: ModuleType, tmp_path: Path) -> None:
    info = tmp_path / "citeproof" / "_internal" / "citeproof-1.0.dist-info"
    info.mkdir(parents=True)
    for name in ("METADATA", "RECORD", "direct_url.json", "uv_cache.json", "entry_points.txt"):
        (info / name).write_text("x", encoding="utf-8")
    removed = build.scrub_metadata(tmp_path / "citeproof")
    assert sorted(p.name for p in removed) == ["direct_url.json", "uv_cache.json"]
    assert sorted(p.name for p in info.iterdir()) == ["METADATA", "RECORD", "entry_points.txt"]


def test_assemble_adds_the_quick_start_and_licence(build: ModuleType, tmp_path: Path) -> None:
    bundle = tmp_path / "dist" / "citeproof"
    (bundle / "_internal").mkdir(parents=True)
    (bundle / "citeproof.exe").write_bytes(b"MZ")
    folder = build.assemble(bundle, tmp_path / "staging", "1.2.3", "windows-x64")
    assert folder.name == "citeproof-1.2.3-windows-x64"
    assert (folder / "QUICKSTART.txt").read_bytes() == (PACKAGING / "QUICKSTART.txt").read_bytes()
    assert (folder / "LICENSE.txt").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert (folder / "_internal").is_dir()
    with pytest.raises(build.BuildError, match="did not produce citeproof"):
        build.assemble(bundle, tmp_path / "staging2", "1.2.3", "linux-x64")


def test_installed_version_refuses_an_editable_install(
    build: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dist(direct_url: str | None) -> Any:
        return SimpleNamespace(version="9.9.9", read_text=lambda name: direct_url)

    monkeypatch.setattr(build.importlib.metadata, "distribution", lambda name: dist(None))
    assert build.installed_version() == "9.9.9"
    wheel = '{"url": "file:///w/citeproof.whl", "archive_info": {}}'
    monkeypatch.setattr(build.importlib.metadata, "distribution", lambda name: dist(wheel))
    assert build.installed_version() == "9.9.9"
    editable = '{"url": "file:///src", "dir_info": {"editable": true}}'
    monkeypatch.setattr(build.importlib.metadata, "distribution", lambda name: dist(editable))
    with pytest.raises(build.BuildError, match="editable"):
        build.installed_version()


def test_build_command_line_reports_errors(build: ModuleType, tmp_path: Path, capsys: Any) -> None:
    assert build.main(["checksums", str(tmp_path)]) == 1
    assert "error: no .zip or .tar.gz archives" in capsys.readouterr().err
    (tmp_path / "a.zip").write_bytes(b"z")
    assert build.main(["checksums", str(tmp_path)]) == 0
    assert (tmp_path / "SHA256SUMS").is_file()


def test_build_runs_pyinstaller_with_the_spec(
    build: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], env: dict[str, str], check: bool) -> Any:
        seen.append((argv, env))
        bundle = Path(argv[argv.index("--distpath") + 1]) / "citeproof"
        (bundle / "_internal" / "citeproof-1.0.dist-info").mkdir(parents=True)
        (bundle / "_internal" / "citeproof-1.0.dist-info" / "direct_url.json").write_text(
            "{}", encoding="utf-8"
        )
        (bundle / "citeproof").write_bytes(b"program")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(build.subprocess, "run", fake_run)
    monkeypatch.setattr(build, "installed_version", lambda: "1.0")
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    archive = build.build(tmp_path / "out", tmp_path / "work", "linux-x64", None)
    ((argv, env),) = seen
    assert argv[1:3] == ["-m", "PyInstaller"] and argv[-1] == str(PACKAGING / "citeproof.spec")
    assert "CITEPROOF_TARGET_ARCH" not in env or env["CITEPROOF_TARGET_ARCH"] == os.environ.get(
        "CITEPROOF_TARGET_ARCH"
    )
    assert archive.name == "citeproof-1.0-linux-x64.tar.gz"
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "citeproof-1.0-linux-x64/QUICKSTART.txt" in names
    assert not any(n.endswith("direct_url.json") for n in names)

    def failing_run(argv: list[str], env: dict[str, str], check: bool) -> Any:
        return SimpleNamespace(returncode=2)

    monkeypatch.setattr(build.subprocess, "run", failing_run)
    with pytest.raises(build.BuildError, match="exit status 2"):
        build.build(tmp_path / "out", tmp_path / "work", "linux-x64", "universal2")


# -- spec, entry script and build requirements --------------------------------------------------------


def test_spec_collects_the_package_data_and_metadata() -> None:
    text = (PACKAGING / "citeproof.spec").read_text(encoding="utf-8")
    compile(text, "citeproof.spec", "exec")
    for needed in (
        'collect_submodules("citeproof")',
        'collect_submodules("uvicorn")',
        'collect_submodules("citeproc")',
        'collect_data_files("citeproof", include_py_files=False)',
        'copy_metadata("citeproof", recursive=True)',
        '"anyascii"',
        "console=True",
        "exclude_binaries=True",  # a folder build, not a self-extracting single file
        'HERE / "entry.py"',
    ):
        assert needed in text, needed


def test_spec_builds_the_expected_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the spec with stand-ins for PyInstaller's build classes and hook helpers."""
    calls: dict[str, Any] = {}

    def recorder(name: str) -> Any:
        def record(*args: Any, **kwargs: Any) -> Any:
            calls[name] = (args, kwargs)
            return SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[])

        return record

    hooks = SimpleNamespace(
        collect_data_files=lambda package, include_py_files=False: [(f"{package}/data", package)],
        collect_submodules=lambda package: [f"{package}.sub"],
        copy_metadata=lambda package, recursive=False: [(f"{package}.dist-info", ".")],
    )
    monkeypatch.setitem(__import__("sys").modules, "PyInstaller", SimpleNamespace())
    monkeypatch.setitem(__import__("sys").modules, "PyInstaller.utils", SimpleNamespace())
    monkeypatch.setitem(__import__("sys").modules, "PyInstaller.utils.hooks", hooks)
    namespace: dict[str, Any] = {
        "SPECPATH": str(PACKAGING),
        **{name: recorder(name) for name in ("Analysis", "PYZ", "EXE", "COLLECT")},
    }
    path = PACKAGING / "citeproof.spec"
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)  # noqa: S102
    (scripts,), analysis = calls["Analysis"]
    assert scripts == [str(PACKAGING / "entry.py")]
    datas = analysis["datas"]
    for package in ("citeproof", "citeproc", "anyascii", "latexcodec", "pdfminer", "pypdfium2"):
        assert (f"{package}/data", package) in datas
    assert ("citeproof.dist-info", ".") in datas
    assert {"citeproof.sub", "uvicorn.sub", "citeproc.sub", "lxml.etree"} <= set(analysis["hiddenimports"])
    assert "tkinter" in analysis["excludes"]
    _, exe = calls["EXE"]
    assert exe["name"] == "citeproof" and exe["console"] is True and exe["upx"] is False
    _, collect = calls["COLLECT"]
    assert collect["name"] == "citeproof"


def test_entry_script_hands_over_to_the_launcher() -> None:
    text = (PACKAGING / "entry.py").read_text(encoding="utf-8")
    compile(text, "entry.py", "exec")
    assert "from citeproof.cli.launcher import frozen_main" in text
    assert "freeze_support()" in text
    assert "sys.exit(frozen_main())" in text


def test_build_requirements_are_pinned_hashed_and_not_runtime_dependencies() -> None:
    from tests.test_architecture import FORBIDDEN_DISTRIBUTIONS

    text = (PACKAGING / "requirements-build.txt").read_text(encoding="utf-8")
    blocks = re.split(r"\n(?=[A-Za-z0-9])", text.split("\n", 1)[1] if text.startswith("#") else text)
    names: set[str] = set()
    for block in blocks:
        if not block.strip() or block.lstrip().startswith("#"):
            continue
        head = block.splitlines()[0]
        match = re.match(r"([A-Za-z0-9_.-]+)==([^ ;\\]+)", head)
        assert match, head
        names.add(match.group(1).lower())
        assert "--hash=sha256:" in block, head
    assert {"pyinstaller", "pyinstaller-hooks-contrib"} <= names
    assert not names & {n.lower() for n in FORBIDDEN_DISTRIBUTIONS}
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    runtime = " ".join(project["dependencies"]).lower()
    assert "pyinstaller" not in runtime


# -- smoke script --------------------------------------------------------------------------------------


def test_smoke_script_isolates_the_program(smoke: ModuleType, tmp_path: Path) -> None:
    env = smoke.isolated_env(tmp_path / "home")
    assert env["CITEPROOF_NO_BROWSER"] == "1"
    assert env["HOME"] == str(tmp_path / "home")
    assert env["XDG_DATA_HOME"] == str(tmp_path / "home" / "data")
    assert env["APPDATA"] == str(tmp_path / "home" / "appdata")
    assert not any(k.startswith("CITEPROOF_") and k != "CITEPROOF_NO_BROWSER" for k in env)
    match = smoke.ADDRESS.search(b"CiteProof 1.0 is running at http://127.0.0.1:52817/\n")
    assert match is not None and match.group(1) == b"52817"


def test_smoke_script_drives_the_launcher(smoke: ModuleType, tmp_path: Path) -> None:
    """The smoke script against the launcher run from this Python installation."""
    import sys

    wrapper = tmp_path / ("citeproof-app.cmd" if os.name == "nt" else "citeproof-app")
    if os.name == "nt":
        pytest.skip("the wrapper below is a POSIX shell script")
    wrapper.write_text(
        f'#!/bin/sh\nif [ "$#" -eq 0 ]; then exec "{sys.executable}" -m citeproof.cli.launcher; fi\n'
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    smoke.check_launcher(str(wrapper), tmp_path)
    smoke.check_worker(str(wrapper), tmp_path)


# -- quick start, maintainer notes and authorship ---------------------------------------------------------


def test_quick_start_covers_every_platform_and_first_start_warning() -> None:
    text = (PACKAGING / "QUICKSTART.txt").read_text(encoding="utf-8")
    for needed in (
        "citeproof.exe",
        "Extract All",
        "Privacy & Security",
        "tar -xzf",
        "More info",
        "Run anyway",
        "Open Anyway",
        "xattr -dr com.apple.quarantine",
        "SHA256SUMS",
        "Ctrl+C",
        "127.0.0.1",
        "CITEPROOF_NO_BROWSER",
        "unavailable",
    ):
        assert needed in text, needed
    assert all(len(line) <= 80 for line in text.splitlines())
    assert text.isascii()


#: Marketing words the UI style guide bans from user-facing text.
_HYGIENE = re.compile(r"\b(ai-powered|llm-powered|powered by ai|magic|sparkles?)\b", re.I)


@pytest.mark.parametrize(
    "text", ["An AI-powered checker", "LLM-powered", "Powered by AI", "magic fix", "sparkles"]
)
def test_the_wording_check_catches_marketing_words(text: str) -> None:
    assert _HYGIENE.search(text)


@pytest.mark.parametrize(
    "path",
    [
        *sorted(p for p in PACKAGING.iterdir() if p.is_file()),
        ROOT / "src" / "citeproof" / "cli" / "launcher.py",
    ],
    ids=lambda p: p.name,
)
def test_packaging_files_use_plain_wording(path: Path) -> None:
    assert not _HYGIENE.search(path.read_text(encoding="utf-8")), path


# -- release workflow --------------------------------------------------------------------------------------


def _workflow() -> dict[str, Any]:
    if not WORKFLOW.is_file():
        pytest.skip("the release workflow is not part of this source tree")
    data: dict[str, Any] = YAML(typ="safe").load(WORKFLOW.read_text(encoding="utf-8"))
    return data


def test_release_workflow_builds_every_target() -> None:
    wf = _workflow()
    on = wf.get("on", wf.get(True))
    assert on["push"]["tags"] == ["v*"]
    assert "workflow_dispatch" in on
    matrix = wf["jobs"]["build"]["strategy"]["matrix"]["include"]
    assert {row["target"] for row in matrix} == TARGETS
    runners = {row["target"]: row["runner"] for row in matrix}
    assert runners["windows-x64"].startswith("windows-")
    assert runners["macos-arm64"].startswith("macos-") and "intel" not in runners["macos-arm64"]
    assert runners["macos-x86_64"].endswith("-intel")
    assert runners["linux-x64"].startswith("ubuntu-")
    assert wf["jobs"]["build"]["strategy"]["fail-fast"] is False


def test_release_workflow_smoke_tests_each_program() -> None:
    steps = _workflow()["jobs"]["build"]["steps"]
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "packaging/pyinstaller/build.py" in runs
    assert "--require-hashes -r packaging/pyinstaller/requirements-build.txt" in runs
    assert "uv export --locked --no-dev" in runs
    # runtime dependencies come from published wheels, never compiled on the runner
    assert '--require-hashes --only-binary :all: -r "$RUNNER_TEMP/runtime.txt"' in runs
    assert "scripts/smoke_install.py" in runs and "--expect-version" in runs
    assert "packaging/pyinstaller/smoke.py" in runs
    # the smoke tests run on the unpacked archive, after the build
    names = [s["name"] for s in steps]
    assert names.index("Unpack the archive as a user would") < next(
        i for i, s in enumerate(steps) if "smoke_install.py" in str(s.get("run", ""))
    )


#: Wheel platform tags each release target can install, and the Python the build uses.
_TARGET_PLATFORMS = {
    "linux-x64": re.compile(r"manylinux\w*_x86_64"),
    "windows-x64": re.compile(r"win_amd64"),
    "macos-arm64": re.compile(r"macosx_(\d+)_\d+_(?:arm64|universal2)"),
    "macos-x86_64": re.compile(r"macosx_(\d+)_\d+_(?:x86_64|universal2|intel)"),
}
_TARGET_MARKERS = {
    "linux-x64": {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": "x86_64"},
    "windows-x64": {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "AMD64"},
    "macos-arm64": {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "arm64"},
    "macos-x86_64": {"sys_platform": "darwin", "platform_system": "Darwin", "platform_machine": "x86_64"},
}
#: The newest macOS major version a release runner has (macos-15 and macos-15-intel).
_RUNNER_MACOS = 15


def _wheel_installs_on(file_name: str, target: str) -> bool:
    python, abi, platforms = file_name[: -len(".whl")].split("-")[-3:]
    pythons = python.split(".")
    if abi == "abi3":
        ok_python = any(re.fullmatch(r"cp3(\d+)", t) and int(t[3:]) <= 12 for t in pythons)
    else:
        ok_python = abi in ("none", "cp312") and any(t in ("py3", "py312", "cp312") for t in pythons)
    if not ok_python:
        return False
    for tag in platforms.split("."):
        if tag == "any":
            return True
        match = _TARGET_PLATFORMS[target].fullmatch(tag)
        if match and (not match.groups() or int(match.group(1)) <= _RUNNER_MACOS):
            return True
    return False


@pytest.mark.parametrize("target", sorted(TARGETS))
def test_every_locked_runtime_dependency_has_a_wheel_for_each_target(target: str) -> None:
    """The release build installs wheels only (--only-binary): each runtime dependency in
    uv.lock needs a wheel for every target, or the build would compile it on the runner."""
    from packaging.markers import Marker, default_environment

    environment = {**default_environment(), "python_version": "3.12", "python_full_version": "3.12.10"}
    environment["implementation_name"] = "cpython"
    environment["platform_python_implementation"] = "CPython"
    environment.update(_TARGET_MARKERS[target])

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    entries: dict[str, list[dict[str, Any]]] = {}
    for package in lock["package"]:
        entries.setdefault(package["name"], []).append(package)

    def applies(dependency: dict[str, Any]) -> bool:
        marker = dependency.get("marker")
        return marker is None or Marker(marker).evaluate(environment)

    def resolve(dependency: dict[str, Any]) -> dict[str, Any]:
        candidates = entries[dependency["name"]]
        if "version" in dependency:
            candidates = [c for c in candidates if c["version"] == dependency["version"]]
        assert len(candidates) == 1, dependency
        return candidates[0]

    (project,) = entries["citeproof"]
    pending = [resolve(d) for d in project["dependencies"] if applies(d)]
    seen: set[tuple[str, str]] = set()
    missing = []
    while pending:
        package = pending.pop()
        key = (package["name"], package["version"])
        if key in seen:
            continue
        seen.add(key)
        wheels = [str(w["url"]).rsplit("/", 1)[-1] for w in package.get("wheels", [])]
        if not any(_wheel_installs_on(name, target) for name in wheels):
            missing.append(f"{key[0]} {key[1]}")
        pending.extend(resolve(d) for d in package.get("dependencies", []) if applies(d))
    assert len(seen) > 20
    assert not missing, f"no {target} wheel in uv.lock for: {', '.join(sorted(missing))}"


def test_release_workflow_publishes_checksums_in_a_draft_release() -> None:
    jobs = _workflow()["jobs"]
    sums = "\n".join(str(s.get("run", "")) for s in jobs["checksums"]["steps"])
    assert "sha256sum" in sums and "SHA256SUMS" in sums and "--check" in sums
    release = jobs["release"]
    assert release["needs"] == "checksums"
    assert release["if"] == "startsWith(github.ref, 'refs/tags/v')"
    script = "\n".join(str(s.get("run", "")) for s in release["steps"])
    assert "--draft" in script and "SHA256SUMS" in script and "--verify-tag" in script


def test_release_workflow_publishes_the_python_packages() -> None:
    jobs = _workflow()["jobs"]
    build = "\n".join(str(s.get("run", "")) for s in jobs["python-packages"]["steps"])
    assert "uv build --out-dir dist-python" in build and "smoke_install.py" in build
    assert "python-packages" in jobs["checksums"]["needs"]
    sums = "\n".join(str(s.get("run", "")) for s in jobs["checksums"]["steps"])
    assert "whl" in sums and "-eq 6" in sums
    release = "\n".join(str(s.get("run", "")) for s in jobs["release"]["steps"])
    assert "*.whl" in release
    pypi = jobs["pypi"]
    assert pypi["needs"] == "release" and pypi["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert pypi["environment"]["name"] == "pypi"
    uses = [str(s.get("uses", "")) for s in pypi["steps"]]
    assert any(u.startswith("pypa/gh-action-pypi-publish@") for u in uses)
    verify = "\n".join(str(s.get("run", "")) for s in pypi["steps"])
    assert "sha256sum --check" in verify


def test_release_workflow_has_least_privilege() -> None:
    wf = _workflow()
    assert wf["permissions"] == {"contents": "read"}
    for name, job in wf["jobs"].items():
        if name == "release":
            assert job["permissions"] == {"contents": "write"}
        elif name == "pypi":
            assert job["permissions"] == {"id-token": "write"}  # trusted publishing only
        else:
            assert "permissions" not in job, name
    for job in wf["jobs"].values():
        for step in job["steps"]:
            if "actions/checkout" in str(step.get("uses", "")):
                assert step["with"]["persist-credentials"] is False


def test_release_workflow_pins_actions_and_keeps_expressions_out_of_scripts() -> None:
    _workflow()
    text = WORKFLOW.read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)(.*)", text)
    assert uses
    for ref, comment in uses:
        if ref == "./":  # the action of the tag itself (action.yml)
            continue
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.search(r"#\s*v\d+(\.\d+)*", comment), ref
    local = [name for name, job in _workflow()["jobs"].items() for s in job["steps"] if s.get("uses") == "./"]
    assert local == ["action"]
    for job in _workflow()["jobs"].values():
        for step in job["steps"]:
            assert "${{" not in str(step.get("run", "")), step["name"]
    assert "secrets." not in text
    assert "enable-cache: false" in text


def test_workflow_and_ci_use_the_same_action_versions() -> None:
    _workflow()
    ci = ROOT / ".github" / "workflows" / "ci.yml"
    if not ci.is_file():
        pytest.skip("no CI workflow")

    def pins(path: Path) -> dict[str, str]:
        return dict(re.findall(r"uses:\s*([\w.-]+/[\w.-]+)@([0-9a-f]{40})", path.read_text(encoding="utf-8")))

    release, main = pins(WORKFLOW), pins(ci)
    for action in set(release) & set(main):
        assert release[action] == main[action], action


def test_smoke_install_script_runs_without_the_package() -> None:
    """The release workflow runs scripts/smoke_install.py with a plain interpreter."""
    text = (ROOT / "scripts" / "smoke_install.py").read_text(encoding="utf-8")
    assert "import citeproof" not in text and "from citeproof" not in text
    smoke_text = (PACKAGING / "smoke.py").read_text(encoding="utf-8")
    assert "import citeproof" not in smoke_text and "from citeproof" not in smoke_text


@pytest.mark.parametrize("encoding", ["cp1252", "ascii"])
def test_smoke_install_script_prints_on_a_legacy_console(encoding: str) -> None:
    """The command's UTF-8 output (the heart of ``--version``) is echoed without failing."""
    code = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('smoke_install', sys.argv[1])\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "module.tolerant_stdio()\n"
        "print('version: citeproof 0.1.0\\nMade with \\u2665\\ufe0e for researchers')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(ROOT / "scripts" / "smoke_install.py")],
        env={**os.environ, "PYTHONIOENCODING": encoding},
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert done.stdout.decode("ascii").splitlines()[-1] == "Made with \\u2665\\ufe0e for researchers"
