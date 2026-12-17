"""Privacy audit of recorded snapshots (EVALUATION.md section 6.13).

Snapshots keep each exchange's sanitized URL, not the ``OutboundQuery`` objects, so the audit
re-derives what every recorded request sent from its URL and checks it against the inputs of
its partition:

* **canary hits**: the URL contains a canary token (``cpcanary`` followed by base32 letters;
  the manuscript generator places them in body text and comments);
* **query field tabulation**: identifier lookups (a DOI or work id in the path), title
  searches, surnames and years (searched text words that are the partition's author family
  names or years);
* **policy violations**:

  - a searched word that is not in any title, author family name (also transliterated with
    ``anyascii`` and with name particles joined, as CiteProof sends ``van der Schaar``) or year
    of the partition's records (text that is not an allowed query field: venue, abstract,
    manuscript text);
  - a query parameter that is neither a fixed protocol parameter nor a search parameter;
  - a searched title that matches only records whose title confidence is below the policy
    minimum (``high``; ``medium`` for the ``a8-title-medium`` recording).

A DOI looked up that is not written in the partition's records (an arXiv DataCite DOI built
from an arXiv id, or the DOI of a candidate found by a search) is a permitted identifier query;
such lookups are listed as ``derived_identifiers`` and are not violations.

Recorded bundles are read with CiteProof's bundle codec (read-only).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qsl, unquote, urlsplit

from citeproof_bench.score.common import norm_arxiv, norm_doi, norm_text

__all__ = ["CANARY", "audit_bundle", "audit_urls", "privacy_summary"]

CANARY: Final = re.compile(r"cpcanary[a-z2-7]{6,}", re.IGNORECASE)
RANK: Final = {"exact": 4, "high": 3, "medium": 2, "low": 1, "unknown": 0}
#: Query parameters that carry searched text, per provider.
TEXT_PARAMS: Final[dict[str, tuple[str, ...]]] = {
    "crossref": ("query.bibliographic", "query.title", "query.author", "query"),
    "datacite": ("query",),
    "dblp": ("q",),
    "openalex": ("filter", "search"),
    "semanticscholar": ("query",),
    "arxiv": ("search_query",),
    "pubmed": ("term",),
    "europepmc": ("query",),
}
#: Parameters that carry only fixed protocol values (page size, fields, format, ...).
FIXED_PARAMS: Final = frozenset(
    {
        "rows",
        "select",
        "page[size]",
        "app",
        "c",
        "format",
        "h",
        "include_pulled",
        "per_page",
        "fields",
        "mailto",
        "tool",
        "email",
        "max_results",
        "start",
        "retmode",
        "db",
        "resultType",
        "pageSize",
    }
)
_DOI_IN_PATH: Final = re.compile(r"(10\.\d{4,9}/[^?#]+)")
_FILTER_PREFIX: Final = re.compile(
    r"^(title\.search|title|display_name\.search|default\.search):", re.IGNORECASE
)
_DATACITE_PREFIX: Final = re.compile(r'^titles\.title:"?(.*?)"?$')


#: Lower-case name particles that CiteProof joins to a surname in a search (``van der Schaar``).
PARTICLES: Final = frozenset(
    {
        "van",
        "von",
        "der",
        "den",
        "de",
        "da",
        "di",
        "del",
        "della",
        "dos",
        "du",
        "la",
        "le",
        "ten",
        "ter",
        "zu",
    }
)


def _surname_forms(name: str) -> set[str]:
    """Search forms of one family name: its words, its words joined, both also transliterated
    with ``anyascii`` (``Sæbø`` -> ``saebo``)."""
    from anyascii import anyascii

    out: set[str] = set()
    for variant in (name, _stripped(name), anyascii(name)):
        words = _words(variant)
        out.update(words)
        out.add("".join(words))
    return out


def _particle_surname(word: str, families: set[str]) -> bool:
    """``word`` is a family name preceded by one or more name particles (``dasilva``,
    ``vanderschaar``, ``deleone``); every particle split is tried."""
    for p in PARTICLES:
        if word.startswith(p) and len(word) > len(p):
            rest = word[len(p) :]
            if rest in families or _particle_surname(rest, families):
                return True
    return False


def _stripped(text: str, mark: str = "") -> str:
    """``text`` without format characters and with combining marks replaced by ``mark``
    (a zero-width space is dropped; an ogonek becomes ``mark``, so a word may split in two)."""
    import unicodedata

    out = []
    for c in unicodedata.normalize("NFKD", text):
        cat = unicodedata.category(c)
        if cat == "Cf":
            continue
        out.append(mark if cat == "Mn" else c)
    return "".join(out)


def _text_forms(text: str) -> set[str]:
    """Words of ``text`` as written, without combining marks and transliterated."""
    from anyascii import anyascii

    out: set[str] = set()
    for variant in (text, _stripped(text), _stripped(text, " "), anyascii(text)):
        out.update(_words(variant))
    return out


def _words(text: str) -> list[str]:
    return [w for w in norm_text(text).split() if w]


def _record_vocab(records: Sequence[Mapping[str, Any]]) -> tuple[set[str], set[str], set[str], set[str]]:
    title_words: set[str] = set()
    families: set[str] = set()
    years: set[str] = set()
    dois: set[str] = set()
    for r in records:
        title_words.update(_text_forms(str(r.get("title") or "")))
        for fam in r.get("authors") or []:
            families.update(_surname_forms(str(fam)))
        if r.get("year"):
            years.add(str(r["year"]))
        if r.get("doi"):
            dois.add(str(norm_doi(str(r["doi"]))))
        if r.get("arxiv"):
            # an arXiv id is looked up through its DataCite DOI
            dois.add(f"10.48550/arxiv.{norm_arxiv(str(r['arxiv']))}")
        raw = str(r.get("raw") or "")
        for m in re.finditer(r"10\.\d{4,9}/\S+", raw):
            dois.add(str(norm_doi(m.group(0))))
        squashed = re.sub(r"\s+", "", raw.lower())
        dois.add(squashed)
    return title_words, families, years, dois


def _search_text(provider: str, key: str, value: str) -> str | None:
    if key not in TEXT_PARAMS.get(provider, ()):
        return None
    if provider == "openalex" and key == "filter":
        parts = []
        for clause in value.split(","):
            if _FILTER_PREFIX.match(clause):
                parts.append(_FILTER_PREFIX.sub("", clause))
        return " ".join(parts) if parts else None
    if provider == "datacite":
        m = _DATACITE_PREFIX.match(value)
        return m.group(1) if m else value
    return value


def audit_urls(
    provider_urls: Iterable[tuple[str, str]],
    records: Sequence[Mapping[str, Any]],
    *,
    min_title_confidence: str = "high",
) -> dict[str, Any]:
    """Audit (provider, sanitized URL) pairs of one partition."""
    title_words, families, years, dois = _record_vocab(records)
    allowed = title_words | families | years
    fields: Counter[str] = Counter()
    violations: list[dict[str, str]] = []
    derived: list[dict[str, str]] = []
    canary = 0
    for provider, url in provider_urls:
        if CANARY.search(unquote(url)):
            canary += 1
        parts = urlsplit(url)
        path = unquote(parts.path)
        m = _DOI_IN_PATH.search(path)
        if m:
            fields["identifier"] += 1
            for doi in m.group(1).split(","):
                d = norm_doi(doi) or ""
                if d not in dois and not any(
                    d.replace("-", "") in s.replace("-", "") for s in dois if len(s) > 40
                ):
                    derived.append({"provider": provider, "value": d})
        elif re.search(r"/(works|dois|paper|pubs)/[A-Za-z]*:?[\w.]+$", path) and not parts.query.startswith(
            "filter"
        ):
            fields["identifier"] += 1
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            text = _search_text(provider, key, value)
            if text is None:
                if key not in FIXED_PARAMS and key not in TEXT_PARAMS.get(provider, ()):
                    if provider == "openalex" and key == "filter" and value.startswith(("doi:", "ids.")):
                        fields["identifier"] += 1
                        continue
                    violations.append({"kind": "unknown_parameter", "provider": provider, "value": key})
                continue
            words = _words(text)
            if not words:
                continue
            fields["title"] += 1
            if any(w in families for w in words) and any(
                w not in title_words for w in words if w in families
            ):
                fields["author_surnames"] += 1
            if any(w in years for w in words if w not in title_words):
                fields["year"] += 1
            stray = sorted({w for w in words if w not in allowed and not _particle_surname(w, families)})
            if stray:
                violations.append(
                    {"kind": "text_not_from_record", "provider": provider, "value": " ".join(stray[:5])}
                )
            core = {w for w in words if w in title_words and w not in families and w not in years}
            matching = [r for r in records if core and core <= _text_forms(str(r.get("title") or ""))]
            if matching and all(
                RANK.get(str(r.get("title_confidence") or "unknown"), 0) < RANK[min_title_confidence]
                for r in matching
            ):
                violations.append(
                    {
                        "kind": "title_below_min_confidence",
                        "provider": provider,
                        "value": " ".join(sorted(core))[:80],
                    }
                )
    return {
        "canary_hits": canary,
        "derived_identifiers": derived,
        "query_fields": dict(sorted(fields.items())),
        "violations": violations,
    }


def audit_bundle(
    path: Path, records: Sequence[Mapping[str, Any]], *, min_title_confidence: str = "high"
) -> dict[str, Any]:
    """Audit every exchange of one bundle."""
    from citeproof.snapshot.bundle import read_bundle

    bundle = read_bundle(path)
    urls = sorted((ex.provider, ex.sanitized_url) for ex in bundle.exchanges.values())
    out = audit_urls(urls, records, min_title_confidence=min_title_confidence)
    out["exchanges"] = len(urls)
    return out


def privacy_summary(audits: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Totals over audited bundles."""
    fields: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    examples: list[dict[str, Any]] = []
    for a in audits:
        fields.update(a.get("query_fields") or {})
        for v in a.get("violations") or []:
            kinds[v["kind"]] += 1
            if len(examples) < 50:
                examples.append({**v, "bundle": a.get("bundle")})
    return {
        "bundles": len(audits),
        "canary_hits": sum(int(a.get("canary_hits") or 0) for a in audits),
        "derived_identifier_lookups": sum(len(a.get("derived_identifiers") or []) for a in audits),
        "exchanges": sum(int(a.get("exchanges") or 0) for a in audits),
        "policy_violations": sum(kinds.values()),
        "query_field_counts": dict(sorted(fields.items())),
        "violation_kinds": dict(sorted(kinds.items())),
        "violation_examples": examples,
    }
