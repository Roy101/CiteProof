"""Style compliance checks (CP-STYLE): rendered differences, citation order, unused fields,
field forms the style mishandles, engine warnings (RULE_SPECIFICATION.md section 5.2).

* ``style.rendered_diff`` (detector, entry): the printed reference differs from the rendering
  of the selected style: ``entry.style_token_ratio`` is below 1 for a compared reference.
  The token diff itself is in the run's ``StyleComparison``. The ratio is the
  :func:`content_token_ratio` of the comparison: a numeric label that differs only because the
  entry stands at another position of the list (``[7]`` printed, ``[6]`` rendered, nothing
  else different) is not a difference of the entry. The position is the list order, which
  CP-STYLE-002 and CP-STYLE-008 judge.
* ``style.citation_order`` (detector, citation): ``citation.order_violation_labels`` names
  numeric labels first cited out of sequence; one sub-finding per label.
* ``style.unused_field`` (detector, entry): fields the entry itself writes that the ``.bst``
  does not declare in its ``ENTRY`` block (``ctx.style_fields``), except the ``ignore`` list;
  one sub-finding per field. Unknown when the style's field list is unknown.
* ``style.field_format`` (detector, entry): a field written in a form the style handles badly;
  one sub-finding per field and aspect:

  - ``page_dash``: a page range with a single hyphen (``1-5``); the expected form is ``1--5``.
    Only for styles that print the field as written: the standard bibtex styles (their
    ``n.dashify``) and biber repair a single hyphen, so the built-in CP-STYLE-005 does not
    use this aspect;
  - ``et_al_literal``: ``et al.`` written as a name in ``author`` / ``editor`` instead of
    ``and others``; the expected value replaces a trailing ``and et al.`` with ``and others``;
  - ``doi_resolver_prefix``: the ``doi`` field holds a resolver URL or a ``doi:`` prefix,
    which styles print a second time; the expected value is the bare DOI.

* ``style.engine_warnings`` (detector, entry): the style engine reported findings for the
  entry's key (``entry.render_findings``, codes of the ``.blg`` parser); one sub-finding per
  code, with a fixed description of the code.

All checks are pure functions of the subject and their params; values are read as written in
the ``.bib`` (raw text, LaTeX kept) where the form matters.
"""

from __future__ import annotations

import re
from typing import Final, Literal

from pydantic import Field

from citeproof.core.rules.checks.common import NoParams, field_text, raw_text
from citeproof.core.rules.registry import CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.render import StyleComparison
from citeproof.model.rules_context import CheckInput, CheckOutcome, FieldFacts, SubFinding

__all__ = [
    "CHECKS",
    "ENGINE_WARNING_TEXT",
    "FieldFormatParams",
    "UnusedFieldParams",
    "content_token_ratio",
    "format_ratio",
]

Aspect = Literal["page_dash", "et_al_literal", "doi_resolver_prefix"]


class UnusedFieldParams(CPModel):
    ignore: tuple[str, ...] = ()


class FieldFormatParams(CPModel):
    aspects: tuple[Aspect, ...] = Field(min_length=1)


def format_ratio(ratio: float) -> str:
    """A ratio with at most 6 decimals and no trailing zeros (``0.95``, ``1``)."""
    text = f"{ratio:.6f}".rstrip("0").rstrip(".")
    return text or "0"


# ----------------------------------------------------------------------------- rendered diff
_NUMERIC_LABEL: Final = re.compile(r"^\[(\d+)\] ")


def content_token_ratio(comparison: StyleComparison) -> float:
    """The token ratio of a style comparison without a positional numeric label difference.

    The comparison texts start with ``[n] `` when both sides carry a numeric label. When the
    labels differ and that label is the only difference, the entry is rendered as printed and
    only its position in the list differs, so the ratio is 1. Any other difference keeps the
    comparison's own ratio."""
    expected = _NUMERIC_LABEL.match(comparison.expected)
    actual = _NUMERIC_LABEL.match(comparison.actual)
    if expected is None or actual is None or expected.group(1) == actual.group(1):
        return comparison.token_ratio
    if len(comparison.ops) != 1:
        return comparison.token_ratio
    op = comparison.ops[0]
    if op.op == "replace" and op.expected == expected.group(1) and op.actual == actual.group(1):
        return 1.0
    return comparison.token_ratio


def _rendered_diff(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    ratio = entry.style_token_ratio
    if not entry.style_compared or ratio is None:
        return CheckOutcome(value=None)
    return CheckOutcome(value=ratio < 1.0, message_args={"ratio": format_ratio(ratio)})


# ----------------------------------------------------------------------------- citation order
def _citation_order(subject: CheckInput, params: NoParams) -> CheckOutcome:
    cit = subject.citation
    if cit is None:  # pragma: no cover
        return CheckOutcome(value=None)
    labels = sorted(set(cit.order_violation_labels))
    findings = tuple(SubFinding(discriminator=lb, message_args={"label": lb}) for lb in labels)
    return CheckOutcome(value=bool(findings), findings=findings)


# ----------------------------------------------------------------------------- unused fields
def _unused_field(subject: CheckInput, params: UnusedFieldParams) -> CheckOutcome:
    entry, ctx = subject.entry, subject.ctx
    if entry is None or ctx is None:  # pragma: no cover
        return CheckOutcome(value=None)
    if not ctx.style_fields:
        return CheckOutcome(value=None)  # the style's field list is unknown
    used = {f.casefold() for f in ctx.style_fields}
    ignored = {f.casefold() for f in params.ignore}
    findings = [
        SubFinding(discriminator=name, field=name)
        for name in sorted(entry.fields)
        if not entry.fields[name].inherited and name.casefold() not in used and name.casefold() not in ignored
    ]
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


# ----------------------------------------------------------------------------- field formats
_SINGLE_DASH_RANGE: Final = re.compile(r"^\s*([A-Za-z]*\d+[A-Za-z]*)\s*-\s*([A-Za-z]*\d+[A-Za-z]*)\s*$")
_ET_AL: Final = re.compile(r"^\{?\s*et\.?\s*al\.?\s*\}?$", re.IGNORECASE)
_TRAILING_ET_AL: Final = re.compile(r"\s+and\s+\{?\s*et\.?\s*al\.?\s*\}?\s*$", re.IGNORECASE)
_COMMA_ET_AL: Final = re.compile(r",\s*et\.?\s*al\.?\s*\}?\s*$", re.IGNORECASE)
_AND: Final = re.compile(r"\s+and\s+", re.IGNORECASE)
_DOI_PREFIX: Final = re.compile(r"^\s*(?:https?://(?:dx\.)?doi\.org/|doi:\s*)(10\.\S+)\s*$", re.IGNORECASE)


def _written(ff: FieldFacts) -> str | None:
    """The value as written (LaTeX kept), else the decoded value."""
    written = raw_text(ff)
    return written if written is not None else field_text(ff)


def _page_dash(name: str, ff: FieldFacts) -> SubFinding | None:
    text = _written(ff)
    if text is None:
        return None
    m = _SINGLE_DASH_RANGE.match(text)
    if m is None:
        return None
    return SubFinding(
        discriminator=f"{name}:page_dash",
        field=name,
        original=text,
        expected=f"{m.group(1)}--{m.group(2)}",
        message_args={"problem": "the page range uses a single hyphen; write it with '--' (an en dash)"},
    )


def _et_al(name: str, ff: FieldFacts) -> SubFinding | None:
    text = _written(ff)
    if text is None:
        return None
    names = _AND.split(text.strip())
    literal = any(_ET_AL.match(n.strip()) for n in names) or bool(_COMMA_ET_AL.search(names[-1]))
    if not literal:
        return None
    expected: str | None = None
    if _TRAILING_ET_AL.search(text):
        expected = _TRAILING_ET_AL.sub(" and others", text.rstrip())
    return SubFinding(
        discriminator=f"{name}:et_al_literal",
        field=name,
        original=text,
        expected=expected,
        message_args={"problem": "'et al.' is written as a name; end the list with 'and others' instead"},
    )


def _doi_prefix(name: str, ff: FieldFacts) -> SubFinding | None:
    text = _written(ff)
    if text is None:
        return None
    m = _DOI_PREFIX.match(text)
    if m is None:
        return None
    return SubFinding(
        discriminator=f"{name}:doi_resolver_prefix",
        field=name,
        original=text,
        expected=m.group(1),
        message_args={"problem": "the DOI is stored with a resolver prefix; store the bare DOI"},
    )


_ASPECT_FIELDS: Final = {
    "page_dash": (("pages", _page_dash),),
    "et_al_literal": (("author", _et_al), ("editor", _et_al)),
    "doi_resolver_prefix": (("doi", _doi_prefix),),
}


def _field_format(subject: CheckInput, params: FieldFormatParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    for aspect in sorted(set(params.aspects)):
        for name, detect in _ASPECT_FIELDS[aspect]:
            ff = entry.fields.get(name)
            if ff is None or ff.inherited:
                continue
            found = detect(name, ff)
            if found is not None:
                findings.append(found)
    findings.sort(key=lambda s: s.discriminator)
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


# ----------------------------------------------------------------------------- engine warnings
#: Fixed descriptions of the engine finding codes (``render.bibtex.parse_blg`` and the CSL engines).
ENGINE_WARNING_TEXT: Final[dict[str, str]] = {
    "bibtex.warning.missing_entry": "there is no database entry for this key",
    "bibtex.warning.empty_field": "a field the style prints is empty or missing",
    "bibtex.warning.undefined_string": "the entry uses an undefined @string macro",
    "bibtex.warning.other": "the style issued a warning",
    "bibtex.error.missing_field": "a field the style requires is missing",
    "bibtex.error.style": "the style reported an error",
    "bibtex.error.style_syntax": "the style file has a syntax error",
    "bibtex.error.repeated_entry": "the entry is defined more than once",
    "bibtex.error.database_syntax": "the entry has a syntax error",
    "bibtex.error.aux": "the citation could not be processed",
    "bibtex.error.fatal": "bibtex stopped with a fatal error",
    "bibtex.input.unsafe_key": "the key contains characters bibtex cannot process",
    "bibtex.input.unescaped_character": "a character has no LaTeX form and was passed unescaped",
    "bibtex.output.invalid_utf8": "the style cut a multi-byte character, so the output is not valid UTF-8",
}


def _engine_warnings(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    codes = sorted(set(entry.render_findings))
    findings = tuple(
        SubFinding(
            discriminator=code,
            message_args={"warning": ENGINE_WARNING_TEXT.get(code, f"engine message {code}")},
        )
        for code in codes
    )
    return CheckOutcome(value=bool(findings), findings=findings)


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec(
        name="style.citation_order",
        version="1.0.0",
        scope="citation",
        params_model=NoParams,
        fn=_citation_order,
        message_args=("label",),
    ),
    CheckSpec(
        name="style.engine_warnings",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_engine_warnings,
        message_args=("warning",),
    ),
    CheckSpec(
        name="style.field_format",
        version="1.0.0",
        scope="entry",
        params_model=FieldFormatParams,
        fn=_field_format,
        message_args=("problem",),
    ),
    CheckSpec(
        name="style.rendered_diff",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_rendered_diff,
        message_args=("ratio",),
    ),
    CheckSpec(
        name="style.unused_field",
        version="1.0.0",
        scope="entry",
        params_model=UnusedFieldParams,
        fn=_unused_field,
    ),
)
