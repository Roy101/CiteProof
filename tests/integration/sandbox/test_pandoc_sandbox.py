"""pandoc through the sandbox runner (the CSL renderer's engine)."""

from __future__ import annotations

import pytest

from citeproof.adapters.sandbox.probe import probe_pandoc
from citeproof.adapters.sandbox.runner import SandboxJob, SandboxStatus
from tests.integration.sandbox.helpers import RunnerFactory

pytestmark = [pytest.mark.integration, pytest.mark.sandbox, pytest.mark.pandoc]


def test_pandoc_runs_in_the_sandbox_with_its_binds(make_runner: RunnerFactory) -> None:
    engine = probe_pandoc()
    job = SandboxJob(
        engine=engine,
        args=("--sandbox", "-f", "markdown", "-t", "html", "-o", "out.html", "in.md"),
        files=(("in.md", b"Hello *sandbox*.\n"),),
        collect=("out.html",),
    )
    result = make_runner().run(job)
    assert result.status is SandboxStatus.OK, result.stderr
    assert result.output("out.html") == b"<p>Hello <em>sandbox</em>.</p>\n"
    info = result.engine_info()
    assert info is not None
    assert info.name == "pandoc" and info.isolation == "bwrap"
    assert info.version == engine.version
    assert info.detail["source"] == dict(engine.detail)["source"]


def test_pandoc_reads_stdin_and_cannot_fetch_remote_resources(make_runner: RunnerFactory) -> None:
    job = SandboxJob(
        engine=probe_pandoc(),
        args=("-f", "markdown", "-t", "html", "--embed-resources", "--standalone", "--metadata", "title=t"),
        stdin=b"![x](https://example.org/image.png)\n",
    )
    result = make_runner(wall_timeout_s=3.0).run(job)
    # Without network the remote image cannot be fetched (no DNS, no route); it is never embedded.
    # Name resolution may fail fast or stall until the wall timeout, depending on the host libc.
    assert result.status in (SandboxStatus.OK, SandboxStatus.TIMEOUT)
    assert b"data:image" not in result.stdout
    if result.status is SandboxStatus.OK:
        assert b"Could not fetch resource https://example.org/image.png" in result.stderr
