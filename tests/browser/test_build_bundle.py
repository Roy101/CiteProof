"""scripts/build_browser_bundle.py: wheel selection, deterministic repacking, the TeX style copy,
the page sources (nothing loaded from another site), and, when a built bundle is given in
``CITEPROOF_BROWSER_BUNDLE``, the bundle's own integrity."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import sys
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from citeproof.branding import TAGLINE_LINKS
from tests.browser.support import skip_or_fail

REPO = Path(__file__).resolve().parents[2]
SITE = REPO / "site" / "browser"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "build_browser_bundle", REPO / "scripts" / "build_browser_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bb = _load_script()


# ----------------------------------------------------------------------------- wheel selection
@pytest.mark.parametrize(
    ("name", "rank"),
    [
        ("pydantic_core-2.50.5-cp314-cp314-pyemscripten_2026_0_wasm32.whl", 0),
        ("pkg-1.0-cp312-abi3-pyemscripten_2026_0_wasm32.whl", 0),
        ("pkg-1.0-py3-none-any.whl", 1),
        ("pkg-1.0-py2.py3-none-any.whl", 1),
        ("pkg-1.0-cp312-cp312-manylinux_2_17_x86_64.whl", None),
        ("pkg-1.0-cp313-cp313-pyemscripten_2026_0_wasm32.whl", None),
        ("pkg-1.0-cp314-cp314-pyodide_2025_0_wasm32.whl", None),
        ("not-a-wheel.tar.gz", None),
    ],
)
def test_wheel_rank(name: str, rank: int | None) -> None:
    assert bb._wheel_rank(name) == rank


def test_lock_wheel_prefers_the_webassembly_build() -> None:
    entry = {
        "name": "pkg",
        "version": "1.0",
        "wheels": [
            {"url": "https://files.example/pkg-1.0-py3-none-any.whl", "hash": "sha256:" + "a" * 64},
            {
                "url": "https://files.example/pkg-1.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl",
                "hash": "sha256:" + "b" * 64,
            },
            {"url": "https://files.example/pkg-1.0-cp314-cp314-win_amd64.whl", "hash": "sha256:" + "c" * 64},
        ],
    }
    art = bb.lock_wheel(entry)
    assert art.file_name.endswith("pyemscripten_2026_0_wasm32.whl") and art.sha256 == "b" * 64
    with pytest.raises(SystemExit, match="no browser wheel"):
        bb.lock_wheel({"name": "pkg", "version": "1.0", "wheels": entry["wheels"][2:]})


def test_every_runtime_dependency_is_shipped_or_explained() -> None:
    """Each runtime dependency of CiteProof is in the bundle or listed with a reason."""
    import tomllib

    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    deps = {
        bb._canonical(re.split(r"[<>=!~\[; ]", d, maxsplit=1)[0]) for d in data["project"]["dependencies"]
    }
    shipped = {bb._canonical(n) for n in (*bb.FROM_PYODIDE, *bb.FROM_UV_LOCK, *bb.PURE_REPACK)}
    explained = {bb._canonical(n) for n in bb.NOT_SHIPPED}
    assert deps <= shipped | explained, deps - shipped - explained
    assert not shipped & explained


def test_uv_lock_has_every_package_the_bundle_takes_from_it() -> None:
    lock = bb.read_uv_lock(REPO / "uv.lock")
    for name in (*bb.FROM_UV_LOCK, *bb.PURE_REPACK):
        assert name in lock, name
    for name in bb.FROM_UV_LOCK:
        bb.lock_wheel(lock[name])  # raises when no browser wheel is locked
    for name in bb.PURE_REPACK:
        bb.lock_sdist(lock[name])


def test_pyodide_package_closure() -> None:
    lock = {
        "packages": {
            "a": {"depends": ["b", "C_d"]},
            "b": {"depends": []},
            "c-d": {"depends": ["e"]},
            "e": {"depends": []},
        }
    }
    assert bb.pyodide_packages(lock, ["a"], skip={"e"}) == ["a", "b", "c-d"]
    with pytest.raises(SystemExit, match="no package"):
        bb.pyodide_packages(lock, ["zzz"], skip=set())


# ----------------------------------------------------------------------------- wheels we make
def _sdist(tmp: Path) -> Path:
    path = tmp / "demo-1.2.tar.gz"
    files = {
        "demo-1.2/LICENSE": b"MIT\n",
        "demo-1.2/src/demo/__init__.py": b"VALUE = 1\n",
        "demo-1.2/src/demo/_impl.py": b"def f():\n    return 2\n",
        "demo-1.2/src/demo/py.typed": b"",
        "demo-1.2/src/demo/_native.cpp": b"int main() {}\n",
        "demo-1.2/src/demo/__pyinstaller/hook.py": b"x = 1\n",
        "demo-1.2/setup.py": b"raise SystemExit\n",
    }
    with tarfile.open(path, "w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def test_repack_pure_keeps_only_python_modules_and_is_reproducible(tmp_path: Path) -> None:
    sdist = _sdist(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one = bb.repack_pure(sdist, "demo", "1.2", tmp_path / "a")
    two = bb.repack_pure(sdist, "demo", "1.2", tmp_path / "b")
    assert one.name == "demo-1.2-py3-none-any.whl"
    assert one.read_bytes() == two.read_bytes()
    with zipfile.ZipFile(one) as zf:
        names = zf.namelist()
        assert names == sorted(names)
        assert "demo/__init__.py" in names and "demo/_impl.py" in names and "demo/py.typed" in names
        assert not any("_native" in n or "__pyinstaller" in n or "setup.py" in n for n in names)
        assert "demo-1.2.dist-info/LICENSE" in names
        record = zf.read("demo-1.2.dist-info/RECORD").decode()
        for name in names:
            if name.endswith("RECORD"):
                continue
            digest = hashlib.sha256(zf.read(name)).digest()
            encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            assert f"{name},sha256={encoded}," in record
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in zf.infolist())
    assert bb.wheel_imports(one) == ("demo",)


def test_repack_without_modules_fails(tmp_path: Path) -> None:
    path = tmp_path / "empty-1.0.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        info = tarfile.TarInfo("empty-1.0/README")
        info.size = 2
        tf.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(SystemExit, match="no Python modules"):
        bb.repack_pure(path, "empty", "1.0", tmp_path)


def test_wheel_imports_without_top_level(tmp_path: Path) -> None:
    path = tmp_path / "x-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("x/__init__.py", "")
        zf.writestr("single.py", "")
        zf.writestr("_private.py", "")
        zf.writestr("_cffi_backend.py", "")
        zf.writestr("x-1.0.dist-info/METADATA", "")
    assert bb.wheel_imports(path) == ("_cffi_backend", "single", "x")


# ----------------------------------------------------------------------------- downloads
def test_fetch_refuses_plain_http_and_checks_hashes(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="non-https"):
        bb.fetch(bb.Artifact("http://example.org/x.whl", "0" * 64), tmp_path)
    digest = hashlib.sha256(b"data").hexdigest()
    art = bb.Artifact("https://example.org/x.whl", digest)
    target = tmp_path / digest[:2] / "x.whl"
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b"data")
    assert bb.fetch(art, tmp_path) == target  # cached and verified: no download


# ----------------------------------------------------------------------------- TeX styles
def _fake_kpsewhich(tmp: Path, styles: dict[str, Path]) -> str:
    table = {f"{k}.bst": str(v) for k, v in styles.items()}
    impl = tmp / "kpsewhich_impl.py"
    impl.write_text(
        f"import sys\ntable = {table!r}\n"
        "name = sys.argv[1]\nif name in table:\n    print(table[name])\nelse:\n    sys.exit(1)\n",
        encoding="utf-8",
    )
    script = tmp / "kpsewhich"  # a shell wrapper: the interpreter path may contain spaces
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{impl}" "$@"\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return str(script)


@pytest.mark.posix
def test_copy_tex_styles_keeps_the_tree_layout(tmp_path: Path) -> None:
    dist = tmp_path / "texmf-dist" / "bibtex" / "bst"
    (dist / "base").mkdir(parents=True)
    (dist / "natbib").mkdir()
    (dist / "base" / "plain.bst").write_bytes(b"plain")
    (dist / "natbib" / "plainnat.bst").write_bytes(b"plainnat")
    exe = _fake_kpsewhich(
        tmp_path, {"plain": dist / "base" / "plain.bst", "plainnat": dist / "natbib" / "plainnat.bst"}
    )
    out = tmp_path / "out"
    copied = bb.copy_tex_styles(out, ("plain", "plainnat", "missing"), kpsewhich=exe)
    assert copied == ["texmf/bibtex/bst/base/plain.bst", "texmf/bibtex/bst/natbib/plainnat.bst"]
    assert (out / "texmf/bibtex/bst/base/plain.bst").read_bytes() == b"plain"


@pytest.mark.posix
def test_copy_tex_styles_needs_plain(tmp_path: Path) -> None:
    exe = _fake_kpsewhich(tmp_path, {})
    with pytest.raises(SystemExit, match=r"no plain\.bst"):
        bb.copy_tex_styles(tmp_path / "out", ("plain",), kpsewhich=exe)


def test_notice_lists_packages_and_styles() -> None:
    pkg = bb.Package("demo", "1.0", "demo-1.0-py3-none-any.whl", "0" * 64, ("demo",), (), "uv.lock")
    text = bb.notice_text([pkg], ["texmf/bibtex/bst/base/plain.bst"])
    assert "demo 1.0" in text and "texmf/bibtex/bst/base/plain.bst" in text and "Pyodide" in text


@pytest.mark.parametrize("domain", ["not a domain", "http://x.org", "x"])
def test_bad_site_domain_is_refused(domain: str) -> None:
    with pytest.raises(SystemExit):
        bb.main(["--out", "unused", "--site-domain", domain])


def test_output_inside_src_is_refused() -> None:
    with pytest.raises(SystemExit, match="inside src"):
        bb.build(REPO / "src" / "citeproof" / "bundle-out", cache=REPO / "unused")


# ----------------------------------------------------------------------------- page sources
_EXTERNAL = re.compile(r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//""", re.IGNORECASE)


@pytest.mark.parametrize("name", ["index.html", "app.js", "worker.js", "browser.css"])
def test_page_loads_nothing_from_another_site(name: str) -> None:
    text = (SITE / name).read_text(encoding="utf-8")
    # the only links out are the three names of the closing line: plain <a> links, never loaded
    for link in TAGLINE_LINKS:
        text = text.replace(f'<a href="{link.url}" rel="noopener">', "<a>")
    assert not _EXTERNAL.search(text)
    assert "cdn" not in text.lower()
    assert "import(" not in text  # no dynamic imports from computed URLs
    for url in re.findall(r"""(?:from|import)\s+["']([^"']+)["']""", text):
        assert url.startswith("./"), url
    assert "googletagmanager" not in text and "analytics" not in text.replace("No analytics", "")


def test_page_has_no_ai_wording_or_emoji() -> None:
    for path in SITE.iterdir():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\bAI\b|sparkle|magic", text), path.name
        assert not re.search("[\U0001f300-\U0001faff✨]", text), path.name


def test_page_markup_basics() -> None:
    html = (SITE / "index.html").read_text(encoding="utf-8")
    for needle in (
        'lang="en"',
        'class="skip-link"',
        '<main id="main"',
        "<noscript>",
        'aria-live="polite"',
        'id="summary"',
        'type="module" src="app.js"',
        "Content-Security-Policy",
        'id="snapshot"',
    ):
        assert needle in html, needle
    assert "unavailable" in html  # the limitations are stated, not hidden


# ----------------------------------------------------------------------------- a built bundle
def _bundle() -> Path:
    value = os.environ.get("CITEPROOF_BROWSER_BUNDLE")
    if not value or not (Path(value) / "bundle.json").is_file():
        skip_or_fail("set CITEPROOF_BROWSER_BUNDLE to a folder built by scripts/build_browser_bundle.py")
    return Path(value)


def test_built_bundle_matches_its_manifest() -> None:
    bundle = _bundle()
    manifest = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    for rel, digest in manifest["files"].items():
        assert hashlib.sha256((bundle / rel).read_bytes()).hexdigest() == digest, rel
    lock = json.loads((bundle / "pyodide" / "pyodide-lock.json").read_text(encoding="utf-8"))
    for name, entry in lock["packages"].items():
        data = (bundle / "pyodide" / entry["file_name"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], name
    assert "citeproof" in lock["packages"]
    assert not any(n in lock["packages"] for n in ("google-re2", "httpx", "fastapi", "uvicorn", "typer"))
    for rel in manifest["tex_styles"]:
        assert rel.startswith("texmf/bibtex/bst/") and rel in manifest["files"]
    for name in bb.PYODIDE_RUNTIME_FILES:
        assert (bundle / "pyodide" / name).is_file()
    assert (bundle / ".nojekyll").is_file()
    # every pinned package ships at its pin, or the difference is the accepted, recorded one
    pins = bb.exact_pins(REPO / "pyproject.toml")
    shipped = {p["name"]: p["version"] for p in manifest["packages"]}
    recorded = {d["name"]: (d["pinned"], d["bundled"]) for d in manifest["pin_differences"]}
    for name, version in shipped.items():
        if name in pins and pins[name] != version:
            assert recorded.get(name) == (pins[name], version), name


# ----------------------------------------------------------------------------- pins and the CSP
def _lock(**versions: str) -> dict[str, object]:
    return {"packages": {name: {"version": v} for name, v in versions.items()}}


def test_exact_pins_are_read_from_pyproject() -> None:
    pins = bb.exact_pins(REPO / "pyproject.toml")
    assert pins["lxml"] == bb.ACCEPTED_PIN_DIFFERENCES["lxml"][0]
    assert "pdfminer-six" in pins and "citeproc-py" in pins


def test_a_pyodide_version_that_differs_from_a_pin_stops_the_build() -> None:
    pinned, bundled, _reason = bb.ACCEPTED_PIN_DIFFERENCES["lxml"]
    accepted = bb.pin_differences(_lock(lxml=bundled, pyyaml="6.0"), {"lxml": pinned})
    assert [(d["name"], d["pinned"], d["bundled"]) for d in accepted] == [("lxml", pinned, bundled)]
    assert bb.pin_differences(_lock(lxml=pinned), {"lxml": pinned}) == []
    with pytest.raises(SystemExit, match=r"lxml: pyproject\.toml pins"):
        bb.pin_differences(_lock(lxml="9.9.9"), {"lxml": pinned})
    with pytest.raises(SystemExit, match="cffi"):
        bb.pin_differences(_lock(cffi="1.0"), {"cffi": "2.0"})


def _provider_hosts() -> set[str]:
    """Hosts of the request URLs of every provider the browser edition may call."""
    import importlib
    from urllib.parse import urlsplit

    from citeproof.browser.runner import BROWSER_BLOCKED_PROVIDERS
    from citeproof.providers.registry import BUILTIN_PROVIDERS

    hosts: set[str] = set()
    for entry in BUILTIN_PROVIDERS:
        if entry.name in BROWSER_BLOCKED_PROVIDERS:
            continue
        module = importlib.import_module(entry.module)
        for attr, value in vars(module).items():
            is_url = isinstance(value, str) and value.startswith("https://")
            if attr.isupper() and attr.endswith(("_URL", "_BASE")) and is_url:
                hosts.add(urlsplit(value).netloc)
    return hosts


def test_the_page_may_connect_only_to_its_own_site_and_the_registries() -> None:
    html = (SITE / "index.html").read_text(encoding="utf-8")
    csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html)
    assert csp is not None
    directives = {d.split()[0]: d.split()[1:] for d in csp.group(1).split(";") if d.strip()}
    connect = directives["connect-src"]
    assert "https:" not in connect and "*" not in connect and "http:" not in connect
    hosts = _provider_hosts()
    assert len(hosts) >= 8
    assert sorted(connect) == sorted(["'self'", *(f"https://{h}" for h in hosts)])
    assert directives["default-src"] == ["'self'"]
