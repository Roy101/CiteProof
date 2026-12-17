"""Issue-level detection: manuscript consistency and coverage (suite K), the syntax stratum
(``SYN`` files of suite C) and the shared issue matcher (EVALUATION.md section 6.10).

The unit is the gold issue (rule ids, logical key, discriminator). A predicted issue matches a
gold issue when its rule id is one of the gold's rule ids, its logical key equals the gold's
(or the gold leaves it unset) and its discriminator equals the gold's (or the gold leaves it
unset). A gold discriminator also matches a predicted issue whose key is that value (a cited
key in a comment is reported under that key). When the gold leaves both unset but its note
names an entry (``... in key:x``), an issue about that entry is preferred.

A duplicate-group issue (logical key ``group:key:a,key:b``) matches a gold issue on any member
key, and a document-level issue matches on the ``key:x`` names in its discriminator
(``misplaced:key:x`` of ``CP-STYLE-008``).

Each gold issue counts at most once in recall; a predicted issue may explain several gold
issues (a document-level ``CP-STYLE-008`` names two swapped entries), and several predicted
issues may be explained by one gold issue whose rule ids list them all (``CP-DUP-001`` and
``CP-DUP-004`` for one duplicate pair). ``P(rule)`` = predicted issues of that rule that match
an expected gold issue / predicted issues of that rule; ``R`` = matched gold / gold. Forbidden
gold items (controls) that match a predicted issue are false alarms.

The generators inject the listed perturbations only; an organic finding on an entry the
generator did not touch (for example an unprotected proper noun in a source title) has no gold
issue and counts against ``P``. The secondary ``issue_precision_perturbed_scope`` therefore
also reports precision over predicted issues on perturbed or control entries and
document-level issues only.

PDF-track issues are mapped to the gold keys through the alignment of extracted records to the
extraction gold (:func:`citeproof_bench.score.common.record_key_map`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from citeproof_bench.score.common import GoldSet, MetricRow, Projection, count_row, ratio_row, record_key_map

__all__ = ["IssueMatch", "consistency_rows", "match_issues", "normalized_issues", "syntax_rows"]

K_RULES: Final = frozenset(
    {
        "CP-COV-001",
        "CP-COV-002",
        "CP-CONS-001",
        "CP-CONS-002",
        "CP-CONS-003",
        "CP-CONS-004",
        "CP-DUP-001",
        "CP-DUP-002",
        "CP-DUP-003",
        "CP-DUP-004",
        "CP-STYLE-002",
    }
)
_NOTE_KEY: Final = re.compile(r"key:([^\s,;]+)")


def normalized_issues(p: Projection, gold: GoldSet) -> list[dict[str, Any]]:
    """The partition's issues with PDF logical keys replaced by gold keys where aligned."""
    keymap = record_key_map(p, gold) if p.track.startswith("pdf") else {}
    # the members of a duplicate group are named by their PDF logical keys: map those too
    lk_map = {
        str(r["logical_key"]): f"key:{keymap[str(r['record_id'])]}"
        for r in p.data.get("records") or []
        if r.get("logical_key") and str(r.get("record_id")) in keymap
    }
    # identical printed references share one PDF logical key; the duplicate group names each
    # printed member by its record, so a group key is mapped member by member through the records
    group_records: dict[tuple[str, ...], list[str]] = {}
    for grp in p.data.get("duplicate_groups") or []:
        pairs = [(str(lk_), str(rid)) for lk_, rid in grp.get("member_records") or []]
        lks = tuple(sorted(lk_ for lk_, _ in pairs))
        rids = [rid for _, rid in pairs]
        if pairs and all(lks) and all(r in keymap for r in rids):
            group_records.setdefault(lks, rids)
    out = []
    for i in p.data.get("issues") or []:
        row = dict(i)
        rid = i.get("record_id")
        lk = str(i.get("logical_key") or "")
        if keymap and lk.startswith("group:"):
            members = [m for m in lk.removeprefix("group:").split(",") if m]
            printed = group_records.get(tuple(sorted(members)))
            if printed is not None and len(set(members)) < len(members):
                row["logical_key"] = "group:" + ",".join(sorted(f"key:{keymap[r]}" for r in printed))
            else:
                row["logical_key"] = "group:" + ",".join(sorted(lk_map.get(m, m) for m in members))
        elif keymap and rid in keymap:
            row["logical_key"] = f"key:{keymap[rid]}"
            row["key"] = keymap[rid]
        out.append(row)
    return out


def _bare(lk: str | None) -> str | None:
    if lk is None:
        return None
    return lk.removeprefix("key:")


def _members(lk: str | None) -> set[str]:
    """Logical keys named by an issue's logical key (the members of a ``group:`` key)."""
    if not lk:
        return set()
    if lk.startswith("group:"):
        return {m for m in lk.removeprefix("group:").split(",") if m}
    return {lk}


def _named(i: Mapping[str, Any]) -> set[str]:
    """Logical keys an issue is about: its own (or its group's members) and the ``key:x`` names
    in its discriminator (a document-level ``CP-STYLE-008`` names the misplaced entry)."""
    out = _members(i.get("logical_key"))
    disc = str(i.get("discriminator") or "")
    out |= {f"key:{k}" for k in _NOTE_KEY.findall(disc)}
    if disc and ":" not in disc:
        out.add(f"key:{disc}")
    return out


def _matches(g: Mapping[str, Any], i: Mapping[str, Any]) -> bool:
    if i.get("rule_id") not in set(g["rule_ids"]):
        return False
    glk = g.get("logical_key")
    if glk is not None and glk not in _named(i):
        return False
    gd = g.get("discriminator")
    if gd is not None:
        cands = {
            str(i.get("discriminator") or ""),
            str(i.get("key") or ""),
            _bare(i.get("logical_key")) or "",
        }
        if gd not in cands:
            return False
    return True


def _prefers(g: Mapping[str, Any], i: Mapping[str, Any]) -> bool:
    note = g.get("note") or ""
    keys = set(_NOTE_KEY.findall(note))
    if not keys:
        return True
    named = {str(i.get("key") or ""), str(i.get("discriminator") or "")} | {_bare(m) or "" for m in _named(i)}
    return bool(keys & named)


class IssueMatch:
    """The result of matching one partition's gold issues with its predicted issues."""

    def __init__(
        self, golds: Sequence[Mapping[str, Any]], predicted: Sequence[Mapping[str, Any]], rules: Iterable[str]
    ):
        self.rules = frozenset(rules)
        self.predicted = [i for i in predicted if i.get("rule_id") in self.rules]
        self.golds = sorted(
            golds,
            key=lambda g: (
                str(g["code"]),
                str(g.get("logical_key") or ""),
                str(g.get("discriminator") or ""),
                str(g.get("note") or ""),
            ),
        )
        self.gold_hit: list[bool] = []
        self.pred_hit = [False] * len(self.predicted)
        scope: set[str] = set()
        for g in self.golds:
            cands = [n for n, i in enumerate(self.predicted) if _matches(g, i)]
            preferred = [n for n in cands if _prefers(g, self.predicted[n])]
            self.gold_hit.append(bool(cands))
            if g.get("logical_key"):
                scope.add(str(g["logical_key"]))
            scope |= {f"key:{k}" for k in _NOTE_KEY.findall(str(g.get("note") or ""))}
            if g.get("polarity", "expected") == "expected":
                for n in preferred or cands:
                    self.pred_hit[n] = True
        #: Whether a predicted issue is on a perturbed or control entry, or document-level.
        self.pred_in_scope = [
            self.pred_hit[n]
            or not _members(i.get("logical_key"))
            or bool(_members(i.get("logical_key")) & scope)
            or not str(i.get("logical_key") or "").startswith(("key:", "group:"))
            for n, i in enumerate(self.predicted)
        ]

    def expected(self) -> list[tuple[Mapping[str, Any], bool]]:
        return [
            (g, h) for g, h in zip(self.golds, self.gold_hit, strict=True) if g.get("polarity") == "expected"
        ]

    def forbidden(self) -> list[tuple[Mapping[str, Any], bool]]:
        return [
            (g, h) for g, h in zip(self.golds, self.gold_hit, strict=True) if g.get("polarity") == "forbidden"
        ]


def match_issues(
    golds: Sequence[Mapping[str, Any]], predicted: Sequence[Mapping[str, Any]], rules: Iterable[str]
) -> IssueMatch:
    return IssueMatch(golds, predicted, rules)


def _rows_from_matches(
    suite: str,
    split: str,
    variant: str,
    stratum_prefix: str,
    matches: Sequence[IssueMatch],
    rule_list: Iterable[str],
) -> list[MetricRow]:
    rows: list[MetricRow] = []
    pred_by_rule: dict[str, list[bool]] = {}
    scoped_by_rule: dict[str, list[bool]] = {}
    gold_by_group: dict[str, list[bool]] = {}
    gold_by_code: dict[str, list[bool]] = {}
    forbidden: dict[str, list[bool]] = {}
    for m in matches:
        for i, hit, in_scope in zip(m.predicted, m.pred_hit, m.pred_in_scope, strict=True):
            pred_by_rule.setdefault(str(i["rule_id"]), []).append(hit)
            if in_scope:
                scoped_by_rule.setdefault(str(i["rule_id"]), []).append(hit)
        for g, hit in m.expected():
            gold_by_group.setdefault("|".join(g["rule_ids"]), []).append(hit)
            gold_by_code.setdefault(str(g["code"]), []).append(hit)
        for g, hit in m.forbidden():
            forbidden.setdefault(str(g["code"]), []).append(hit)
    for rule in sorted(set(rule_list)):
        hits = pred_by_rule.get(rule, [])
        rows.append(
            ratio_row(
                suite,
                split,
                f"{stratum_prefix}rule={rule}",
                variant,
                "issue_precision",
                sum(hits),
                len(hits),
                unit="issue",
            )
        )
        sh = scoped_by_rule.get(rule, [])
        rows.append(
            ratio_row(
                suite,
                split,
                f"{stratum_prefix}rule={rule}",
                variant,
                "issue_precision_perturbed_scope",
                sum(sh),
                len(sh),
                unit="issue",
            )
        )
    for group, hits in sorted(gold_by_group.items()):
        rows.append(
            ratio_row(
                suite,
                split,
                f"{stratum_prefix}rules={group}",
                variant,
                "issue_recall",
                sum(hits),
                len(hits),
                unit="gold_issue",
            )
        )
    for code, hits in sorted(gold_by_code.items()):
        rows.append(
            ratio_row(
                suite,
                split,
                f"{stratum_prefix}code={code}",
                variant,
                "issue_recall",
                sum(hits),
                len(hits),
                unit="gold_issue",
            )
        )
    allp = [h for hs in pred_by_rule.values() for h in hs]
    alls = [h for hs in scoped_by_rule.values() for h in hs]
    rows.append(
        ratio_row(
            suite,
            split,
            f"{stratum_prefix}all",
            variant,
            "issue_precision_perturbed_scope",
            sum(alls),
            len(alls),
            unit="issue",
        )
    )
    allg = [h for hs in gold_by_group.values() for h in hs]
    rows.append(
        ratio_row(
            suite,
            split,
            f"{stratum_prefix}all",
            variant,
            "issue_precision",
            sum(allp),
            len(allp),
            unit="issue",
        )
    )
    rows.append(
        ratio_row(
            suite,
            split,
            f"{stratum_prefix}all",
            variant,
            "issue_recall",
            sum(allg),
            len(allg),
            unit="gold_issue",
        )
    )
    allf = [h for hs in forbidden.values() for h in hs]
    if allf:
        rows.append(
            ratio_row(
                suite,
                split,
                f"{stratum_prefix}all",
                variant,
                "control_false_alarm_rate",
                sum(allf),
                len(allf),
                unit="control",
            )
        )
        for code, hs in sorted(forbidden.items()):
            rows.append(
                ratio_row(
                    suite,
                    split,
                    f"{stratum_prefix}code={code}",
                    variant,
                    "control_false_alarm_rate",
                    sum(hs),
                    len(hs),
                    unit="control",
                )
            )
    return rows


def consistency_rows(
    split: str, variant: str, projections: Sequence[Projection], gold: GoldSet
) -> tuple[list[MetricRow], list[dict[str, Any]]]:
    """Suite K rows per track (``tex``, ``pdf``) and the unmatched predicted issues."""
    rows: list[MetricRow] = []
    leftovers: list[dict[str, Any]] = []
    for track in ("tex", "pdf"):
        parts = [p for p in projections if p.suite == "K" and p.track == track and p.ok]
        if not parts:
            continue
        matches = []
        for p in parts:
            golds = [
                g
                for g in gold.issues.get(p.case_id, [])
                if g["suite"] == "K" and track in (g.get("tracks") or (track,))
            ]
            m = match_issues(golds, normalized_issues(p, gold), K_RULES)
            matches.append(m)
            for i, hit in zip(m.predicted, m.pred_hit, strict=True):
                if not hit:
                    leftovers.append(
                        {
                            "partition_id": p.partition_id,
                            "rule_id": i["rule_id"],
                            "logical_key": i.get("logical_key"),
                            "discriminator": i.get("discriminator"),
                        }
                    )
        rows += _rows_from_matches("K", split, variant, f"track={track}|", matches, K_RULES)
        rows.append(count_row("K", split, f"track={track}|all", variant, "partitions", len(parts)))
        paged = sum(
            1
            for p in parts
            for i in p.data.get("issues") or []
            if i.get("rule_id") in K_RULES and i.get("page") is not None
        )
        rows.append(count_row("K", split, f"track={track}|all", variant, "issues_with_page", paged))
    return rows, leftovers


def syntax_rows(
    split: str, variant: str, projections: Sequence[Projection], gold: GoldSet
) -> list[MetricRow]:
    """The CP-SYN stratum (``SYN-*`` files)."""
    parts = [p for p in projections if p.case_id.startswith("SYN-") and p.ok]
    if not parts:
        return []
    syn_rules = {
        str(r) for gl in gold.issues.values() for g in gl if g["suite"] == "C" for r in g["rule_ids"]
    }
    syn_rules |= {
        str(i["rule_id"])
        for p in parts
        for i in p.data.get("issues") or []
        if str(i["rule_id"]).startswith("CP-SYN-")
    }
    matches = [
        match_issues(gold.issues.get(p.case_id, []), p.data.get("issues") or [], syn_rules) for p in parts
    ]
    return _rows_from_matches("C-SYN", split, variant, "", matches, syn_rules)
