"""Identifier checks of the ``integrity`` rule pack (CP-INT-008, -009, -010, -013;
RULE_SPECIFICATION.md section 5.2): DOI syntax, ISBN/ISSN check digits, a DOI given only as
a resolver URL, and arXiv identifier forms.

All syntax decisions are delegated to :mod:`citeproof.core.normalize.identifiers`
(VERIFICATION_PROTOCOL.md sections 8.4 and 8.5), so a value these checks accept is exactly a
value the verify stage can look up, and a value they reject is never looked up.
"""

from __future__ import annotations

import re
from typing import Final, Literal

from pydantic import Field

from citeproof.core.normalize.identifiers import (
    clean_doi,
    normalize_arxiv,
    normalize_isbn,
    normalize_issn,
    split_isbn_field,
    split_issn_field,
)
from citeproof.core.rules.checks.common import NoParams, field_text
from citeproof.core.rules.registry import CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.rules_context import CheckInput, CheckOutcome, EntryFacts, SubFinding

__all__ = ["CHECKS", "doi_repair"]

#: A DOI-shaped token inside a value (used only to propose a repair).
_DOI_TOKEN_RE: Final = re.compile(r"10\.[0-9]{4,9}/[^\s\"<>{}]+")
#: Resolver prefixes and labels that may surround a DOI (VERIFICATION_PROTOCOL.md 8.4 step 4).
_DOI_LABEL_RE: Final = re.compile(
    r"(?:https?://)?(?:dx\.|www\.)?doi\.org/?|info:doi/?|\bdoi\b\s*:?", re.IGNORECASE
)
_REPAIR_LEFTOVER: Final = frozenset("<>()[]{}.,;:\"'") | frozenset(" \t\r\n\f\v")
#: A DOI resolver URL in free text (section 8.4 step 1).
_RESOLVER_URL_RE: Final = re.compile(
    r"https?://(?:dx\.|www\.)?doi\.org/(10\.[0-9]{4,9}(?:/|%2[Ff])[^\s\"<>{}]+)", re.IGNORECASE
)
_DOI_URL_FIELDS: Final[tuple[str, ...]] = ("howpublished", "note", "url")


class ChecksumParams(CPModel):
    kinds: tuple[Literal["isbn", "issn"], ...] = Field(min_length=1)


def doi_repair(text: str) -> str | None:
    """A deterministic repair of an invalid DOI value: the canonical DOI when the value holds
    exactly one DOI-shaped token and everything else is a resolver prefix, a ``doi:`` label,
    brackets, quotes, punctuation or whitespace. ``None`` otherwise (no guessing)."""
    matches = list(_DOI_TOKEN_RE.finditer(text))
    candidates = {c for c in (clean_doi(m.group(0)) for m in matches) if c is not None}
    if len(matches) != 1 or len(candidates) != 1:
        return None
    leftover = _DOI_LABEL_RE.sub("", text[: matches[0].start()] + " " + text[matches[0].end() :])
    if any(ch not in _REPAIR_LEFTOVER for ch in leftover):
        return None
    return candidates.pop()


def _doi_syntax(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    text = field_text(entry.fields.get("doi"))
    if text is None:
        return CheckOutcome(value=None)
    if not text.strip():
        return CheckOutcome(value=False)  # an empty field is CP-SYN-015, not a DOI
    if clean_doi(text) is not None:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, expected=doi_repair(text))


def _doi_in_url(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    if "doi" in entry.fields:
        return CheckOutcome(value=False)
    eprinttype = field_text(entry.fields.get("eprinttype"))
    if eprinttype is not None and eprinttype.strip().casefold() == "doi" and "eprint" in entry.fields:
        return CheckOutcome(value=False)  # biblatex: eprinttype = doi declares the DOI
    dois: list[str] = []
    unknown = False
    for name in _DOI_URL_FIELDS:
        ff = entry.fields.get(name)
        if ff is None:
            continue
        text = field_text(ff)
        if text is None:
            unknown = True
            continue
        for m in _RESOLVER_URL_RE.finditer(text):
            doi = clean_doi(m.group(1))
            if doi is not None and doi not in dois:
                dois.append(doi)
    if not dois:
        return CheckOutcome(value=None if unknown else False)
    return CheckOutcome(value=True, expected=dois[0] if len(dois) == 1 else None)


def _checksum(subject: CheckInput, params: ChecksumParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    unknown = False
    for kind in sorted(set(params.kinds)):
        ff = entry.fields.get(kind)
        if ff is None or ff.inherited:
            continue
        text = field_text(ff)
        if text is None:
            unknown = True
            continue
        parts = split_isbn_field(text) if kind == "isbn" else split_issn_field(text)
        for part in parts:
            if kind == "isbn":
                isbn = normalize_isbn(part)
                bad, digits = isbn.checksum_valid is False, isbn.digits
            else:
                issn = normalize_issn(part)
                bad, digits = issn.checksum_valid is False, issn.digits
            if bad:
                findings.append(
                    SubFinding(
                        discriminator=f"{kind}:{digits}",
                        field=kind,
                        original=ff.raw,
                        message_args={"kind": kind.upper(), "identifier": part},
                    )
                )
    if findings:
        unique = {f.discriminator: f for f in reversed(findings)}
        return CheckOutcome(value=True, findings=tuple(unique[k] for k in sorted(unique)))
    return CheckOutcome(value=None if unknown else False)


def _arxiv_sources(entry: EntryFacts) -> list[tuple[str, str | None]]:
    """``(field, text)`` of every arXiv identifier the entry declares: ``eprint`` with
    ``archiveprefix``/``eprinttype`` = arXiv or an ``arXiv:`` prefix, and an ``arxiv`` field."""
    out: list[tuple[str, str | None]] = []
    eprint = entry.fields.get("eprint")
    if eprint is not None:
        text = field_text(eprint)
        prefix = field_text(entry.fields.get("archiveprefix")) or field_text(entry.fields.get("eprinttype"))
        declared = prefix is not None and prefix.strip().casefold() == "arxiv"
        if declared or (text is not None and text.strip().casefold().startswith("arxiv:")):
            out.append(("eprint", text))
    arxiv = entry.fields.get("arxiv")
    if arxiv is not None:
        out.append(("arxiv", field_text(arxiv)))
    return out


def _arxiv_syntax(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    unknown = False
    for name, text in _arxiv_sources(entry):
        if text is None:
            unknown = True
            continue
        if not text.strip():
            continue  # empty field: CP-SYN-015
        if normalize_arxiv(text) is None:
            ff = entry.fields[name]
            findings.append(SubFinding(discriminator=f"{name}:{text.strip()}", field=name, original=ff.raw))
    if findings:
        return CheckOutcome(value=True, findings=tuple(sorted(findings, key=lambda s: s.discriminator)))
    return CheckOutcome(value=None if unknown else False)


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec("identifiers.arxiv_syntax", "1.0.0", "entry", NoParams, _arxiv_syntax),
    CheckSpec("identifiers.checksum", "1.0.0", "entry", ChecksumParams, _checksum, ("kind", "identifier")),
    CheckSpec("identifiers.doi_in_url", "1.0.0", "entry", NoParams, _doi_in_url),
    CheckSpec("identifiers.doi_syntax", "1.0.0", "entry", NoParams, _doi_syntax),
)
