"""BibRecord -> CSL-JSON conversion, case protection and the pure output parsers."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.model.person import Person
from citeproof.model.render import EngineFinding
from citeproof.render.pandoc import (
    csl_json_items,
    csl_name,
    inline_locale,
    item_ids,
    nocase_markup,
    parse_pandoc_html,
    parse_pandoc_warnings,
)
from tests.integration.render_csl.helpers import KEYS, csl_style, records

pytestmark = pytest.mark.integration

EDGE_KEYS = ("waals2021", "roe2019", "doe2018", "web2022")


def _items(bib: str = "refs.bib", keys: tuple[str, ...] = KEYS) -> list[dict[str, Any]]:
    return csl_json_items(records(bib), keys)


def test_item_ids_are_positional_and_follow_the_citation_order() -> None:
    assert item_ids(("b", "a", "c")) == {"r1": "b", "r2": "a", "r3": "c"}
    assert [i["id"] for i in _items(keys=("knuth1984", "vaswani2017"))] == ["r1", "r2"]


def test_article_conversion() -> None:
    goedel = _items(keys=("goedel2020",))[0]
    assert goedel == {
        "id": "r1",
        "type": "article-journal",
        "author": [
            {"family": "Gödel", "given": "Kurt"},
            {"family": "Müller", "given": "José"},
            {"family": "O'Brien", "given": "Seán"},
        ],
        "title": 'On <span class="nocase">B</span>ayesian inference for sorting & search',
        "container-title": "Journal of Machine Learning Research",
        "container-title-short": "J. Mach. Learn. Res.",
        "volume": "21",
        "issue": "4",
        "page": "101-115",
        "DOI": "10.1007/978-3-030-00000-0_7",
        "issued": {"date-parts": [[2020, 3]]},
    }


def test_proceedings_and_book_conversion() -> None:
    vaswani, _, knuth = _items()
    assert vaswani["type"] == "paper-conference"
    assert vaswani["container-title"] == "Advances in Neural Information Processing Systems"
    assert vaswani["publisher"] == "Curran Associates, Inc."
    assert vaswani["publisher-place"] == "Red Hook, NY"
    assert vaswani["page"] == "5998-6008"
    assert len(vaswani["author"]) == 8
    assert vaswani["author"][6] == {"family": "Kaiser", "given": "Łukasz"}
    # {\TeX} is a special character group, not case protection
    assert knuth["title"] == "The TeXbook"
    assert knuth["type"] == "book"


def test_edge_entries() -> None:
    waals, roe, doe, web = _items("edge.bib", EDGE_KEYS)
    assert waals["author"] == [
        {"family": "Waals", "given": "J. D.", "non-dropping-particle": "van der"},
        {"family": "Smith", "given": "John", "suffix": "Jr."},
        {"literal": "World Health Organization"},
    ]  # 'and others' has no CSL-JSON form and is dropped
    assert (
        waals["title"] == '<span class="nocase">BERT</span> and the <span class="nocase">TCP/IP</span> stack'
    )
    assert waals["container-title"] == 'Proc. <span class="nocase">IEEE</span> Symposium'
    assert waals["collection-title"] == "LNCS"
    assert waals["issued"] == {"literal": "in press"}  # never a 'raw' date
    assert waals["accessed"] == {"date-parts": [[2021, 5, 6]]}
    assert waals["URL"] == "https://example.org/a_b"
    assert roe["type"] == "thesis" and roe["genre"] == "PhD thesis"
    assert roe["publisher"] == "Example University"
    assert roe["issued"] == {"date-parts": [[2019, 1]]}
    assert doe["type"] == "report" and doe["number"] == "TR-7" and "issue" not in doe
    assert doe["publisher"] == "Example Institute" and doe["note"] == "Version 2"
    assert web["type"] == "document"
    assert web["accessed"] == {"literal": "not a date"}


def test_conversion_is_deterministic_bytes() -> None:
    first = canonical_dumps(_items("edge.bib", EDGE_KEYS))
    second = canonical_dumps(csl_json_items(records("edge.bib"), EDGE_KEYS))
    assert first == second


def test_csl_name_forms() -> None:
    assert csl_name(Person(raw="others", is_others=True)) is None
    assert csl_name(Person(raw="{ACM}", literal="ACM")) == {"literal": "ACM"}
    assert csl_name(Person(raw="Knuth", family="Knuth")) == {"family": "Knuth"}


def test_nocase_markup_falls_back_to_the_plain_value() -> None:
    goedel = records()[1]
    title = goedel.fields["title"]
    assert nocase_markup(title) == 'On <span class="nocase">B</span>ayesian inference for sorting & search'
    # no raw text (e.g. an extracted record): the decoded value as is
    assert nocase_markup(title.model_copy(update={"raw": None})) == title.value
    # a value with @string macros is not decorated
    assert nocase_markup(title.model_copy(update={"macro_refs": ("x",), "delimiter": "bare"})) == title.value
    # a whole-value group protects the whole title
    whole = title.model_copy(update={"raw": "{{On Bayesian inference for sorting \\& search}}"})
    assert nocase_markup(whole) == '<span class="nocase">On Bayesian inference for sorting & search</span>'
    # quoted values work too
    quoted = title.model_copy(update={"raw": '"On {B}ayesian inference for sorting \\& search"'})
    assert nocase_markup(quoted) == 'On <span class="nocase">B</span>ayesian inference for sorting & search'
    # markers that do not survive decoding fall back to the value
    odd = title.model_copy(update={"raw": "{On Bayesian inference}", "value": "something else"})
    assert nocase_markup(odd) == "something else"


def test_inline_locale_appends_an_unlabelled_locale_after_the_style_locales() -> None:
    apa = csl_style("apa")
    assert apa.locale is not None
    out = inline_locale(apa.data, apa.locale.data)
    from lxml import etree

    root = etree.fromstring(out)
    ns = "{http://purl.org/net/xbiblio/csl}"
    locales = root.findall(f"{ns}locale")
    assert len(locales) > 1
    added = locales[-1]
    assert added.get("{http://www.w3.org/XML/1998/namespace}lang") is None
    assert added.find(f"{ns}terms") is not None and added.find(f"{ns}info") is None
    # the style's own locales come first, then the added one, then the macros
    tags = [c.tag for c in root if isinstance(c.tag, str)]
    assert tags.index(f"{ns}macro") > tags.index(f"{ns}locale") + len(locales) - 1
    assert inline_locale(apa.data, apa.locale.data) == out
    with pytest.raises(ValueError):
        inline_locale(apa.locale.data, apa.data)


def test_inline_locale_without_style_locales_goes_after_info() -> None:
    acm = csl_style("association-for-computing-machinery")
    assert acm.locale is not None
    from lxml import etree

    assert b"<locale" not in acm.data
    root = etree.fromstring(inline_locale(acm.data, acm.locale.data))
    tags = [c.tag.split("}")[1] for c in root if isinstance(c.tag, str)]
    assert tags[:2] == ["info", "locale"]
    assert tags.count("locale") == 1


PANDOC_HTML = """<p>[1]</p>
<div id="refs" class="references csl-bib-body" role="list">
<div id="ref-r2" class="csl-entry" role="listitem">
<div class="csl-left-margin">[1] </div><div class="csl-right-inline">K. Gödel, <span>“On &amp; off,”</span> <em>J</em>, 2020.</div>
</div>
<div id="ref-r1" class="csl-entry" role="listitem">
Knuth, D. E. (1984). <em>The TeXbook</em>.
Addison-Wesley.
</div>
<div id="ref-r9" class="csl-entry" role="listitem">ignored</div>
<div id="ref-r1" class="csl-entry" role="listitem">duplicate</div>
</div>
"""


def test_parse_pandoc_html() -> None:
    entries = parse_pandoc_html(PANDOC_HTML, {"r1": "knuth", "r2": "goedel"})
    assert [e.key for e in entries] == ["goedel", "knuth"]
    goedel, knuth = entries
    assert goedel.label == "[1]"
    assert goedel.text == "K. Gödel, “On & off,” J, 2020."
    assert goedel.latex is not None and goedel.latex.startswith('<div class="csl-left-margin">')
    assert "&amp;" in goedel.latex  # markup is kept verbatim
    assert knuth.label is None
    assert knuth.text == "Knuth, D. E. (1984). The TeXbook. Addison-Wesley."


def test_parse_pandoc_warnings() -> None:
    stderr = (
        "[WARNING] Citeproc: citation r2 not found\n"
        "[WARNING] Citeproc: citation r2 not found\n"
        "[WARNING] Something else happened\n"
        "\n"
        "plain line\n"
    )
    findings, messages = parse_pandoc_warnings(stderr, {"r2": "goedel"})
    assert findings == (
        EngineFinding(code="pandoc.warning.citation_not_found", key="goedel"),
        EngineFinding(code="pandoc.warning.other"),
    )
    assert messages[-1] == "plain line" and len(messages) == 4


def test_the_tested_styles_are_the_csl_styles_of_the_family_table() -> None:
    from citeproof.render.styles import STYLE_FAMILIES
    from tests.integration.render_csl.helpers import STYLES

    assert sorted({name for f in STYLE_FAMILIES for name in f.csl}) == sorted(STYLES)
