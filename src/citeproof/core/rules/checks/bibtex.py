"""BibTeX syntax and field checks of the ``syntax`` rule pack (CP-SYN, RULE_SPECIFICATION.md
sections 5.2 and 14).

Checks read the field values *as written* (``FieldFacts.raw`` with its delimiters) where the
question is about syntax (braces, quotes, macros, escapes, name-list separators), and the
compared text (:func:`~citeproof.core.rules.checks.common.field_text`) where it is about a
value (pages, month). Fields inherited through ``crossref``/``xdata`` are checked on the
parent that defines them, never again on each child; for required fields they count as
present.

Reference data (entry-type tables, required fields, month macros) are module constants
covered by each check's ``version``. Sources: btxdoc (Patashnik, *BibTeXing*, 1988) for the
bibtex data model; the biblatex manual, sections 2.1.1-2.1.3, and ``blx-dm.def`` for the
biblatex data model; biber's default source map for the field aliases it applies
(``journal`` -> ``journaltitle``, ``school`` -> ``institution``).
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import Field, field_validator

from citeproof.core.normalize.dates import MONTH_MACROS, month_macro
from citeproof.core.normalize.latex import VERBATIM_FIELDS, encode_non_ascii
from citeproof.core.normalize.pages import page_range_valid
from citeproof.core.rules.checks.common import (
    DataModel,
    NoParams,
    data_model,
    describe_chars,
    field_text,
    is_blank,
    own_raw_fields,
    raw_text,
    split_value,
)
from citeproof.core.rules.registry import CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.rules_context import CheckInput, CheckOutcome, EntryFacts, FieldFacts, SubFinding

__all__ = [
    "BIBLATEX_ALIASES",
    "BIBLATEX_TYPES",
    "BIBTEX_TYPES",
    "CHECKS",
    "REQUIRED_BIBLATEX",
    "REQUIRED_BIBTEX",
    "required_for",
]

# --------------------------------------------------------------------------- reference data
#: A requirement is a tuple of alternatives: any one of them present satisfies it.
Requirement = tuple[str, ...]

#: btxdoc standard entry types (``conference`` is the btxdoc alias of ``inproceedings``).
BIBTEX_TYPES: Final[frozenset[str]] = frozenset(
    {
        "article",
        "book",
        "booklet",
        "conference",
        "inbook",
        "incollection",
        "inproceedings",
        "manual",
        "mastersthesis",
        "misc",
        "phdthesis",
        "proceedings",
        "techreport",
        "unpublished",
    }
)

#: biblatex data-model types (``blx-dm.def``): regular (2.1.1), unsupported-by-standard-styles
#: (2.1.3, styles fall back to ``@misc``) and the custom types.
BIBLATEX_TYPES: Final[frozenset[str]] = frozenset(
    {
        "article",
        "book",
        "mvbook",
        "inbook",
        "bookinbook",
        "suppbook",
        "booklet",
        "collection",
        "mvcollection",
        "incollection",
        "suppcollection",
        "dataset",
        "manual",
        "misc",
        "online",
        "patent",
        "periodical",
        "suppperiodical",
        "proceedings",
        "mvproceedings",
        "inproceedings",
        "reference",
        "mvreference",
        "inreference",
        "report",
        "set",
        "software",
        "thesis",
        "unpublished",
        "xdata",
        "customa",
        "customb",
        "customc",
        "customd",
        "custome",
        "customf",
        "artwork",
        "audio",
        "bibnote",
        "commentary",
        "image",
        "jurisdiction",
        "legislation",
        "legal",
        "letter",
        "movie",
        "music",
        "performance",
        "review",
        "standard",
        "video",
    }
)

#: biblatex type aliases (manual 2.1.2): alias -> (target type, whether the alias implies ``type``).
BIBLATEX_ALIASES: Final[dict[str, tuple[str, bool]]] = {
    "conference": ("inproceedings", False),
    "electronic": ("online", False),
    "mastersthesis": ("thesis", True),
    "phdthesis": ("thesis", True),
    "techreport": ("report", True),
    "www": ("online", False),
}

_AUTHOR: Final[Requirement] = ("author",)
_TITLE: Final[Requirement] = ("title",)
_YEAR: Final[Requirement] = ("year",)
_DATE: Final[Requirement] = ("date", "year")
_AUTHOR_EDITOR: Final[Requirement] = ("author", "editor")

#: Section 14, bibtex table.
REQUIRED_BIBTEX: Final[dict[str, tuple[Requirement, ...]]] = {
    "article": (_AUTHOR, _TITLE, ("journal",), _YEAR),
    "book": (_AUTHOR_EDITOR, _TITLE, ("publisher",), _YEAR),
    "booklet": (_TITLE,),
    "inbook": (_AUTHOR_EDITOR, _TITLE, ("chapter", "pages"), ("publisher",), _YEAR),
    "incollection": (_AUTHOR, _TITLE, ("booktitle",), ("publisher",), _YEAR),
    "inproceedings": (_AUTHOR, _TITLE, ("booktitle",), _YEAR),
    "conference": (_AUTHOR, _TITLE, ("booktitle",), _YEAR),
    "manual": (_TITLE,),
    "mastersthesis": (_AUTHOR, _TITLE, ("school",), _YEAR),
    "misc": (),
    "phdthesis": (_AUTHOR, _TITLE, ("school",), _YEAR),
    "proceedings": (_TITLE, _YEAR),
    "techreport": (_AUTHOR, _TITLE, ("institution",), _YEAR),
    "unpublished": (_AUTHOR, _TITLE, ("note",)),
}

_ARTICLE_BLX: Final = (_AUTHOR, _TITLE, ("journaltitle", "journal"), _DATE)
_BOOK_BLX: Final = (_AUTHOR, _TITLE, _DATE)
_INBOOK_BLX: Final = (_AUTHOR, _TITLE, ("booktitle",), _DATE)
_COLLECTION_BLX: Final = (("editor",), _TITLE, _DATE)
_MISC_BLX: Final = (_AUTHOR_EDITOR, _TITLE, _DATE)
_PROCEEDINGS_BLX: Final = (_TITLE, _DATE)
_REPORT_BLX: Final = (_AUTHOR, _TITLE, ("type",), ("institution", "school"), _DATE)

#: Section 14, biblatex table (after alias resolution). Types the table does not list follow
#: the manual: ``reference``/``mvreference`` as ``collection``, ``inreference`` as
#: ``incollection``, ``suppperiodical`` as ``article``, the unsupported types (2.1.3) as
#: ``misc`` (their standard-style fallback); ``set``, ``xdata`` and the custom types require
#: nothing.
REQUIRED_BIBLATEX: Final[dict[str, tuple[Requirement, ...]]] = {
    "article": _ARTICLE_BLX,
    "suppperiodical": _ARTICLE_BLX,
    "book": _BOOK_BLX,
    "mvbook": _BOOK_BLX,
    "inbook": _INBOOK_BLX,
    "bookinbook": _INBOOK_BLX,
    "suppbook": _INBOOK_BLX,
    "booklet": _MISC_BLX,
    "collection": _COLLECTION_BLX,
    "mvcollection": _COLLECTION_BLX,
    "reference": _COLLECTION_BLX,
    "mvreference": _COLLECTION_BLX,
    "incollection": _INBOOK_BLX,
    "suppcollection": _INBOOK_BLX,
    "inreference": _INBOOK_BLX,
    "dataset": _MISC_BLX,
    "manual": _MISC_BLX,
    "misc": _MISC_BLX,
    "software": _MISC_BLX,
    "online": (_AUTHOR_EDITOR, _TITLE, _DATE, ("doi", "eprint", "url")),
    "patent": (_AUTHOR, _TITLE, ("number",), _DATE),
    "periodical": (("editor",), _TITLE, _DATE),
    "proceedings": _PROCEEDINGS_BLX,
    "mvproceedings": _PROCEEDINGS_BLX,
    "inproceedings": _INBOOK_BLX,
    "report": _REPORT_BLX,
    "thesis": _REPORT_BLX,
    "unpublished": (_AUTHOR, _TITLE, _DATE),
    "set": (),
    "xdata": (),
    **{f"custom{c}": () for c in "abcdef"},
    **{
        t: _MISC_BLX
        for t in (
            "artwork",
            "audio",
            "bibnote",
            "commentary",
            "image",
            "jurisdiction",
            "legislation",
            "legal",
            "letter",
            "movie",
            "music",
            "performance",
            "review",
            "standard",
            "video",
        )
    },
}

_JR_PARTS: Final[frozenset[str]] = frozenset({"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "2nd", "3rd"})
_URL_MACROS: Final[frozenset[str]] = frozenset({"url", "href", "path", "nolinkurl", "doi"})
_UNSAFE_KEY_CHARS: Final[frozenset[str]] = frozenset(',{}\\#%~"')

_PROBLEMS: Final[dict[str, str]] = {
    "comma_separated": "names are separated by commas instead of 'and'",
    "semicolon_separated": "names are separated by semicolons instead of 'and'",
    "leading_or_trailing_and": "the list starts or ends with 'and'",
    "doubled_and": "two consecutive 'and' separators",
    "too_many_commas": "a name has more than two commas",
}


def _entry_type(entry: EntryFacts) -> str:
    return entry.original_type.strip().casefold() or entry.type


def required_for(type_: str, model: DataModel) -> tuple[Requirement, ...] | None:
    """The requirements of an entry type in a data model (aliases resolved), ``None`` when
    the data model does not define the type."""
    if model == "bibtex":
        return REQUIRED_BIBTEX.get(type_)
    alias = BIBLATEX_ALIASES.get(type_)
    if alias is not None:
        target, implies_type = alias
        reqs = REQUIRED_BIBLATEX[target]
        return tuple(r for r in reqs if r != ("type",)) if implies_type else reqs
    return REQUIRED_BIBLATEX.get(type_)


# --------------------------------------------------------------------------- params
class DataModelParams(CPModel):
    data_model: Literal["auto", "bibtex", "biblatex"] = "auto"


class FieldParams(CPModel):
    field: str = Field(default="pages", pattern=r"^[a-z][a-z0-9_\-]*$")


class NameListParams(CPModel):
    fields: tuple[str, ...] = Field(min_length=1)


class UnescapedParams(CPModel):
    chars: tuple[str, ...] = Field(default=("%", "&", "#"), min_length=1)
    fields: tuple[str, ...] | None = None

    @field_validator("chars")
    @classmethod
    def _specials(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        bad = sorted(c for c in v if c not in ("%", "&", "#", "$", "_", "^"))
        if bad:
            raise ValueError(f"chars must be LaTeX special characters (% & # $ _ ^), got {bad}")
        return v


# --------------------------------------------------------------------------- helpers
def _balance_problem(raw: str) -> bool:
    """Unbalanced braces (bibtex counts every brace) or an unterminated quoted string."""
    depth = 0
    in_quote = False
    for ch in raw:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return True
        elif ch == '"' and depth == 0:
            in_quote = not in_quote
    return depth != 0 or in_quote


def _top_level_tokens(text: str) -> list[str]:
    """Whitespace-separated tokens at brace depth 0 (brace groups stay inside their token)."""
    tokens: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(depth - 1, 0)
        if ch.isspace() and depth == 0:
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(ch)
    if current:
        tokens.append("".join(current))
    return tokens


def _top_level_count(text: str, char: str) -> int:
    depth = 0
    count = 0
    for ch in text:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(depth - 1, 0)
        elif ch == char and depth == 0:
            count += 1
    return count


def _name_list_problems(text: str) -> list[str]:
    tokens = _top_level_tokens(text)
    if not tokens:
        return []
    names: list[list[str]] = [[]]
    for tok in tokens:
        if tok.casefold() == "and":
            names.append([])
        else:
            names[-1].append(tok)
    problems: set[str] = set()
    if len(names) > 1:
        if not names[0] or not names[-1]:
            problems.add("leading_or_trailing_and")
        if any(not n for n in names[1:-1]):
            problems.add("doubled_and")
    if _top_level_count(text, ";") > 0:
        problems.add("semicolon_separated")
    for name in (n for n in names if n):
        joined = " ".join(name)
        commas = _top_level_count(joined, ",")
        if len(names) == 1 and commas >= 2 and "semicolon_separated" not in problems:
            parts = [p.strip().casefold() for p in joined.split(",")]
            if commas > 2 or parts[1] not in _JR_PARTS:
                problems.add("comma_separated")
        elif commas > 2:
            problems.add("too_many_commas")
    return sorted(problems)


def _unescaped(text: str, chars: frozenset[str]) -> list[str]:
    """Special characters of ``chars`` not preceded by a backslash, outside the verbatim
    argument of ``\\url``, ``\\href`` (first argument), ``\\path``, ``\\nolinkurl``, ``\\doi``."""
    found: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            j = i + 1
            while j < n and text[j].isalpha():
                j += 1
            word = text[i + 1 : j]
            if not word:
                i += 2  # an escaped character (\%, \&, \#, \\, ...)
                continue
            if word in _URL_MACROS:
                k = j
                while k < n and text[k].isspace():
                    k += 1
                if k < n and text[k] == "{":
                    depth = 0
                    while k < n:
                        if text[k] == "{":
                            depth += 1
                        elif text[k] == "}":
                            depth -= 1
                            if depth == 0:
                                break
                        k += 1
                    i = k + 1
                    continue
            i = j
            continue
        if ch in chars:
            found.append(ch)
        i += 1
    return found


def _present(ff: FieldFacts | None) -> bool:
    if ff is None:
        return False
    blank = is_blank(ff)
    return blank is not True  # a value that cannot be told empty (a macro) counts as present


# --------------------------------------------------------------------------- checks
def _brace_balance(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    findings = tuple(
        SubFinding(discriminator=name, field=name, original=ff.raw)
        for name, ff in own_raw_fields(entry)
        if ff.raw is not None and ff.delimiter is not None and _balance_problem(ff.raw)
    )
    return CheckOutcome(value=bool(findings), findings=findings)


def _duplicate_fields(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    names = sorted(set(entry.duplicate_field_names))
    if not names:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, message_args={"fields": ", ".join(names)})


def _empty_field(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings = tuple(
        SubFinding(discriminator=name, field=name, original=ff.raw)
        for name, ff in own_raw_fields(entry)
        if is_blank(ff) is True
    )
    return CheckOutcome(value=bool(findings), findings=findings)


def _key_charset(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None or entry.key is None:
        return CheckOutcome(value=None)
    ascii_only = subject.ctx.backend == "bibtex"
    bad = "".join(
        ch for ch in entry.key if ch.isspace() or ch in _UNSAFE_KEY_CHARS or (ascii_only and ord(ch) > 127)
    )
    if not bad:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, message_args={"chars": describe_chars(bad)})


def _known_type(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    type_ = _entry_type(entry)
    if data_model(entry, subject.ctx) == "bibtex":
        return CheckOutcome(value=type_ in BIBTEX_TYPES)
    return CheckOutcome(value=type_ in BIBLATEX_TYPES or type_ in BIBLATEX_ALIASES)


def _month_format(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    ff = entry.fields.get("month")
    if ff is None:
        return CheckOutcome(value=None)
    biblatex = data_model(entry, subject.ctx) == "biblatex"
    if ff.raw is not None and ff.delimiter is not None:
        pieces = split_value(ff.raw)
        if pieces is None:
            return CheckOutcome(value=None)  # malformed: CP-SYN-005
        macros = [p.text.casefold() for p in pieces if p.is_macro]
        if macros:
            if any(m in MONTH_MACROS for m in macros):
                return CheckOutcome(value=False)  # jan, or the btxdoc idiom "1~" # jan
            return CheckOutcome(value=None)  # a user macro: its expansion is unknown here
        text: str | None = "".join(p.text for p in pieces)
    else:
        text = ff.value if ff.value is not None else ff.raw
    if text is None:
        return CheckOutcome(value=None)
    stripped = text.strip().strip("{}").strip()
    if biblatex and stripped.isdigit() and 1 <= int(stripped) <= 12:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, expected=month_macro(stripped))


def _name_list_syntax(subject: CheckInput, params: NameListParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    unknown = False
    for name in sorted(set(params.fields)):
        ff = entry.fields.get(name)
        if ff is None or ff.inherited:
            continue
        text = raw_text(ff)
        if text is None:
            unknown = True
            continue
        for problem in _name_list_problems(text):
            findings.append(
                SubFinding(
                    discriminator=f"{name}:{problem}",
                    field=name,
                    original=ff.raw,
                    message_args={"problem": _PROBLEMS[problem]},
                )
            )
    if findings:
        return CheckOutcome(value=True, findings=tuple(sorted(findings, key=lambda s: s.discriminator)))
    return CheckOutcome(value=None if unknown else False)


def _non_ascii_for_bibtex(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    for name, ff in own_raw_fields(entry):
        raw = ff.raw or ""
        chars = "".join(ch for ch in raw if ord(ch) > 127)
        if not chars:
            continue
        expected: str | None = None
        if name not in VERBATIM_FIELDS:
            encoded = encode_non_ascii(raw)
            expected = encoded if encoded.isascii() else None
        findings.append(
            SubFinding(
                discriminator=name,
                field=name,
                original=raw,
                expected=expected,
                message_args={"chars": describe_chars(chars)},
            )
        )
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


def _page_range_valid(subject: CheckInput, params: FieldParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    text = field_text(entry.fields.get(params.field))
    if text is None:
        return CheckOutcome(value=None)
    return CheckOutcome(value=page_range_valid(text))


def _required_fields(subject: CheckInput, params: DataModelParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    reqs = required_for(_entry_type(entry), data_model(entry, subject.ctx, params.data_model))
    if reqs is None:
        return CheckOutcome(value=None)  # the type is unknown to the data model: CP-SYN-010
    findings: list[SubFinding] = []
    for req in reqs:
        if any(_present(entry.fields.get(f)) for f in req):
            continue
        findings.append(
            SubFinding(discriminator="/".join(req), field=req[0], message_args={"missing": " or ".join(req)})
        )
    findings.sort(key=lambda s: s.discriminator)
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


def _undefined_macro(subject: CheckInput, params: NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    found: dict[str, SubFinding] = {}
    for name, ff in own_raw_fields(entry):
        if ff.value is not None or ff.delimiter not in ("bare", "concat") or ff.raw is None:
            continue  # the records stage expanded every macro of this value
        pieces = split_value(ff.raw)
        if pieces is None:
            continue
        for p in pieces:
            macro = p.text.casefold()
            if p.is_macro and macro not in MONTH_MACROS:
                disc = f"{name}:{macro}"
                args = {"macro": p.text}
                found.setdefault(
                    disc, SubFinding(discriminator=disc, field=name, original=ff.raw, message_args=args)
                )
    findings = tuple(found[k] for k in sorted(found))
    return CheckOutcome(value=bool(findings), findings=findings)


def _unescaped_special(subject: CheckInput, params: UnescapedParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    wanted = frozenset(params.chars)
    only = None if params.fields is None else frozenset(params.fields)
    findings: list[SubFinding] = []
    for name, ff in own_raw_fields(entry):
        if name in VERBATIM_FIELDS or (only is not None and name not in only):
            continue
        if ff.delimiter is None:
            continue  # extracted text: no LaTeX source to check
        pieces = split_value(ff.raw or "")
        if pieces is None:
            continue
        chars = sorted({c for p in pieces if p.kind != "bare" for c in _unescaped(p.text, wanted)})
        findings.extend(
            SubFinding(discriminator=f"{name}:{c}", field=name, original=ff.raw, message_args={"char": c})
            for c in chars
        )
    findings.sort(key=lambda s: s.discriminator)
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec("bibtex.brace_balance", "1.0.0", "entry", NoParams, _brace_balance),
    CheckSpec("bibtex.duplicate_fields", "1.0.0", "entry", NoParams, _duplicate_fields, ("fields",)),
    CheckSpec("bibtex.empty_field", "1.0.0", "entry", NoParams, _empty_field),
    CheckSpec("bibtex.key_charset", "1.0.0", "entry", NoParams, _key_charset, ("chars",)),
    CheckSpec("bibtex.known_type", "1.0.0", "entry", NoParams, _known_type),
    CheckSpec("bibtex.month_format", "1.0.0", "entry", NoParams, _month_format),
    CheckSpec("bibtex.name_list_syntax", "1.0.0", "entry", NameListParams, _name_list_syntax, ("problem",)),
    CheckSpec("bibtex.non_ascii_for_bibtex", "1.0.0", "entry", NoParams, _non_ascii_for_bibtex, ("chars",)),
    CheckSpec("bibtex.page_range_valid", "1.0.0", "entry", FieldParams, _page_range_valid),
    CheckSpec("bibtex.required_fields", "1.0.0", "entry", DataModelParams, _required_fields, ("missing",)),
    CheckSpec("bibtex.undefined_macro", "1.0.0", "entry", NoParams, _undefined_macro, ("macro",)),
    CheckSpec("bibtex.unescaped_special", "1.0.0", "entry", UnescapedParams, _unescaped_special, ("char",)),
)
