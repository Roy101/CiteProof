"""The committed PDF fixture corpus rebuilds byte for byte from its sources.

``scripts/build_pdf_fixtures.sh`` compiles every ``src/*.tex`` with TeX Live into a temporary
directory; the resulting ``MANIFEST.sha256`` must equal the committed one. Skips cleanly when
pdflatex, bibtex or biber is not installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.integration.pdf_adapters.corpus_support import FIXTURES, ROOT
from tests.support.engines import engine_missing

pytestmark = [pytest.mark.integration, pytest.mark.tex, pytest.mark.slow]

SCRIPT = ROOT / "scripts" / "build_pdf_fixtures.sh"
TOOLS = ("pdflatex", "bibtex", "biber")
BASH = shutil.which("bash") or "/bin/bash"


def _require_tex() -> None:
    missing = [t for t in TOOLS if shutil.which(t) is None]
    if missing:
        engine_missing(f"TeX Live tools not found: {', '.join(missing)}")


def _manifest(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="ascii").splitlines():
        digest, name = line.split("  ", 1)
        out[name] = digest
    return out


def _build(out: Path, *names: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("SOURCE_DATE_EPOCH", None)  # the script must set it itself
    env.pop("FORCE_SOURCE_DATE", None)
    return subprocess.run(
        [BASH, str(SCRIPT), str(out), *names],
        cwd=out,
        env=env,
        capture_output=True,
        text=True,
        timeout=1200,
        check=False,
    )


def test_full_rebuild_matches_the_committed_manifest(tmp_path: Path) -> None:
    _require_tex()
    proc = _build(tmp_path)
    assert proc.returncode == 0, proc.stderr[-4000:]
    rebuilt = _manifest(tmp_path / "MANIFEST.sha256")
    committed = _manifest(FIXTURES / "MANIFEST.sha256")
    differing = sorted(n for n in set(rebuilt) | set(committed) if rebuilt.get(n) != committed.get(n))
    assert differing == [], f"rebuilt files differ from the committed corpus: {differing}"
    assert (tmp_path / "MANIFEST.sha256").read_bytes() == (FIXTURES / "MANIFEST.sha256").read_bytes()


def test_single_fixture_rebuild_is_identical_and_leaves_no_temporary_files(tmp_path: Path) -> None:
    _require_tex()
    proc = _build(tmp_path, "unsrt_cite")
    assert proc.returncode == 0, proc.stderr[-4000:]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "MANIFEST.sha256",
        "unsrt_cite.aux",
        "unsrt_cite.bbl",
        "unsrt_cite.pdf",
    ]
    committed = _manifest(FIXTURES / "MANIFEST.sha256")
    for name, digest in _manifest(tmp_path / "MANIFEST.sha256").items():
        assert committed[name] == digest, name


def test_unknown_fixture_name_is_rejected(tmp_path: Path) -> None:
    _require_tex()
    proc = _build(tmp_path, "no_such_fixture")
    assert proc.returncode == 2
    assert "no source" in proc.stderr
