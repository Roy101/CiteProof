"""Build the container image and run the smoke test against it (opt-in: CITEPROOF_DOCKER=1).

Building takes a few minutes and downloads the TeX Live installer and the Python packages, so
these tests run only when ``CITEPROOF_DOCKER=1`` is set and Docker is installed. They check
the replayed ``result_hash`` against the committed golden report and against this checkout's
own ``citeproof``, the sandbox level with and without the bubblewrap options, and the server
with and without a token.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "citeproof:test-local"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(
        os.environ.get("CITEPROOF_DOCKER") != "1", reason="set CITEPROOF_DOCKER=1 to build the image"
    ),
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker is not installed"),
]


def _smoke() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "citeproof_docker_smoke_it", ROOT / "scripts" / "docker_smoke.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def image() -> str:
    docker = shutil.which("docker")
    assert docker is not None
    subprocess.run([docker, "build", "-q", "-t", IMAGE, str(ROOT)], check=True, timeout=3600)
    return IMAGE


def test_image_replays_the_golden_run_and_serves(image: str) -> None:
    host = shutil.which("citeproof", path=str(Path(sys.executable).parent))
    args = [image]
    if host is not None:
        args += ["--host-exe", host]
    assert _smoke().main(args) == 0


def test_image_with_the_full_sandbox(image: str) -> None:
    assert _smoke().main([image, "--full-sandbox", "--skip-serve"]) == 0
