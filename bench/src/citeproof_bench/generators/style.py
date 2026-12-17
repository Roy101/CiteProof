"""Suite ``S``: style-violation sets (EVALUATION.md section 2.11), ``.bst`` part.

For each official style, a clean subset of genuine works is rendered by sandboxed bibtex. The
render is the *expected* bibliography; the *actual* bibliography is the same ``.bbl`` with
controlled perturbations: about 40% of the entries get one perturbation, 10% two, and 50% stay
as clean controls. A perturbation is applied only where its target text is found in the
rendered entry (the gold field value located in the ``\\bibitem`` text), so every planted
violation is real; an entry where no perturbation applies stays a control.

Perturbations here: ``S-PUNCT``, ``S-DASH``, ``S-NAME``, ``S-ETAL``, ``S-CASE``, ``S-QUOTE``,
``S-VENUE``, ``S-DROP``, ``S-MOVE`` and ``S-ORDER``. ``S-LABEL`` (printed labels are computed
by LaTeX, not stored in a numeric ``.bbl``) and ``S-FONT`` (out of scope by design) are not
generated; CSL styles are not part of this build (see EVALUATION.md section 2.15).
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Final

from citeproof_bench.gold import GoldIssue
from citeproof_bench.pools import PoolWork
from citeproof_bench.seeds import shuffled

__all__ = ["GENERATOR", "PERTURBATIONS", "VERSION", "BblEntry", "perturb_bbl", "split_bbl"]

GENERATOR: Final = "style"
VERSION: Final = "1.0"
PERTURBATIONS: Final[tuple[str, ...]] = (
    "S-PUNCT", "S-DASH", "S-NAME", "S-ETAL", "S-CASE", "S-QUOTE", "S-VENUE", "S-DROP", "S-MOVE",
)  # fmt: skip
_RULE: Final = {code: ("CP-STYLE-001",) for code in PERTURBATIONS} | {"S-DASH": ("CP-STYLE-005",)}
_BIBITEM: Final = re.compile(r"\\bibitem(\[[^\]]*\])?\{([^}]*)\}")


@dataclass
class BblEntry:
    key: str
    head: str
    body: str


@dataclass
class StyleResult:
    bbl: str
    issues: list[GoldIssue] = field(default_factory=list)
    applied: dict[str, list[str]] = field(default_factory=dict)


def split_bbl(text: str) -> tuple[str, list[BblEntry], str]:
    """Preamble, entries and the closing part of a ``thebibliography`` ``.bbl``."""
    matches = list(_BIBITEM.finditer(text))
    if not matches:
        return text, [], ""
    end = text.rfind("\\end{thebibliography}")
    preamble = text[: matches[0].start()]
    entries: list[BblEntry] = []
    for i, m in enumerate(matches):
        stop = matches[i + 1].start() if i + 1 < len(matches) else end
        entries.append(BblEntry(key=m.group(2), head=m.group(0), body=text[m.end() : stop]))
    return preamble, entries, text[end:]


def join_bbl(preamble: str, entries: list[BblEntry], tail: str) -> str:
    return preamble + "".join(e.head + e.body for e in entries) + tail


def _find_ci(body: str, needle: str) -> int:
    """Position of ``needle`` in ``body`` ignoring case and LaTeX braces/ties; -1 if absent."""
    if not needle:
        return -1
    return body.lower().find(needle.lower())


def _authors_block(body: str) -> tuple[int, int] | None:
    """The span of the author list: up to the first ``\\newblock`` or the first quote/title."""
    m = re.search(r"\\newblock|``|\\emph|\\textit", body)
    if not m or m.start() < 3:
        return None
    return 0, m.start()


def _apply(code: str, e: BblEntry, w: PoolWork, rng: random.Random) -> str | None:
    b = e.body
    f = w.fields
    if code == "S-DASH":
        m = re.search(r"(\d+)--(\d+)", b)
        return b[: m.start()] + f"{m.group(1)}-{m.group(2)}" + b[m.end() :] if m else None
    if code == "S-PUNCT":
        span = _authors_block(b)
        if span is None:
            return None
        seg = b[span[0] : span[1]]
        for old, new in ((".\n", ",\n"), (". ", ", "), (", ", ". ")):
            i = seg.rfind(old)
            if i > 0:
                return b[:i] + new + b[i + len(old) :]
        return None
    if code == "S-NAME":
        span = _authors_block(b)
        if span is None:
            return None
        seg = b[span[0] : span[1]]
        if " and " in seg:
            return seg.replace(" and ", " \\& ", 1) + b[span[1] :]
        if "\\&" in seg:
            return seg.replace("\\&", "and", 1) + b[span[1] :]
        return None
    if code == "S-ETAL":
        span = _authors_block(b)
        if span is None or len(f.authors) < 3:
            return None
        seg = b[span[0] : span[1]]
        cut = re.search(r",|\band\b|\\&", seg)
        if not cut:
            return None
        rest_end = re.search(r"[.,]\s*$", seg.rstrip()) or None
        ending = seg.rstrip()[-1] if rest_end else "."
        return seg[: cut.start()] + " et~al" + ending + "\n" + b[span[1] :]
    if code in ("S-CASE", "S-QUOTE"):
        title = (f.title or "").split(":")[0].strip()
        words = title.split()
        if len(words) < 3:
            return None
        probe = " ".join(words[:2])
        i = _find_ci(b, probe)
        if i < 0:
            return None
        if code == "S-CASE":
            seg_end = b.find("\n\\newblock", i)
            seg_end = seg_end if seg_end > 0 else min(len(b), i + len(title) + 20)
            seg = b[i:seg_end]
            upper = sum(1 for x in seg.split() if x[:1].isupper())
            if upper > len(seg.split()) / 2:
                new = seg[:1] + re.sub(r"(?<= )([A-Z])(?=[a-z])", lambda m: m.group(1).lower(), seg[1:])
            else:
                new = re.sub(r"(?<= )([a-z])(?=[a-z]{3,})", lambda m: m.group(1).upper(), seg)
            return b[:i] + new + b[seg_end:] if new != seg else None
        q = b.rfind("``", 0, i + 1)
        if q >= 0 and i - q <= 3:
            close = b.find("''", i)
            if close < 0:
                return None
            return b[:q] + b[q + 2 : close] + b[close + 2 :]
        end = b.find("\n", i)
        end = end if end > 0 else len(b)
        return b[:i] + "``" + b[i:end].rstrip() + "''" + b[end:]
    if code == "S-VENUE":
        if not f.container or not f.container_short or f.container_short.lower() == f.container.lower():
            return None
        i = _find_ci(b, f.container)
        if i >= 0:
            return b[:i] + f.container_short + b[i + len(f.container) :]
        i = _find_ci(b, f.container_short)
        if i >= 0:
            return b[:i] + f.container + b[i + len(f.container_short) :]
        return None
    if code == "S-DROP":
        for value, pattern in ((f.volume, r"(vol\.~|volume~)?{v}"), (f.pages, r"(pp\.~?|pages~)?{v}")):
            if not value:
                continue
            v = re.escape(value.replace("-", "--").replace("----", "--"))
            m = re.search(pattern.replace("{v}", v), b)
            if m:
                s, t = m.start(), m.end()
                if b[t : t + 2] in (", ", ": ", "):"):
                    t += 2
                elif b[s - 2 : s] == ", ":
                    s -= 2
                return b[:s] + b[t:]
        return None
    if code == "S-MOVE":
        if f.year is None:
            return None
        y = str(f.year)
        hits = [m.start() for m in re.finditer(rf"(?<!\d){y}(?!\d)", b)]
        if len(hits) != 1:
            return None
        i = hits[0]
        s, t = i, i + 4
        while s > 0 and b[s - 1] in " ,(":
            s -= 1
        while t < len(b) and b[t] in ").":
            t += 1
        stripped = b[:s] + b[t:]
        span = _authors_block(stripped)
        if span is None:
            return None
        seg = stripped[: span[1]].rstrip()
        return seg + f" ({y})" + "\n" + stripped[span[1] :]
    raise ValueError(code)


def perturb_bbl(
    text: str,
    works: dict[str, PoolWork],
    keys: dict[str, str],
    rng: random.Random,
    *,
    case_id: str,
    split: str,
    ordered: bool,
) -> StyleResult:
    """Perturb a rendered ``.bbl``; ``keys`` maps citation key -> logical key."""
    preamble, entries, tail = split_bbl(text)
    result = StyleResult(bbl=text)
    plan: list[int] = []
    for _ in range(len(entries)):
        r = rng.random()
        plan.append(0 if r < 0.5 else (1 if r < 0.9 else 2))
    for e, n in zip(entries, plan, strict=True):
        w = works[e.key]
        done: list[str] = []
        for code in shuffled(rng, list(PERTURBATIONS)):
            if len(done) >= n:
                break
            new = _apply(code, e, w, rng)
            if new is None or new == e.body:
                continue
            e.body = new
            done.append(code)
            result.issues.append(
                GoldIssue(
                    case_id=case_id,
                    suite="S",
                    split=split,
                    track="bbl",
                    code=code,
                    rule_ids=_RULE[code],
                    logical_key=keys[e.key],
                )
            )
        result.applied[e.key] = done
    if ordered and len(entries) >= 4 and rng.random() < 0.8:
        i = rng.randrange(0, len(entries) - 1)
        entries[i], entries[i + 1] = entries[i + 1], entries[i]
        for k in (entries[i].key, entries[i + 1].key):
            result.issues.append(
                GoldIssue(
                    case_id=case_id,
                    suite="S",
                    split=split,
                    track="bbl",
                    code="S-ORDER",
                    rule_ids=("CP-STYLE-002", "CP-STYLE-008"),
                    logical_key=keys[k],
                )
            )
            result.applied.setdefault(k, []).append("S-ORDER")
    for e in entries:
        if not result.applied.get(e.key):
            result.issues.append(
                GoldIssue(
                    case_id=case_id,
                    suite="S",
                    split=split,
                    track="bbl",
                    code="S-CONTROL",
                    rule_ids=("CP-STYLE-001", "CP-STYLE-005"),
                    logical_key=keys[e.key],
                    polarity="forbidden",
                )
            )
    result.bbl = join_bbl(preamble, entries, tail)
    return result
