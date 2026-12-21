"""Field correction accuracy and entry integrity (EVALUATION.md section 6.6).

The unit is the (reference, field) pair. ``D(r)`` is every proposed ``FieldDiff`` of the
reference, whatever its mode. A diff is *correct* when its ``after`` value equals the gold
value under the field's gold equality:

========== ===================================================================================
title      strict text normalization
author     same sequence of (ASCII-folded family name, first initial); a gold list truncated
           with ``and others`` is compared on its length
year       integer equality
pages      same first and last page after dash normalization
container  normalized equality, or every token an abbreviation (prefix) of the gold token in
           order, ignoring ``of``, ``the``, ``and``, ``for``, ``in``, ``on``, ``&``
doi        normalized equality
others     normalized equality
========== ===================================================================================

Metrics: correction recall (required fields corrected; overall and given a correct link),
correction precision (correct diffs over diffs on fields that have a gold value and are not
``expected = none``; removing a DOI that is not an identifier of the gold work counts as correct
for precision only), the harmful correction rate (a field that was not corrupted and equalled
the gold value changed to a non-gold value), incorrect autofixes and wrong-work substitutions
(diffs on references linked to another work). Fields whose gold value is unknown are excluded
and counted.

**Entry integrity** compares each corrected bibliography (``bib-corrected`` export) with its
input: the same entries with the same keys in the same order, balanced braces, untouched
entries byte-identical and, in edited entries, every field other than the autofixed ones
byte-identical.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from citeproof_bench.score.common import (
    MetricRow,
    author_key,
    count_row,
    norm_doi,
    norm_text,
    parse_names,
    ratio_row,
    strip_value,
)
from citeproof_bench.score.items import ScoredRef

__all__ = ["correction_rows", "diff_correct", "entry_integrity", "removes_wrong_doi", "split_entries"]

#: Diff field -> gold field.
FIELD_MAP: Final[dict[str, str]] = {
    "title": "title",
    "author": "authors",
    "year": "year",
    "journal": "container",
    "booktitle": "container",
    "volume": "volume",
    "number": "issue",
    "pages": "pages",
    "doi": "doi",
    "@type": "entry_type",
}
#: Gold expected_diffs field -> diff fields.
EXPECTED_MAP: Final[dict[str, tuple[str, ...]]] = {
    "title": ("title",),
    "author": ("author",),
    "year": ("year",),
    "container": ("journal", "booktitle"),
    "volume": ("volume",),
    "issue": ("number",),
    "pages": ("pages",),
    "doi": ("doi",),
    "entry_type": ("@type",),
    "publisher": ("publisher",),
}
_STOP: Final = frozenset({"of", "the", "and", "for", "in", "on", "&"})


def _pages(text: str) -> tuple[str, str]:
    """First and last page; an abbreviated end page is read in full (``438-45`` is 438-445,
    ``1330-3`` is 1330-1333: the printed end page keeps only the digits that differ)."""
    t = re.sub(r"\s*(--|\u2013|\u2014|-)\s*", "-", text.strip())
    first, _, last = t.partition("-")
    first, last = first.strip().lower(), (last.strip().lower() or first.strip().lower())
    if first.isdigit() and last.isdigit() and len(last) < len(first):
        last = first[: len(first) - len(last)] + last
    return first, last


def _container_equal(after: str, gold: str) -> bool:
    a, g = norm_text(after), norm_text(gold)
    if a == g:
        return True
    at = [t for t in a.split() if t not in _STOP]
    gt = [t for t in g.split() if t not in _STOP]
    if not at or len(at) != len(gt):
        return False
    return all(y.startswith(x) for x, y in zip(at, gt, strict=True))


def diff_correct(field: str, after: str | None, gold_fields: Mapping[str, Any]) -> bool | None:
    """True/False when the gold value of ``field`` is known; ``None`` when it is not."""
    gname = FIELD_MAP.get(field)
    if gname is None:
        return None
    gold = gold_fields.get(gname)
    if gname == "authors":
        if not gold:
            return None
        if after is None:
            return False
        got = [author_key(f, g) for f, g in parse_names(after)]
        want = [author_key(str(a["family"]), str(a.get("initials") or "")) for a in gold]
        if gold_fields.get("authors_truncated"):
            return got[: len(want)] == want
        return got == want
    if gold is None or gold == "":
        return None
    if after is None:
        return False
    value = strip_value(after) or ""
    if gname == "year":
        m = re.search(r"\d{4}", value)
        return m is not None and int(m.group(0)) == int(gold)
    if gname == "pages":
        return _pages(value) == _pages(str(gold))
    if gname == "container":
        return _container_equal(value, str(gold))
    if gname == "doi":
        return norm_doi(value) == norm_doi(str(gold))
    if gname == "entry_type":
        return value.strip().lower().lstrip("@") == str(gold).lower()
    return norm_text(value) == norm_text(str(gold))


def removes_wrong_doi(diff: Mapping[str, Any], gold: Mapping[str, Any]) -> bool:
    """A diff that removes a DOI which is not an identifier of the gold work (``doi remove`` on a
    reference whose DOI names another work). It states nothing false, so correction precision
    counts it as correct; it never counts as correcting a required field (recall needs the gold
    DOI itself)."""
    if str(diff.get("field")) != "doi" or diff.get("after") is not None:
        return False
    before = norm_doi(diff.get("before"))
    gold_doi = norm_doi((gold.get("gold_fields") or {}).get("doi")) or norm_doi(
        (gold.get("gold_work") or {}).get("doi")
    )
    if before is None or gold_doi is None:
        return False
    alternates = {norm_doi(str(d)) for d in gold.get("alternate_dois") or ()}
    return before != gold_doi and before not in alternates


def _expected(it: ScoredRef) -> dict[str, str]:
    """diff field -> expected flag, from the gold ``expected_diffs``."""
    out: dict[str, str] = {}
    for d in it.gold.get("expected_diffs") or []:
        for f in EXPECTED_MAP.get(str(d["field"]), (str(d["field"]),)):
            out[f] = str(d["expected"])
    return out


def in_scope(it: ScoredRef) -> bool:
    """C items, W-VERSION items and G items with organic (REAL) differences."""
    g = it.gold
    return (
        g["suite"] == "C" or g.get("generator_type") == "W-VERSION" or "REAL" in (g.get("corruptions") or [])
    )


def correction_rows(
    suite: str,
    split: str,
    variant: str,
    strata: Sequence[tuple[str, Any]],
    items: Sequence[ScoredRef],
    diffs_by_record: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
) -> tuple[list[MetricRow], list[dict[str, Any]]]:
    """Correction metrics per stratum, and the per-reference correction facts (for
    ``outcomes.csv``)."""
    rows: list[MetricRow] = []
    facts: list[dict[str, Any]] = []
    for it in items:
        if it.record_id is None:
            continue
        diffs = diffs_by_record.get((it.partition_id, it.record_id), ())
        exp = _expected(it)
        judged = [
            (d, diff_correct(str(d["field"]), d.get("after"), it.gold.get("gold_fields") or {}))
            for d in diffs
        ]
        facts.append(
            {
                "diffs_correct": sum(1 for _, ok in judged if ok),
                "diffs_total": len(judged),
                "item": it,
                "judged": judged,
                "expected": exp,
            }
        )
    for name, pred in strata:
        sel = [f for f in facts if pred(f["item"])]
        scope = [f for f in sel if in_scope(f["item"])]
        if scope:
            req_all = req_ok_all = req_link = req_ok_link = 0
            cp_num = cp_den = harmful = unknown = total = 0
            for f in scope:
                it = f["item"]
                corrected_fields = {str(d["field"]) for d, ok in f["judged"] if ok}
                for field, flag in f["expected"].items():
                    if flag != "required":
                        continue
                    req_all += 1
                    hit = field in corrected_fields
                    req_ok_all += hit
                    if it.link_strict:
                        req_link += 1
                        req_ok_link += hit
                for d, ok in f["judged"]:
                    total += 1
                    fld = str(d["field"])
                    if ok is None:
                        unknown += 1
                        continue
                    if f["expected"].get(fld) == "none":
                        continue
                    cp_den += 1
                    cp_num += bool(ok) or removes_wrong_doi(d, it.gold)
                    if fld not in f["expected"] and not ok:
                        before_ok = diff_correct(fld, d.get("before"), it.gold.get("gold_fields") or {})
                        harmful += bool(before_ok)
            rows.append(
                ratio_row(
                    suite,
                    split,
                    name,
                    variant,
                    "correction_recall_given_link",
                    req_ok_link,
                    req_link,
                    unit="field",
                )
            )
            rows.append(
                ratio_row(
                    suite, split, name, variant, "correction_recall_all", req_ok_all, req_all, unit="field"
                )
            )
            rows.append(
                ratio_row(suite, split, name, variant, "correction_precision", cp_num, cp_den, unit="diff")
            )
            rows.append(
                ratio_row(suite, split, name, variant, "harmful_correction_rate", harmful, total, unit="diff")
            )
            rows.append(count_row(suite, split, name, variant, "diffs_without_gold_value", unknown))
        gen = [f for f in sel if f["item"].in_gen()]
        if gen:
            bad_auto = 0
            wrong_work = 0
            harmful_all = total_all = 0
            for f in gen:
                it = f["item"]
                for d, ok in f["judged"]:
                    total_all += 1
                    if d.get("mode") == "autofix" and ok is False:
                        bad_auto += 1
                    if ok is False and str(d["field"]) not in f["expected"]:
                        harmful_all += bool(
                            diff_correct(str(d["field"]), d.get("before"), it.gold.get("gold_fields") or {})
                        )
                if it.link and not it.link_lenient and it.link_decidable and f["judged"]:
                    wrong_work += sum(
                        1 for d, _ in f["judged"] if d.get("basis") in ("identifier_lookup", "search_match")
                    )
            rows.append(count_row(suite, split, name, variant, "incorrect_autofix_count", bad_auto))
            rows.append(count_row(suite, split, name, variant, "wrong_work_substitutions", wrong_work))
            rows.append(
                ratio_row(
                    suite,
                    split,
                    name,
                    variant,
                    "harmful_correction_rate_genuine",
                    harmful_all,
                    total_all,
                    unit="diff",
                )
            )
    return rows, facts


# ============================================================================ entry integrity

_ENTRY: Final = re.compile(r"(?m)^[ \t]*@([A-Za-z]+)\s*([({])\s*([^,\s]*)\s*,")


def split_entries(text: str) -> list[tuple[str, str, str]]:
    """(entry type lower-cased, key, full entry text) of every entry, in file order. An entry
    ends at its balanced closing delimiter; ``@string``/``@comment``/``@preamble`` are skipped."""
    out: list[tuple[str, str, str]] = []
    for m in _ENTRY.finditer(text):
        kind = m.group(1).lower()
        if kind in ("string", "comment", "preamble"):
            continue
        start = m.end(2) - 1
        end = None
        depth = 0
        if m.group(2) == "{":
            for i in range(start, len(text)):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        end = i + 1
                        break
        else:
            for i in range(start + 1, len(text)):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                elif text[i] == ")" and depth == 0:
                    end = i + 1
                    break
        out.append((kind, m.group(3), text[m.start() : end] if end is not None else text[m.start() :]))
    return out


_FIELD: Final = re.compile(r"(?m)^\s*([A-Za-z][\w:.+-]*)\s*=")


def _fields(entry: str) -> dict[str, str]:
    """Field name (lower case) -> raw text of the field line(s)."""
    marks = [(m.start(), m.group(1).lower()) for m in _FIELD.finditer(entry)]
    out: dict[str, str] = {}
    for n, (start, name) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(entry)
        out[name] = entry[start:end].rstrip().rstrip("}").rstrip()
    return out


def entry_integrity(original: str, corrected: str, autofixed: Mapping[str, set[str]]) -> dict[str, int]:
    """Violation counts of one corrected bibliography (see the module docstring).

    ``autofixed`` maps a citation key to the fields an autofix diff may change."""
    a = split_entries(original)
    b = split_entries(corrected)
    v = {
        "entries": len(a),
        "missing_or_reordered": 0,
        "unbalanced": 0,
        "changed_untouched": 0,
        "changed_other_field": 0,
    }
    if [(k, key) for k, key, _ in a] != [(k, key) for k, key, _ in b]:
        akeys = [key for _, key, _ in a]
        bkeys = [key for _, key, _ in b]
        v["missing_or_reordered"] = max(1, len(set(akeys) ^ set(bkeys)))
        return v
    for (_, key, ta), (_, _, tb) in zip(a, b, strict=True):
        # Only an entry the write left unbalanced counts; a malformed input entry kept as is
        # (the syntax suite has some) is byte preservation, not a violation.
        if tb.count("{") != tb.count("}") and ta.count("{") == ta.count("}"):
            v["unbalanced"] += 1
        if ta == tb:
            continue
        allowed = {f.lstrip("@") for f in autofixed.get(key, set())}
        if not allowed:
            v["changed_untouched"] += 1
            continue
        fa, fb = _fields(ta), _fields(tb)
        for name in sorted(set(fa) | set(fb)):
            if name in allowed:
                continue
            if fa.get(name) != fb.get(name):
                v["changed_other_field"] += 1
    return v


def integrity_for_partition(
    input_bib: Path, corrected_bib: Path, corrections: Sequence[Mapping[str, Any]]
) -> dict[str, int] | None:
    if not input_bib.is_file() or not corrected_bib.is_file():
        return None
    autofixed: dict[str, set[str]] = {}
    for d in corrections:
        if d.get("mode") == "autofix" and d.get("key"):
            field = str(d["field"])
            autofixed.setdefault(str(d["key"]), set()).add("type" if field == "@type" else field)
    return entry_integrity(
        input_bib.read_text(encoding="utf-8", errors="replace"),
        corrected_bib.read_text(encoding="utf-8", errors="replace"),
        autofixed,
    )
