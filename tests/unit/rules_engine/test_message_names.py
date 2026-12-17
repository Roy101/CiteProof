"""How messages name a reference read from a PDF (no key, no printed label) and an extracted
field without source text: the message shows the first author and year and the field's value,
while the issue's ``key``, ``original`` and fingerprints stay as they were."""

from __future__ import annotations

from citeproof.core.rules.engine import EntrySubject, run_rules
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.rules_context import FieldFacts
from tests.unit.rules_engine.helpers import engine_input, entry, make_registry, rule

AS_OF = "2026-12-11"


def _pdf_reference(display: str | None) -> EntrySubject:
    e = entry("x", fmt=RecordSourceFormat.PDF_REFERENCE, logical_key="pdf:0123456789abcdef")
    facts = e.facts.model_copy(
        update={
            "key": None,
            "fields": {"title": FieldFacts(value="Deep learning"), "year": FieldFacts(value="2015")},
        }
    )
    return EntrySubject(record_id="b" * 16 + ":0", facts=facts, display=display)


def _issue(display: str | None):  # type: ignore[no-untyped-def]
    r = rule(message="Year ${original} of ${key}.", field="year")
    (issue,) = run_rules(
        [r], make_registry(), engine_input((_pdf_reference(display),)), as_of_date=AS_OF
    ).issues
    return issue


def test_keyless_reference_is_named_by_author_and_year_in_the_message_only() -> None:
    named = _issue("LeCun 2015")
    assert named.message == "Year 2015 of LeCun 2015."
    assert named.key is None and named.original is None
    unnamed = _issue(None)
    assert unnamed.message == "Year 2015 of (unknown)."
    assert unnamed.fingerprints == named.fingerprints
