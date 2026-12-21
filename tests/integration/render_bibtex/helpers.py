"""Shared helpers for the BibTeX renderer tests (records, styles, runners, fake sandbox results)."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any

from citeproof.adapters.sandbox.probe import ToolProbe
from citeproof.adapters.sandbox.runner import SandboxRunner
from citeproof.config.models import SandboxConfig
from citeproof.core.normalize.records import normalize_records
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.bibfile import BibFile
from citeproof.model.document import StyleRef
from citeproof.model.enums import StyleKind
from citeproof.model.record import BibRecord
from citeproof.render.base import RenderRequest, ResolvedStyle
from citeproof.render.styles import StyleResolver

FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = Path(__file__).parents[2] / "golden" / "render_bst" / "inputs" / "sample.bib"

#: Citation order of docs/research/09 section 2.4.
KEYS: tuple[str, ...] = ("vaswani2017", "goedel2020", "knuth1984")


@cache
def read(path: Path) -> tuple[tuple[BibRecord, ...], BibFile]:
    result = read_bib(path.read_bytes(), path=path.name)
    return normalize_records(result.records, [result.bib_file]), result.bib_file


def records(path: Path = SAMPLE) -> tuple[BibRecord, ...]:
    return read(path)[0]


def macros(path: Path) -> tuple[tuple[str, str], ...]:
    return tuple((m.name, m.raw) for m in read(path)[1].macro_history)


@cache
def bst_style(name: str) -> ResolvedStyle:
    style = StyleResolver().resolve(name)
    assert isinstance(style, ResolvedStyle), style
    return style


def user_bst(data: bytes, name: str = "custom.bst") -> ResolvedStyle:
    style = StyleResolver().resolve_file(data, file_name=name)
    assert isinstance(style, ResolvedStyle), style
    return style


def fake_bst(data: bytes = b"ENTRY {} {} {}\n") -> ResolvedStyle:
    """A ``.bst`` style value that needs no TeX installation (never run by a real bibtex)."""
    sha = hashlib.sha256(data).hexdigest()
    ref = StyleRef(kind=StyleKind.BST, name="fake", sha256=sha, artifact_id=sha, source="user")
    return ResolvedStyle(ref=ref, data=data, requested="fake", location="fake.bst")


def request(
    style: ResolvedStyle | None = None,
    keys: Sequence[str] = KEYS,
    path: Path = SAMPLE,
) -> RenderRequest:
    return RenderRequest(records=records(path), style=style or fake_bst(), cite_keys=tuple(keys))


def runner(tmp_path: Path, **config: Any) -> SandboxRunner:
    root = tmp_path / "sandbox"
    root.mkdir(exist_ok=True)
    options: dict[str, Any] = {"wall_timeout_s": 20.0}
    options.update(config)
    return SandboxRunner(SandboxConfig.model_validate(options), temp_root=str(root))


def fake_bibtex(version: str = "0.99e (TeX Live 2026)", sha: str = "0" * 64) -> ToolProbe:
    """An 'available' bibtex that is never executed (used with a fake runner)."""
    return ToolProbe(
        name="bibtex",
        available=True,
        executable="/nonexistent/bibtex",
        resolved="/nonexistent/bibtex",
        version=version,
        executable_sha256=sha,
    )
