"""TeX runs for the ``bbl`` and ``pdf`` tracks (EVALUATION.md sections 2.10 and 2.14).

Everything runs through CiteProof's sandbox runner (bubblewrap with no network, resource
limits, a private work directory, ``SOURCE_DATE_EPOCH=0``). Official ``.bst`` styles are located
with ``kpsewhich`` and passed into the work directory as ``style.bst``, as CiteProof's own
renderer does. PDFs are compiled with ``FORCE_SOURCE_DATE=1`` and no shell escape; they are
frozen artefacts for the release deposit, never committed. Rendered ``.bbl`` files are data and
are committed with the corpus.

A missing TeX installation makes :func:`tex_available` false; the build then reports the
``bbl``/``pdf`` tracks as not built rather than producing anything.
"""

from __future__ import annotations

import functools
import os
import subprocess
from dataclasses import dataclass
from typing import Final

from citeproof.adapters.sandbox import probe as sandbox_probe
from citeproof.adapters.sandbox.probe import ToolProbe
from citeproof.adapters.sandbox.runner import SandboxJob, SandboxRunner, SandboxStatus
from citeproof.render.bibtex import latex_escape

__all__ = [
    "BST_STYLES",
    "CompileResult",
    "TexTools",
    "compile_pdf",
    "render_bbl",
    "tex_available",
    "tex_version",
]

#: The eight official styles of the S suite and the synthetic PDF set (EVALUATION.md section 2.10).
BST_STYLES: Final[tuple[str, ...]] = (
    "IEEEtran",
    "ACM-Reference-Format",
    "splncs04",
    "elsarticle-num",
    "elsarticle-harv",
    "plainnat",
    "apalike",
    "unsrt",
)


@dataclass(frozen=True)
class CompileResult:
    ok: bool
    output: bytes | None
    log: str
    reason: str | None = None


class TexTools:
    """Probed TeX tools and one sandbox runner (created once per build)."""

    def __init__(self) -> None:
        self.runner = SandboxRunner()
        self.bibtex: ToolProbe = sandbox_probe.probe_bibtex()
        self.kpsewhich: ToolProbe = sandbox_probe.probe_kpsewhich()
        self.pdflatex: ToolProbe = sandbox_probe._simple(  # the runner accepts any probed executable
            "pdflatex",
            "pdflatex not found (TeX Live not installed)",
            None,
            sandbox_probe._tex_binds_for(None),
        )

    @property
    def available(self) -> bool:
        return self.bibtex.available and self.kpsewhich.available and self.pdflatex.available

    @functools.cache  # noqa: B019 - one instance per build
    def style(self, name: str) -> bytes | None:
        """The bytes of an official ``.bst`` found by ``kpsewhich``."""
        exe = self.kpsewhich.executable
        if not exe:
            return None
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [exe, f"{name}.bst"],
                capture_output=True,
                timeout=30,
                check=False,
                env={"PATH": os.path.dirname(exe), "LC_ALL": "C"},
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        path = done.stdout.decode("utf-8", "replace").strip()
        if done.returncode != 0 or not path:
            return None
        with open(path, "rb") as f:
            return f.read()


def tex_available(tools: TexTools) -> bool:
    return tools.available


def tex_version(tools: TexTools) -> str:
    """The TeX Live version line of pdflatex (recorded with every compiled PDF)."""
    return tools.pdflatex.version or "unknown"


def render_bbl(tools: TexTools, bib: bytes, style: str, citations: list[str] | None = None) -> CompileResult:
    """Run bibtex on ``bib`` with ``style``; ``citations`` None means ``\\nocite{*}`` order."""
    data = tools.style(style)
    if data is None:
        return CompileResult(False, None, "", f"style {style} not found by kpsewhich")
    # BibTeX 0.99 is an 8-bit program: like CiteProof's own renderer, hand it LaTeX escapes for
    # non-ASCII characters so that its line wrapping cannot split a UTF-8 sequence.
    bib = latex_escape(bib.decode("utf-8")).encode("utf-8")
    cites = "\\citation{*}\n" if citations is None else "".join(f"\\citation{{{k}}}\n" for k in citations)
    aux = f"\\relax\n{cites}\\bibstyle{{style}}\n\\bibdata{{refs}}\n".encode()
    job = SandboxJob(
        engine=tools.bibtex,
        args=("job",),
        files=(("job.aux", aux), ("refs.bib", bib), ("style.bst", data)),
        collect=("job.bbl", "job.blg"),
        error_exit_codes=(1, 2),
    )
    result = tools.runner.run(job)
    log = (result.output("job.blg") or b"").decode("utf-8", "replace")
    if result.status not in (SandboxStatus.OK, SandboxStatus.ERROR):
        return CompileResult(False, None, log, f"bibtex {result.status.value}: {result.reason}")
    bbl = result.output("job.bbl")
    return CompileResult(bbl is not None, bbl, log, None if bbl is not None else "bibtex wrote no .bbl")


def compile_pdf(
    tools: TexTools, tex: bytes, bbl: bytes | None, extra: tuple[tuple[str, bytes], ...] = ()
) -> CompileResult:
    """Two pdflatex runs over ``main.tex`` with a frozen ``main.bbl``; returns the PDF bytes."""
    files: list[tuple[str, bytes]] = [("main.tex", tex), *extra]
    if bbl is not None:
        files.append(("main.bbl", bbl))
    env = (("FORCE_SOURCE_DATE", "1"),)
    args = ("-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "main.tex")
    first = tools.runner.run(
        SandboxJob(
            engine=tools.pdflatex, args=args, files=tuple(files), collect=("main.aux", "main.log"), env=env
        )
    )
    if first.status != SandboxStatus.OK:
        log = (first.output("main.log") or first.stdout).decode("utf-8", "replace")
        return CompileResult(False, None, log[-4000:], f"pdflatex {first.status.value}")
    aux = first.output("main.aux")
    files2 = [*files, ("main.aux", aux)] if aux is not None else files
    second = tools.runner.run(
        SandboxJob(
            engine=tools.pdflatex,
            args=args,
            files=tuple(files2),
            collect=("main.pdf", "main.log", "main.aux"),
            env=env,
        )
    )
    log = (second.output("main.log") or b"").decode("utf-8", "replace")
    if second.status != SandboxStatus.OK or second.output("main.pdf") is None:
        return CompileResult(False, None, log[-4000:], f"pdflatex {second.status.value}")
    return CompileResult(True, second.output("main.pdf"), log)
