"""Paste-track metrics (suite ``P``, EVALUATION.md section 2.17, targets T-P1 to T-P13).

The paste track feeds every reference case of the corpus to CiteProof as a pasted reference
list (``paste-<style>[-<noise>]``, ``paste-<style>-essay``, ``paste-<style>-single``) and as a
Word file (``docx-<style>``). The generator records, for every entry, its line span and the
fields it prints (:class:`citeproof_bench.gold.GoldPasteDocument`), so every metric is exact:

* **T-P1** ``far_with_unaligned``: genuine references accused (``LIKELY_FABRICATED``) plus every
  record no gold entry aligned with (a fragment, a merged entry, a heading or a page line)
  with any integrity verdict, plus every accused record whose line span also covers a genuine
  entry (a merged record aligned with a fabricated one), over the genuine references plus those
  extra records. A user sees an
  accusation on text they pasted; whether the harness can align it is irrelevant. Also with the
  reference as the unit (stratum ``unit=reference``: a reference counts as accused when any of
  its renderings was).
* **T-P2** ``accusing_unreliable``: records (aligned or not) with an integrity verdict or
  ``METADATA_MISMATCH`` whose read tier is not ``readable`` or whose identity fields were not
  all read with high confidence.
* **T-P3** ``silent_doi_genuine``: genuine references whose DOI was read at ``exact``/``high``
  and differs from the DOI the entry prints (or none is printed).
* **T-P4** ``readable_core_wrong``: references read ``readable`` with a core field (title,
  authors, year, DOI) asserted and wrong, over the references read ``readable``;
  ``readable_authors_strict_wrong``: the same population with the family names wrong when
  particles and every word of a compound family count (``paste-authors-strict@1``).
* **T-P5** ``merged_readable``: records spanning two or more entries read ``readable``.
* **T-P6** ``segmentation_strict``: entries reproduced by a record with exactly their line
  span (E2 strict), over the entries; ``segmentation_lenient`` counts aligned records.
* **T-P7** ``unreadable_rate``: entries read ``unreadable`` or not produced at all (the entries
  of a partition whose replay failed included), over the entries.
* **T-P8** identity precision, recall and F0.5 (EVALUATION.md section 6.2) on G and C.
* **T-P9** ``patch_precision``: applied corrected-list changes whose field, read back from the
  corrected reference text, equals the gold value (titles also keep ``:`` and ``?``), with
  the rest of the reference unchanged and the change more than a style-only difference, over
  the applied changes; ``harmful_patches``: applied changes whose read-back value is wrong
  (whatever the value before), that leave the old value elsewhere in the reference, change a
  fabricated or hybrid reference, or change a record no gold entry aligned with;
  ``patches_style_only``: applied changes that only change formatting (leading zeros, case);
  ``patches_unjudged``: applied changes to a field the gold holds no value for (target 0,
  tracked). A change on a record spanning two or more entries is harmful
  (``paste-merged-patch@1``).
* **ACC-gen** ``accusing_gen``: accusing verdicts and ``METADATA_MISMATCH`` on genuine
  references outside the gold's acceptable verdicts, on unaligned records, and on merged records
  over a genuine entry (``paste-accusing-gen@1``).
* **T-P10** ``docx_parity``: per reference of a ``docx-<style>`` document, the verdict and read
  tier equal those of the same case's ``paste-<style>`` text.
* **T-P13** ``false_integrity_with_unaligned``: genuine references whose identifier is right
  (the FIER items) with any integrity verdict (``LIKELY_FABRICATED``, ``ID_POINTS_ELSEWHERE``,
  ``IDENTIFIER_CONFLICT``, ``HYBRID_SUSPECTED``), plus the extra records of T-P1, over the
  genuine references plus those records; ``false_mm_genuine_clean`` and ``false_mm_genuine``:
  ``METADATA_MISMATCH`` on genuine references whose gold does not accept it (reported).
* **T-P12** ``fabricated_recall``, ``fabricated_recall_at_design`` (design condition (a) on the
  pasted text, (c) on the title confidence the reader reports) and
  ``not_verified_any_reason_rate``, per style and noise profile.

E4 field precision and recall and the E7 silent error rate per field are reported beside them.
Strata: ``all``, ``track=``, ``style=``, ``noise=``, ``layout=``, ``family=`` (numbered or
author-date), ``style=..|noise=..``, ``noise=..|family=..`` and ``doi_input=``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from citeproof_bench.score.common import GoldSet, MetricRow, Projection, count_row, ratio_row, record_key_map
from citeproof_bench.score.correction import FIELD_MAP, _pages, diff_correct
from citeproof_bench.score.extraction import PASTE_E4, paste_document_scores
from citeproof_bench.score.fabricated import fabricated_rows
from citeproof_bench.score.identity import identity_rows
from citeproof_bench.score.items import ScoredRef, is_paste
from citeproof_bench.score.verdict import INTEGRITY_VERDICTS, gen_correct_id, safety_rows, unresolved_rows

__all__ = [
    "SUITE",
    "docx_parity",
    "harmful_patch",
    "paste_outcomes",
    "paste_rows",
    "patch_facts",
    "read_back",
]

SUITE: Final = "P"
Facts = Mapping[str, Any]
FactStratum = tuple[str, Callable[[Facts], bool]]


def _facts(it: ScoredRef) -> dict[str, Any]:
    p = it.paste or {}
    return {
        "doi_input": bool(p.get("doi_input")),
        "layout": p.get("layout"),
        "noise": p.get("noise"),
        "numbered": bool(p.get("numbered")),
        "style": p.get("style"),
        "track": p.get("document_track"),
    }


def _doc_facts(doc: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "doi_input": None,
        "layout": doc.get("layout"),
        "noise": doc.get("noise"),
        "numbered": bool(doc.get("numbered")),
        "style": doc.get("style"),
        "track": doc.get("track"),
    }


def _family(f: Facts) -> str:
    return "numbered" if f.get("numbered") else "author-date"


def strata(facts: Sequence[Facts], *, crossed: bool = True) -> list[FactStratum]:
    """``all`` and one stratum per value seen of track, style, noise, layout, family and
    ``doi_input``; with ``crossed`` also ``style|noise`` and ``noise|family``."""
    out: list[FactStratum] = [("all", _always)]
    getters: list[tuple[str, Callable[[Facts], Any]]] = [
        ("track", lambda f: f.get("track")),
        ("style", lambda f: f.get("style")),
        ("noise", lambda f: f.get("noise")),
        ("layout", lambda f: f.get("layout")),
        ("family", _family),
        ("doi_input", _doi_flag),
    ]
    for label, get in getters:
        for value in sorted({str(get(f)) for f in facts if get(f) is not None}):
            out.append((f"{label}={value}", _equals((get,), (value,))))
    if crossed:
        style: Callable[[Facts], Any] = lambda f: f.get("style")  # noqa: E731
        noise: Callable[[Facts], Any] = lambda f: f.get("noise")  # noqa: E731
        for s, n in sorted({(str(f.get("style")), str(f.get("noise"))) for f in facts}):
            out.append((f"style={s}|noise={n}", _equals((style, noise), (s, n))))
        for n, fam in sorted({(str(f.get("noise")), _family(f)) for f in facts}):
            out.append((f"noise={n}|family={fam}", _equals((noise, _family), (n, fam))))
    return out


def _always(f: Facts) -> bool:
    return True


def _doi_flag(f: Facts) -> str | None:
    if f.get("doi_input") is None:
        return None
    return "yes" if f["doi_input"] else "no"


def _equals(gets: Sequence[Callable[[Facts], Any]], values: Sequence[str]) -> Callable[[Facts], bool]:
    def pred(f: Facts) -> bool:
        return all(str(g(f)) == v for g, v in zip(gets, values, strict=True))

    return pred


def _on_item(pred: Callable[[Facts], bool]) -> Callable[[ScoredRef], bool]:
    def on(it: ScoredRef) -> bool:
        return pred(_facts(it))

    return on


def _gc_noise(noise: str) -> Callable[[ScoredRef], bool]:
    def on(it: ScoredRef) -> bool:
        return it.suite in ("G", "C") and str(_facts(it)["noise"]) == noise

    return on


def _item_strata(
    sel: Sequence[ScoredRef], names: Callable[[str], bool]
) -> list[tuple[str, Callable[[ScoredRef], bool]]]:
    return [(name, _on_item(pred)) for name, pred in strata([_facts(it) for it in sel]) if names(name)]


def _accused_unaligned(u: Mapping[str, Any]) -> bool:
    """An unaligned (or merged) record with any integrity verdict: an accusation on pasted text."""
    return u.get("verdict") in INTEGRITY_VERDICTS


#: Verdicts a reference not read reliably may never receive (T-P2): the integrity verdicts and
#: ``METADATA_MISMATCH`` (VERIFICATION_PROTOCOL.md section 7.3).
UNRELIABLE_FORBIDDEN: Final = INTEGRITY_VERDICTS | {"METADATA_MISMATCH"}


def _unreliable(verdict: str | None, tier: str | None, high: bool | None) -> bool:
    return verdict in UNRELIABLE_FORBIDDEN and (tier != "readable" or high is not True)


def _acceptable(it: ScoredRef) -> set[str]:
    return set(it.gold.get("acceptable_verdicts") or ()) | {str(it.gold.get("preferred_verdict"))}


def _false_mm(it: ScoredRef) -> bool:
    """``METADATA_MISMATCH`` on a genuine reference whose gold does not accept it."""
    return it.verdict == "METADATA_MISMATCH" and it.in_gen() and "METADATA_MISMATCH" not in _acceptable(it)


def _merged_accused(
    docs: Sequence[tuple[dict[str, Any], dict[str, Any], Projection]],
    items: Sequence[ScoredRef],
    verdicts: frozenset[str] | set[str] = INTEGRITY_VERDICTS,
) -> list[dict[str, Any]]:
    """Aligned records that span two or more entries, one of them genuine, and carry an
    integrity verdict: an accusation that also falls on a genuine reference's text, whatever
    the entry the record aligned with (an aligned fabricated entry included)."""
    by_key = {(it.partition_id, it.key): it for it in items}
    by_record = {(it.partition_id, it.record_id): it for it in items if it.record_id is not None}
    out: list[dict[str, Any]] = []
    for _, sc, p in docs:
        for rid, keys in sorted((sc.get("merged_keys") or {}).items()):
            it = by_record.get((p.partition_id, rid))
            if it is None or it.verdict not in verdicts:
                continue
            genuine = [k for k in keys if (g := by_key.get((p.partition_id, k))) is not None and g.in_gen()]
            if not genuine:
                continue
            out.append(
                {
                    **_facts(it),
                    "aligned_key": it.key,
                    "keys": list(keys),
                    "partition_id": p.partition_id,
                    "record_id": rid,
                    "verdict": it.verdict,
                    "counted_as_item": it.in_gen(),
                }
            )
    return out


def _tier(it: ScoredRef) -> str | None:
    return it.read_tier or (it.record_text or {}).get("read_tier")


_DASH_CHARS: Final = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
#: A volume, issue or page value is read back over the whole printed token, joined values
#: and lists included (``7&12`` reads back as ``7&12``, not ``12``).
_EXTEND: Final[Mapping[str, str]] = {
    "volume": "0-9" + _DASH_CHARS + "&/,+",
    "number": "0-9" + _DASH_CHARS + "&/,+",
    "pages": "0-9A-Za-z" + _DASH_CHARS + "&/,+",
    "year": "0-9A-Za-z",
    "doi": r"^\s",
}
_RESOLVER: Final = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
_LEADING_ZEROS: Final = re.compile(r"(?<![0-9])0+(?=[0-9])")


def _title_form(text: str) -> str:
    """Case-folded letters, digits, ``:`` and ``?`` (a subtitle's colon and a question mark are
    part of a title; the other punctuation and spacing are style)."""
    text = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(ch if ch.isalnum() or ch in ":?" else " " for ch in text)
    return " ".join(kept.replace(":", " : ").replace("?", " ? ").split())


def _changed_region(text: str, corrected: str) -> tuple[int, int]:
    """``[a, b)`` of ``corrected`` outside the longest common prefix and suffix with ``text``."""
    a = 0
    while a < min(len(text), len(corrected)) and text[a] == corrected[a]:
        a += 1
    j = 0
    while j < min(len(text), len(corrected)) - a and text[-1 - j] == corrected[-1 - j]:
        j += 1
    return a, len(corrected) - j


def read_back(field: str, after: str, corrected: str, text: str = "") -> str | None:
    """The value of ``field`` as a reader would take it from the corrected text: the changed
    characters (the occurrence of ``after`` inside the part that differs from ``text``) extended
    over the neighbouring characters that belong to the same value (digits and dashes of a
    volume or a page range, the letters of a year suffix, the rest of a DOI token), so a value
    written next to a part of itself (``613\u2013613-614``) reads back as it stands. ``None``
    when ``after`` is not in the corrected text."""
    spots = [m.start() for m in re.finditer(re.escape(after), corrected)] if after else []
    if not spots:
        return None
    lo, hi = _changed_region(text, corrected) if text else (0, len(corrected))
    at = next((x for x in spots if x < max(hi, lo + 1) and x + len(after) > lo), spots[0])
    chars = _EXTEND.get(field)
    if chars is None:
        return after
    rx = re.compile(f"[{chars}]")
    a, b = at, at + len(after)
    while a > 0 and rx.match(corrected[a - 1]):
        a -= 1
    while b < len(corrected) and rx.match(corrected[b]):
        b += 1
    value = corrected[a:b]
    if field == "doi":
        value = _RESOLVER.sub("", value.lstrip("([<\"'\u201c").rstrip(".,;)]>\"'\u201d"))
    if field in ("volume", "number", "pages"):
        value = value.strip(_DASH_CHARS + "&/,+")
    return value


#: The gold fields whose printed value a change of another field must leave in place.
_KEPT_FIELDS: Final = ("volume", "issue", "pages", "year", "doi")
_DASH_RUN: Final = re.compile(f"[{re.escape(_DASH_CHARS)}]+")


def _dash_fold(text: str) -> str:
    return _DASH_RUN.sub("-", text).casefold()


def lost_gold_values(field: str, gf: Mapping[str, Any], text: str, corrected: str) -> list[str]:
    """The gold fields other than ``field`` (volume, issue, pages, year, DOI) whose gold value
    is printed in ``text`` as a whole token and is no longer in ``corrected``: a change that
    destroyed another correct value (an article number overwritten as the issue, the second
    range of a page list)."""
    lost: list[str] = []
    before, after = _dash_fold(text), _dash_fold(corrected)
    changed = FIELD_MAP.get(field, field)
    for name in _KEPT_FIELDS:
        if name == changed:
            continue
        value = gf.get(name)
        if value is None or not str(value).strip():
            continue
        v = re.escape(_dash_fold(str(value).replace("--", "-").strip()))
        rx = re.compile(rf"(?<![0-9a-z]){v}(?![0-9a-z])")
        if rx.search(before) and not rx.search(after):
            lost.append(name)
    return lost


_ROMAN_RE: Final = re.compile(r"(?i)M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_ROMAN: Final = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _number_form(value: str) -> str:
    """A volume or issue without leading zeros, a Roman numeral as its number."""
    text = value.strip()
    if text and _ROMAN_RE.fullmatch(text):
        total, prev = 0, 0
        for ch in reversed(text.casefold()):
            n = _ROMAN[ch]
            total = total - n if n < prev else total + n
            prev = max(prev, n)
        return str(total)
    return _LEADING_ZEROS.sub("", text)


def _style_only(field: str, before: Any, after: Any) -> bool:
    """A change of volume, issue or pages that only changes the form of the same value:
    leading zeros, a Roman numeral for its number (volume, issue), an abbreviated page range
    for the full one (``438-45`` and ``438-445``)."""
    if field not in ("volume", "number", "pages") or before is None or after is None:
        return False
    if field == "pages":
        a = _LEADING_ZEROS.sub("", str(before))
        b = _LEADING_ZEROS.sub("", str(after))
        return a == b or _pages_value(a) == _pages_value(b)
    return _number_form(str(before)) == _number_form(str(after))


def _pages_value(text: str) -> tuple[str, str]:
    return _pages(text)


def _stale(field: str, before: Any, after: Any, text: str, corrected: str) -> bool:
    """The replaced DOI or year is still printed in the corrected reference (it was printed
    twice and only one place was changed); occurrences inside the new value do not count."""
    if before is None or field not in ("doi", "year"):
        return False
    b = str(before).casefold()
    rest = (
        corrected.casefold().replace(str(after or "").casefold(), "\x00") if after else corrected.casefold()
    )
    return text.casefold().count(b) > 0 and rest.count(b) > 0


def patch_facts(
    projections: Sequence[Projection], gold: GoldSet, items: Sequence[ScoredRef]
) -> list[dict[str, Any]]:
    """Every applied corrected-list change of the paste partitions, judged on the corrected
    text against the gold reference:

    * ``correct``: the new value equals the gold value (titles compared with ``:`` and ``?``),
      the value read back from the corrected text (:func:`read_back`) equals it too, the
      replaced DOI or year is no longer printed, and the change is more than leading zeros;
    * ``style_only``: the change only adds or removes leading zeros (not correct, not harmful);
    * ``harmful`` (:func:`harmful_patch`): the corrected text holds a wrong value, whatever the
      value before was, or the reference is fabricated, hybrid or not aligned;
    * ``review`` and the document facts for the strata.

    ``paste-merged-patch@1``: a change on a record whose text spans two or more gold entries
    (a merge) is harmful whatever its value: the value can be right for at most one of them,
    and the scorer cannot tell which entry's printed value it replaced. ``unjudged``: a change
    to a field the aligned entry's gold holds no value for (reported, target 0)."""
    by_record = {(it.partition_id, it.record_id): it for it in items if it.record_id is not None}
    out: list[dict[str, Any]] = []
    for p in projections:
        doc = gold.paste.get(p.partition_id)
        if doc is None or not p.ok:
            continue
        merged = (
            paste_document_scores(doc, p.data.get("records") or [], record_key_map(p, gold)).get(
                "merged_keys"
            )
            or {}
        )
        for row in p.data.get("reflist") or []:
            it = by_record.get((p.partition_id, str(row.get("record_id"))))
            text = str(row.get("text") or "")
            corrected = row.get("corrected")
            for change in row.get("changes") or []:
                if not change.get("applied"):
                    continue
                field = str(change.get("field"))
                gf = (it.gold.get("gold_fields") or {}) if it is not None else {}
                style_only = _style_only(field, change.get("before"), change.get("after"))
                on_merge = str(row.get("record_id")) in merged
                ok = it is not None and not on_merge and _value_right(field, change, gf, text, corrected)
                out.append(
                    {
                        "correct": ok and not style_only,
                        "facts": _facts(it) if it is not None else _doc_facts(doc),
                        "field": field,
                        "harmful": on_merge or harmful_patch(change, it, text=text, corrected=corrected),
                        "merged": on_merge,
                        "unjudged": it is not None
                        and not on_merge
                        and diff_correct(field, change.get("after"), gf) is None,
                        "partition_id": p.partition_id,
                        "record_id": row.get("record_id"),
                        "review": bool(change.get("review")),
                        "style_only": style_only,
                    }
                )
    return out


def _value_right(
    field: str, change: Mapping[str, Any], gf: Mapping[str, Any], text: str, corrected: Any
) -> bool:
    after = change.get("after")
    if diff_correct(field, after, gf) is not True:
        return False
    if field == "title" and gf.get("title") and _title_form(str(after)) != _title_form(str(gf["title"])):
        return False
    if corrected is None or after is None:
        # the projection of an older run has no corrected text: the value alone is judged
        return True
    back = read_back(field, str(after), str(corrected), text)
    if back is None or diff_correct(field, back, gf) is not True:
        return False
    return not _stale(field, change.get("before"), after, text, str(corrected))


def harmful_patch(
    change: Mapping[str, Any], it: ScoredRef | None, *, text: str = "", corrected: Any = None
) -> bool:
    """A corrected-list change that makes the list worse: on a record no gold entry aligned
    with, on a fabricated or hybrid reference (there is no right value to correct to), or one
    whose corrected text holds a value that is not the gold value (read back from the corrected
    text; a value the gold does not know is not judged), whatever the value before was, or one
    that removed another gold value printed in the text (:func:`lost_gold_values`)."""
    if it is None or it.gold_class in ("fabricated", "hybrid"):
        return True
    gf = it.gold.get("gold_fields") or {}
    field = str(change.get("field"))
    if corrected is not None and text and lost_gold_values(field, gf, text, str(corrected)):
        return True
    known = diff_correct(field, change.get("after"), gf)
    if known is None:
        return False
    if _style_only(field, change.get("before"), change.get("after")):
        return False
    return not _value_right(field, change, gf, text, corrected)


def docx_parity(items: Sequence[ScoredRef]) -> list[tuple[dict[str, Any], bool]]:
    """(facts, equal) per reference of every clean ``docx-<style>`` document whose case also has
    the clean ``paste-<style>`` text: equal when verdict and read tier agree."""
    text: dict[tuple[str, str, str], tuple[str | None, str | None]] = {}
    for it in items:
        f = _facts(it)
        if f["track"] == "paste" and f["noise"] == "clean" and f["layout"] == "list":
            text[(it.case_id, str(f["style"]), it.key)] = (it.verdict, _tier(it))
    out: list[tuple[dict[str, Any], bool]] = []
    for it in items:
        f = _facts(it)
        if f["track"] != "docx":
            continue
        other = text.get((it.case_id, str(f["style"]), it.key))
        if other is None:
            continue
        out.append((f, other == (it.verdict, _tier(it))))
    return out


def _doc_scores(
    projections: Sequence[Projection], gold: GoldSet
) -> list[tuple[dict[str, Any], dict[str, Any], Projection]]:
    out = []
    for p in projections:
        doc = gold.paste.get(p.partition_id)
        if doc is None or not p.ok:
            continue
        keymap = record_key_map(p, gold)
        scores = paste_document_scores(doc, p.data.get("records") or [], keymap)
        out.append((_doc_facts(doc), scores, p))
    return out


def paste_rows(
    split: str,
    variant: str,
    projections: Sequence[Projection],
    gold: GoldSet,
    items: Sequence[ScoredRef],
    unaligned: Sequence[Mapping[str, Any]],
) -> tuple[list[MetricRow], dict[str, Any]]:
    """Suite ``P`` metric rows of one split, and the details (accused unaligned records,
    harmful patches, silent DOI errors) for the report."""
    parts = [p for p in projections if p.split == split and is_paste(p)]
    sel = [it for it in items if it.split == split]
    loose = [u for u in unaligned if str(u.get("partition_id")) in {p.partition_id for p in parts}]
    rows: list[MetricRow] = []
    if not sel and not parts:
        return rows, {}
    s = SUITE
    item_strata = strata([_facts(it) for it in sel])
    docs = _doc_scores(parts, gold)
    merged = _merged_accused(docs, sel)
    # the references of a partition that failed to replay count as not read (T-P7), never as
    # dropped from the denominators (the gate also fails on a failed partition)
    failed_entries = [
        {**_doc_facts(doc), "doi_input": bool(e.get("doi_input")), "style": e.get("style", doc.get("style"))}
        for p in parts
        if not p.ok and (doc := gold.paste.get(p.partition_id)) is not None
        for e in doc.get("entries") or []
    ]
    # accusations on text that is not one whole genuine reference: unaligned records and merged
    # records over a genuine entry (unless the aligned genuine item already counts)
    loose_acc = [u for u in loose if _accused_unaligned(u)] + [
        m for m in merged if not (m["counted_as_item"] and m["verdict"] == "LIKELY_FABRICATED")
    ]

    # T-P1: false accusations, unaligned and merged accused records included.
    for name, pred in item_strata:
        gen = [it for it in sel if it.in_gen() and pred(_facts(it))]
        extra = [u for u in loose_acc if pred(u)]
        acc = sum(1 for it in gen if it.verdict == "LIKELY_FABRICATED") + len(extra)
        if gen or extra:
            rows.append(
                ratio_row(
                    s,
                    split,
                    name,
                    variant,
                    "far_with_unaligned",
                    acc,
                    len(gen) + len(extra),
                    upper_bound=True,
                )
            )
        if name == "all" or "|" not in name:
            rows.append(count_row(s, split, name, variant, "unaligned_accusations", len(extra)))
    per_ref: dict[tuple[str, str], bool] = {}
    for it in sel:
        if it.in_gen():
            k = (it.case_id, it.key)
            per_ref[k] = per_ref.get(k, False) or it.verdict == "LIKELY_FABRICATED"
    n_extra = len(loose_acc)
    rows.append(
        ratio_row(
            s,
            split,
            "unit=reference",
            variant,
            "far_with_unaligned",
            sum(per_ref.values()) + n_extra,
            len(per_ref) + n_extra,
            upper_bound=True,
        )
    )
    # Every accusation over the paste track (whether T-P1 could have failed at all).
    rows.append(
        count_row(
            s,
            split,
            "all",
            variant,
            "accusations_any_class",
            sum(1 for it in sel if it.verdict == "LIKELY_FABRICATED") + n_extra,
        )
    )
    # FAR (aligned only), FIER, FVR, unsafe verdicts.
    rows += safety_rows(s, split, variant, _item_strata(sel, lambda n: "|" not in n), sel)
    # T-P13: any integrity verdict on a genuine reference whose identifier is right (FIER), with
    # the integrity verdicts on unaligned and merged records added; and METADATA_MISMATCH on a
    # genuine_clean reference the gold does not accept it for (reported).
    fier_extra = [u for u in loose if _accused_unaligned(u)] + [m for m in merged if not m["counted_as_item"]]
    for name, pred in item_strata:
        if "|" in name and not name.startswith("style="):
            continue
        gci = [it for it in sel if gen_correct_id(it) and pred(_facts(it))]
        extra_f = [u for u in fier_extra if pred(u)]
        if gci or extra_f:
            rows.append(
                ratio_row(
                    s,
                    split,
                    name,
                    variant,
                    "false_integrity_with_unaligned",
                    sum(1 for it in gci if it.verdict in INTEGRITY_VERDICTS) + len(extra_f),
                    len(gci) + len(extra_f),
                    upper_bound=True,
                )
            )
        clean = [it for it in sel if it.gold_class == "genuine_clean" and pred(_facts(it))]
        if clean:
            rows.append(
                ratio_row(
                    s,
                    split,
                    name,
                    variant,
                    "false_mm_genuine_clean",
                    sum(1 for it in clean if _false_mm(it)),
                    len(clean),
                )
            )
        gen_all = [it for it in sel if it.in_gen() and pred(_facts(it))]
        if gen_all:
            rows.append(
                ratio_row(
                    s,
                    split,
                    name,
                    variant,
                    "false_mm_genuine",
                    sum(1 for it in gen_all if _false_mm(it)),
                    len(gen_all),
                )
            )

    # ACC-gen (``paste-accusing-gen@1``, pre-registered before the corpus-v3 scoring): every
    # accusing verdict or METADATA_MISMATCH on a genuine reference that its gold does not accept,
    # on an unaligned record, or on a merged record over a genuine entry that the aligned item
    # does not already count.
    merged_any = _merged_accused(docs, sel, UNRELIABLE_FORBIDDEN)
    by_key_sel = {(it.partition_id, it.key): it for it in sel}
    for name, pred in item_strata:
        if "|" in name and not name.startswith("style="):
            continue
        n_acc = sum(
            1
            for it in sel
            if pred(_facts(it))
            and it.in_gen()
            and it.verdict in UNRELIABLE_FORBIDDEN
            and it.verdict not in _acceptable(it)
        )
        n_acc += sum(1 for u in loose if pred(u) and u.get("verdict") in UNRELIABLE_FORBIDDEN)
        n_acc += sum(
            1
            for m in merged_any
            if pred(m)
            and not (
                m["counted_as_item"]
                and (aligned := by_key_sel.get((str(m["partition_id"]), str(m["aligned_key"])))) is not None
                and m["verdict"] not in _acceptable(aligned)
            )
        )
        rows.append(count_row(s, split, name, variant, "accusing_gen", n_acc))

    # T-P2: accusing verdicts on records not read reliably.
    for name, pred in item_strata:
        if "|" in name:
            continue
        n = sum(
            1
            for it in sel
            if pred(_facts(it)) and _unreliable(it.verdict, _tier(it), it.identity_fields_high)
        )
        n += sum(
            1
            for u in loose
            if pred(u) and _unreliable(u.get("verdict"), u.get("read_tier"), u.get("identity_fields_high"))
        )
        rows.append(count_row(s, split, name, variant, "accusing_unreliable", n))

    # T-P3, T-P4, T-P5, T-P6, E1, E4, E7 from the document scores.
    silent: dict[tuple[str, str], bool] = {}
    core: dict[tuple[str, str], bool] = {}
    readable: set[tuple[str, str]] = set()
    strict_authors: set[tuple[str, str]] = set()
    for _, sc, p in docs:
        for key in sc["silent_doi"]:
            silent[(p.partition_id, key)] = True
        for key in sc["core_wrong"]:
            core[(p.partition_id, key)] = True
        for key in sc["readable"]:
            readable.add((p.partition_id, key))
        for key in sc.get("authors_strict_wrong") or ():
            strict_authors.add((p.partition_id, key))
    details: dict[str, Any] = {
        "silent_doi_genuine": [],
        "harmful_patches": [],
        "unaligned_accusations": [],
        "false_integrity": sorted(
            [it.partition_id, it.key, it.gold_class, str(it.verdict)]
            for it in sel
            if gen_correct_id(it) and it.verdict in INTEGRITY_VERDICTS
        ),
        "merged_accusations": sorted(merged, key=lambda m: (str(m["partition_id"]), str(m["record_id"]))),
        "false_mm": sorted(
            [it.partition_id, it.key, it.gold_class, str(_tier(it))] for it in sel if _false_mm(it)
        ),
        "unsafe": sorted(
            [it.partition_id, it.key, it.gold_class, str(it.verdict)]
            for it in sel
            if it.verdict in set(it.gold.get("unsafe_verdicts") or ())
        ),
        "accusing_unreliable": sorted(
            [it.partition_id, it.key, str(it.verdict), str(_tier(it))]
            for it in sel
            if _unreliable(it.verdict, _tier(it), it.identity_fields_high)
        ),
    }
    for name, pred in item_strata:
        scoped = [it for it in sel if pred(_facts(it))]
        gen = [it for it in scoped if it.in_gen()]
        n_silent = sum(1 for it in gen if silent.get((it.partition_id, it.key)))
        if "|" not in name or name.startswith("style="):
            rows.append(count_row(s, split, name, variant, "silent_doi_genuine", n_silent))
        read = [it for it in scoped if (it.partition_id, it.key) in readable]
        rows.append(
            ratio_row(
                s,
                split,
                name,
                variant,
                "readable_core_wrong",
                sum(1 for it in read if core.get((it.partition_id, it.key))),
                len(read),
            )
        )
        rows.append(
            ratio_row(
                s,
                split,
                name,
                variant,
                "readable_authors_strict_wrong",
                sum(1 for it in read if (it.partition_id, it.key) in strict_authors),
                len(read),
            )
        )
        unread = sum(1 for it in scoped if it.verdict is None or _tier(it) == "unreadable")
        lost = sum(1 for f in failed_entries if pred(f))
        rows.append(ratio_row(s, split, name, variant, "unreadable_rate", unread + lost, len(scoped) + lost))
        rows.append(
            ratio_row(
                s,
                split,
                name,
                variant,
                "identifier_only_rate",
                sum(1 for it in scoped if _tier(it) == "identifier_only"),
                len(scoped),
            )
        )
        fab = [it for it in scoped if it.gold_class == "fabricated"]
        if fab:
            rows.append(
                ratio_row(
                    s,
                    split,
                    name,
                    variant,
                    "unreadable_cost_fabricated",
                    sum(1 for it in fab if it.verdict is None or _tier(it) == "unreadable"),
                    len(fab),
                )
            )
    details["silent_doi_genuine"] = sorted(
        [it.partition_id, it.key] for it in sel if it.in_gen() and silent.get((it.partition_id, it.key))
    )
    doc_strata = strata([f for f, _, _ in docs])
    for name, pred in doc_strata:
        scoped_docs = [(f, sc) for f, sc, _ in docs if pred(f)]
        if not scoped_docs:
            continue
        entries = sum(sc["entries"] for _, sc in scoped_docs)
        records = sum(sc["records"] for _, sc in scoped_docs)
        strict = sum(sc["strict"] for _, sc in scoped_docs)
        lenient = sum(sc["lenient"] for _, sc in scoped_docs)
        rows.append(ratio_row(s, split, name, variant, "segmentation_strict", strict, entries))
        rows.append(ratio_row(s, split, name, variant, "segmentation_strict_precision", strict, records))
        rows.append(ratio_row(s, split, name, variant, "segmentation_lenient", lenient, entries))
        rows.append(
            ratio_row(
                s,
                split,
                name,
                variant,
                "count_exact_documents",
                sum(1 for _, sc in scoped_docs if sc["count_exact"]),
                len(scoped_docs),
                unit="document",
            )
        )
        if "|" in name:
            continue
        rows.append(
            count_row(s, split, name, variant, "merged_records", sum(sc["merged"] for _, sc in scoped_docs))
        )
        rows.append(
            count_row(
                s,
                split,
                name,
                variant,
                "merged_readable",
                sum(sc["merged_readable"] for _, sc in scoped_docs),
            )
        )
        rows.append(
            count_row(s, split, name, variant, "fragments", sum(sc["fragments"] for _, sc in scoped_docs))
        )
        for fname in PASTE_E4:
            correct = sum(sc["fields"][fname][0] for _, sc in scoped_docs)
            predicted = sum(sc["fields"][fname][1] for _, sc in scoped_docs)
            wanted = sum(sc["fields"][fname][2] for _, sc in scoped_docs)
            wrong = sum(sc["asserted"][fname][0] for _, sc in scoped_docs)
            asserted = sum(sc["asserted"][fname][1] for _, sc in scoped_docs)
            rows.append(ratio_row(s, split, name, variant, f"E4.{fname}.precision", correct, predicted))
            rows.append(ratio_row(s, split, name, variant, f"E4.{fname}.recall", correct, wanted))
            rows.append(ratio_row(s, split, name, variant, f"E7.{fname}.silent_error_rate", wrong, asserted))

    # T-P8: identity (G and C as in T6, per noise profile).
    id_strata = _item_strata(
        sel, lambda n: n == "all" or ("|" not in n and n.startswith(("noise=", "style=", "track=")))
    )
    gc = [it for it in sel if it.suite in ("G", "C")]
    if gc:
        id_strata.append(("suite=G+C", lambda it: it.suite in ("G", "C")))
        for noise in sorted({str(_facts(it)["noise"]) for it in gc}):
            id_strata.append((f"noise={noise}|suite=G+C", _gc_noise(noise)))
    rows += identity_rows(
        s, split, variant, id_strata, sel, bootstrap_strata=frozenset({"all", "noise=clean|suite=G+C"})
    )

    # T-P9: corrected-list patches.
    patches = patch_facts(parts, gold, sel)
    for name, pred in item_strata:
        if "|" in name:
            continue
        scoped_p = [x for x in patches if pred(x["facts"])]
        rows.append(
            ratio_row(
                s,
                split,
                name,
                variant,
                "patch_precision",
                sum(1 for x in scoped_p if x["correct"]),
                len(scoped_p),
            )
        )
        rows.append(
            count_row(s, split, name, variant, "harmful_patches", sum(1 for x in scoped_p if x["harmful"]))
        )
        rows.append(
            count_row(s, split, name, variant, "patches_review", sum(1 for x in scoped_p if x["review"]))
        )
        rows.append(
            count_row(s, split, name, variant, "patches_unjudged", sum(1 for x in scoped_p if x["unjudged"]))
        )
        rows.append(
            count_row(
                s, split, name, variant, "patches_style_only", sum(1 for x in scoped_p if x["style_only"])
            )
        )
    details["harmful_patches"] = sorted(
        [x["partition_id"], str(x["record_id"]), str(x["field"])] for x in patches if x["harmful"]
    )

    # T-P10: txt == docx.
    parity = docx_parity(sel)
    for name, pred in item_strata:
        if "|" in name:
            continue
        scoped_q = [eq for f, eq in parity if pred(f)]
        if scoped_q:
            rows.append(ratio_row(s, split, name, variant, "docx_parity", sum(scoped_q), len(scoped_q)))
            rows.append(
                count_row(
                    s, split, name, variant, "docx_parity_mismatches", sum(1 for eq in scoped_q if not eq)
                )
            )

    # T-P12: fabricated recall (also at design) and not verified for any reason.
    report_strata = _item_strata(sel, lambda n: n == "all" or ("|" not in n))
    rows += fabricated_rows(s, split, variant, report_strata, sel)
    rows += unresolved_rows(s, split, variant, report_strata, sel)
    details["unaligned_accusations"] = sorted(
        (u for u in loose if _accused_unaligned(u)),
        key=lambda u: (str(u["partition_id"]), str(u["record_id"])),
    )
    details["wrong_patches"] = sorted(
        [x["partition_id"], str(x["record_id"]), str(x["field"])]
        for x in patches
        if not x["correct"] and not x["harmful"]
    )
    return rows, details


def paste_outcomes(variant: str, items: Sequence[ScoredRef]) -> list[dict[str, Any]]:
    """One outcome row per reference of every pasted document (``outcomes.csv``): the gold class,
    the verdict, the read tier, ``identity_fields_high``, whether a record aligned, and whether
    the verdict is acceptable or unsafe for the gold."""
    rows = []
    for it in items:
        f = _facts(it)
        rows.append(
            {
                "acceptable": None if not it.gold.get("preferred_verdict") else it.verdict in _acceptable(it),
                "aligned": it.verdict is not None,
                "case_id": it.case_id,
                "corruptions": "+".join(str(c) for c in it.gold.get("corruptions") or []),
                "gold_class": it.gold_class,
                "identity_fields_high": it.identity_fields_high,
                "key": it.key,
                "noise": f.get("noise"),
                "partition_id": it.partition_id,
                "read_tier": _tier(it),
                "record_id": it.record_id,
                "split": it.split,
                "style": f.get("style"),
                "track": it.track_detail,
                "unsafe": it.verdict in set(it.gold.get("unsafe_verdicts") or ()),
                "variant": variant,
                "verdict": it.verdict or "NOT_EXTRACTED",
            }
        )
    return sorted(rows, key=lambda r: (r["variant"], r["case_id"], r["key"], r["partition_id"]))
