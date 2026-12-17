"""Inconsistent author formatting (full given names vs initials, name order) across entries and
against the style.

**Given-name format mix** (``DocumentFacts.author_format_mix``, rule CP-CONS-002). Each entry
of the bibliography is classified by the given names of its authors and editors:

* ``initials``: every given name is written as initials (``J.``, ``J.-P.``, ``JA``);
* ``full``: every person has a written-out first given name (``John``, ``John A.``);
* ``mixed``: both occur in the same entry.

Corporate names, the ``others`` marker and names without a given part are ignored, and an
entry without classifiable names is not counted. A name list read from a printed reference
with less than high confidence, or of a reference read with low confidence, is not
classified (its name boundaries are uncertain). When
both ``initials`` and ``full`` entries occur, the more frequent of the two prevails and every
entry written otherwise (including ``mixed`` entries) is reported. On a tie no form prevails
and nothing is reported. The fact items are ``'<form>|<prevailing>|<entry key>'``
(:func:`format_mix_item`).

**Name variants** (stage finding ``consistency.author_name_variants``, CP-CONS-008): the same
person written in different ways across entries. Two names can denote the same person when
their family keys are equal (:func:`citeproof.core.normalize.names.family_key`) and their given
names agree token by token (a full token equals a full token after folding, an initial
matches the first letter of the other token; a missing middle name is allowed). Compatible
names are not proof of one person (``Y. Chen`` and ``Y.-b. Chen``, ``W. Xu`` and ``Wei Xu`` are
often different people), so two written forms are reported as one person only when an entry
with each form shares another person with it (a coauthor or editor with agreeing names), as
the preprint and the published version of one paper do. Names are clustered only when every
pair in the cluster qualifies, so ``J. Smith`` is never joined to both ``John Smith`` and
``James Smith``. A cluster written in two or more forms (case, accents, initials or full names;
spacing between initials is ignored) is one finding.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.consistency.coverage import display_key
from citeproof.core.normalize.names import family_key, fold_name
from citeproof.model.enums import Confidence
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import SubFinding

__all__ = [
    "AUTHOR_NAME_VARIANTS",
    "FORM_TEXT",
    "GivenFormat",
    "author_format_mix",
    "author_name_variants",
    "entry_format",
    "format_mix_item",
    "given_tokens",
    "same_person",
    "split_format_mix_item",
    "written_form",
]

#: Stage-finding code of CP-CONS-008.
AUTHOR_NAME_VARIANTS: Final = "consistency.author_name_variants"

GivenFormat = Literal["initials", "full", "mixed"]
#: How a format is named in messages.
FORM_TEXT: Final[dict[str, str]] = {
    "initials": "initials",
    "full": "full names",
    "mixed": "a mix of initials and full names",
}

_TOKEN_SPLIT_RE: Final = re.compile(r"[\s~\xa0]+|(?<=\.)(?=\S)")
_DETAIL_LIMIT: Final = 6


@dataclass(frozen=True, slots=True)
class _Token:
    folded: str
    initial: bool


def given_tokens(given: str) -> tuple[_Token, ...]:
    """The tokens of a given name: ``J.-P.`` and ``J.P.`` are two initials, ``Jean-Pierre`` one
    full token, ``JA`` (all capitals, at most three letters) two initials."""
    out: list[_Token] = []
    for raw in _TOKEN_SPLIT_RE.split(unicodedata.normalize("NFC", given)):
        tok = raw.strip(",")
        if not tok:
            continue
        letters = [c for c in tok if c.isalpha()]
        if not letters:
            continue
        if all(len(seg.strip(".")) <= 1 for seg in tok.split("-")) and (
            tok.endswith(".") or len(letters) == 1
        ):
            for seg in tok.split("-"):
                seg = seg.strip(".")
                if seg:
                    out.append(_Token(fold_name(seg), True))
            continue
        if (
            len(letters) <= 3
            and all(c.isupper() for c in letters)
            and "." not in tok
            and len(tok) == len(letters)
        ):
            out.extend(_Token(fold_name(c), True) for c in letters)
            continue
        folded = fold_name(tok)
        if folded:
            out.append(_Token(folded, False))
    return tuple(out)


def _person_format(person: Person) -> GivenFormat | None:
    if person.is_others or person.literal is not None or not person.given:
        return None
    tokens = given_tokens(person.given)
    if not tokens:
        return None
    return "initials" if tokens[0].initial else "full"


def _certain_names(record: BibRecord) -> tuple[Person, ...]:
    """The authors and editors whose name list was read with at least high confidence, of a
    record that is not itself read with low confidence."""
    out: list[Person] = []
    if record.uncertainty.confidence.rank < Confidence.MEDIUM.rank:
        return ()
    for view, persons in (("authors", record.authors), ("editors", record.editors)):
        unc = record.view_uncertainty.get(view)
        if unc is not None and unc.confidence.rank < Confidence.HIGH.rank:
            continue
        out.extend(persons)
    return tuple(out)


def entry_format(record: BibRecord) -> GivenFormat | None:
    """The given-name format of one entry (``None`` without classifiable names)."""
    forms = {f for p in _certain_names(record) if (f := _person_format(p)) is not None}
    if not forms:
        return None
    if forms == {"initials"}:
        return "initials"
    if forms == {"full"}:
        return "full"
    return "mixed"


def format_mix_item(form: str, prevailing: str, entry: str) -> str:
    """The fact item ``'<form>|<prevailing>|<entry>'``."""
    return f"{form}|{prevailing}|{entry}"


def split_format_mix_item(item: str) -> tuple[str, str, str]:
    """``(form, prevailing, entry)`` of a fact item (the entry key may contain ``|``)."""
    form, _, rest = item.partition("|")
    prevailing, _, entry = rest.partition("|")
    return form, prevailing, entry


def author_format_mix(records: Sequence[BibRecord]) -> tuple[str, ...]:
    """CP-CONS-002 fact items (sorted), empty when the bibliography is consistent."""
    classified = [(r, f) for r in records if (f := entry_format(r)) is not None]
    n_init = sum(1 for _, f in classified if f == "initials")
    n_full = sum(1 for _, f in classified if f == "full")
    if not n_init and not n_full:
        return ()
    if n_init == n_full:
        return ()  # no form prevails: neither side is the inconsistent one
    prevailing: GivenFormat = "initials" if n_init > n_full else "full"
    items = {
        format_mix_item(FORM_TEXT[f], FORM_TEXT[prevailing], display_key(r))
        for r, f in classified
        if f != prevailing
    }
    return tuple(sorted(items))


# -- name variants ------------------------------------------------------------------------------------


def _compatible_given(a: Sequence[_Token], b: Sequence[_Token]) -> bool:
    for x, y in zip(a, b, strict=False):
        if x.initial or y.initial:
            if x.folded[:1] != y.folded[:1]:
                return False
        elif x.folded != y.folded:
            return False
    return True


def same_person(a: Person, b: Person) -> bool:
    """Whether two written names denote the same person (see the module docstring)."""
    if a.is_others or b.is_others or a.literal is not None or b.literal is not None:
        return False
    if not a.family or not b.family or family_key(a) != family_key(b):
        return False
    ga, gb = given_tokens(a.given or ""), given_tokens(b.given or "")
    if not ga or not gb:
        return False
    return _compatible_given(ga, gb)


def written_form(person: Person) -> str:
    """How a name is written, for comparison: NFC, parts in ``given von family suffix`` order,
    white space collapsed and removed after a full stop (``J. A.`` = ``J.A.``)."""
    parts = [p for p in (person.given, person.von, person.family, person.suffix) if p]
    text = unicodedata.normalize("NFC", " ".join(" ".join(parts).split()))
    return re.sub(r"\.\s+(?=\S\.)", ".", text)


def _find(parent: dict[str, str], x: str) -> str:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def _entries_text(entries: Sequence[str]) -> str:
    more = ", ..." if len(entries) > _DETAIL_LIMIT else ""
    return ", ".join(entries[:_DETAIL_LIMIT]) + more


def _shared_coauthor(
    family: str,
    entries_a: Sequence[str],
    entries_b: Sequence[str],
    people: dict[str, list[Person]],
) -> bool:
    """Two different entries, one with each written form, share another person (a coauthor
    or editor whose family differs from ``family`` and whose names agree)."""
    for ea in entries_a:
        for eb in entries_b:
            if ea == eb:
                continue
            others_a = [p for p in people.get(ea, ()) if family_key(p) != family]
            others_b = [q for q in people.get(eb, ()) if family_key(q) != family]
            if any(same_person(p, q) for p in others_a for q in others_b):
                return True
    return False


def author_name_variants(records: Sequence[BibRecord]) -> tuple[SubFinding, ...]:
    """CP-CONS-008 findings (sorted by discriminator)."""
    # distinct written forms -> (a person, the entries using that form), in first-use order
    forms: dict[str, tuple[Person, list[str]]] = {}
    people: dict[str, list[Person]] = {}
    for r in records:
        people.setdefault(display_key(r), []).extend(
            p for p in (*r.authors, *r.editors) if not p.is_others and p.literal is None and p.family
        )
        for p in (*r.authors, *r.editors):
            if p.is_others or p.literal is not None or not p.family or not p.given:
                continue
            form = written_form(p)
            entry = display_key(r)
            if form not in forms:
                forms[form] = (p, [entry])
            elif entry not in forms[form][1]:
                forms[form][1].append(entry)
    by_family: dict[str, list[str]] = {}
    for form, (p, _) in forms.items():
        by_family.setdefault(family_key(p), []).append(form)
    findings: list[SubFinding] = []
    for fam, members in sorted(by_family.items()):
        if len(members) < 2:
            continue
        # connected components of the compatibility graph; keep only cliques
        parent = {m: m for m in members}

        def related(a: str, b: str, fam: str = fam) -> bool:
            return same_person(forms[a][0], forms[b][0]) and _shared_coauthor(
                fam, forms[a][1], forms[b][1], people
            )

        for i, a in enumerate(members):
            for b in members[i + 1 :]:
                if related(a, b):
                    ra, rb = _find(parent, a), _find(parent, b)
                    if ra != rb:
                        parent[max(ra, rb)] = min(ra, rb)
        clusters: dict[str, list[str]] = {}
        for m in members:
            clusters.setdefault(_find(parent, m), []).append(m)
        for cluster in clusters.values():
            if len(cluster) < 2:
                continue
            if not all(related(a, b) for i, a in enumerate(cluster) for b in cluster[i + 1 :]):
                continue  # ambiguous (e.g. 'J. Smith' with 'John Smith' and 'James Smith')
            longest = max(cluster, key=lambda f: (len(given_tokens(forms[f][0].given or "")), len(f), f))
            initials = "".join(t.folded[:1] for t in given_tokens(forms[longest][0].given or ""))
            shown = "; ".join(f"'{f}' ({_entries_text(forms[f][1])})" for f in sorted(cluster))
            findings.append(
                SubFinding(
                    discriminator=f"{fam}:{initials}",
                    original=longest,
                    message_args={"detail": shown},
                )
            )
    findings.sort(key=lambda s: s.discriminator)
    unique: dict[str, SubFinding] = {}
    for f in findings:
        unique.setdefault(f.discriminator, f)
    return tuple(unique.values())
