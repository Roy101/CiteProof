"""Gold fields of a DOI from its registration agency's record.

The agency is asked first (doi.org/ra), then the agency's own API: Crossref for Crossref
DOIs, DataCite for DataCite DOIs. DOIs of other agencies (mEDRA, JaLC, KISTI, ...) have no
open metadata API used here; such works are kept only as positive controls for agency routing
when another registry record (DBLP, PubMed) supplies their fields.
"""

from __future__ import annotations

from dataclasses import dataclass

from citeproof_bench.generators.sources.crossref import (
    crossref_record,
    datacite_fields,
    fetch_crossref,
    fetch_datacite,
)
from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.pools import PoolFields

__all__ = ["RegistryRecord", "lookup"]


@dataclass(frozen=True)
class RegistryRecord:
    registry: str
    agency: str
    fields: PoolFields
    work_kind: str


def lookup(fetcher: Fetcher, doi: str, agency: str | None) -> RegistryRecord | None:
    """The registry record of ``doi`` (``agency`` from doi.org/ra), or None."""
    doi = doi.lower()
    if agency == "Crossref":
        message = fetch_crossref(fetcher, doi)
        mapped = crossref_record(message) if message is not None else None
        if mapped is not None:
            return RegistryRecord("crossref", agency, mapped[0], mapped[1])
        return None
    if agency == "DataCite":
        attributes = fetch_datacite(fetcher, doi)
        mapped = datacite_fields(attributes) if attributes is not None else None
        if mapped is not None:
            return RegistryRecord("datacite", agency, mapped[0], mapped[1])
        return None
    return None
