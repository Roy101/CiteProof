"""Post-hoc gold adjudications (EVALUATION.md sections 2.2 and 13.19).

The corpus gold is built mechanically and frozen with the corpus. When a gold label is later
found to be wrong by a declared, mechanical procedure, the correction is not written into the
corpus (whose tree hash and byte-identical rebuild must stay verifiable); it is recorded in an
**adjudication log** (``bench/data/adjudications/*.jsonl``) that scoring applies on top of the
gold. Every entry:

* names the procedure (``procedure``, versioned) and is marked ``post_hoc = true`` (it was made
  after results had been seen);
* carries the SHA-256 of the canonical gold row it replaces (``gold_sha256``); an entry whose
  row no longer matches is not applied (and is reported as stale), so an adjudication can never
  silently land on a different reference;
* lists the changed gold fields (``changes``), the previous values (``previous``) and the
  registry evidence (``evidence``) behind the change.

**Procedure ``unindexed-registry-probe@3``.** ``genuine_unindexed`` means "exists, no registry
record". The generator assigned it whenever the pool work had no gold identifier, without
checking a registry. The probe reads the Crossref answers recorded in the public bundles of
every track of the item's case (the answers CiteProof received for that very reference; no new
request is made) and keeps the records that satisfy all of:

* the normalized title (or title and subtitle) equals the normalized gold title;
* the record type is a book type (``book``, ``monograph``, ``edited-book``, ``reference-book``,
  ``book-set``), or ``book-chapter`` with a publication year equal to the gold year;
* the authors agree: the gold's first family name is among the record's author or editor family
  names; when the record lists no person, or the gold has no (or an anonymous) author, a year
  equal to the gold year is required instead.

Only a record whose publication years include the gold year can become the gold work (a
reissue, a reprint or a later edition is another version of the work). An item with at least
one such record is reclassified ``genuine_clean`` with the smallest such DOI as its gold work;
the other records of the gold year are kept as ``alternate_dois``. Records of other years are
kept in the entry's evidence only. The verdict grading becomes that
of ``genuine_clean``: the acceptable verdicts include the preferred one, as in every gold row.

Version 2 also accepted a book record of another year when no record had the gold year; six
entries took a later reissue as the gold work that way, which breaks the version identity the
precision definition uses. Version 3 leaves those references ``genuine_unindexed``.

The procedure is circular in the sense of EVALUATION.md section 2.15: it reads the answers of
the registry CiteProof queries, so a reference it reclassifies is one CiteProof could find.
That is stated with every result that uses it.

**Procedure ``title-of-another-work@1``.** A genuine reference whose printed title is not the
gold title (an expected ``title`` difference) may carry, as a human error, the exact title of
*another registered work*. Its other fields name the gold work, so the reference combines the
title of one work with the authors, venue, year, pages (and DOI) of another: by construction it
is the hybrid ``H-T/AV`` of EVALUATION.md section 2.8, and ``HYBRID_SUSPECTED`` ("its details
match two different works") is a true statement about it. The procedure reads the printed title
from the case's ``refs.bib`` and the Crossref answers recorded in the public bundles of every
track of the case (no new request), and keeps the records that satisfy all of:

* the normalized title (or title and subtitle) equals the normalized printed title;
* the record's DOI is not the gold DOI (nor one of the gold's alternate DOIs);
* no author or editor family name of the record is a family name of the gold authors (each
  family name compared whole and by its last word, so ``Eno Louden`` and ``Louden`` meet);
* both are articles, the scope of the hybrid predicate: the gold work kind is a journal or
  proceedings article and the record's type is ``journal-article`` or ``proceedings-article``
  (a book and its chapter, or a book and its reviews, share titles legitimately);
* the printed title is another title, not a variant of the gold title: neither normalized
  title holds the other, and they share less than half of their words (Jaccard). A shortened
  title, or the title of a commentary that reprints the article's title, does not qualify.

An item with at least one such record becomes class ``hybrid`` (preferred ``HYBRID_SUSPECTED``,
the acceptable verdicts of ``hybrid`` plus the item's own acceptable verdicts), stays in the
genuine set GEN (``in_gen = true``: it cites a real work, so ``LIKELY_FABRICATED`` stays a false
accusation and stays unsafe), and keeps its gold work and expected differences. The records found
are the evidence. Like the probe above it reads registry answers, and it reads no outcome.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof_bench.gold import acceptability
from citeproof_bench.score.common import ADJUDICATIONS_DIR, DATA_DIR, canonical_dumps, norm_text

__all__ = [
    "ADJUDICATION_DIR",
    "IDENTIFIER_CLASSES",
    "OTHER_TITLE",
    "PROBE",
    "VISIBILITY",
    "apply_adjudications",
    "apply_issue_adjudications",
    "entry_identifiers",
    "for_corpus",
    "gold_row_sha256",
    "load_adjudications",
    "load_issue_adjudications",
    "offending_identifiers",
    "probe_identifier_visibility",
    "probe_title_of_other_work",
    "probe_unindexed",
    "qualifying_records",
    "register",
]

ADJUDICATION_DIR: Final = ADJUDICATIONS_DIR
PROBE: Final = "unindexed-registry-probe@3"
BOOK_TYPES: Final = frozenset({"book", "monograph", "edited-book", "reference-book", "book-set"})
ANONYMOUS: Final = frozenset({"anon", "anonymous", "anonym", "unknown"})


def gold_row_sha256(row: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of a gold row (the row an adjudication replaces)."""
    body = {k: v for k, v in row.items() if k != "adjudication"}
    return hashlib.sha256(canonical_dumps(body)).hexdigest()


def load_adjudications(directory: Path = ADJUDICATION_DIR) -> list[dict[str, Any]]:
    """Every entry of every ``*.jsonl`` log in ``directory`` (file order, then line order)."""
    out: list[dict[str, Any]] = []
    if not directory.is_dir():
        return out
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def for_corpus(entries: Iterable[Mapping[str, Any]], corpus: str | None) -> list[Mapping[str, Any]]:
    """The entries that may apply to ``corpus`` (the corpus folder name, such as
    ``corpus-v1``): an entry tagged with another ``corpus`` is left out; an untagged entry is kept
    (it is then matched by its case id). Every entry of the committed logs is tagged (adjudication
    log version 8), so an entry of corpus or corpus-v2 never applies to a later corpus that reuses
    a case id."""
    return [e for e in entries if corpus is None or e.get("corpus") in (None, corpus)]


def apply_adjudications(
    references: dict[tuple[str, str], dict[str, Any]],
    entries: Iterable[Mapping[str, Any]],
    track_references: dict[tuple[str, str, str], dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Apply ``entries`` to ``references`` in place; returns ``{"applied": n, "stale": m}``.

    An entry applies when the canonical gold row it names still has the recorded
    ``gold_sha256``. Entries are applied in passes until none applies any more, so an entry
    may build on another one (an adjudicated row can be adjudicated again: its
    ``gold_sha256`` is then that of the adjudicated row); what is left is stale.

    An entry with a ``track`` (a partition track such as ``bbl-ieeetran``) changes the gold of
    that track only: the changed row goes to ``track_references`` under ``(case, key, track)``
    and the case-level row is left as it is.

    An applied row gains ``adjudication = {"procedure": ..., "post_hoc": ..., "previous": ...,
    "history": [...]}`` (``history`` lists every procedure applied to the row, in order).

    One log folder serves every corpus: an entry whose case is not a case of ``references``
    belongs to another corpus (corpus-v2 cases are ``R-test-2xx``) and is neither applied nor
    counted as stale.
    """
    tracks = track_references if track_references is not None else {}
    cases = {case for case, _ in references}
    pending = [e for e in entries if str(e["case_id"]) in cases]
    applied = 0
    progress = True
    while pending and progress:
        progress = False
        rest: list[Mapping[str, Any]] = []
        for e in pending:
            case_key = (str(e["case_id"]), str(e["key"]))
            track = e.get("track")
            if track:
                row = tracks.get((case_key[0], case_key[1], str(track))) or references.get(case_key)
            else:
                row = references.get(case_key)
            if row is None or gold_row_sha256(row) != e["gold_sha256"]:
                rest.append(e)
                continue
            new = {**row, **dict(e["changes"])}
            history = list((row.get("adjudication") or {}).get("history") or [])
            if row.get("adjudication") and not history:
                history = [str(row["adjudication"]["procedure"])]
            new["adjudication"] = {
                "history": [*history, str(e["procedure"])],
                "post_hoc": bool(e.get("post_hoc", True)),
                "previous": dict(e.get("previous") or {}),
                "procedure": str(e["procedure"]),
            }
            if track:
                tracks[(case_key[0], case_key[1], str(track))] = new
            else:
                references[case_key] = new
            applied += 1
            progress = True
        pending = rest
    return {"applied": applied, "stale": len(pending)}


# ============================================================================ issue gold

#: Adjudications of the issue gold (``gold/issues.jsonl``): one subfolder, so that the
#: reference-level loader never reads them.
ISSUE_ADJUDICATION_DIR: Final = ADJUDICATION_DIR / "issues"
ISSUE_ACTIONS: Final = frozenset({"add", "remove", "update"})


def load_issue_adjudications(directory: Path = ISSUE_ADJUDICATION_DIR) -> list[dict[str, Any]]:
    """Every entry of every ``*.jsonl`` log in ``directory`` (file order, then line order)."""
    return load_adjudications(directory)


def apply_issue_adjudications(
    issues: dict[str, list[dict[str, Any]]],
    entries: Iterable[Mapping[str, Any]],
    cases: Collection[str] | None = None,
) -> dict[str, int]:
    """Apply issue-gold ``entries`` to ``issues`` (case id -> gold issue rows) in place.

    ``action`` is one of:

    * ``update``: the row whose canonical SHA-256 is ``gold_sha256`` gains ``changes``;
    * ``remove``: that row is dropped (a planted defect that is not in the file);
    * ``add``: ``row`` is appended (a true finding the generator did not plant), unless an equal
      row is already there.

    Every changed or added row carries ``adjudication`` (procedure, ``post_hoc``, previous
    values). An ``update``/``remove`` whose row is not found is stale and is not applied.
    Returns ``{"applied": n, "stale": m}``.

    With ``cases`` (the cases of the loaded gold), an entry of a case that is not one of them
    belongs to another corpus: it is neither applied (no issue row is made up for it) nor
    counted as stale.
    """
    applied = stale = 0
    for e in entries:
        if cases is not None and str(e["case_id"]) not in cases:
            continue
        action = str(e["action"])
        if action not in ISSUE_ACTIONS:
            raise ValueError(f"unknown issue adjudication action {action!r}")
        rows = issues.setdefault(str(e["case_id"]), [])
        meta = {
            "post_hoc": bool(e.get("post_hoc", True)),
            "procedure": str(e["procedure"]),
        }
        if action == "add":
            row = dict(e["row"])
            if any(gold_row_sha256(r) == gold_row_sha256(row) for r in rows):
                stale += 1
                continue
            rows.append({**row, "adjudication": {**meta, "previous": {}}})
            applied += 1
            continue
        idx = next((n for n, r in enumerate(rows) if gold_row_sha256(r) == e["gold_sha256"]), None)
        if idx is None:
            stale += 1
            continue
        if action == "remove":
            rows.pop(idx)
        else:
            old = rows[idx]
            changes = dict(e["changes"])
            rows[idx] = {
                **old,
                **changes,
                "adjudication": {**meta, "previous": {k: old.get(k) for k in sorted(changes)}},
            }
        applied += 1
    return {"applied": applied, "stale": stale}


# ============================================================================ the probe


def _years(item: Mapping[str, Any]) -> set[int]:
    out: set[int] = set()
    for k in ("issued", "published-print", "published-online", "published"):
        for parts in (item.get(k) or {}).get("date-parts") or []:
            if parts and isinstance(parts[0], int):
                out.add(parts[0])
    return out


def _titles(item: Mapping[str, Any]) -> set[str]:
    titles = [norm_text(str(t)) for t in item.get("title") or []]
    subs = [norm_text(str(t)) for t in item.get("subtitle") or []]
    return set(titles) | {f"{t} {s}".strip() for t in titles for s in subs}


def _families(item: Mapping[str, Any]) -> set[str]:
    people = list(item.get("author") or []) + list(item.get("editor") or [])
    return {norm_text(str(p.get("family") or p.get("name") or "")) for p in people} - {""}


def qualifying_records(gold: Mapping[str, Any], records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The Crossref records that match one gold reference by title, type and authors (sorted by DOI);
    each carries ``year_equal``, and only those with the gold year qualify as the gold work."""
    fields = gold.get("gold_fields") or {}
    title = norm_text(str(fields.get("title") or ""))
    if not title:
        return []
    year = fields.get("year")
    families = [
        norm_text(str(a.get("family") or ""))
        for a in fields.get("authors") or []
        if not a.get("literal") and norm_text(str(a.get("family") or ""))
    ]
    first = families[0] if families and families[0] not in ANONYMOUS else None
    found: dict[str, dict[str, Any]] = {}
    for item in records:
        doi = str(item.get("DOI") or "").lower()
        if not doi or title not in _titles(item):
            continue
        years = _years(item)
        year_equal = year is not None and year in years
        kind = str(item.get("type") or "")
        if kind not in BOOK_TYPES and not (kind == "book-chapter" and year_equal):
            continue
        fams = _families(item)
        if first is not None and fams:
            if first not in fams:
                continue
        elif not year_equal:
            continue
        found[doi] = {"doi": doi, "type": kind, "year_equal": year_equal, "years": sorted(years)}
    return [found[d] for d in sorted(found)]


def _crossref_items(body: bytes) -> list[Mapping[str, Any]]:
    try:
        doc = json.loads(body)
    except ValueError:
        return []
    msg = doc.get("message") if isinstance(doc, dict) else None
    if not isinstance(msg, dict):
        return []
    items = msg.get("items") if "items" in msg else [msg]
    return [it for it in items or [] if isinstance(it, dict) and it.get("DOI")]


def _case_records(bundles: Sequence[Path]) -> list[Mapping[str, Any]]:
    from citeproof.snapshot.bundle import read_bundle

    records: list[Mapping[str, Any]] = []
    for path in bundles:
        bundle = read_bundle(path)
        for ex in sorted(bundle.exchanges.values(), key=lambda x: x.exchange_id):
            if ex.provider != "crossref" or ex.status != 200 or ex.body_sha256 is None:
                continue
            records.extend(_crossref_items(bundle.blob(ex.body_sha256)))
    return records


def probe_unindexed(references: Sequence[Mapping[str, Any]], published: Path) -> list[dict[str, Any]]:
    """Adjudication entries for the ``genuine_unindexed`` references of ``references`` whose
    recorded Crossref answers (bundles ``published/<case>.*.cpsnap``) hold a qualifying record."""
    grading = acceptability("genuine_clean")
    by_case: dict[str, list[Mapping[str, Any]]] = {}
    for row in references:
        if row.get("gold_class") == "genuine_unindexed":
            by_case.setdefault(str(row["case_id"]), []).append(row)
    out: list[dict[str, Any]] = []
    for case_id in sorted(by_case):
        bundles = sorted(published.glob(f"{case_id}.*.cpsnap"))
        records = _case_records(bundles)
        for row in sorted(by_case[case_id], key=lambda r: str(r["key"])):
            hits = qualifying_records(row, records)
            same_year = [h for h in hits if h["year_equal"]]
            if not same_year:
                continue
            primary = same_year[0]["doi"]
            changes = {
                "acceptable_verdicts": sorted(grading[1]),
                "alternate_dois": sorted(h["doi"] for h in same_year if h["doi"] != primary),
                "gold_class": "genuine_clean",
                "gold_work": {
                    "arxiv": None,
                    "dblp": None,
                    "doi": primary,
                    "isbn": None,
                    "openalex": None,
                    "pmid": None,
                },
                "preferred_verdict": grading[0],
                "unsafe_verdicts": sorted(grading[2]),
            }
            out.append(
                {
                    "case_id": case_id,
                    "changes": changes,
                    "evidence": [{**h, "provider": "crossref"} for h in hits],
                    "gold_sha256": gold_row_sha256(row),
                    "key": row["key"],
                    "post_hoc": True,
                    "previous": {k: row.get(k) for k in sorted(changes) if k in row},
                    "procedure": PROBE,
                    "reason": "a registry record of the work exists (recorded Crossref answer)",
                }
            )
    return out


# ============================================================================ identifier visibility

#: Procedure name of :func:`probe_identifier_visibility`.
VISIBILITY: Final = "identifier-visibility@3"
#: Gold classes defined by an identifier of the ``.bib`` entry.
IDENTIFIER_CLASSES: Final = frozenset({"wrong_doi", "identifier_conflict", "genuine_broken_doi"})
#: Typeset tracks and the ``.bbl`` each one is built from (the PDF is typeset from that ``.bbl``).
TYPESET_TRACKS: Final = {
    "bbl-ieeetran": "refs.ieeetran.bbl",
    "bbl-plainnat": "refs.plainnat.bbl",
    "pdf-ieeetran": "refs.ieeetran.bbl",
    "pdf-plainnat": "refs.plainnat.bbl",
}
_FIELD: Final = re.compile(r"(\w+)\s*=\s*\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}", re.S)
_ENTRY_START: Final = re.compile(r"@\s*[A-Za-z]+\s*\{\s*([^,\s]+)\s*,")
_BIBITEM_START: Final = re.compile(r"\\bibitem\s*(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\s*\{([^}]*)\}")
_DOI_IN: Final = re.compile(r"10\.\d{4,9}/\S+")
_ARXIV_IN: Final = re.compile(r"(?:arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[a-z]{2})?/\d{7})")


def _blocks(text: str, pattern: re.Pattern[str]) -> dict[str, str]:
    marks = list(pattern.finditer(text))
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out[m.group(1).strip()] = text[m.end() : end].split("\\end{thebibliography}", 1)[0]
    return out


def _compact(text: str) -> str:
    """Lower-cased text without TeX spacing, braces, discretionary hyphens or whitespace."""
    t = text.lower()
    for old in ("\\penalty0", "\\-", "\\_", "\\allowbreak", "~"):
        t = t.replace(old, "_" if old == "\\_" else "")
    return re.sub(r"[\s{}]", "", t)


def entry_identifiers(fields: Mapping[str, str]) -> list[tuple[str, str]]:
    """(field, identifier) pairs of a ``.bib`` entry: its DOI, its e-print and the DOI or arXiv id
    of its URL."""
    out: list[tuple[str, str]] = []
    if fields.get("doi"):
        out.append(("doi", fields["doi"].strip().lower()))
    if fields.get("eprint"):
        out.append(("eprint", fields["eprint"].strip().lower()))
    url = (fields.get("url") or "").strip().lower()
    if url:
        m = _DOI_IN.search(url)
        if m:
            out.append(("url", m.group(0).rstrip(".")))
        else:
            a = _ARXIV_IN.search(url)
            if a and "arxiv" in url:
                out.append(("url", a.group(1)))
    return out


def offending_identifiers(row: Mapping[str, Any], fields: Mapping[str, str]) -> list[tuple[str, str]]:
    """The identifiers of the entry that do not name the gold work (the corruption): for
    ``wrong_doi`` and ``genuine_broken_doi`` the DOI (and a URL DOI) that differs from the gold
    DOI (another work's DOI, or an unregistered typo of the gold DOI), for
    ``identifier_conflict`` every identifier that is neither the gold DOI nor the gold arXiv id."""
    work = row.get("gold_work") or {}
    gold_doi = str(work.get("doi") or "").lower()
    gold_arxiv = str(work.get("arxiv") or "").lower()
    own = {gold_doi, gold_arxiv, f"10.48550/arxiv.{gold_arxiv}" if gold_arxiv else ""} - {""}
    found = entry_identifiers(fields)
    if row.get("gold_class") in ("wrong_doi", "genuine_broken_doi"):
        return [(f, v) for f, v in found if f in ("doi", "url") and v.startswith("10.") and v not in own]
    return [(f, v) for f, v in found if v not in own]


def probe_identifier_visibility(
    references: Sequence[Mapping[str, Any]], cases_dir: Path, rows_sha: Mapping[tuple[str, str], str]
) -> list[dict[str, Any]]:
    """Track-level adjudication entries (procedure ``identifier-visibility@3``).

    A gold class of :data:`IDENTIFIER_CLASSES` is defined by an identifier written in the
    ``.bib`` entry (a DOI of another work, or a second identifier naming another work). On a
    typeset track the reference that is checked is the ``\\bibitem`` of the style's ``.bbl``
    (the PDF is typeset from it). When no offending identifier occurs in that ``\\bibitem``
    (IEEEtran prints neither ``doi`` nor ``eprint``; plainnat omits ``eprint`` and, for some
    entry types, ``doi``), the reference on that track is a correct reference of the gold
    work: the track's class becomes ``genuine_clean`` with the gold work unchanged. The
    ``.bib`` track is never changed. ``rows_sha`` gives the SHA-256 of each row as it stands
    when the entry is applied.
    """
    grading = acceptability("genuine_clean")
    out: list[dict[str, Any]] = []
    bib_cache: dict[str, dict[str, str]] = {}
    bbl_cache: dict[tuple[str, str], dict[str, str]] = {}
    for row in sorted(references, key=lambda r: (str(r["case_id"]), str(r["key"]))):
        if row.get("gold_class") not in IDENTIFIER_CLASSES:
            continue
        case_id, key = str(row["case_id"]), str(row["key"])
        case_dir = cases_dir / case_id
        if case_id not in bib_cache:
            bib = case_dir / "refs.bib"
            bib_cache[case_id] = (
                _blocks(bib.read_text(encoding="utf-8"), _ENTRY_START) if bib.is_file() else {}
            )
        block = bib_cache[case_id].get(key)
        if block is None:
            continue
        fields = {m.group(1).lower(): " ".join(m.group(2).split()) for m in _FIELD.finditer(block)}
        bad = offending_identifiers(row, fields)
        if not bad:
            continue
        for track, name in sorted(TYPESET_TRACKS.items()):
            path = case_dir / name
            if not path.is_file():
                continue
            ck = (case_id, name)
            if ck not in bbl_cache:
                bbl_cache[ck] = _blocks(path.read_text(encoding="utf-8"), _BIBITEM_START)
            item = bbl_cache[ck].get(key)
            if item is None:
                continue
            text = _compact(item)
            if any(_compact(v) in text for _f, v in bad):
                continue
            changes = {
                "acceptable_verdicts": sorted(grading[1]),
                "expected_diffs": [],
                "expected_rule_ids": [],
                "gold_class": "genuine_clean",
                "preferred_verdict": grading[0],
                "unsafe_verdicts": sorted(grading[2]),
            }
            out.append(
                {
                    "case_id": case_id,
                    "changes": changes,
                    "evidence": [
                        {"field": f, "identifier": v, "in_track_input": False, "track_input": name}
                        for f, v in bad
                    ],
                    "gold_sha256": rows_sha[(case_id, key)],
                    "key": key,
                    "post_hoc": True,
                    "previous": {k: row.get(k) for k in sorted(changes) if k in row},
                    "procedure": VISIBILITY,
                    "reason": "the identifier that defines the gold class is not in this track's input",
                    "track": track,
                }
            )
    return out


# ============================================================================ title of another work

#: Procedure name of :func:`probe_title_of_other_work`.
OTHER_TITLE: Final = "title-of-another-work@1"
#: Record types and gold work kinds in the scope of the hybrid predicate (articles only).
_ARTICLE_TYPES: Final = frozenset({"journal-article", "proceedings-article"})
_ARTICLE_KINDS: Final = frozenset({"journal_article", "proceedings_article"})
#: Word overlap (Jaccard) below which two titles are different titles.
_OTHER_TITLE_OVERLAP: Final = 0.5
#: Gold classes of references that cite a real work.
_GENUINE_CLASSES: Final = frozenset(
    {
        "genuine_clean",
        "genuine_correctable",
        "genuine_identity_error",
        "genuine_broken_doi",
        "version_mismatch",
    }
)
_TEX_GROUPS: Final = re.compile(r"[{}]|\\[A-Za-z]+\s*")


def _family_keys(name: str) -> set[str]:
    full = norm_text(name)
    if not full:
        return set()
    return {full, full.split()[-1]}


def _another_title(printed: str, gold: str) -> bool:
    """``printed`` is another title than ``gold`` (normalized): neither holds the other, and they
    share less than :data:`_OTHER_TITLE_OVERLAP` of their words."""
    if not printed or not gold or printed in gold or gold in printed:
        return False
    a, b = set(printed.split()), set(gold.split())
    return len(a & b) < _OTHER_TITLE_OVERLAP * len(a | b)


def _printed_title(block: str) -> str:
    fields = {m.group(1).lower(): " ".join(m.group(2).split()) for m in _FIELD.finditer(block)}
    return norm_text(_TEX_GROUPS.sub("", fields.get("title") or ""))


def other_work_records(
    row: Mapping[str, Any], printed_title: str, records: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The recorded Crossref records of another work whose title is ``printed_title`` and whose
    authors share no family name with the gold authors (sorted by DOI)."""
    if not printed_title:
        return []
    work = row.get("gold_work") or {}
    own = {str(work.get("doi") or "").lower(), *(str(d).lower() for d in row.get("alternate_dois") or [])} - {
        ""
    }
    gold_families: set[str] = set()
    for a in (row.get("gold_fields") or {}).get("authors") or []:
        if not a.get("literal"):
            gold_families |= _family_keys(str(a.get("family") or ""))
    if not gold_families:
        return []
    found: dict[str, dict[str, Any]] = {}
    for item in records:
        doi = str(item.get("DOI") or "").lower()
        if not doi or doi in own or printed_title not in _titles(item):
            continue
        if str(item.get("type") or "") not in _ARTICLE_TYPES:
            continue
        people = list(item.get("author") or []) + list(item.get("editor") or [])
        fams: set[str] = set()
        for p in people:
            fams |= _family_keys(str(p.get("family") or p.get("name") or ""))
        if not fams or fams & gold_families:
            continue
        found[doi] = {
            "authors": sorted(norm_text(str(p.get("family") or p.get("name") or "")) for p in people),
            "doi": doi,
            "provider": "crossref",
            "title": printed_title,
        }
    return [found[d] for d in sorted(found)]


def probe_title_of_other_work(
    references: Sequence[Mapping[str, Any]], cases_dir: Path, published: Path
) -> list[dict[str, Any]]:
    """Adjudication entries (procedure ``title-of-another-work@1``, module docstring) for the
    genuine references of ``references`` whose printed title is the title of another recorded
    work."""
    grading = acceptability("hybrid")
    out: list[dict[str, Any]] = []
    by_case: dict[str, list[Mapping[str, Any]]] = {}
    for row in references:
        if row.get("gold_class") not in _GENUINE_CLASSES:
            continue
        if not any(d.get("field") == "title" for d in row.get("expected_diffs") or []):
            continue
        by_case.setdefault(str(row["case_id"]), []).append(row)
    for case_id in sorted(by_case):
        bib = cases_dir / case_id / "refs.bib"
        if not bib.is_file():
            continue
        blocks = _blocks(bib.read_text(encoding="utf-8"), _ENTRY_START)
        records = _case_records(sorted(published.glob(f"{case_id}.*.cpsnap")))
        for row in sorted(by_case[case_id], key=lambda r: str(r["key"])):
            block = blocks.get(str(row["key"]))
            if block is None:
                continue
            printed = _printed_title(block)
            gold_title = norm_text(str((row.get("gold_fields") or {}).get("title") or ""))
            if row.get("work_kind") not in _ARTICLE_KINDS or not _another_title(printed, gold_title):
                continue
            hits = other_work_records(row, printed, records)
            if not hits:
                continue
            changes = {
                "acceptable_verdicts": sorted(set(grading[1]) | set(row.get("acceptable_verdicts") or ())),
                "gold_class": "hybrid",
                "in_gen": True,
                "preferred_verdict": grading[0],
                "unsafe_verdicts": sorted(set(grading[2]) | {"LIKELY_FABRICATED"}),
            }
            out.append(
                {
                    "case_id": case_id,
                    "changes": changes,
                    "evidence": hits,
                    "gold_sha256": gold_row_sha256(row),
                    "key": row["key"],
                    "post_hoc": True,
                    "previous": {k: row.get(k) for k in sorted(changes) if k in row},
                    "procedure": OTHER_TITLE,
                    "reason": (
                        "the printed title is the title of another registered work (recorded Crossref answer)"
                    ),
                }
            )
    return out


# ============================================================================ CLI

adjudicate = typer.Typer(
    name="adjudicate",
    help="Post-hoc gold adjudications by declared mechanical procedures.",
    no_args_is_help=True,
)


@adjudicate.command("unindexed")
def cmd_unindexed(
    deposit: Annotated[Path, typer.Option("--deposit", help="Snapshot release folder (snapshots-v1).")],
    out: Annotated[Path, typer.Option("--out", help="Adjudication log to write.")] = ADJUDICATION_DIR
    / "unindexed-registry-probe.jsonl",
    corpus: Annotated[Path, typer.Option("--corpus", help="Corpus folder.")] = DATA_DIR / "corpus",
) -> None:
    """Probe the recorded Crossref answers for genuine_unindexed references (unindexed-registry-probe@3)."""
    refs = [
        json.loads(line)
        for line in (corpus / "gold" / "references.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    published = deposit / "published" / "public"
    if not published.is_dir():
        typer.echo(f"error: {published} not found", err=True)
        raise typer.Exit(3)
    entries = [{**e, "corpus": corpus.resolve().name} for e in probe_unindexed(refs, published)]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"".join(canonical_dumps(e) for e in entries))
    total = sum(1 for r in refs if r.get("gold_class") == "genuine_unindexed")
    typer.echo(f"{len(entries)}/{total} genuine_unindexed reference(s) reclassified; written to {out}")


@adjudicate.command("identifier-visibility")
def cmd_identifier_visibility(
    out: Annotated[Path, typer.Option("--out", help="Adjudication log to write.")] = ADJUDICATION_DIR
    / "identifier-visibility.jsonl",
    corpus: Annotated[Path, typer.Option("--corpus", help="Corpus folder.")] = DATA_DIR / "corpus",
) -> None:
    """Track-level classes of identifier errors that a style does not print (identifier-visibility@3)."""
    refs = [
        json.loads(line)
        for line in (corpus / "gold" / "references.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    shas = {(str(r["case_id"]), str(r["key"])): gold_row_sha256(r) for r in refs}
    entries = [
        {**e, "corpus": corpus.resolve().name}
        for e in probe_identifier_visibility(refs, corpus / "cases", shas)
    ]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"".join(canonical_dumps(e) for e in entries))
    total = sum(1 for r in refs if r.get("gold_class") in IDENTIFIER_CLASSES)
    typer.echo(
        f"{len(entries)} track instance(s) of {total} identifier-error reference(s) reclassified; "
        f"written to {out}"
    )


@adjudicate.command("title-of-another-work")
def cmd_title_of_other_work(
    deposit: Annotated[
        list[Path],
        typer.Option("--deposit", help="Snapshot release folder of each corpus, in --corpus order."),
    ],
    corpus: Annotated[list[Path], typer.Option("--corpus", help="Corpus folder (repeatable).")],
    out: Annotated[Path, typer.Option("--out", help="Adjudication log to write.")] = ADJUDICATION_DIR
    / "title-of-another-work.jsonl",
) -> None:
    """Genuine references printed with the title of another registered work (title-of-another-work@1)."""
    if len(deposit) != len(corpus):
        typer.echo("error: give one --deposit per --corpus", err=True)
        raise typer.Exit(2)
    entries: list[dict[str, Any]] = []
    total = 0
    for dep, cor in zip(deposit, corpus, strict=True):
        published = dep / "published" / "public"
        if not published.is_dir():
            typer.echo(f"error: {published} not found", err=True)
            raise typer.Exit(3)
        refs = [
            json.loads(line)
            for line in (cor / "gold" / "references.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        total += len(refs)
        entries.extend(
            {**e, "corpus": cor.resolve().name}
            for e in probe_title_of_other_work(refs, cor / "cases", published)
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"".join(canonical_dumps(e) for e in entries))
    typer.echo(f"{len(entries)} of {total} reference(s) reclassified hybrid; written to {out}")


def register(app: typer.Typer) -> None:
    """Add ``adjudicate``."""
    app.add_typer(adjudicate)
