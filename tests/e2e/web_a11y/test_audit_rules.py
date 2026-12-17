"""The auditor itself: a well-built page passes, and each kind of problem is found."""

from __future__ import annotations

import pytest

from tests.e2e.web_a11y.audit import audit_page, parse, text_of

HEAD = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width, initial-scale=1">'
    "<title>Issues</title></head><body>"
)
CHROME = (
    '<a class="skip-link" href="#main">Skip to content</a>'
    '<header><nav aria-label="Main"><a href="/">Projects</a></nav></header>'
)


def page(main: str, *, head: str = HEAD, chrome: str = CHROME, extra: str = "") -> str:
    return f'{head}{chrome}<main id="main" tabindex="-1">{main}</main>{extra}</body></html>'


GOOD = page(
    "<h1>Issues</h1>"
    '<section aria-labelledby="s"><h2 id="s">List</h2>'
    '<form method="get" action="/x"><label for="q">Filter</label><input id="q" name="q" type="search">'
    '<label><input type="checkbox" name="c" value="1"> Only errors</label>'
    '<select aria-label="Severity" name="s"><option>Any</option></select>'
    "<button>Apply</button></form>"
    "<table><caption>Issues</caption><thead><tr>"
    '<th scope="col">Severity</th><th scope="col">Rule</th></tr></thead>'
    '<tbody><tr><td><span class="badge tone-error">Error</span></td><td>CP-META-001</td></tr></tbody></table>'
    "<details><summary>More</summary><p>text</p></details>"
    '<fieldset><legend>Options</legend><input type="radio" id="r" name="r"><label for="r">One</label></fieldset>'
    '<progress id="p" max="2" value="1" aria-labelledby="s">1 of 2</progress>'
    "</section>",
    extra='<footer><p>CiteProof</p></footer><script src="/static/js/keys.js" defer></script>',
)


def problems(html: str) -> list[str]:
    return audit_page(html)


def test_a_well_built_page_passes() -> None:
    assert problems(GOOD) == []


def test_the_tree_and_text_helpers() -> None:
    root = parse('<p>a <span aria-hidden="true">x</span><img alt="b"> <b>c</b><br>d</p>')
    (p,) = [n for n in root.elements() if n.tag == "p"]
    assert text_of(p) == "a b c d"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (GOOD.replace(' lang="en"', ""), "no lang attribute"),
        (GOOD.replace("<title>Issues</title>", "<title> </title>"), "has no title"),
        (GOOD.replace('<meta charset="utf-8">', ""), "no character set"),
        (GOOD.replace("initial-scale=1", "initial-scale=1, user-scalable=no"), "stops the user from zooming"),
        (GOOD.replace("<header>", "<div>").replace("</header>", "</div>"), "one banner <header>"),
        (GOOD.replace('<main id="main"', '<main id="content"'), 'no id="main"'),
        (GOOD.replace('href="#main"', 'href="#top"'), "not a skip link"),
        (GOOD.replace("<h1>Issues</h1>", "<h2>Issues</h2>"), "expected one <h1>"),
        (GOOD.replace('<h2 id="s">List</h2>', '<h3 id="s">List</h3>'), "heading level skipped"),
        (GOOD.replace('<h2 id="s">List</h2>', '<h2 id="s"> </h2>'), "empty heading"),
        (GOOD.replace('<th scope="col">Rule</th>', "<th>Rule</th>"), "<th> without scope"),
        (GOOD.replace('<label for="q">Filter</label>', ""), "form control without a label"),
        (GOOD.replace(' aria-label="Severity"', ""), "form control without a label"),
        (GOOD.replace("<button>Apply</button>", "<button> </button>"), "button without a name"),
        (GOOD.replace('<a href="/">Projects</a>', '<a href="/"></a>'), "link without text"),
        (GOOD.replace('<a href="/">Projects</a>', "<a>Projects</a>"), "<a> without href"),
        (GOOD.replace("<legend>Options</legend>", ""), "without a leading <legend>"),
        (GOOD.replace("<summary>More</summary>", ""), "without a leading <summary>"),
        (GOOD.replace(' aria-labelledby="s">1 of 2', ">1 of 2"), "<progress> without a label"),
        (GOOD.replace('<label for="q">', '<label for="nowhere">'), "points at no element"),
        (GOOD.replace('id="r"', 'id="q"'), "duplicate id"),
        (GOOD.replace("<p>text</p>", '<p tabindex="0">text</p>'), "is not a control and has no role"),
        (GOOD.replace("<button>Apply</button>", '<button tabindex="2">Apply</button>'), "positive tabindex"),
        (
            GOOD.replace("<p>text</p>", '<div aria-hidden="true"><a href="/x">x</a></div>'),
            "hidden from assistive",
        ),
        (GOOD.replace("<p>text</p>", '<p role="widget">x</p>'), "unknown role"),
        (GOOD.replace(">Error</span>", "></span>"), "colour without text"),
        (GOOD.replace("<p>text</p>", '<p style="color:red">x</p>'), "inline style"),
        (GOOD.replace("<p>text</p>", '<p onclick="x()">x</p>'), "inline event handler"),
        (GOOD.replace("<p>text</p>", "<script>alert(1)</script>"), "inline script"),
        (GOOD.replace('<form method="get"', "<form"), "without an explicit method"),
        (GOOD.replace("<p>CiteProof</p>", "<p>CiteProof AI</p>"), "'AI' wording"),
        (GOOD.replace("Apply</button>", f"Apply {chr(0x2728)}</button>"), "emoji"),
        (GOOD.replace("<p>text</p>", '<img src="/x.png">'), "<img> without alt"),
        (GOOD.replace("<p>text</p>", "<li>x</li>"), "<li> outside a list"),
        (GOOD.replace("<p>text</p>", '<a href="/x" accesskey="x">x</a>'), "accesskey"),
        (
            GOOD.replace("</header>", '<nav><a href="/y">Y</a></nav></header>'),
            "has no label",
        ),
        (
            GOOD.replace("</header>", '<nav aria-label="Main"><a href="/y">Y</a></nav></header>'),
            "share the label",
        ),
        (
            GOOD.replace("<p>text</p>", "<table><tr><td>a</td><td>b</td></tr></table>"),
            "data table without header cells",
        ),
    ],
)
def test_each_problem_is_found(html: str, expected: str) -> None:
    found = problems(html)
    assert any(expected in p for p in found), found


def test_bibliographic_data_is_not_judged_as_wording() -> None:
    # a reference title with "AI" in a table cell is data, not the interface speaking
    html = GOOD.replace("<td>CP-META-001</td>", "<td>Trustworthy AI in practice</td>")
    assert problems(html) == []


def test_a_single_nothing_found_cell_needs_no_header() -> None:
    html = GOOD.replace("<p>text</p>", "<table><caption>Other</caption><tr><td>None found.</td></tr></table>")
    assert problems(html) == []


def test_names_from_aria_and_wrapping_labels() -> None:
    html = GOOD.replace(
        "<p>text</p>",
        '<span id="lbl">Note</span><input name="n" aria-labelledby="lbl">'
        '<textarea name="t" aria-label="Justification"></textarea>'
        '<input type="submit" value="Save">'
        '<input type="hidden" name="csrf_token" value="x">',
    )
    assert problems(html) == []
    unnamed = GOOD.replace("<p>text</p>", '<input type="submit" value="">')
    assert any("button without a name" in p for p in problems(unnamed))
