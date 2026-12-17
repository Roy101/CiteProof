"""RunContext: everything a stage may use, built once per run by the orchestrator.

Stages receive the context plus their typed input and return their typed output
(``pipeline/stages/<stage>.py``). The context holds VALUES (config, options, the reference
date, the check registry, the plugin set); I/O objects (transports, stores, engines) are
created by the orchestrator from them and handed to the stages that need them.
"""

from __future__ import annotations

from dataclasses import dataclass

from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.rules.registry import CheckRegistry
from citeproof.model.verdict import ProviderRelevanceTable
from citeproof.plugins import PluginSet

__all__ = ["RunContext"]


@dataclass(frozen=True, slots=True)
class RunContext:
    config: CiteProofConfig
    options: RunOptions
    as_of_date: str
    checks: CheckRegistry
    plugins: PluginSet
    relevance: ProviderRelevanceTable
