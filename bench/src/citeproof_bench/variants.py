"""Configuration variants and matcher variants of the ablations (EVALUATION.md section 7).

**Configuration variants** are ``--set`` overrides (and, for some ablations, another recording
profile, a derived fault snapshot set or an offline mode) applied to a replay. They are read
from ``bench/data/variants/*.toml``:

.. code-block:: toml

    [[variant]]
    name = "a2-upper-8000"
    ablation = "A2"
    overrides = ["matching.upper=8000"]
    description = "..."

    [[grid]]                       # expanded by :func:`expand_grid`
    kind = "set_levels"            # one variant per non-default level of one setting
    ablation = "A2"
    key = "matching.upper"
    levels = [8000, 9000, ...]
    default = 12000

Grid kinds: ``set_levels``, ``provider_subsets`` (every subset of the listed search
registries times the on/off switches, A4), ``rule_categories`` (every built-in rule category
disabled in turn, A3; the rule ids come from CiteProof's packaged rule files) and
``derived_faults`` (every derived fault snapshot set in ``release.json``, A5).

**Matcher variants** (A1, the one documented exception to black-box use): the harness runs
``citeproof check`` in a fresh Python process (``python -m citeproof_bench.variants matcher
NAME -- ARGS``) after replacing one matching function of ``citeproof.core.matching``. The
recorded candidates are re-scored and the unmodified decision table
(``citeproof.core.verdict.policy.decide``) is applied to the new match results. The variants:

* ``exact-title``: MATCH iff a title key of the entry equals one of the candidate (b);
* ``rule-baseline``: MATCH iff the title similarity is at least ``matching.title_similar``, the
  first authors' family names are compatible and the years differ by at most one (c);
* ``sbmv-crossref``: MATCH iff the candidate comes from Crossref and passes the SBMV
  validation ported from Crossref's marple (``citeproof.core.matching.scoring.sbmv``, which
  uses ``anyascii``) (d);
* ``title-levenshtein`` / ``title-jaccard``: the Fellegi-Sunter matcher with the title
  comparator replaced by the normalized Levenshtein ratio or by the token Jaccard index (e).

For (b)-(d) every other candidate is a NON_MATCH; an identifier that resolves to another work
stays a NON_MATCH (that check belongs to the protocol, not to the matcher). The fixed-weight
Fellegi-Sunter matcher with the Indel ratio is the product itself, variant (a).
"""

from __future__ import annotations

import dataclasses
import itertools
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

__all__ = [
    "MATCHER_VARIANTS",
    "Variant",
    "apply_matcher",
    "expand_grid",
    "load_variants",
    "main",
    "rule_ids_by_category",
]

BENCH_ROOT: Final = Path(__file__).resolve().parents[2]
VARIANTS_DIR: Final = BENCH_ROOT / "data" / "variants"

#: Replay modes: a snapshot replay, or ``--offline`` with a warm or an empty cache (A6).
MODES: Final = ("replay", "offline-warm", "offline-empty")

#: The public-track providers whose subsets A4 enumerates.
SEARCH_REGISTRIES: Final = ("crossref", "datacite", "openalex", "dblp")
SWITCHES: Final = ("doi_ra", "arxiv")


@dataclass(frozen=True)
class Variant:
    """One ablation level: what changes relative to the default replay."""

    name: str
    ablation: str | None = None
    overrides: tuple[str, ...] = ()
    matcher: str | None = None
    profile: str = "public"
    derived: str | None = None
    mode: str = "replay"
    strict: bool = False
    description: str = ""
    factor: dict[str, Any] = field(default_factory=dict)

    def jsonable(self) -> dict[str, Any]:
        return {
            "ablation": self.ablation,
            "derived": self.derived,
            "description": self.description,
            "factor": dict(sorted(self.factor.items())),
            "matcher_variant": self.matcher,
            "mode": self.mode,
            "name": self.name,
            "overrides": list(self.overrides),
            "profile": self.profile,
            "strict": self.strict,
        }


#: The default configuration: the public recording replayed strictly with no override.
DEFAULT: Final = Variant(
    name="default", strict=True, description="default configuration, strict replay of the public track"
)


def _variant(obj: Mapping[str, Any]) -> Variant:
    unknown = set(obj) - {f.name for f in dataclasses.fields(Variant)}
    if unknown:
        raise ValueError(f"unknown variant fields {sorted(unknown)}")
    v = Variant(
        name=str(obj["name"]),
        ablation=obj.get("ablation"),
        overrides=tuple(str(s) for s in obj.get("overrides", ())),
        matcher=obj.get("matcher"),
        profile=str(obj.get("profile", "public")),
        derived=obj.get("derived"),
        mode=str(obj.get("mode", "replay")),
        strict=bool(obj.get("strict", False)),
        description=str(obj.get("description", "")),
        factor=dict(obj.get("factor", {})),
    )
    if v.mode not in MODES:
        raise ValueError(f"{v.name}: unknown mode {v.mode!r}")
    if v.matcher is not None and v.matcher not in MATCHER_VARIANTS:
        raise ValueError(f"{v.name}: unknown matcher variant {v.matcher!r}")
    return v


def _toml_value(value: Any) -> str:
    """A ``--set`` value: TOML literal syntax (strings quoted only when needed)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(f'"{v}"' for v in value) + "]"
    return str(value)


def rule_ids_by_category() -> dict[str, list[str]]:
    """Built-in rule ids per category, read from CiteProof's packaged rule files."""
    import importlib.resources

    from ruamel.yaml import YAML

    yaml = YAML(typ="safe")
    out: dict[str, list[str]] = {}
    root = importlib.resources.files("citeproof") / "data" / "rules"
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.name.endswith((".yaml", ".yml")):
            continue
        doc = yaml.load(entry.read_text(encoding="utf-8"))
        rules = doc.get("rules", doc) if isinstance(doc, dict) else doc
        for rule in rules or []:
            if isinstance(rule, dict) and "id" in rule and "category" in rule:
                out.setdefault(str(rule["category"]), []).append(str(rule["id"]))
    return {k: sorted(set(v)) for k, v in sorted(out.items())}


def expand_grid(grid: Mapping[str, Any], *, derived_sets: Sequence[str] = ()) -> list[Variant]:
    """The variants of one ``[[grid]]`` table (see the module docstring)."""
    kind = grid["kind"]
    ablation = grid.get("ablation")
    out: list[Variant] = []
    if kind == "set_levels":
        key = str(grid["key"])
        default = grid.get("default")
        for level in grid["levels"]:
            if level == default:
                continue
            text = _toml_value(level)
            out.append(
                Variant(
                    name=f"{str(ablation).lower()}-{key.split('.')[-1].replace('_', '-')}-{text}",
                    ablation=ablation,
                    overrides=(f"{key}={text}",),
                    description=f"{key} = {text} (default {_toml_value(default)})",
                    factor={"key": key, "level": level, "default": default},
                )
            )
    elif kind == "provider_subsets":
        registries = tuple(grid.get("registries", SEARCH_REGISTRIES))
        switches = tuple(grid.get("switches", SWITCHES))
        names = registries + switches
        for bits in itertools.product((True, False), repeat=len(names)):
            enabled = {n for n, on in zip(names, bits, strict=True) if on}
            if len(enabled) == len(names):
                continue  # the default configuration
            off = [n for n in names if n not in enabled]
            out.append(
                Variant(
                    name=f"{str(ablation).lower()}-off-" + "-".join(off),
                    ablation=ablation,
                    overrides=tuple(f"providers.{n}.enabled=false" for n in off),
                    description="disabled: " + ", ".join(off),
                    factor={"enabled": sorted(enabled), "disabled": off},
                )
            )
    elif kind == "rule_categories":
        by_cat = rule_ids_by_category()
        for cat in grid.get("categories", sorted(by_cat)):
            ids = by_cat.get(cat, [])
            if not ids:
                continue
            out.append(
                Variant(
                    name=f"{str(ablation).lower()}-minus-{cat}",
                    ablation=ablation,
                    overrides=("rules.disabled=" + _toml_value(ids),),
                    description=f"built-in rules minus category {cat} ({len(ids)} rules)",
                    factor={"category": cat, "rules": ids},
                )
            )
    elif kind == "derived_faults":
        for name in sorted(derived_sets):
            out.append(
                Variant(
                    name=f"{str(ablation).lower()}-{name}",
                    ablation=ablation,
                    derived=name,
                    strict=bool(grid.get("strict", False)),
                    description=f"derived fault snapshots {name}",
                    factor={"fault": name, "provider": name.split("-", 1)[0]},
                )
            )
    else:
        raise ValueError(f"unknown grid kind {kind!r}")
    return out


def load_variants(directory: Path = VARIANTS_DIR, *, derived_sets: Sequence[str] = ()) -> dict[str, Variant]:
    """Every variant of every ``*.toml`` file in ``directory`` (plus ``default``)."""
    out: dict[str, Variant] = {DEFAULT.name: DEFAULT}
    for path in sorted(directory.glob("*.toml")):
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
        items = [_variant(v) for v in doc.get("variant", [])]
        for grid in doc.get("grid", []):
            items.extend(expand_grid(grid, derived_sets=derived_sets))
        for v in items:
            if v.name in out:
                raise ValueError(f"duplicate variant {v.name!r} ({path.name})")
            out[v.name] = v
    return out


# ============================================================================ matcher variants


def _assess_inputs(args: Sequence[Any], kwargs: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    """(entry, member, cfg) of a call ``resolver._assess(record_id, entry, member, cluster_id,
    cfg, ...)``, positional or by keyword (the signature is pinned by a test)."""
    names = ("record_id", "entry", "member", "cluster_id", "cfg")
    bound = dict(zip(names, args, strict=False)) | dict(kwargs)
    return bound["entry"], bound["member"], bound["cfg"]


def _keep_match_competitors(original: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap ``policy._alternatives`` so that every MATCH-level competitor stays among the
    alternatives of the verification result.

    The product's matcher only reaches MATCH above ``matching.upper``, so the alternatives
    (candidates above ``matching.lower``) always contain the competitors that make a result
    AMBIGUOUS. A decision variant can call a candidate MATCH whatever its Fellegi-Sunter weight;
    without this step such a low-weight competitor makes the result AMBIGUOUS while missing from
    the alternatives, which the result model rejects (the A1 exact-title variant failed on two
    partitions of the v1 pilot this way)."""

    def alternatives(resolution: Any, best: Any, cfg: Any, extra: Iterable[str] = ()) -> Any:
        keep = (*extra, *(c.candidate_id for c in resolution.competitors))
        return original(resolution, best, cfg, keep)

    return alternatives


def _patch_decision(name: str, decide: Callable[..., bool]) -> None:
    """Wrap ``resolver._assess`` so that each candidate's decision is ``decide(entry, view,
    candidate, cfg)`` (MATCH when true, NON_MATCH otherwise), keeping the identifier check, and
    keep MATCH-level competitors among the alternatives (:func:`_keep_match_competitors`)."""
    from citeproof.core.matching import resolver
    from citeproof.core.verdict import policy
    from citeproof.model.enums import MatchDecision
    from citeproof.model.matching import MatchResult, TraceStep

    original = resolver._assess

    def assess(*args: Any, **kwargs: Any) -> Any:
        a = original(*args, **kwargs)
        entry, member, cfg = _assess_inputs(args, kwargs)
        ok = (not a.resolves_elsewhere) and decide(entry, member.view, member.candidate, cfg)
        decision = MatchDecision.MATCH if ok else MatchDecision.NON_MATCH
        res = a.result
        step = TraceStep(step="decision", rule="bench.matcher_variant@1", result=decision.value, detail=name)
        payload = {f: getattr(res, f) for f in type(res).model_fields}
        payload.update(decision=decision, trace=(*res.trace, step))
        return dataclasses.replace(a, result=MatchResult.model_validate(payload))

    resolver._assess = assess
    policy._alternatives = _keep_match_competitors(policy._alternatives)


def _exact_title(entry: Any, view: Any, candidate: Any, cfg: Any) -> bool:
    return bool(set(entry.title_keys) & set(view.title_keys))


def _rule_baseline(entry: Any, view: Any, candidate: Any, cfg: Any) -> bool:
    from citeproof.core.matching.comparators import families_compatible, title_similarity, year_gap

    best = title_similarity(entry, view)
    if best is None or best[0] < cfg.title_similar:
        return False
    if not entry.author_families or not view.author_families:
        return False
    if not families_compatible(entry.author_families[0], view.author_families[0]):
        return False
    gap = year_gap(entry, view)
    return gap is not None and gap <= 1


def _sbmv_crossref(entry: Any, view: Any, candidate: Any, cfg: Any) -> bool:
    from citeproof.core.matching.comparators import compare_venue, title_similarity
    from citeproof.core.matching.scoring import sbmv

    if candidate.provider_record.provider != "crossref":
        return False
    best = title_similarity(entry, view)
    level, _, _ = compare_venue(entry, view)
    return sbmv(entry, view, None if best is None else best[0], level, cfg).passed


def _levenshtein(a: str, b: str) -> float:
    from rapidfuzz.distance import Levenshtein

    return round(float(Levenshtein.normalized_similarity(a, b)), 6)


def _jaccard(a: str, b: str) -> float:
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    return round(len(ta & tb) / len(ta | tb), 6)


#: Modules whose ``title_similarity`` binding the title-comparator variants replace (the
#: matching and verdict modules; consistency and duplicate detection keep the product's).
TITLE_MODULES: Final = (
    "citeproof.core.matching.comparators",
    "citeproof.core.matching.constraints",
    "citeproof.core.verdict.signals",
    "citeproof.core.verdict.policy",
)


def _patch_title_ratio(ratio: Callable[[str, str], float]) -> None:
    import importlib

    def title_similarity(a: Any, b: Any) -> tuple[float, str, str] | None:
        if not a.title_keys or not b.title_keys:
            return None
        best: tuple[float, str, str] | None = None
        for ka in a.title_keys:
            for kb in b.title_keys:
                s = 1.0 if ka == kb else ratio(ka, kb)
                cand = (s, ka, kb)
                if best is None or (-cand[0], cand[1], cand[2]) < (-best[0], best[1], best[2]):
                    best = cand
        return best

    for name in TITLE_MODULES:
        module = importlib.import_module(name)
        module.title_similarity = title_similarity  # type: ignore[attr-defined]


#: Matcher variant name -> patch.
MATCHER_VARIANTS: Final[dict[str, Callable[[], None]]] = {
    "exact-title": lambda: _patch_decision("exact-title", _exact_title),
    "rule-baseline": lambda: _patch_decision("rule-baseline", _rule_baseline),
    "sbmv-crossref": lambda: _patch_decision("sbmv-crossref", _sbmv_crossref),
    "title-levenshtein": lambda: _patch_title_ratio(_levenshtein),
    "title-jaccard": lambda: _patch_title_ratio(_jaccard),
}


def apply_matcher(name: str) -> None:
    """Install matcher variant ``name`` in this process (before CiteProof runs)."""
    MATCHER_VARIANTS[name]()


def main(argv: Iterable[str] | None = None) -> int:
    """``python -m citeproof_bench.variants matcher NAME -- CITEPROOF-ARGS``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3 or args[0] != "matcher" or args[2] != "--":
        sys.stderr.write("usage: python -m citeproof_bench.variants matcher NAME -- CITEPROOF-ARGS\n")
        return 2
    name = args[1]
    if name not in MATCHER_VARIANTS:
        sys.stderr.write(f"unknown matcher variant {name!r}\n")
        return 2
    apply_matcher(name)
    from citeproof.cli import main as citeproof_main

    sys.argv = ["citeproof", *args[3:]]
    try:
        citeproof_main()
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
