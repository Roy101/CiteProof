"""Shared pieces of the scorers: metric rows, normalization, gold loading, run projections and
the alignment of PDF-track records to gold entries.

**Metric rows** follow EVALUATION.md section 9: integer numerator and denominator, the value as a
6-decimal ROUND_HALF_EVEN string (``None`` for 0/0) and a 95% interval. Proportions carry the
exact Clopper-Pearson interval (``method = "clopper_pearson"``) and, for safety rates, the exact
one-sided upper bound (``ub95``). F-scores carry a seeded case-level percentile bootstrap.

**Projection.** :func:`project_report` reduces one CiteProof JSON report and its evidence file to
the facts the scorers need (verdicts, link identifiers, signals, coverage, corrections, issues,
duplicates, style comparisons, renders and request counts). The runner stores it as canonical
JSON, so scoring never depends on report fields it does not read.

**Normalization** is the harness's own (it does not call CiteProof's normalizers): Unicode
NFKD, combining marks removed, case folded, LaTeX markup decoded and every run of characters
that are not letters or digits replaced by one space.
"""

from __future__ import annotations

import gzip
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

from citeproof_bench.stats import (
    bootstrap_percentile,
    clopper_pearson,
    f_beta,
    ratio_text,
    round6,
    upper_bound_one_sided,
)

__all__ = [
    "BOOTSTRAP_SEED",
    "GoldSet",
    "MetricRow",
    "Projection",
    "align_paste_records",
    "align_records",
    "canonical_dumps",
    "fold",
    "fscore_row",
    "load_projection",
    "norm_arxiv",
    "norm_doi",
    "norm_text",
    "parse_names",
    "project_report",
    "ratio_row",
    "strip_value",
]

#: Seed of every percentile bootstrap (EVALUATION.md section 6.15); recorded in the report.
BOOTSTRAP_SEED: Final = 20261211
#: Bootstrap resamples (EVALUATION.md section 6.15).
BOOTSTRAP_RESAMPLES: Final = 10_000

BENCH_ROOT: Final = Path(__file__).resolve().parents[3]
DATA_DIR: Final = BENCH_ROOT / "data"
CORPUS_DIR: Final = DATA_DIR / "corpus"
EXTERNAL_GOLD: Final = DATA_DIR / "external" / "badalova-mayr" / "badalova-mayr.gold.jsonl"
ADJUDICATIONS_DIR: Final = DATA_DIR / "adjudications"


def canonical_dumps(obj: Any) -> bytes:
    """Canonical JSON: sorted keys, compact, UTF-8, no NaN, trailing newline."""
    return (
        json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")


# ============================================================================ metric rows


@dataclass(frozen=True)
class MetricRow:
    """One metric value (EVALUATION.md section 9, ``metrics``)."""

    suite: str
    split: str
    stratum: str
    variant: str
    metric: str
    unit: str
    numerator: int | None
    denominator: int | None
    value: str | None
    ci95: tuple[str | None, str | None] = (None, None)
    method: str = "exact"
    ub95: str | None = None

    def sort_key(self) -> tuple[str, str, str, str, str]:
        return (self.suite, self.split, self.stratum, self.variant, self.metric)

    def jsonable(self) -> dict[str, Any]:
        return {
            "ci95": list(self.ci95),
            "denominator": self.denominator,
            "method": self.method,
            "metric": self.metric,
            "numerator": self.numerator,
            "split": self.split,
            "stratum": self.stratum,
            "suite": self.suite,
            "ub95": self.ub95,
            "unit": self.unit,
            "value": self.value,
            "variant": self.variant,
        }


def ratio_row(
    suite: str,
    split: str,
    stratum: str,
    variant: str,
    metric: str,
    numerator: int,
    denominator: int,
    *,
    unit: str = "reference",
    upper_bound: bool = False,
) -> MetricRow:
    """A proportion with its exact Clopper-Pearson interval (and the one-sided upper bound when
    ``upper_bound``)."""
    ci = clopper_pearson(numerator, denominator)
    return MetricRow(
        suite=suite,
        split=split,
        stratum=stratum,
        variant=variant,
        metric=metric,
        unit=unit,
        numerator=numerator,
        denominator=denominator,
        value=ratio_text(numerator, denominator),
        ci95=(ci.lo, ci.hi),
        method="clopper_pearson",
        ub95=upper_bound_one_sided(numerator, denominator) if upper_bound else None,
    )


def count_row(
    suite: str, split: str, stratum: str, variant: str, metric: str, count: int, *, unit: str = "count"
) -> MetricRow:
    """A plain count (no interval)."""
    return MetricRow(
        suite, split, stratum, variant, metric, unit, count, None, str(count), (None, None), "count"
    )


def fscore_row(
    suite: str,
    split: str,
    stratum: str,
    variant: str,
    metric: str,
    per_cluster: Sequence[tuple[int, int, int]],
    beta: Fraction,
    *,
    unit: str = "reference",
    resamples: int = BOOTSTRAP_RESAMPLES,
) -> MetricRow:
    """F-beta from per-cluster (TP, FP, FN) counts, with a seeded percentile bootstrap over the
    clusters (cases or documents). Numerator and denominator are those of the F formula:
    ``(1 + b^2) TP`` over ``(1 + b^2) TP + b^2 FN + FP`` (scaled to integers)."""
    tp = sum(c[0] for c in per_cluster)
    fp = sum(c[1] for c in per_cluster)
    fn = sum(c[2] for c in per_cluster)
    value = f_beta(tp, fp, fn, beta)
    b2 = beta * beta
    scale = b2.denominator
    num = int((1 + b2) * tp * scale)
    den = int(((1 + b2) * tp + b2 * fn + fp) * scale)

    def stat(sample: Sequence[tuple[int, int, int]]) -> Fraction | None:
        return f_beta(sum(s[0] for s in sample), sum(s[1] for s in sample), sum(s[2] for s in sample), beta)

    interval = bootstrap_percentile(
        [c for c in per_cluster if any(c)], stat, seed=BOOTSTRAP_SEED, resamples=resamples
    )
    return MetricRow(
        suite=suite,
        split=split,
        stratum=stratum,
        variant=variant,
        metric=metric,
        unit=unit,
        numerator=num if value is not None else None,
        denominator=den if value is not None else None,
        value=None if value is None else round6(value),
        ci95=(interval.lo, interval.hi),
        method=f"bootstrap_percentile_b{resamples}_seed{BOOTSTRAP_SEED}",
    )


# ============================================================================ normalization

#: An accent macro: a symbol accent (``\'e``) or a letter accent that is a whole control word
#: (``\c{c}``, ``\v s``), so that ``\textendash`` or ``\url`` is never read as ``\t`` or ``\u``.
_LATEX_ACCENT: Final = re.compile(r"\\(?:[`'^\"~=.]|[uvHtcdbkr](?![A-Za-z]))\s*\{?\s*\\?([A-Za-z])\s*\}?")
_LATEX_CMD: Final = re.compile(r"\\[A-Za-z]+\*?\s*")
_NON_ALNUM: Final = re.compile(r"[^\w]+|_+")
_ACCENT_MAP: Final[dict[str, str]] = {
    "`": "\u0300",
    "'": "\u0301",
    "^": "\u0302",
    '"': "\u0308",
    "~": "\u0303",
    "=": "\u0304",
    ".": "\u0307",
    "u": "\u0306",
    "v": "\u030c",
    "H": "\u030b",
    "c": "\u0327",
    "k": "\u0328",
    "r": "\u030a",
}
_SPECIAL: Final[dict[str, str]] = {
    r"\ss": "ss",
    r"\o": "o",
    r"\O": "O",
    r"\ae": "ae",
    r"\AE": "AE",
    r"\oe": "oe",
    r"\OE": "OE",
    r"\aa": "a",
    r"\AA": "A",
    r"\l": "l",
    r"\L": "L",
    r"\i": "i",
    r"\j": "j",
    r"\&": "&",
    r"\%": "%",
    r"\_": "_",
    r"\$": "$",
    r"\#": "#",
}


def _decode_latex(text: str) -> str:
    def accent(m: re.Match[str]) -> str:
        cmd = m.group(0)[1]
        return m.group(1) + _ACCENT_MAP.get(cmd, "")

    out = _LATEX_ACCENT.sub(accent, text)
    for macro, plain in sorted(_SPECIAL.items(), key=lambda kv: -len(kv[0])):
        out = re.sub(re.escape(macro) + r"(?![A-Za-z])\s*", plain, out)
    out = _LATEX_CMD.sub(" ", out)
    return out.replace("{", "").replace("}", "").replace("~", " ").replace("--", "-")


def fold(text: str) -> str:
    """NFKD, combining marks removed, case folded (no other change)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def norm_text(text: str | None) -> str:
    """Strict comparison form: LaTeX decoded, folded, non-alphanumeric runs to one space."""
    if not text:
        return ""
    return " ".join(_NON_ALNUM.sub(" ", fold(_decode_latex(text))).split())


def strip_value(raw: str | None) -> str | None:
    """A BibTeX value without its outer delimiters (``{...}`` or ``"..."``), whitespace collapsed."""
    if raw is None:
        return None
    v = raw.strip()
    while len(v) >= 2 and ((v[0] == "{" and v[-1] == "}" and _balanced(v[1:-1])) or (v[0] == v[-1] == '"')):
        v = v[1:-1].strip()
    return " ".join(v.split())


def _balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


_DOI_PREFIX: Final = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


def norm_doi(value: str | None) -> str | None:
    """A DOI lower-cased, without resolver prefix or trailing punctuation."""
    if not value:
        return None
    v = _DOI_PREFIX.sub("", strip_value(value) or "").strip().rstrip(".,;")
    return v.lower() or None


_ARXIV_VERSION: Final = re.compile(r"v\d+$")


def norm_arxiv(value: str | None) -> str | None:
    """An arXiv id without the ``arXiv:`` prefix and without its version."""
    if not value:
        return None
    v = value.strip().lower()
    v = v.removeprefix("arxiv:")
    v = v.split("/abs/")[-1]
    return _ARXIV_VERSION.sub("", v) or None


def identifier_token(kind: str, value: str) -> str | None:
    """The normalized ``kind:value`` form used to compare links with gold works."""
    k = kind.lower()
    if k == "doi":
        d = norm_doi(value)
        if d and d.startswith("10.48550/arxiv."):
            return f"arxiv:{norm_arxiv(d.removeprefix('10.48550/arxiv.'))}"
        return f"doi:{d}" if d else None
    if k == "arxiv":
        a = norm_arxiv(value)
        return f"arxiv:{a}" if a else None
    if k in ("pmid", "dblp", "isbn"):
        v = value.strip()
        return f"{k}:{v.lower() if k == 'dblp' else v}" if v else None
    if k == "openalex":
        v = value.strip().upper().rsplit("/", 1)[-1]
        return f"openalex:{v}" if v else None
    return None


#: Provider prefix of a candidate id -> identifier kind of its value.
CANDIDATE_KIND: Final[dict[str, str]] = {
    "crossref": "doi",
    "datacite": "doi",
    "doi": "doi",
    "arxiv": "arxiv",
    "openalex": "openalex",
    "dblp": "dblp",
    "pubmed": "pmid",
    "pmid": "pmid",
}


def tokens_of_ids(values: Iterable[str]) -> set[str]:
    """Normalized identifier tokens of ``kind:value`` strings (candidate ids, cluster ids,
    identifier comparisons); unknown kinds are skipped. A DOI and the same work's arXiv DOI
    normalize to the same ``arxiv:`` token."""
    out: set[str] = set()
    for raw in values:
        for part in re.split(r"[,;|]\s*", raw or ""):
            kind, sep, value = part.strip().partition(":")
            if not sep:
                continue
            mapped = CANDIDATE_KIND.get(kind.lower(), kind.lower())
            tok = identifier_token(mapped, value)
            if tok:
                out.add(tok)
                if tok.startswith("arxiv:"):
                    out.add("doi:10.48550/arxiv." + tok.removeprefix("arxiv:"))
    return out


def gold_work_tokens(work: Mapping[str, Any] | None) -> set[str]:
    """Normalized identifier tokens of a gold work (DOI lower-cased; arXiv base id)."""
    if not work:
        return set()
    out: set[str] = set()
    for kind in ("doi", "arxiv", "pmid", "dblp", "isbn", "openalex"):
        v = work.get(kind)
        if v:
            tok = identifier_token(kind, str(v))
            if tok:
                out.add(tok)
                if tok.startswith("arxiv:"):
                    out.add("doi:10.48550/arxiv." + tok.removeprefix("arxiv:"))
    return out


def _split_top(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if depth == 0 and text.startswith(sep, i):
            parts.append("".join(buf))
            buf = []
            i += len(sep)
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def parse_names(raw: str | None) -> list[tuple[str, str]]:
    """BibTeX names as (family, given) pairs: ``and`` at brace depth 0 separates names;
    ``Family, Given`` or ``Given Family`` (lower-case particles join the family); a name that is
    one brace group is a literal family name. ``others`` is dropped."""
    if raw is None:
        return []
    value = raw.strip()
    if len(value) >= 2 and (
        (value[0] == "{" and value[-1] == "}" and _balanced(value[1:-1])) or (value[0] == value[-1] == '"')
    ):
        value = value[1:-1]  # the field delimiters only: an inner brace group stays a literal
    value = " ".join(value.split())
    if not value:
        return []
    out: list[tuple[str, str]] = []
    for name in _split_top(value, " and "):
        name = name.strip()
        if not name or name.lower() == "others":
            continue
        if len(name) >= 2 and name[0] == "{" and name[-1] == "}" and _balanced(name[1:-1]):
            # a brace-protected name is one literal (a corporate author such as {ATLAS Collaboration})
            out.append((" ".join(name[1:-1].split()), ""))
            continue
        parts = [p.strip() for p in _split_top(name, ",")]
        if len(parts) > 1:
            family, given = parts[0], parts[-1]
        else:
            words = name.split()
            if len(words) == 1:
                family, given = words[0], ""
            else:
                i = len(words) - 1
                while i > 1 and words[i - 1][:1].islower():
                    i -= 1
                family, given = " ".join(words[i:]), " ".join(words[:i])
        out.append((family, given))
    return out


def author_key(family: str, given: str) -> tuple[str, str]:
    """(ASCII-folded family name, first initial) of EVALUATION.md section 6.6."""
    fam = norm_text(family).replace(" ", "")
    g = norm_text(given)
    return fam, (g[:1] if g else "")


# ============================================================================ gold


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@dataclass
class GoldSet:
    """Every gold file, indexed (EVALUATION.md section 2.2)."""

    references: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    issues: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    duplicates: dict[str, dict[str, Any]] = field(default_factory=dict)
    extraction: dict[str, dict[str, Any]] = field(default_factory=dict)
    cases: dict[str, dict[str, Any]] = field(default_factory=dict)
    external: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)

    adjudications: dict[str, int] = field(default_factory=dict)
    issue_adjudications: dict[str, int] = field(default_factory=dict)
    #: Gold rows adjudicated for one partition track only: (case, key, track) -> row.
    track_references: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    #: Paste-track documents (``gold/paste.jsonl`` of a paste build) by document (= partition) id.
    paste: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(
        cls,
        corpus_dir: Path = CORPUS_DIR,
        external_gold: Path | None = EXTERNAL_GOLD,
        adjudications: Path | None = ADJUDICATIONS_DIR,
        paste_dir: Path | None = None,
    ) -> GoldSet:
        """Every gold file of ``corpus_dir``, with the post-hoc adjudication logs of
        ``adjudications`` applied (:mod:`citeproof_bench.adjudicate`; ``None`` for the gold as
        built). A corpus other than the committed v1 corpus reads the logs beside it
        (``<corpus>/../adjudications``) when the default is given. With ``paste_dir`` the
        paste-track documents of that build are loaded too (EVALUATION.md 2.17)."""
        g = cls()
        if (
            adjudications == ADJUDICATIONS_DIR
            and corpus_dir.resolve() != CORPUS_DIR.resolve()
            and (corpus_dir.parent / "adjudications").is_dir()
        ):
            adjudications = corpus_dir.parent / "adjudications"
        gold = corpus_dir / "gold"
        for row in _read_jsonl(gold / "references.jsonl"):
            g.references[(row["case_id"], row["key"])] = row
        if adjudications is not None:
            from citeproof_bench.adjudicate import apply_adjudications, for_corpus, load_adjudications

            g.adjudications = apply_adjudications(
                g.references,
                for_corpus(load_adjudications(adjudications), corpus_dir.resolve().name),
                g.track_references,
            )
        for row in _read_jsonl(gold / "issues.jsonl"):
            g.issues.setdefault(row["case_id"], []).append(row)
        if adjudications is not None:
            from citeproof_bench.adjudicate import (
                apply_issue_adjudications,
                for_corpus,
                load_issue_adjudications,
            )

            g.issue_adjudications = apply_issue_adjudications(
                g.issues,
                for_corpus(load_issue_adjudications(adjudications / "issues"), corpus_dir.resolve().name),
                cases={case for case, _ in g.references}
                | set(g.issues)
                | {row["case_id"] for row in _read_jsonl(gold / "cases.jsonl")},
            )
        for row in _read_jsonl(gold / "duplicates.jsonl"):
            g.duplicates[row["case_id"]] = row
        for row in _read_jsonl(gold / "extraction.jsonl"):
            g.extraction[row["document_id"]] = row
        for row in _read_jsonl(gold / "cases.jsonl"):
            g.cases[row["case_id"]] = row
        if external_gold is not None and external_gold.is_file():
            for row in _read_jsonl(external_gold):
                g.external[(row["case_id"], row["key"])] = row
        if paste_dir is not None and (paste_dir / "gold" / "paste.jsonl").is_file():
            for row in _read_jsonl(paste_dir / "gold" / "paste.jsonl"):
                g.paste[row["document_id"]] = row
        return g

    def references_of(self, case_id: str, track: str | None = None) -> dict[str, dict[str, Any]]:
        """The gold rows of ``case_id``; with ``track``, a row adjudicated for that track
        replaces the case-level row."""
        out = {k: v for (c, k), v in self.references.items() if c == case_id}
        if track is not None:
            for (c, k, t), v in self.track_references.items():
                if c == case_id and t == track:
                    out[k] = v
        return out

    def external_of(self, case_id: str) -> dict[str, dict[str, Any]]:
        return {k: v for (c, k), v in self.external.items() if c == case_id}


# ============================================================================ projection

#: Unavailable reasons that never send a request (CiteProof's ``UnavailableReason``).
NOT_SENT_REASONS: Final = frozenset(
    {"disabled", "unsupported", "privacy_blocked", "run_budget_exhausted", "offline", "not_in_snapshot"}
)
PDF_PREFIX: Final = "pdf:"


def _identifier_values(match: Mapping[str, Any]) -> list[str]:
    out = [str(match.get("work_cluster_id") or ""), str(match.get("candidate_id") or "")]
    for comp in match.get("comparisons") or []:
        if comp.get("field") == "identifier" and comp.get("right"):
            out.append(str(comp["right"]))
    return out


def link_tokens(verification: Mapping[str, Any]) -> list[str]:
    """Identifier tokens of the best match's work cluster: the cluster id, the candidate ids
    and identifier comparisons of the best match and of every alternative in the same cluster."""
    best = verification.get("best_match")
    if not best:
        return []
    cluster = best.get("work_cluster_id")
    values = _identifier_values(best)
    for alt in verification.get("alternatives") or []:
        if alt.get("work_cluster_id") == cluster:
            values.extend(_identifier_values(alt))
    return sorted(tokens_of_ids(values))


def _verdict_row(trace: Sequence[Mapping[str, Any]]) -> str | None:
    for step in trace:
        if step.get("rule") == "verdict.table@1":
            return str(step.get("result"))
    return None


def _best_rule(trace: Sequence[Mapping[str, Any]]) -> str | None:
    for step in trace:
        if step.get("rule") == "resolve.best@1":
            return str(step.get("result"))
    return None


def _retrievals(verification: Mapping[str, Any]) -> list[str]:
    modes: set[str] = set()
    for m in [verification.get("best_match"), *(verification.get("alternatives") or [])]:
        if not m:
            continue
        for step in m.get("trace") or []:
            if step.get("step") == "retrieval":
                modes.add(str(step.get("result")))
    return sorted(modes)


def _field_value(record: Mapping[str, Any], name: str) -> str | None:
    f = (record.get("fields") or {}).get(name)
    if not f:
        return None
    v = f.get("value")
    return None if v is None else str(v)


def _field_confidence(record: Mapping[str, Any], name: str) -> str | None:
    f = (record.get("fields") or {}).get(name)
    if not f:
        return None
    return str(((f.get("uncertainty") or {}).get("confidence")) or "") or None


def _url_step(url: str) -> str:
    """The plan step of a recorded request URL: ``doi_ra``, ``identifier_lookup`` or ``search``."""
    if "doi.org/ra/" in url:
        return "doi_ra"
    if (
        re.search(r"[?&](query(\.bibliographic)?|q|filter=title\.search|filter=title)", url)
        or "/search" in url
    ):
        return "search"
    return "identifier_lookup"


#: Read tiers of a plain-text reference (``structured`` belongs to .bib and .bbl records).
TEXT_TIERS: Final = frozenset({"readable", "identifier_only", "unreadable"})
#: Fields of a plain-text reference whose value and confidence the paste projection keeps.
TEXT_FIELDS: Final[tuple[str, ...]] = (
    "title",
    "author",
    "year",
    "journal",
    "booktitle",
    "volume",
    "number",
    "pages",
    "doi",
)


def _text_facts(rec: Mapping[str, Any]) -> dict[str, Any]:
    """Line span, read tier, label and field readings of a plain-text reference (paste track)."""
    loc = rec.get("location") or {}
    return {
        "end_line": loc.get("end_line"),
        "fields": {
            name: [_field_value(rec, name), _field_confidence(rec, name)]
            for name in TEXT_FIELDS
            if (rec.get("fields") or {}).get(name)
        },
        "label": rec.get("label"),
        "line": loc.get("line"),
        "read_tier": rec.get("read_tier"),
    }


def _reflist_rows(reflist: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Per reference of ``reference-list.json``: read tier, verdict, the corrected-list changes,
    the user's text and the corrected text (``None`` when nothing was changed)."""
    out: list[dict[str, Any]] = []
    for lst in reflist.get("lists") or []:
        for ref in lst.get("references") or []:
            out.append(
                {
                    "changes": [
                        {
                            "after": c.get("after"),
                            "applied": bool(c.get("applied")),
                            "basis": c.get("basis"),
                            "before": c.get("before"),
                            "field": c.get("field"),
                            "op": c.get("op"),
                            "review": bool(c.get("review")),
                        }
                        for c in ref.get("changes") or []
                    ],
                    "corrected": ref.get("corrected"),
                    "read_tier": ref.get("read_tier"),
                    "record_id": ref.get("record_id"),
                    "text": ref.get("text"),
                    "verdict": ref.get("verdict"),
                }
            )
    return sorted(out, key=lambda r: str(r["record_id"]))


def project_report(
    report: Mapping[str, Any], evidence: Mapping[str, Any] | None, reflist: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The scoring projection of one CiteProof report (see the module docstring). Plain-text
    references (paste track) also carry their line span, read tier and field readings, their
    verifications the read tier and ``identity_fields_high``; with ``reflist`` (the
    ``reference-list.json`` export) the corrected-list changes are kept as ``reflist``. A
    report of the corpus tracks projects exactly as before."""
    result = report.get("result") or {}
    manifest = report.get("manifest") or {}
    records_by_id: dict[str, Mapping[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for rec in result.get("records") or []:
        rid = str(rec["record_id"])
        records_by_id[rid] = rec
        ids = rec.get("identifiers") or {}
        records.append(
            {
                "record_id": rid,
                "key": rec.get("key"),
                "logical_key": rec.get("logical_key"),
                "ordinal": rec.get("ordinal"),
                "entry_type": rec.get("entry_type"),
                "title": _field_value(rec, "title"),
                "title_confidence": _field_confidence(rec, "title"),
                "authors": [str(a.get("family") or a.get("literal") or "") for a in rec.get("authors") or []],
                "year": (rec.get("issued") or {}).get("year"),
                "doi": ids.get("doi"),
                "arxiv": ids.get("arxiv"),
                "raw": (rec.get("raw_text") or "")[:400],
            }
        )
        if rec.get("source_format") == "text_reference":
            records[-1]["text"] = _text_facts(rec)
    lk = {r["record_id"]: r["logical_key"] for r in records}
    verifications: list[dict[str, Any]] = []
    for v in result.get("verifications") or []:
        best = v.get("best_match") or None
        coverage = [
            {
                "outcome": c.get("outcome"),
                "provider": c.get("provider"),
                "relevant": bool(c.get("relevant_to_work_kind")),
                "requests": int(c.get("requests") or 0),
                "role": c.get("role"),
                "unavailable_reason": c.get("unavailable_reason"),
            }
            for c in v.get("coverage") or []
        ]
        signals = [
            {
                "code": s.get("code"),
                "group": s.get("independence_group"),
                "strength": s.get("strength"),
                "evidence_ids": sorted({str(e.get("evidence_id")) for e in s.get("evidence") or []}),
            }
            for s in v.get("signals") or []
        ]
        verifications.append(
            {
                "record_id": v["record_id"],
                "logical_key": lk.get(v["record_id"]),
                "verdict": v.get("verdict"),
                "work_kind": v.get("work_kind"),
                "best_candidate": best.get("candidate_id") if best else None,
                "best_decision": best.get("decision") if best else None,
                "best_cluster": best.get("work_cluster_id") if best else None,
                "best_weight": best.get("total_weight") if best else None,
                "best_rule": _best_rule(v.get("trace") or []),
                "retrievals": _retrievals(v),
                "link_tokens": link_tokens(v),
                "verdict_row": _verdict_row(v.get("trace") or []),
                "signals": signals,
                "coverage": coverage,
                "incomplete": any(c["unavailable_reason"] == "not_in_snapshot" for c in coverage),
            }
        )
        if v.get("read_tier") in TEXT_TIERS:
            verifications[-1]["read_tier"] = v.get("read_tier")
            verifications[-1]["identity_fields_high"] = v.get("identity_fields_high")
    corrections: list[dict[str, Any]] = []
    for c in result.get("corrections") or []:
        for d in c.get("diffs") or []:
            corrections.append(
                {
                    "after": d.get("after"),
                    "basis": d.get("basis"),
                    "before": d.get("before"),
                    "field": d.get("field"),
                    "key": d.get("key") or c.get("key"),
                    "logical_key": d.get("logical_key"),
                    "mode": c.get("mode"),
                    "op": d.get("op"),
                    "providers": sorted({str(e.get("provider")) for e in d.get("evidence") or []}),
                    "reason": c.get("reason"),
                    "record_id": d.get("record_id") or c.get("record_id"),
                    "rule_id": d.get("rule_id"),
                    "target_record_id": d.get("target_record_id"),
                }
            )
    issues: list[dict[str, Any]] = []
    for i in result.get("issues") or []:
        loc = i.get("location") or {}
        issues.append(
            {
                "category": i.get("category"),
                "discriminator": i.get("discriminator"),
                "evidence_ids": sorted({str(e.get("evidence_id")) for e in i.get("evidence") or []}),
                "field": i.get("field"),
                "key": i.get("key"),
                "logical_key": i.get("logical_key"),
                "message": i.get("message"),
                "page": loc.get("pdf_page"),
                "path": loc.get("path"),
                "record_id": i.get("record_id"),
                "rule_id": i.get("rule_id"),
                "severity": i.get("severity"),
            }
        )
    groups: list[dict[str, Any]] = []
    for g in result.get("duplicate_groups") or []:
        members = {str(m["record_id"]): str(m.get("logical_key")) for m in g.get("members") or []}
        groups.append(
            {
                "canonical": members.get(str(g.get("canonical_record_id"))),
                "class": g.get("class"),
                "members": sorted(members.values()),
                # identical printed references share a logical key; their records tell them apart
                "member_records": sorted([lk_, rid] for rid, lk_ in members.items()),
                "pairs": sorted(
                    [
                        lk.get(str(p.get("a")), str(p.get("a"))),
                        lk.get(str(p.get("b")), str(p.get("b"))),
                        str(p.get("class")),
                        str(p.get("related_kind")),
                    ]
                    for p in g.get("pairs") or []
                ),
                "refused_merges": len(g.get("refused_merges") or []),
            }
        )
    related = sorted(
        [
            lk.get(str(r.get("a")), str(r.get("a"))),
            lk.get(str(r.get("b")), str(r.get("b"))),
            str(r.get("kind")),
        ]
        for r in result.get("related_links") or []
    )
    kmm = result.get("key_migration_map") or {}
    migrations = sorted([str(m.get("from")), str(m.get("to"))] for m in kmm.get("migrations") or [])
    renames = sorted(json.dumps(r, sort_keys=True) for r in result.get("key_renames") or [])
    styles = [
        {
            "key": s.get("key"),
            "level": s.get("level"),
            "nonequal_ops": sum(1 for op in s.get("ops") or [] if op.get("op") != "equal"),
        }
        for s in result.get("style_comparisons") or []
    ]
    renders = [
        {
            "engine": (r.get("engine") or {}).get("name"),
            "status": r.get("status"),
            "style": (r.get("style") or {}).get("name"),
            "suppressed_categories": list(r.get("suppressed_categories") or []),
        }
        for r in result.get("renders") or []
    ]
    requests: dict[str, dict[str, int]] = {}
    seen: set[str] = set()
    outcomes: dict[str, dict[str, int]] = {}
    if evidence is not None:
        for ev in evidence.get("evidence") or []:
            if ev.get("kind") != "http":
                continue
            provider = str(ev.get("provider"))
            reason = ev.get("unavailable_reason")
            slot = outcomes.setdefault(provider, {})
            label = str(ev.get("outcome")) + ("" if reason is None else f":{reason}")
            slot[label] = slot.get(label, 0) + 1
            if reason in NOT_SENT_REASONS:
                continue
            fpr = str(ev.get("request_fingerprint"))
            if fpr in seen:
                continue
            seen.add(fpr)
            step = _url_step(str(ev.get("sanitized_url") or ""))
            per = requests.setdefault(provider, {})
            per[step] = per.get(step, 0) + 1
    out: dict[str, Any] = {
        "config_hash": manifest.get("config_hash"),
        "corrections": sorted(corrections, key=lambda d: json.dumps(d, sort_keys=True)),
        "duplicate_groups": sorted(groups, key=lambda g: json.dumps(g, sort_keys=True)),
        "issues": sorted(issues, key=lambda d: json.dumps(d, sort_keys=True)),
        "key_migrations": migrations,
        "key_renames": renames,
        "logical_requests": {p: dict(sorted(v.items())) for p, v in sorted(requests.items())},
        "evidence_outcomes": {p: dict(sorted(v.items())) for p, v in sorted(outcomes.items())},
        "mode": manifest.get("mode"),
        "records": records,
        "related_links": related,
        "renders": renders,
        "result_hash": manifest.get("result_hash"),
        "rules_hash": manifest.get("rules_hash"),
        "snapshot_id": manifest.get("snapshot_id"),
        "style_comparisons": styles,
        "verifications": sorted(verifications, key=lambda v: str(v["record_id"])),
    }
    if reflist is not None:
        out["reflist"] = _reflist_rows(reflist)
    return out


@dataclass(frozen=True)
class Projection:
    """One partition's projection plus the run facts the runner recorded with it."""

    partition_id: str
    case_id: str
    suite: str
    split: str
    track: str
    style: str | None
    exit_code: int
    data: Mapping[str, Any]

    @property
    def ok(self) -> bool:
        return self.exit_code in (0, 1) and bool(self.data)


def load_projection(path: Path) -> Projection:
    """Read ``outcome.json`` (or ``outcome.json.gz``) written by the runner."""
    raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    obj = json.loads(raw)
    return Projection(
        partition_id=obj["partition_id"],
        case_id=obj["case_id"],
        suite=obj["suite"],
        split=obj["split"],
        track=obj["track"],
        style=obj.get("style"),
        exit_code=int(obj["exit_code"]),
        data=obj.get("projection") or {},
    )


# ============================================================================ alignment

_TOKEN: Final = re.compile(r"[a-z0-9]+")
#: Minimum token Jaccard similarity for a record to align with a gold entry.
ALIGN_MIN: Final = Fraction(1, 2)


def _tokens(text: str) -> frozenset[str]:
    return frozenset(t for t in _TOKEN.findall(norm_text(text)) if len(t) > 1)


def _similarity(a: frozenset[str], b: frozenset[str]) -> Fraction:
    if not a or not b:
        return Fraction(0)
    return Fraction(len(a & b), len(a | b))


def align_records(
    records: Sequence[Mapping[str, Any]], gold_entries: Sequence[Mapping[str, Any]]
) -> dict[str, str]:
    """Order-preserving alignment of extracted records (printed order) to gold entries (printed
    order) by title token similarity; returns ``record_id -> gold key``.

    A record aligns with a gold entry only when the Jaccard similarity of the record's title
    tokens (its raw text when it has no title) and the gold title tokens is at least
    :data:`ALIGN_MIN`. Among order-preserving alignments, the one with the largest total
    similarity wins (dynamic programming; ties prefer skipping the gold entry first, which is
    deterministic). Records and gold entries left over are unaligned (extraction errors)."""
    recs = sorted(records, key=lambda r: (int(r.get("ordinal") or 0), str(r["record_id"])))
    golds = sorted(gold_entries, key=lambda e: int(e["order"]))
    rt = [_tokens(str(r.get("title") or r.get("raw") or "")) for r in recs]
    gt = [_tokens(str((e.get("fields") or {}).get("title") or "")) for e in golds]
    n, m = len(recs), len(golds)
    sim = [[_similarity(rt[i], gt[j]) for j in range(m)] for i in range(n)]
    best = [[Fraction(0)] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            options = [best[i + 1][j], best[i][j + 1]]
            if sim[i][j] >= ALIGN_MIN:
                options.append(sim[i][j] + best[i + 1][j + 1])
            best[i][j] = max(options)
    out: dict[str, str] = {}
    i = j = 0
    while i < n and j < m:
        if sim[i][j] >= ALIGN_MIN and best[i][j] == sim[i][j] + best[i + 1][j + 1]:
            out[str(recs[i]["record_id"])] = str(golds[j]["key"])
            i += 1
            j += 1
        elif best[i][j] == best[i][j + 1]:
            j += 1
        else:
            i += 1
    return out


def _containment(gold: frozenset[str], text: frozenset[str]) -> Fraction:
    """Share of the gold title's tokens found in the record's text."""
    if not gold:
        return Fraction(0)
    return Fraction(len(gold & text), len(gold))


def _record_span(record: Mapping[str, Any]) -> tuple[int, int] | None:
    t = record.get("text") or {}
    if t.get("line") is None:
        return None
    return int(t["line"]), int(t.get("end_line") or t["line"])


def align_paste_records(
    records: Sequence[Mapping[str, Any]], gold_entries: Sequence[Mapping[str, Any]]
) -> dict[str, str]:
    """:func:`align_records` for a pasted list, with the line spans the generator recorded.

    A record may align with a gold entry only when their line spans overlap (a record without a
    span falls back to the title rule alone). The similarity is the larger of the title token
    Jaccard similarity and the share of the gold title's tokens found in the record's text
    (a correctly cut reference whose title was read badly still aligns); it must be at least
    :data:`ALIGN_MIN`. The order-preserving alignment with the largest total similarity wins;
    among equal totals, the one with more records whose span equals the gold span (span
    tie-break), then the one that skips a gold entry first. A fragment, a heading or a merged
    entry that no gold entry takes stays unaligned."""
    recs = sorted(records, key=lambda r: (int(r.get("ordinal") or 0), str(r["record_id"])))
    golds = sorted(gold_entries, key=lambda e: int(e["order"]))
    n, m = len(recs), len(golds)
    sim: list[list[Fraction | None]] = [[None] * m for _ in range(n)]
    exact: list[list[int]] = [[0] * m for _ in range(n)]
    for i, r in enumerate(recs):
        span = _record_span(r)
        title = _tokens(str(r.get("title") or ""))
        text = _tokens(str(r.get("raw") or "")) | title
        for j, e in enumerate(golds):
            gspan = (int(e["line"]), int(e["end_line"]))
            if span is not None and (span[1] < gspan[0] or gspan[1] < span[0]):
                continue
            gt = _tokens(str((e.get("fields") or {}).get("title") or ""))
            value = max(_similarity(title, gt), _containment(gt, text))
            if value >= ALIGN_MIN:
                sim[i][j] = value
                exact[i][j] = int(span == gspan)
    zero = (Fraction(0), 0)
    best = [[zero] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            options = [best[i + 1][j], best[i][j + 1]]
            v = sim[i][j]
            if v is not None:
                nxt = best[i + 1][j + 1]
                options.append((v + nxt[0], exact[i][j] + nxt[1]))
            best[i][j] = max(options)
    out: dict[str, str] = {}
    i = j = 0
    while i < n and j < m:
        v = sim[i][j]
        if v is not None and best[i][j] == (v + best[i + 1][j + 1][0], exact[i][j] + best[i + 1][j + 1][1]):
            out[str(recs[i]["record_id"])] = str(golds[j]["key"])
            i += 1
            j += 1
        elif best[i][j] == best[i][j + 1]:
            j += 1
        else:
            i += 1
    return out


def pdf_document_id(case_id: str, track: str) -> str | None:
    """The extraction-gold document id of a PDF-track partition."""
    if track == "pdf":
        return f"{case_id}.pdf"
    if track.startswith("pdf-"):
        return f"{case_id}.{track.removeprefix('pdf-')}.pdf"
    return None


def record_key_map(projection: Projection, gold: GoldSet) -> dict[str, str]:
    """``record_id -> gold key`` for one partition: the record's own key for bib, bbl and tex
    tracks; the order-preserving title alignment for PDF tracks; the title alignment with
    line spans for paste-track documents (:func:`align_paste_records`)."""
    records = projection.data.get("records") or []
    if projection.partition_id in gold.paste:
        return align_paste_records(records, gold.paste[projection.partition_id]["entries"])
    doc = pdf_document_id(projection.case_id, projection.track)
    if doc is None:
        return {str(r["record_id"]): str(r["key"]) for r in records if r.get("key")}
    entries = (gold.extraction.get(doc) or {}).get("entries") or []
    return align_records(records, entries)
