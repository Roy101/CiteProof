"""Pure helpers behind the pages: the byte-preserving TOML edit of the user configuration, the
side-by-side token diff, the per-metric blocks and the rule configuration script."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from citeproof.model.enums import Population
from citeproof.model.metrics import MetricValue
from citeproof.model.render import TokenOp
from citeproof.pipeline.project_admin import apply_toml_edits
from citeproof.pipeline.stages.stats import load_metric_definitions
from citeproof.web.views_more import SideToken, metric_blocks, side_tokens

STATIC_JS = Path(__file__).resolve().parents[3] / "src" / "citeproof" / "web" / "static" / "js"


# ----------------------------------------------------------------------------- TOML edits
def test_toml_edit_keeps_every_other_byte() -> None:
    text = '# mine\n[network]\n# the pool\nmode = "online"\n\n[privacy]\nallow_search = true # keep\n'
    out = apply_toml_edits(text, [(("network",), "mode", "offline")])
    assert out == text.replace('mode = "online"', 'mode = "offline"')


def test_toml_edit_adds_keys_and_tables() -> None:
    text = '[network]\nmode = "online"\n'
    out = apply_toml_edits(
        text,
        [
            (("network",), "contact_email", "a@example.org"),
            (("providers", "openalex"), "api_key", 'k"\\y'),
            (("privacy",), "allowed_identifier_types", ["doi", "arxiv"]),
        ],
    )
    assert out is not None and out.startswith(text)
    assert tomllib.loads(out) == {
        "network": {"mode": "online", "contact_email": "a@example.org"},
        "providers": {"openalex": {"api_key": 'k"\\y'}},
        "privacy": {"allowed_identifier_types": ["doi", "arxiv"]},
    }


def test_toml_edit_replaces_a_multiline_array_and_removes_keys() -> None:
    text = '[privacy]\nallowed_identifier_types = [\n  "doi",\n  "isbn",\n]\nallow_search = true\n'
    out = apply_toml_edits(
        text, [(("privacy",), "allowed_identifier_types", ["doi"]), (("privacy",), "allow_search", None)]
    )
    assert out is not None
    assert tomllib.loads(out) == {"privacy": {"allowed_identifier_types": ["doi"]}}


@pytest.mark.parametrize(
    "text",
    [
        "providers = { dblp = { enabled = true } }\n",
        "providers.dblp.enabled = true\n",
        "[network\n",
    ],
)
def test_toml_layouts_that_cannot_be_edited_safely_give_none(text: str) -> None:
    assert apply_toml_edits(text, [(("providers", "dblp"), "enabled", False)]) is None


def test_toml_edit_keeps_crlf_line_ends() -> None:
    text = '[network]\r\nmode = "online"\r\n'
    out = apply_toml_edits(text, [(("network",), "contact_email", "a@example.org")])
    assert out is not None and "\n" not in out.replace("\r\n", "")


# ----------------------------------------------------------------------------- token diff
def test_side_tokens_mark_only_the_differing_tokens() -> None:
    ops = [
        TokenOp(op="equal", expected="Attention is", actual="Attention is"),
        TokenOp(op="replace", expected="everything", actual="all"),
        TokenOp(op="equal", expected="you need.", actual="you need."),
        TokenOp(op="delete", expected="Extra.", actual=""),
        TokenOp(op="insert", expected="", actual="In NeurIPS."),
    ]
    left, right, changes = side_tokens(ops, "", "")
    assert changes == 3
    assert left == (
        SideToken("Attention is", False),
        SideToken("everything", True),
        SideToken("you need.", False),
        SideToken("Extra.", True),
    )
    assert right == (
        SideToken("Attention is", False),
        SideToken("all", True),
        SideToken("you need.", False),
        SideToken("In NeurIPS.", True),
    )


def test_side_tokens_without_ops_compare_the_texts() -> None:
    assert side_tokens([], "Same.", "Same.") == (
        (SideToken("Same.", False),),
        (SideToken("Same.", False),),
        0,
    )
    left, right, changes = side_tokens([], "A.", "")
    assert left == (SideToken("A.", False),) and right == () and changes == 1


# ----------------------------------------------------------------------------- metric blocks
def _value(key: str, population: Population, stratum: str = "", **kw: object) -> MetricValue:
    return MetricValue.model_validate(
        {"key": key, "version": "1.0.0", "population": population, "stratum": stratum, **kw}
    )


def test_metric_blocks_cover_every_definition_and_both_populations() -> None:
    definitions = load_metric_definitions()
    by_key = {d.key: d for d in definitions}
    ratio = by_key["doi_coverage"]
    dist = by_key["type_distribution"]
    metrics = [
        _value(
            "doi_coverage",
            Population.ORIGINAL_ENTRIES,
            kind=ratio.kind,
            numerator=3,
            denominator=4,
            value="0.750000",
        ),
        _value(
            "doi_coverage",
            Population.UNIQUE_PUBLICATIONS,
            kind=ratio.kind,
            numerator=2,
            denominator=3,
            value="0.666667",
        ),
        _value(
            "type_distribution",
            Population.ORIGINAL_ENTRIES,
            kind=dist.kind,
            numerator=3,
            breakdown={"article": 1, "book": 2},
        ),
        _value(
            "type_distribution",
            Population.UNIQUE_PUBLICATIONS,
            kind=dist.kind,
            numerator=2,
            breakdown={"article": 1, "book": 1},
        ),
    ]
    blocks = metric_blocks(definitions, metrics)
    assert [b.definition.key for b in blocks] == [d.key for d in definitions]
    assert sum(b.computed for b in blocks) == 2
    cov = next(b for b in blocks if b.definition.key == "doi_coverage")
    assert cov.total_original is not None and cov.total_original.value == "0.750000"
    assert cov.total_unique is not None and cov.total_unique.numerator == 2
    assert cov.anchor == "metric-doi_coverage"
    types = next(b for b in blocks if b.definition.key == "type_distribution")
    # most frequent first, ties by name
    assert [(r.bucket, r.original, r.unique) for r in types.buckets] == [("book", 2, 1), ("article", 1, 1)]


# ----------------------------------------------------------------------------- script
def test_rules_script_builds_no_markup_from_strings() -> None:
    source = (STATIC_JS / "rules.js").read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "fetch("):
        assert banned not in source, banned
    assert '"use strict"' in source
