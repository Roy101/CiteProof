"""Pipeline stages, one module each, in execution order (ARCHITECTURE.md section 4).

Every stage module declares frozen ``<Stage>In`` / ``<Stage>Out`` dataclasses and
``run(ctx: RunContext, inp: <Stage>In) -> <Stage>Out``. Fact-producing stages run first;
rules run ONCE over all scopes after every fact exists; corrections consume rule policies
and duplicate consolidations; statistics come last.
"""

STAGE_ORDER: tuple[str, ...] = (
    "ingest",
    "parse",
    "normalize",
    "align",
    "retrieve",
    "resolve",
    "verdict",
    "duplicates",
    "consistency",
    "render",
    "rules",
    "corrections",
    "stats",
    "report",
)

__all__ = ["STAGE_ORDER"]
