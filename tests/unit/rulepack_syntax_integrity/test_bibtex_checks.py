"""Unit tests of the ``bibtex.*`` check functions (RULE_SPECIFICATION.md sections 5.2 and 14)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.core.rules.checks.bibtex import (
    BIBLATEX_ALIASES,
    BIBLATEX_TYPES,
    BIBTEX_TYPES,
    REQUIRED_BIBLATEX,
    REQUIRED_BIBTEX,
    required_for,
)
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.rules_context import FieldFacts
from tests.unit.rulepack_syntax_integrity.helpers import bib_fields, call, ctx, facts, registry

BIBLATEX = ctx(backend="biber", input_formats=("biblatex",))


# --------------------------------------------------------------------------- brace_balance
@pytest.mark.parametrize(
    ("raw", "bad"),
    [
        ("{A {B} c}", False),
        ('"A {"} c"', False),  # a quote inside braces does not end a quoted string
        ('"x" # jan # {y}', False),
        ("{x \\} y}", True),  # bibtex counts escaped braces too
        ("{a {b}", True),
        ('"unterminated', True),
        ('"a } b {"', True),
        ("2020", False),
    ],
)
def test_brace_balance(raw: str, bad: bool) -> None:
    out = call("bibtex.brace_balance", facts(fields=bib_fields(title=raw)))
    assert out.value is bad
    if bad:
        (sf,) = out.findings
        assert (sf.discriminator, sf.field, sf.original) == ("title", "title", raw)


def test_brace_balance_one_finding_per_field_and_skips_inherited_and_extracted() -> None:
    fields = bib_fields(title="{a {b}", note="{c}}x}", booktitle="{fine}")
    fields["series"] = FieldFacts(raw="{bad", delimiter="brace", inherited=True)
    fields["journal"] = FieldFacts(raw="text { from a pdf", value="text { from a pdf")  # no delimiter
    out = call("bibtex.brace_balance", facts(fields=fields))
    assert [f.discriminator for f in out.findings] == ["note", "title"]


# --------------------------------------------------------------------------- duplicate_fields
def test_duplicate_fields() -> None:
    out = call("bibtex.duplicate_fields", facts(duplicate_field_names=("year", "month")))
    assert out.value is True and out.message_args == {"fields": "month, year"}
    assert call("bibtex.duplicate_fields", facts()).value is False


# --------------------------------------------------------------------------- empty_field
@pytest.mark.parametrize(
    ("raw", "empty"),
    [("{}", True), ('""', True), ("{  }", True), ('"" # {}', True), ("{x}", False), ("jan", False)],
)
def test_empty_field(raw: str, empty: bool) -> None:
    out = call("bibtex.empty_field", facts(fields=bib_fields(editor=raw)))
    assert out.value is empty
    assert [f.field for f in out.findings] == (["editor"] if empty else [])


def test_empty_field_ignores_inherited_values() -> None:
    fields = {"editor": FieldFacts(raw="{}", delimiter="brace", inherited=True)}
    assert call("bibtex.empty_field", facts(fields=fields)).value is False


# --------------------------------------------------------------------------- key_charset
@pytest.mark.parametrize(
    ("key", "backend", "chars"),
    [
        ("smith2020", "bibtex", None),
        ("smith 2020", "bibtex", "U+0020"),
        ("a~b,c", "biber", "~, ,"),
        ("m\u00fcller2020", "bibtex", "\u00fc"),
        ("m\u00fcller2020", "biber", None),  # biber handles UTF-8 keys
        ("a{b}%#\\", "unknown", "{, }, %, #, \\"),
    ],
)
def test_key_charset(key: str, backend: str, chars: str | None) -> None:
    out = call("bibtex.key_charset", facts(key=key), ctx(backend=backend))
    assert out.value is (chars is not None)
    if chars is not None:
        assert out.message_args == {"chars": chars}


def test_key_charset_without_key_is_unknown() -> None:
    entry = facts(key=None, logical_key="label:1", source_format=RecordSourceFormat.PDF_REFERENCE)
    assert call("bibtex.key_charset", entry).value is None


# --------------------------------------------------------------------------- known_type
@pytest.mark.parametrize(
    ("type_", "context", "fmt", "known"),
    [
        ("Article", ctx(), RecordSourceFormat.BIBTEX_ENTRY, True),
        ("conference", ctx(), RecordSourceFormat.BIBTEX_ENTRY, True),
        ("online", ctx(), RecordSourceFormat.BIBTEX_ENTRY, False),
        ("online", BIBLATEX, RecordSourceFormat.BIBLATEX_ENTRY, True),
        ("www", BIBLATEX, RecordSourceFormat.BIBLATEX_ENTRY, True),  # alias
        ("software", ctx(backend="unknown"), RecordSourceFormat.BIBLATEX_ENTRY, True),
        ("software", ctx(backend="unknown"), RecordSourceFormat.BIBTEX_ENTRY, False),
        ("foo", BIBLATEX, RecordSourceFormat.BIBLATEX_ENTRY, False),
    ],
)
def test_known_type(type_: str, context: object, fmt: RecordSourceFormat, known: bool) -> None:
    entry = facts(type_=type_.lower(), original_type=type_, source_format=fmt)
    assert call("bibtex.known_type", entry, context).value is known  # type: ignore[arg-type]


def test_type_tables_are_consistent() -> None:
    assert set(REQUIRED_BIBTEX) == BIBTEX_TYPES
    assert set(REQUIRED_BIBLATEX) == BIBLATEX_TYPES
    assert all(target in BIBLATEX_TYPES for target, _ in BIBLATEX_ALIASES.values())


# --------------------------------------------------------------------------- month_format
@pytest.mark.parametrize(
    ("raw", "context", "value", "expected"),
    [
        ("jan", ctx(), False, None),
        ("Jan", ctx(), False, None),  # macro names are case-insensitive
        ('"1~" # jan', ctx(), False, None),  # the btxdoc idiom
        ("{March}", ctx(), True, "mar"),
        ('"jan"', ctx(), True, "jan"),  # a braced/quoted "jan" prints literally
        ("{3}", ctx(), True, "mar"),
        ("{3}", BIBLATEX, False, None),
        ("3", BIBLATEX, False, None),
        ("{13}", BIBLATEX, True, None),
        ("{May/June}", ctx(), True, None),  # a range maps to no single macro
        ("{Sept.}", ctx(), True, "sep"),
        ("mymonth", ctx(), None, None),  # a user macro: expansion unknown here
        ("{x", ctx(), None, None),  # malformed: CP-SYN-005
    ],
)
def test_month_format(raw: str, context: object, value: bool | None, expected: str | None) -> None:
    out = call("bibtex.month_format", facts(fields=bib_fields(month=raw)), context)  # type: ignore[arg-type]
    assert out.value is value
    assert out.expected == expected


def test_month_format_without_month_or_from_extracted_value() -> None:
    assert call("bibtex.month_format", facts()).value is None
    pdf = {"month": FieldFacts(value="June", raw="June")}
    out = call("bibtex.month_format", facts(fields=pdf))
    assert (out.value, out.expected) == (True, "jun")


# --------------------------------------------------------------------------- name_list_syntax
@pytest.mark.parametrize(
    ("raw", "problems"),
    [
        ("{Smith, John and Doe, Jane}", []),
        ("{John Smith and Jane Doe and others}", []),
        ("{Smith, Jr., John}", []),
        ("{{Barnes and Noble, Inc.} and Smith, J.}", []),  # braces protect 'and' and commas
        ("{Smith, J., Doe, K.}", ["comma_separated"]),
        ("{Smith, John, Doe}", ["comma_separated"]),
        ("{Smith, J.; Doe, K.}", ["semicolon_separated"]),
        ("{Smith, J. and Doe, K. and}", ["leading_or_trailing_and"]),
        ("{and Smith, J.}", ["leading_or_trailing_and"]),
        ("{Smith, J. and and Doe, K.}", ["doubled_and"]),
        ("{Smith, J. AND Doe, K.}", []),  # bibtex's 'and' is case-insensitive
        ("{Smith, J., Doe, K., and Lee, M.}", ["too_many_commas"]),
    ],
)
def test_name_list_syntax(raw: str, problems: list[str]) -> None:
    out = call("bibtex.name_list_syntax", facts(fields=bib_fields(author=raw)), fields=["author", "editor"])
    assert out.value is bool(problems)
    assert [f.discriminator for f in out.findings] == [f"author:{p}" for p in problems]
    for f in out.findings:
        assert f.field == "author" and f.original == raw and f.message_args["problem"]


def test_name_list_syntax_unknown_for_macro_and_false_without_names() -> None:
    assert (
        call("bibtex.name_list_syntax", facts(fields=bib_fields(author="authors")), fields=["author"]).value
        is None
    )
    assert call("bibtex.name_list_syntax", facts(), fields=["author"]).value is False
    with pytest.raises(ValidationError):
        registry().validate_params("bibtex.name_list_syntax", {"fields": []})


# --------------------------------------------------------------------------- non_ascii_for_bibtex
def test_non_ascii_for_bibtex() -> None:
    fields = bib_fields(
        title="{M\u00fcller and Erd\u0151s}", url="{https://x.org/\u00e9}", note="{CJK \u6f22}"
    )
    out = call("bibtex.non_ascii_for_bibtex", facts(fields=fields))
    assert out.value is True
    by = {f.discriminator: f for f in out.findings}
    assert list(by) == ["note", "title", "url"]
    assert by["title"].expected == '{M{\\"u}ller and Erd{\\H{o}}s}'
    assert by["title"].message_args == {"chars": "\u00fc, \u0151"}
    assert by["note"].expected is None  # no LaTeX form for the CJK character
    assert by["url"].expected is None  # verbatim fields are never escaped
    assert call("bibtex.non_ascii_for_bibtex", facts(fields=bib_fields(title="{Muller}"))).value is False


# --------------------------------------------------------------------------- page_range_valid
@pytest.mark.parametrize(
    ("raw", "value", "valid"),
    [
        ("{10--12}", None, True),
        ("{12--10}", None, False),
        ('"e1234"', None, True),
        ("{12+}", None, True),
        ("{abc}", None, False),
        ("{10--12}", "10\u201312", True),  # decoded value preferred
        ("pagesmacro", None, None),  # unexpanded macro
    ],
)
def test_page_range_valid(raw: str, value: str | None, valid: bool | None) -> None:
    f = bib_fields(pages=raw)
    f["pages"] = f["pages"].model_copy(update={"value": value})
    assert call("bibtex.page_range_valid", facts(fields=f), field="pages").value is valid


def test_page_range_valid_other_field_and_missing() -> None:
    assert call("bibtex.page_range_valid", facts(fields=bib_fields(eid="{9--1}")), field="eid").value is False
    assert call("bibtex.page_range_valid", facts(), field="pages").value is None


# --------------------------------------------------------------------------- required_fields
def _missing(entry: object, context: object = None, **params: object) -> list[str]:
    out = call("bibtex.required_fields", entry, context, **params)  # type: ignore[arg-type]
    return [f.message_args["missing"] for f in out.findings]


def test_required_fields_bibtex_model() -> None:
    full = bib_fields(author="{A}", title="{T}", journal="{J}", year="2020")
    assert _missing(facts(fields=full)) == []
    assert call("bibtex.required_fields", facts(fields=full)).value is False
    partial = bib_fields(title="{T}", year="{  }")
    assert _missing(facts(type_="book", fields=partial)) == ["author or editor", "publisher", "year"]
    inbook = bib_fields(editor="{E}", title="{T}", pages="{1--2}", publisher="{P}", year="2001")
    assert _missing(facts(type_="inbook", fields=inbook)) == []
    assert _missing(facts(type_="misc")) == []


def test_required_fields_findings_name_the_first_alternative() -> None:
    out = call("bibtex.required_fields", facts(type_="book", fields=bib_fields(title="{T}")))
    sf = next(f for f in out.findings if f.discriminator == "author/editor")
    assert sf.field == "author"


def test_required_fields_inherited_and_macro_values_count_as_present() -> None:
    fields = bib_fields(author="{A}", title="{T}", year="2020", journal="jacm")
    fields["booktitle"] = FieldFacts(raw="{Proc.}", delimiter="brace", inherited=True)
    assert _missing(facts(type_="inproceedings", fields=fields)) == []
    assert _missing(facts(fields=fields)) == []


def test_required_fields_biblatex_model_aliases_and_source_maps() -> None:
    fields = bib_fields(author="{A}", title="{T}", journal="{J}", date="{2020-05}")
    entry = facts(fields=fields, source_format=RecordSourceFormat.BIBLATEX_ENTRY)
    assert _missing(entry, BIBLATEX) == []
    assert _missing(entry, ctx()) == ["year"]  # the bibtex model needs year
    thesis = facts(
        type_="phdthesis",
        fields=bib_fields(author="{A}", title="{T}", school="{S}", year="2000"),
        source_format=RecordSourceFormat.BIBLATEX_ENTRY,
    )
    assert _missing(thesis, BIBLATEX) == []  # the alias implies 'type'; school maps to institution
    plain = facts(
        type_="thesis", fields=bib_fields(author="{A}", title="{T}", institution="{I}", year="2000")
    )
    assert _missing(plain, BIBLATEX) == ["type"]
    online = facts(type_="online", fields=bib_fields(author="{A}", title="{T}", year="2000"))
    assert _missing(online, BIBLATEX) == ["doi or eprint or url"]
    assert _missing(online, ctx(), data_model="biblatex") == ["doi or eprint or url"]


def test_required_fields_unknown_type_is_unknown() -> None:
    assert call("bibtex.required_fields", facts(type_="foo")).value is None
    assert required_for("foo", "bibtex") is None
    assert required_for("set", "biblatex") == ()


# --------------------------------------------------------------------------- undefined_macro
def test_undefined_macro() -> None:
    fields = bib_fields(journal="tpami", note='undef # " x" # jan', month="jan", year="2020")
    out = call("bibtex.undefined_macro", facts(fields=fields))
    assert out.value is True
    assert [(f.discriminator, f.message_args["macro"]) for f in out.findings] == [
        ("journal:tpami", "tpami"),
        ("note:undef", "undef"),
    ]


def test_undefined_macro_defined_values_are_not_reported() -> None:
    fields = {"journal": FieldFacts(raw="tpami", value="IEEE Trans. PAMI", delimiter="bare")}
    assert call("bibtex.undefined_macro", facts(fields=fields)).value is False
    assert call("bibtex.undefined_macro", facts(fields=bib_fields(title="{x}"))).value is False


# --------------------------------------------------------------------------- unescaped_special
@pytest.mark.parametrize(
    ("raw", "chars"),
    [
        ("{Profit & Loss}", ["&"]),
        ("{50% of #1}", ["#", "%"]),
        ("{50\\% of \\#1 \\& more}", []),
        ("{see \\url{http://x.org/a%20b#c&d}}", []),
        ("{\\href{http://x.org/?a=1&b=2}{the site} & more}", ["&"]),
        ("{line\\\\% comment}", ["%"]),  # \\ is a line break, so % is unescaped
    ],
)
def test_unescaped_special(raw: str, chars: list[str]) -> None:
    out = call("bibtex.unescaped_special", facts(fields=bib_fields(title=raw)), chars=["%", "&", "#"])
    assert out.value is bool(chars)
    assert [f.discriminator for f in out.findings] == [f"title:{c}" for c in chars]


def test_unescaped_special_excludes_verbatim_fields_and_honours_field_list() -> None:
    fields = bib_fields(url="{http://x.org/a%20b#c}", doi="{10.1000/a#b}", note="{a & b}", title="{c & d}")
    out = call("bibtex.unescaped_special", facts(fields=fields), chars=["&"])
    assert [f.discriminator for f in out.findings] == ["note:&", "title:&"]
    out = call("bibtex.unescaped_special", facts(fields=fields), chars=["&"], fields=["title"])
    assert [f.discriminator for f in out.findings] == ["title:&"]
    with pytest.raises(ValidationError):
        registry().validate_params("bibtex.unescaped_special", {"chars": ["a"]})


def test_concat_operator_is_not_an_unescaped_hash() -> None:
    out = call("bibtex.unescaped_special", facts(fields=bib_fields(journal='jacm # " x"')), chars=["#"])
    assert out.value is False
