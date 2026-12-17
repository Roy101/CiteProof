"""Publication status checks (CP-STAT): superseded preprints and related status facts
(RULE_SPECIFICATION.md section 5.2).

* ``status.superseded_preprint`` (detector): the entry is a preprint and a published version
  of it is known. The entry is a preprint when its work kind is ``preprint`` or when it is
  the source side of a ``preprint_of`` relation in this run (``entry.related_as_source``).
  A published version is known from a registry relation of the matched record
  (``entry.published_version_doi``: Crossref ``is-preprint-of``, an arXiv journal-ref DOI,
  DataCite ``IsPreprintOf``) or from another record of this bibliography that the preprint
  points to (``entry.related_keys.preprint_of`` with ``preprint_of`` in
  ``entry.related_as_source``). One sub-finding per published version. Replacing the
  reference is another publication, so the rule only suggests it.

* ``status.title_names_notice`` (detector): the entry's own title starts with the words of an
  update notice (``Erratum``, ``Corrigendum``, ``Correction to``, ``Retraction note``, ...,
  :func:`citeproof.core.normalize.titles.notice_kind` on the title key). Such an entry cites
  the notice itself, so a match to a notice record is the cited work and CP-STAT-007 does not
  apply. Unknown without a readable title.

The superseded-preprint check states a published version only for an entry that is itself a
preprint: an entry that names a journal or proceedings other than a preprint server
describes a published version whatever its identifier says (a wrong-version identifier is a
metadata finding, CP-META-001), and an entry whose own DOI is the published version's DOI
already names that version.

The retraction rules (CP-STAT-001, -002, -004 to -006, -008) and CP-STAT-007 are declarative
and read ``entry.retraction_status`` and ``evidence.best.work_kind``; they need no check.
"""

from __future__ import annotations

from typing import Final

from citeproof.core.normalize.titles import TitleSource, notice_kind, title_key
from citeproof.core.normalize.venues import is_preprint_venue
from citeproof.core.rules.checks.common import NoParams, field_text
from citeproof.core.rules.registry import CheckSpec
from citeproof.model.enums import RelatedKind, WorkKind
from citeproof.model.rules_context import CheckInput, CheckOutcome, EntryFacts, SubFinding

#: Fields naming the journal or proceedings of an entry.
_VENUE_FIELDS: Final = ("journal", "journaltitle", "booktitle")

__all__ = ["CHECKS"]


def _superseded_preprint(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    source_of_preprint_link = RelatedKind.PREPRINT_OF in entry.related_as_source
    if entry.work_kind in (None, WorkKind.UNKNOWN) and not source_of_preprint_link:
        return CheckOutcome(value=None)  # work kind not determined and no relation: cannot tell
    if entry.work_kind is not WorkKind.PREPRINT and not source_of_preprint_link:
        return CheckOutcome(value=False)
    if _names_published_venue(entry):
        return CheckOutcome(value=False)  # the entry describes a published version
    findings: list[SubFinding] = []
    own_doi = entry.doi.casefold() if entry.doi else None
    if entry.published_version_doi and entry.published_version_doi.casefold() != own_doi:
        doi = entry.published_version_doi
        findings.append(
            SubFinding(discriminator=f"doi:{doi.casefold()}", expected=doi, message_args={"published": doi})
        )
    if source_of_preprint_link:
        for key in sorted(set(entry.related_keys.get(RelatedKind.PREPRINT_OF, ()))):
            findings.append(
                SubFinding(discriminator=f"key:{key}", message_args={"published": f"entry '{key}'"})
            )
    findings.sort(key=lambda s: s.discriminator)
    if not findings:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, findings=tuple(findings))


def _names_published_venue(entry: EntryFacts) -> bool:
    """Whether the entry names a journal or proceedings that is not a preprint server."""
    for name in _VENUE_FIELDS:
        text = field_text(entry.fields.get(name))
        if text and text.strip() and not is_preprint_venue(text, TitleSource.PLAIN):
            return True
    return False


def _title_names_notice(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    text = field_text(entry.fields.get("title"))
    if not text or not text.strip():
        return CheckOutcome(value=None)
    return CheckOutcome(value=notice_kind(title_key(text, TitleSource.PLAIN)) is not None)


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec(
        name="status.superseded_preprint",
        version="1.1.0",
        scope="entry",
        params_model=NoParams,
        fn=_superseded_preprint,
        message_args=("published",),
    ),
    CheckSpec(
        name="status.title_names_notice",
        version="1.0.0",
        scope="entry",
        params_model=NoParams,
        fn=_title_names_notice,
    ),
)
