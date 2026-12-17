"""Issue fingerprints and record logical keys (ARCHITECTURE.md section 22).

Identities must survive edits between bibliography versions, so they never use record
ordinals, line numbers or printed labels:

* keyed records: ``key:<casefold(key)>``; the n-th repetition (n >= 1) of the same key in
  one artifact gets ``#n`` (identical citation keys remain distinguishable);
* keyless PDF references: ``pdf:<H(normalized title, first-author family, year)[:16]>``;
  only when the title is unknown: ``label:<printed label>`` (the caller adds the
  uncertainty reason ``label_only_identity``);
* identity = H("v1", rule_id, logical_key, field, discriminator);
  value = H("v1", identity, H(NFC + whitespace-collapsed original or "<absent>")).
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Sequence

from citeproof.model.issue import Fingerprints

__all__ = [
    "fingerprints",
    "identity_fingerprint",
    "keyed_logical_keys",
    "label_logical_key",
    "pdf_logical_key",
    "value_fingerprint",
]


def _h(*parts: str) -> str:
    data = "\x1f".join(parts).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _norm_value(v: str | None) -> str:
    if v is None:
        return "<absent>"
    return " ".join(unicodedata.normalize("NFC", v).split())


def keyed_logical_keys(keys: Sequence[str]) -> tuple[str, ...]:
    """Logical keys for the keyed records of ONE artifact, given in file order."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for k in keys:
        folded = " ".join(k.split()).casefold() or "?"  # a malformed key may hold line breaks
        n = seen.get(folded, 0)
        seen[folded] = n + 1
        out.append(f"key:{folded}" if n == 0 else f"key:{folded}#{n}")
    return tuple(out)


def pdf_logical_key(normalized_title: str, first_author_family: str | None, year: int | None) -> str:
    """Content-derived identity of a keyless reference (inputs already normalized)."""
    return "pdf:" + _h("pdf", normalized_title, first_author_family or "", str(year or ""))[:16]


def label_logical_key(label: str) -> str:
    return "label:" + " ".join(label.split())


def identity_fingerprint(rule_id: str, logical_key: str | None, field: str | None, discriminator: str) -> str:
    return _h("v1", rule_id, logical_key or "<document>", field or "<entry>", discriminator)[:32]


def value_fingerprint(identity: str, original: str | None) -> str:
    return _h("v1", identity, _h(_norm_value(original)))[:32]


def fingerprints(
    rule_id: str, logical_key: str | None, field: str | None, discriminator: str, original: str | None
) -> Fingerprints:
    ident = identity_fingerprint(rule_id, logical_key, field, discriminator)
    return Fingerprints.model_validate(
        {"citeproofIdentity/v1": ident, "citeproofValue/v1": value_fingerprint(ident, original)}
    )
