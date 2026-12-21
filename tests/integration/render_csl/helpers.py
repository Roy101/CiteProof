"""Shared helpers for the CSL renderer tests (records, styles, runners, fake sandbox results)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.sandbox.probe import ToolProbe
from citeproof.adapters.sandbox.runner import (
    Isolation,
    SandboxJob,
    SandboxResult,
    SandboxRunner,
    SandboxStatus,
)
from citeproof.config.models import SandboxConfig
from citeproof.core.normalize.records import normalize_records
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.record import BibRecord
from citeproof.model.render import RenderResult
from citeproof.render.base import RenderRequest, ResolvedStyle
from citeproof.render.styles import StyleResolver

FIXTURES = Path(__file__).parent / "fixtures"

#: The 12 CSL styles of the SPEC style table (render.styles.STYLE_FAMILIES).
STYLES: tuple[str, ...] = (
    "apa",
    "association-for-computing-machinery",
    "chicago-author-date",
    "chicago-notes-bibliography",
    "elsevier-harvard",
    "elsevier-vancouver",
    "elsevier-with-titles",
    "harvard-cite-them-right",
    "ieee",
    "nlm-citation-sequence",
    "springer-basic-brackets",
    "springer-lecture-notes-in-computer-science",
)

#: Citation order of docs/research/09 (section 2.4 / 5.1).
KEYS: tuple[str, ...] = ("vaswani2017", "goedel2020", "knuth1984")


@cache
def records(name: str = "refs.bib") -> tuple[BibRecord, ...]:
    result = read_bib((FIXTURES / name).read_bytes(), path=name)
    return normalize_records(result.records, [result.bib_file])


@cache
def csl_style(name: str, locale: str | None = "en-US") -> ResolvedStyle:
    style = StyleResolver().resolve("csl:" + name, locale=locale)
    assert isinstance(style, ResolvedStyle), style
    return style


def request(style: str = "ieee", keys: Sequence[str] = KEYS, bib: str = "refs.bib") -> RenderRequest:
    return RenderRequest(records=records(bib), style=csl_style(style), cite_keys=tuple(keys))


def runner(tmp_path: Path, **config: Any) -> SandboxRunner:
    root = tmp_path / "sandbox"
    root.mkdir(exist_ok=True)
    options: dict[str, Any] = {"wall_timeout_s": 20.0}
    options.update(config)
    return SandboxRunner(SandboxConfig.model_validate(options), temp_root=str(root))


def missing_tool(name: str, reason: str) -> ToolProbe:
    return ToolProbe.unavailable(name, reason)


def fake_tool(name: str, version: str = "1.0") -> ToolProbe:
    """An 'available' tool that is never executed (used with :class:`FakeRunner`)."""
    return ToolProbe(
        name=name,
        available=True,
        executable=f"/nonexistent/{name}",
        resolved=f"/nonexistent/{name}",
        version=version,
        executable_sha256="0" * 64,
    )


class FakeRunner(SandboxRunner):
    """A runner that answers every job with a fixed result (status mapping tests)."""

    def __init__(self, status: SandboxStatus, **result: Any) -> None:
        super().__init__(
            SandboxConfig(),
            bwrap=missing_tool("bwrap", "x"),
            prlimit=missing_tool("prlimit", "x"),
            os_name="linux",
        )
        self._status = status
        self._fields = result
        self.jobs: list[SandboxJob] = []

    def isolation(self) -> tuple[Isolation, str | None]:
        return Isolation.BWRAP, None

    def run(self, job: SandboxJob) -> SandboxResult:
        self.jobs.append(job)
        return SandboxResult(self._status, job.engine, isolation=Isolation.BWRAP, **self._fields)


class NoSandbox(SandboxRunner):
    """A Linux runner whose bubblewrap is missing: official styles run with resource limits only,
    untrusted ones are refused unless ``allow`` (``--allow-unsandboxed-styles``) is set."""

    def __init__(self, *, allow: bool = False) -> None:
        super().__init__(
            SandboxConfig(allow_unisolated=allow),
            bwrap=missing_tool("bwrap", "bubblewrap not installed"),
            prlimit=missing_tool("prlimit", "prlimit not installed"),
            os_name="linux",
        )


@contextmanager
def no_subprocess(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail the test if anything tries to start a process."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"a subprocess was started: {args!r}")

    with monkeypatch.context() as m:
        m.setattr(subprocess, "Popen", refuse)
        m.setattr(subprocess, "run", refuse)
        yield


def golden_view(result: RenderResult) -> str:
    """The stable, reviewable part of a rendering, as indented JSON."""
    assert result.engine is not None
    view = {
        "engine": result.engine.name,
        "engine_version": result.engine.version,
        "entries": [
            {"key": e.key, "label": e.label, "markup": e.latex, "text": e.text} for e in result.entries
        ],
        "findings": [f.model_dump(mode="json") for f in result.findings],
        "status": result.status.value,
        "style": result.style.name,
        "style_sha256": result.style.sha256,
        "suppressed_categories": list(result.suppressed_categories),
    }
    return json.dumps(view, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def seed_probe() -> bytes:
    """Both engines' renderings of the docs/research/09 items (all 12 styles), for seed-independence runs."""
    import tempfile

    from citeproof.model.base import canonical_dumps
    from citeproof.render.citeproc_py import CiteprocPyEngine
    from citeproof.render.pandoc import PandocEngine

    with tempfile.TemporaryDirectory() as tmp:
        r = runner(Path(tmp))
        out: list[object] = []
        for style in STYLES:
            for engine in (PandocEngine(r), CiteprocPyEngine(r)):
                result = engine.render(request(style))
                out.append(result.model_dump(mode="json", exclude={"engine_messages", "engine"}))
                out.append(engine.fingerprint(request(style)))
        return canonical_dumps(out)
