"""Persistent identifiers. Models only accept NORMALIZED values.

Normalization (resolver-prefix stripping, case folding, ISBN-10 -> ISBN-13, arXiv
version splitting, checksum validation) is implemented in
:mod:`citeproof.core.normalize.identifiers`; these models reject anything that is not
already in canonical form so that equality is plain string equality.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from citeproof.model.base import CPModel
from citeproof.model.enums import IdentifierType

__all__ = ["PATTERNS", "Identifier", "IdentifierSet"]

#: Canonical-form patterns per identifier type.
PATTERNS: dict[IdentifierType, str] = {
    # lowercase, no resolver prefix, no whitespace
    IdentifierType.DOI: r"^10\.[0-9]{4,9}/[^\sA-Z]+$",
    # base id without version: new-style 2301.01234 or old-style hep-th/9901001
    IdentifierType.ARXIV: r"^([0-9]{4}\.[0-9]{4,5}|[a-z][a-z\-]*(\.[A-Z]{2})?/[0-9]{7})$",
    IdentifierType.ISBN: r"^97[89][0-9]{10}$",  # ISBN-13 digits only
    IdentifierType.ISSN: r"^[0-9]{4}-[0-9]{3}[0-9X]$",
    IdentifierType.PMID: r"^[1-9][0-9]{0,9}$",
    IdentifierType.PMCID: r"^PMC[0-9]+$",
    IdentifierType.DBLP: r"^(conf|journals|books|phd|series|reference|persons|tr|www|ms)/[A-Za-z0-9_\-/.]+$",
    IdentifierType.OPENALEX: r"^W[0-9]+$",
    IdentifierType.S2: r"^[0-9a-f]{40}$",
    IdentifierType.S2_CORPUS: r"^[0-9]+$",
}


def _p(t: IdentifierType) -> str:
    return PATTERNS[t]


Doi = Annotated[str, Field(pattern=_p(IdentifierType.DOI))]
ArxivId = Annotated[str, Field(pattern=_p(IdentifierType.ARXIV))]
Isbn13 = Annotated[str, Field(pattern=_p(IdentifierType.ISBN))]
Issn = Annotated[str, Field(pattern=_p(IdentifierType.ISSN))]


def _sorted_tuple(v: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(set(v)))


class Identifier(CPModel):
    """One typed identifier value in canonical form."""

    type: IdentifierType
    value: str = Field(min_length=1)

    @model_validator(mode="after")
    def _check_pattern(self) -> Identifier:
        import re

        if not re.fullmatch(PATTERNS[self.type], self.value):
            raise ValueError(f"{self.type.value} identifier not in canonical form: {self.value!r}")
        return self


class IdentifierSet(CPModel):
    """All identifiers known for one work. Multi-valued types are sorted, de-duplicated tuples."""

    doi: Doi | None = None
    arxiv: ArxivId | None = None
    arxiv_version: int | None = Field(default=None, ge=1)
    isbn: Annotated[tuple[Isbn13, ...], AfterValidator(_sorted_tuple)] = ()
    issn: Annotated[tuple[Issn, ...], AfterValidator(_sorted_tuple)] = ()
    pmid: Annotated[str, Field(pattern=_p(IdentifierType.PMID))] | None = None
    pmcid: Annotated[str, Field(pattern=_p(IdentifierType.PMCID))] | None = None
    dblp: Annotated[str, Field(pattern=_p(IdentifierType.DBLP))] | None = None
    openalex: Annotated[str, Field(pattern=_p(IdentifierType.OPENALEX))] | None = None
    s2: Annotated[str, Field(pattern=_p(IdentifierType.S2))] | None = None
    s2_corpus: Annotated[str, Field(pattern=_p(IdentifierType.S2_CORPUS))] | None = None

    @model_validator(mode="after")
    def _version_needs_id(self) -> IdentifierSet:
        if self.arxiv_version is not None and self.arxiv is None:
            raise ValueError("arxiv_version requires arxiv")
        return self

    def items(self) -> tuple[Identifier, ...]:
        """All identifiers as typed values, in a fixed (enum, value) order."""
        out: list[Identifier] = []
        for t in IdentifierType:
            v = getattr(self, t.value)
            vals = v if isinstance(v, tuple) else ((v,) if v is not None else ())
            out.extend(Identifier(type=t, value=x) for x in vals)
        return tuple(out)

    def is_empty(self) -> bool:
        return not self.items()
