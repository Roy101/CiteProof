"""CiteProof: deterministic, rule-based bibliography verification and citation auditing.

No AI/ML component exists anywhere in this package (see ARCHITECTURE.md, ADR-001).
The public, stable contract is the canonical data model in :mod:`citeproof.model`
and the provider interface in :mod:`citeproof.providers.base`.
"""

__version__ = "0.1.0.dev0"

__all__ = ["__version__"]
