"""``authors.swapped_name@1``: a registry name with given and family exchanged, or run together
in one part, is the printed person; a compound family printed in part is not (made-up names)."""

from __future__ import annotations

import pytest

from citeproof.core.matching.comparators import swapped_name_fits
from citeproof.model.person import Person


def _p(given: str | None = None, family: str | None = None, literal: str | None = None) -> Person:
    raw = literal or " ".join(x for x in (given, family) if x)
    return Person(raw=raw, given=given, family=family, literal=literal)


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        (_p("T. L.", "Nguyen"), _p("Nguyen", "Thi Lan")),  # swapped
        (_p("TL", "Nguyen"), _p("Nguyen", "Thi Lan")),  # Vancouver initials
        (_p("W. M.", "Zhang"), _p("Zhang", "Wei Ming")),
        (_p("T. L.", "Nguyen"), _p(None, "Nguyen Thi Lan")),  # whole name as the family
        (_p("T. L.", "Nguyen"), _p(literal="Thi Lan Nguyen")),  # literal, given names first
        (_p("T. L.", "Nguyen"), _p("Nguyen Thi", "Lan")),  # a display name split at its last word
    ],
)
def test_a_swapped_or_run_together_registry_name_fits(printed: Person, registry: Person) -> None:
    assert swapped_name_fits(printed, registry)


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        # a compound family printed in part: not the registry's way of storing a name
        (_p("Pooka AA", "Arvadi"), _p("Ali Akbar", "Arvadi-Pooka")),
        # initials that do not fit
        (_p("T. M.", "Nguyen"), _p("Nguyen", "Thi Lan")),
        # another person
        (_p("T. L.", "Tran"), _p("Nguyen", "Thi Lan")),
        # the family is a middle word of the whole name
        (_p("T. N.", "Lan"), _p(None, "Nguyen Lan Thi")),
        (_p("T. N.", "Lan"), _p("Nguyen", "Lan Thi")),
        # a two-word name swapped: as likely the reference's slip as the registry's
        (_p("Y.", "Haiyue"), _p("Haiyue", "Yuan")),
        # more registry words than printed initials
        (_p("T.", "Nguyen"), _p("Nguyen", "Thi Lan")),
        # no initials printed
        (_p(None, "Nguyen"), _p("Nguyen", "Thi Lan")),
    ],
)
def test_other_names_do_not_fit(printed: Person, registry: Person) -> None:
    assert not swapped_name_fits(printed, registry)
