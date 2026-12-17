"""``evidence.<provider>.title`` is the record's full title: its title and subtitle joined.

Crossref and DataCite deliver a subtitle separately from the title. The rules compare the
entry's title with the full title, as the verdict policy does, so an entry that cites
``Title: Subtitle`` agrees with a record holding ``Title`` and ``Subtitle``.
"""

from __future__ import annotations

import pytest

from citeproof.core.rules.context import provider_facts
from citeproof.model.enums import MatchDecision
from tests.support.factories import make_provider_record


@pytest.mark.parametrize(
    ("title", "subtitle", "expected"),
    [
        ("Deep Learning", "A Survey", "Deep Learning: A Survey"),
        ("Deep Learning ", " A Survey ", "Deep Learning: A Survey"),
        ("Deep Learning", None, "Deep Learning"),
        ("Deep Learning", "", "Deep Learning"),
        # a deposit that repeats the subtitle in its title is not joined twice
        ("Deep Learning: A Survey", "a  survey", "Deep Learning: A Survey"),
        (None, "A Survey", None),
    ],
    ids=["joined", "trimmed", "no-subtitle", "empty-subtitle", "already-joined", "no-title"],
)
def test_title_and_subtitle_are_joined(title: str | None, subtitle: str | None, expected: str | None) -> None:
    record = make_provider_record(title=title, subtitle=subtitle)
    facts = provider_facts(record, MatchDecision.MATCH)
    assert facts.title == expected
    assert facts.decision is MatchDecision.MATCH
