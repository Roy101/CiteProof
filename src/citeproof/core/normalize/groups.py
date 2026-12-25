# The apostrophes of names are matched as typed.
# ruff: noqa: RUF001
"""Names of groups of authors (a consortium, a study group, a committee) as opposed to persons.

One vocabulary for every place that has to tell a group author from a person:

* the reading checks of a plain-text reference (:mod:`citeproof.formats.reflist.caps_authors`
  and :mod:`citeproof.formats.reflist.caps_fields`), which only ever **lower** a confidence when
  a title begins with or holds a group's name;
* the cross-checks of an accusation (:mod:`citeproof.core.verdict.crosscheck`), where a
  registry author list made of group names only is not compared name by name with a printed
  list of persons (a writing committee printed in full against a record that lists only the
  group).

The words are the head nouns such names end with (``... Investigators``, ``... Study Group``)
or start with (``Committee on ...``, ``Task Force on ...``). They are evidence that a name is a
group's; their absence is never evidence that it is a person's, so every check built on them
may only withhold a verdict or lower a confidence. Pure and deterministic.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "GROUP_LINK_WORDS",
    "GROUP_NOUNS",
    "GROUP_ONLY_NOUNS",
    "GROUP_QUALIFIERS",
    "ORGANISATION_WORDS",
    "is_group_name",
]

#: Words that end the name of a group of authors in a reference (``ATLAS Collaboration``,
#: ``Northern Sea Monitoring Group``).
GROUP_NOUNS: Final = frozenset(
    {
        *("collaboration", "collaborative", "collaborators", "consortium", "group"),
        *("investigators", "network", "trialists", "team"),
    }
)
#: Group nouns that name a group of authors whatever stands before them.
GROUP_ONLY_NOUNS: Final = frozenset(
    {"collaboration", "collaborators", "consortium", "investigators", "trialists"}
)
#: Words before ``Group`` (or ``Team``, ``Network``) that make it the name of a group of authors.
GROUP_QUALIFIERS: Final = frozenset(
    {"study", "working", "writing", "research", "collaborative", "steering", "trial"}
)
#: Lower-case words that may link the words of a group's name.
GROUP_LINK_WORDS: Final = frozenset({"of", "for", "on", "the", "and", "&", "in", "de", "du"})
#: Words of the name of an organisation or a group, wherever they stand in it (``Committee on
#: Alpine Soils``, ``Royal Society of ...``, ``Task Force on ...``).
ORGANISATION_WORDS: Final = frozenset(
    {
        *GROUP_NOUNS,
        *("committee", "council", "association", "society", "initiative", "alliance", "taskforce"),
        *("organization", "organisation", "registry", "board", "commission", "panel", "agency"),
        *("institute", "foundation", "federation", "union", "academy", "office", "authority"),
        *("partnership", "programme", "program", "project", "unit", "centre", "center"),
    }
)
_WORD_RE: Final = re.compile(r"[^\W\d_][\w'’-]*")


def is_group_name(text: str) -> bool:
    """``text`` is the name of a group rather than of a person: two words or more, one of them a
    word of :data:`ORGANISATION_WORDS` (``REMEDY Investigators``, ``ATLAS Collaboration``,
    ``Committee on Alpine Soils``), or a name that starts with the article ``The`` (``The Tropical
    Forest Research Network``), or ``Task Force``."""
    words = [w.casefold() for w in _WORD_RE.findall(text)]
    if len(words) < 2:
        return False
    if words[0] == "the" or "task force" in " ".join(words):
        return True
    return any(w in ORGANISATION_WORDS for w in words)
