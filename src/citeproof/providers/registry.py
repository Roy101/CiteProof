"""Static table of BUILT-IN providers (no discovery here: this layer is pure).

Entry-point discovery of plugin providers happens only in :mod:`citeproof.plugins` (L3),
which returns a :class:`~citeproof.plugins.PluginSet`. The pipeline combines this table
with the PluginSet; the config loader validates ``[providers.*]`` sections against the
combined names (``CiteProofConfig.check_provider_names``).

``phase`` marks what is implemented in 1.0. ``planned`` providers have docstring-only
modules and MUST NOT be implemented before their milestone (ARCHITECTURE.md section 7).
Every built-in provider is currently implemented; the ``planned`` phase is kept for future
additions.
"""

from __future__ import annotations

from typing import Final, Literal

from citeproof.model.base import CPModel
from citeproof.model.enums import ProviderRole

__all__ = ["BUILTIN_PROVIDERS", "ProviderEntry", "builtin_names"]


class ProviderEntry(CPModel):
    name: str
    module: str
    role: ProviderRole
    phase: Literal["1.0", "planned"]
    default_enabled: bool


BUILTIN_PROVIDERS: Final[tuple[ProviderEntry, ...]] = (
    ProviderEntry(
        name="arxiv",
        module="citeproof.providers.arxiv",
        role=ProviderRole.ID_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="crossref",
        module="citeproof.providers.crossref",
        role=ProviderRole.SEARCH_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="datacite",
        module="citeproof.providers.datacite",
        role=ProviderRole.SEARCH_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="dblp",
        module="citeproof.providers.dblp",
        role=ProviderRole.SEARCH_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="doi_ra",
        module="citeproof.providers.doi_ra",
        role=ProviderRole.REGISTRATION_AGENCY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="europepmc",
        module="citeproof.providers.europepmc",
        role=ProviderRole.ID_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="openalex",
        module="citeproof.providers.openalex",
        role=ProviderRole.SEARCH_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="pubmed",
        module="citeproof.providers.pubmed",
        role=ProviderRole.ID_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="retraction_watch",
        module="citeproof.providers.retraction_watch",
        role=ProviderRole.DATASET,
        phase="1.0",
        default_enabled=True,
    ),
    ProviderEntry(
        name="semanticscholar",
        module="citeproof.providers.semanticscholar",
        role=ProviderRole.SEARCH_REGISTRY,
        phase="1.0",
        default_enabled=True,
    ),
)


def builtin_names(phase: Literal["1.0", "all"] = "1.0") -> tuple[str, ...]:
    return tuple(p.name for p in BUILTIN_PROVIDERS if phase == "all" or p.phase == "1.0")
