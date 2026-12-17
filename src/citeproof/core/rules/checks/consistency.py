"""Citation consistency checks (CP-CONS): attribution, venue abbreviation and author format
mixes, title case protection (RULE_SPECIFICATION.md section 5.2).

* ``consistency.attribution`` (detector, citation): ``citation.attribution_mismatches`` names
  explicit author or year disagreements between an author-year citation's printed text and
  the cited entry (computed by :mod:`citeproof.core.consistency.attribution`); one
  sub-finding per ``<key>:<aspect>`` item.
* ``consistency.author_format_mix`` (detector, document): ``document.author_format_mix`` lists
  the entries whose given-name format differs from the bibliography's prevailing one
  (:mod:`citeproof.core.consistency.authors`); one sub-finding per entry. When the judged
  bibliography is the ``.bib`` file (a ``bibtex`` or ``biblatex`` input was given), the mix is
  visible in the printed list only if the style prints given names as written: the check is
  unknown unless ``ctx.style`` is one of :data:`FULL_GIVEN_NAME_STYLES` with the bibtex
  backend. Styles that abbreviate given names (``abbrv``, ``IEEEtran``, ``splncs04``,
  ``apalike``, ``elsarticle-num``, ...) print ``John`` and ``J.`` alike, and an unknown style
  may do so. A printed list (``.bbl`` or PDF) is judged as printed.
* ``consistency.venue_abbreviation_mix`` (detector, document):
  ``document.venue_abbreviation_mix`` lists the venues written in the less common form
  (abbreviated or in full; :mod:`citeproof.core.consistency.abbreviations`); one sub-finding
  per venue, discriminated by its venue key.
* ``consistency.title_case_protection`` (detector, entry): the ``.bib`` title has tokens that a
  sentence-casing style will lower-case (:func:`citeproof.core.consistency.capitalization.
  unprotected_tokens`); one sub-finding per distinct token, each with the brace-protected
  title as ``expected``. Unknown when the style's title transform is unknown or the title
  cannot be read as written; false when the style does not sentence-case titles.
* ``consistency.title_overprotected`` (detector, entry): the whole ``.bib`` title is wrapped in
  an extra brace pair; ``expected`` is the title without it.

All checks are pure functions of the subject.
"""

from __future__ import annotations

from typing import Final

from citeproof.core.consistency.abbreviations import split_abbreviation_mix_item
from citeproof.core.consistency.attribution import split_mismatch_item
from citeproof.core.consistency.authors import split_format_mix_item
from citeproof.core.consistency.capitalization import overprotected_inner, protect, unprotected_tokens
from citeproof.core.normalize.venues import venue_key
from citeproof.core.rules.checks.common import NoParams, raw_text
from citeproof.core.rules.registry import CheckSpec
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.rules_context import CheckInput, CheckOutcome, CtxFacts, EntryFacts, SubFinding

__all__ = ["ASPECT_TEXT", "CHECKS", "FULL_GIVEN_NAME_STYLES"]

#: How a mismatch aspect is named in messages.
ASPECT_TEXT: Final[dict[str, str]] = {"author": "first author", "year": "year"}

_BIB_SOURCES: Final = (RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY)
_BIB_INPUTS: Final = frozenset({"bibtex", "biblatex"})
#: Standard ``.bst`` styles that print every given name as written in the ``.bib`` (their name
#: format is ``{ff~}{vv~}{ll}{, jj}``), in lower case. Every other style either abbreviates
#: given names (``{f.~}``) or is not known here.
FULL_GIVEN_NAME_STYLES: Final = frozenset(
    {
        "acm-reference-format",
        "alpha",
        "alphaurl",
        "amsalpha",
        "amsplain",
        "plain",
        "plainnat",
        "plainurl",
        "unsrt",
        "unsrtnat",
        "unsrturl",
    }
)


def _attribution(subject: CheckInput, params: NoParams) -> CheckOutcome:
    cit = subject.citation
    if cit is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    for item in sorted(set(cit.attribution_mismatches)):
        key, aspect = split_mismatch_item(item)
        findings.append(
            SubFinding(
                discriminator=item,
                message_args={"cited_key": key, "aspect": ASPECT_TEXT.get(aspect, aspect)},
            )
        )
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


def _given_names_printed_as_written(ctx: CtxFacts) -> bool:
    return ctx.backend != "biber" and (ctx.style or "").casefold() in FULL_GIVEN_NAME_STYLES


def _author_format_mix(subject: CheckInput, params: NoParams) -> CheckOutcome:
    doc = subject.document
    if doc is None:  # pragma: no cover
        return CheckOutcome(value=None)
    if _BIB_INPUTS & set(subject.ctx.input_formats) and not _given_names_printed_as_written(subject.ctx):
        return CheckOutcome(value=None)  # the style may print both forms alike
    findings: dict[str, SubFinding] = {}
    for item in sorted(set(doc.author_format_mix)):
        form, prevailing, entry = split_format_mix_item(item)
        findings.setdefault(
            entry,
            SubFinding(
                discriminator=entry,
                message_args={"entry": entry, "form": form, "prevailing": prevailing},
            ),
        )
    return CheckOutcome(value=bool(findings), findings=tuple(findings[k] for k in sorted(findings)))


def _venue_abbreviation_mix(subject: CheckInput, params: NoParams) -> CheckOutcome:
    doc = subject.document
    if doc is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: dict[str, SubFinding] = {}
    for item in sorted(set(doc.venue_abbreviation_mix)):
        venue, form, prevailing = split_abbreviation_mix_item(item)
        disc = venue_key(venue) or venue
        findings.setdefault(
            disc,
            SubFinding(
                discriminator=disc,
                original=venue,
                message_args={"venue": venue, "form": form, "prevailing": prevailing},
            ),
        )
    return CheckOutcome(value=bool(findings), findings=tuple(findings[k] for k in sorted(findings)))


def _bib_title(entry: EntryFacts) -> str | None:
    """The ``.bib`` title as written (delimiters removed), ``None`` when not readable."""
    if entry.source_format not in _BIB_SOURCES:
        return None
    ff = entry.fields.get("title")
    if ff is None or ff.inherited:
        return None
    return raw_text(ff)


def _title_case_protection(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry, ctx = subject.entry, subject.ctx
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    if ctx.title_case_transform == "unknown":
        return CheckOutcome(value=None)
    raw = _bib_title(entry)
    if raw is None:
        return CheckOutcome(value=None)
    if ctx.title_case_transform != "sentence":
        return CheckOutcome(value=False)
    tokens = unprotected_tokens(raw, keeps_after_colon=ctx.backend == "bibtex")
    if not tokens:
        return CheckOutcome(value=False)
    expected = protect(raw, tokens)
    findings: dict[str, SubFinding] = {}
    for tok in tokens:
        findings.setdefault(
            tok.text,
            SubFinding(
                discriminator=tok.text,
                field="title",
                original=raw,
                expected=expected,
                message_args={"token": tok.text},
            ),
        )
    return CheckOutcome(
        value=True,
        expected=expected,
        findings=tuple(findings[k] for k in sorted(findings)),
    )


def _title_overprotected(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    raw = _bib_title(entry)
    if raw is None:
        return CheckOutcome(value=None)
    inner = overprotected_inner(raw)
    if inner is None:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, expected=inner)


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec(
        name="consistency.attribution",
        version="1.0.0",
        scope="citation",
        params_model=NoParams,
        fn=_attribution,
        message_args=("cited_key", "aspect"),
    ),
    CheckSpec(
        name="consistency.author_format_mix",
        version="1.1.0",
        scope="document",
        params_model=NoParams,
        fn=_author_format_mix,
        message_args=("entry", "form", "prevailing"),
    ),
    CheckSpec(
        name="consistency.title_case_protection",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_title_case_protection,
        message_args=("token",),
    ),
    CheckSpec(
        name="consistency.title_overprotected",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_title_overprotected,
    ),
    CheckSpec(
        name="consistency.venue_abbreviation_mix",
        version="1.0.0",
        scope="document",
        params_model=NoParams,
        fn=_venue_abbreviation_mix,
        message_args=("venue", "form", "prevailing"),
    ),
)
