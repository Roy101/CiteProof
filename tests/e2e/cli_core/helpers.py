"""Shared helpers of the command-line tests: an isolated environment, a small project and a
subprocess runner."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "BIB",
    "BROKEN_ENTRY",
    "TEX",
    "Completed",
    "isolated_env",
    "run_cli",
    "write_project",
]

ROOT = Path(__file__).resolve().parents[3]

#: Two entries: one complete, one without its required ``journal`` (CP-SYN-004, error).
BIB = """@article{good2020,
  author = {Jane Doe and John Roe},
  title = {A Study of Things},
  journal = {Journal of Studies},
  year = {2020},
  volume = {3},
  pages = {1--10},
  doi = {10.1234/abcd.2020.1}
}

@article{broken2019,
  author = {Ann Smith},
  title = {Missing Journal Entry},
  year = {2019}
}
"""

#: Another entry without its required ``journal``: a new error once added.
BROKEN_ENTRY = """
@article{another2021,
  author = {Bea Jones},
  title = {Another Incomplete Entry},
  year = {2021}
}
"""

TEX = r"""\documentclass{article}
\begin{document}
Things were studied \cite{good2020}, and more \cite{broken2019}.
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""


def write_project(root: Path, *, bib: str = BIB, tex: str | None = TEX) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "refs.bib").write_text(bib, encoding="utf-8", newline="\n")
    if tex is not None:
        (root / "main.tex").write_text(tex, encoding="utf-8", newline="\n")
    return root


def isolated_env(home: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The current environment with a private home, user config and cache, and no secrets."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("CITEPROOF_") and k not in ("NO_COLOR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME")
    }
    home.mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    env.update(extra or {})
    return env


@dataclass(frozen=True)
class Completed:
    code: int
    stdout: str
    stderr: str


def run_cli(args: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout: float = 300.0) -> Completed:
    """``python -m citeproof ARGS`` in a fresh interpreter."""
    proc = subprocess.run(
        [sys.executable, "-m", "citeproof", *args],
        cwd=cwd,
        env=dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    return Completed(proc.returncode, proc.stdout, proc.stderr)
