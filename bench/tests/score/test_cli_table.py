"""Every command and option of the command table in EVALUATION.md section 8 exists in the
``citeproof-bench`` command line."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import click
import typer
from citeproof_bench.cli import app

ROOT = Path(__file__).resolve().parents[3]


def _table_rows() -> list[tuple[list[str], list[str]]]:
    text = (ROOT / "EVALUATION.md").read_text(encoding="utf-8")
    start = text.index("**Commands.**")
    end = text.index("**CI.**", start)
    rows = []
    for line in text[start:end].splitlines():
        if not line.startswith("| `citeproof-bench"):
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        command = re.findall(r"`citeproof-bench ([^`]+)`", cells[0])[0].split()
        options: list[str] = []
        for code in re.findall(r"`([^`]+)`", cells[2]):
            for token in code.replace("\\|", " ").split():
                for part in token.split("/"):
                    m = re.match(r"(--[a-z][a-z-]*)", part)
                    if m:
                        options.append(m.group(1))
        rows.append((command, options))
    return rows


def test_command_table_matches_the_cli() -> None:
    rows = _table_rows()
    assert len(rows) >= 15
    root = typer.main.get_command(app)
    assert hasattr(root, "get_command")
    ctx = click.Context(root)  # type: ignore[arg-type]
    for words, options in rows:
        cmd: Any = root
        for w in words:
            assert hasattr(cmd, "get_command"), words
            sub = cmd.get_command(ctx, w)
            assert sub is not None, f"no command {' '.join(words)!r}"
            cmd = sub
        known = {o for p in cmd.params for o in (*p.opts, *p.secondary_opts)}
        for opt in options:
            assert opt in known, f"{' '.join(words)}: no option {opt}"
