"""Diagnostic template registry (``core.diagnostics.TEMPLATES``): shape, rendering and helpers."""

from __future__ import annotations

import re
from string import Template

import pytest
from pydantic import ValidationError

from citeproof.core.diagnostics import TEMPLATES, diagnostic, render, template_args
from citeproof.model.fields import Diagnostic
from citeproof.model.location import SourceLocation

CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
FAMILIES = {
    "approval",
    "aux",
    "bbl",
    "bcf",
    "bib",
    "config",
    "duplicates",
    "engine",
    "pdf",
    "reflist",
    "snapshot",
    "stats",
    "suppression",
    "tex",
}

# Codes the specifications name explicitly (ARCHITECTURE.md, docs/research/08, 09 and 11).
SPEC_NAMED = [
    "approval.orphaned",
    "bbl.biblatex_version_unsupported",
    "bbl.unknown_macro",
    "bbl.unparsed_item",
    "bib.block_failed",
    "bib.crossref_missing",
    "bib.duplicate_field",
    "bib.duplicate_key",
    "bib.encoding_fallback",
    "bib.size_limit",
    "bib.unbalanced_braces",
    "bib.undefined_macro",
    "config.secret_in_project_file",
    "duplicates.identifier_conflict",
    "engine.message",
    "engine.replay_differs",
    "engine.resource_limit",
    "engine.timeout",
    "engine.unavailable",
    "pdf.anchor_mismatch",
    "pdf.encrypted",
    "pdf.no_reference_section",
    "pdf.no_text_layer",
    "pdf.numbering_gap",
    "pdf.outside_page_box",
    "pdf.page_time_budget",
    "suppression.expired",
    "suppression.missing_justification",
    "suppression.unused",
    "tex.macro_cite_command",
    "tex.unbalanced_braces",
    "tex.unknown_cite_command",
    "tex.unreadable_include",
]


def _sample_args(code: str) -> dict[str, str]:
    return {name: f"v-{name}" for name in template_args(code)}


def test_registry_is_sorted_and_nonempty() -> None:
    assert list(TEMPLATES) == sorted(TEMPLATES)
    assert len(TEMPLATES) >= len(SPEC_NAMED)


@pytest.mark.parametrize("code", SPEC_NAMED)
def test_spec_named_code_is_registered(code: str) -> None:
    assert code in TEMPLATES


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_every_family_is_seeded(family: str) -> None:
    assert any(code.split(".", 1)[0] == family for code in TEMPLATES)


@pytest.mark.parametrize("code", sorted(TEMPLATES))
def test_code_shape(code: str) -> None:
    assert CODE_RE.match(code), code
    assert code.split(".", 1)[0] in FAMILIES
    # Diagnostic.code's own validator accepts it.
    Diagnostic(code=code, args=_sample_args(code))


@pytest.mark.parametrize("code", sorted(TEMPLATES))
def test_template_is_valid_and_uses_braced_placeholders(code: str) -> None:
    text = TEMPLATES[code]
    tpl = Template(text)
    assert tpl.is_valid(), code
    assert text.strip() == text and text
    # Only ${name} placeholders: removing them leaves no '$'.
    assert "$" not in re.sub(r"\$\{[a-z][a-z0-9_]*\}", "", text), code


@pytest.mark.parametrize("code", sorted(TEMPLATES))
def test_every_template_renders_with_its_documented_args(code: str) -> None:
    args = _sample_args(code)
    d = diagnostic(code, args)
    msg = render(d)
    assert "${" not in msg
    assert msg == Template(TEMPLATES[code]).substitute(args)
    for value in args.values():
        assert value in msg


def test_render_keeps_missing_args_visible() -> None:
    d = Diagnostic(code="bib.undefined_macro", args={})
    assert render(d) == "Macro '${macro}' is not defined."


def test_render_examples() -> None:
    d = diagnostic("bib.duplicate_field", {"field": "title", "key": "smith2020"})
    assert render(d) == "Field 'title' occurs more than once in 'smith2020'."
    d = diagnostic("pdf.page_time_budget", {"page": "7"})
    assert render(d) == "Page 7 exceeded the extraction time budget."
    d = diagnostic("aux.no_bibdata")
    assert render(d).startswith("The .aux file has no \\bibdata command")


def test_template_args_sorted_and_unique() -> None:
    assert template_args("engine.replay_differs") == ("engine", "local", "recorded")
    assert template_args("pdf.encrypted") == ()


def test_diagnostic_helper_rejects_unknown_code() -> None:
    with pytest.raises(KeyError):
        diagnostic("bib.no_such_code")


def test_diagnostic_helper_rejects_missing_and_extra_args() -> None:
    with pytest.raises(ValueError, match="takes args"):
        diagnostic("bib.duplicate_field", {"field": "title"})
    with pytest.raises(ValueError, match="takes args"):
        diagnostic("bib.duplicate_field", {"field": "title", "key": "k", "extra": "x"})


def test_diagnostic_helper_carries_location() -> None:
    loc = SourceLocation(path="refs.bib", line=3)
    d = diagnostic("tex.unbalanced_braces", {"line": "3"}, location=loc)
    assert d.location == loc and d.args == {"line": "3"}


def test_diagnostic_args_stay_deterministic() -> None:
    # Host paths and object reprs in args are rejected by the model (DeterministicText).
    with pytest.raises(ValidationError):
        diagnostic("tex.unreadable_include", {"path": "/home/user/paper/intro.tex"})
    with pytest.raises(ValidationError):
        diagnostic("bib.block_failed", {"reason": "<object at 0x7f3a12345678>"})
