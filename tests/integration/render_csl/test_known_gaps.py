# Typographic quotes and dashes in engine output are the subject matter here.
# ruff: noqa: RUF001
"""The documented citeproc-py gap categories and their suppression."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pytest

from citeproof.adapters import data as packaged
from citeproof.model.render import EngineFinding
from citeproof.render.citeproc_py import (
    GAP_FINDING_PREFIX,
    KNOWN_GAPS_FILE,
    CiteprocPyEngine,
    _load_gaps,
    explained_by_gaps,
    gap_canonical,
    known_gap_ids,
    known_gaps,
    suppress_gap_findings,
)
from citeproof.render.pandoc import PandocEngine
from tests.integration.render_csl.helpers import STYLES, records, request, runner

pytestmark = pytest.mark.integration

#: The citeproc-py gap categories named in ARCHITECTURE.md section 12.
PLANNED = (
    "citation-number-collapsing",
    "initialize-false",
    "label-separator",
    "nlm-month-spacing",
    "punctuation-in-quote",
    "raw-date",
)


def test_the_gap_file_lists_exactly_the_documented_categories() -> None:
    assert known_gap_ids() == PLANNED
    for gap in known_gaps():
        assert gap.summary and gap.canonical and gap.post_fix
        assert dict(gap.example).keys() == {"citeproc_py", "pandoc"}


def test_every_example_is_explained_by_its_own_category() -> None:
    for gap in known_gaps():
        example = dict(gap.example)
        # the raw-date example is an entry whose year could not be parsed ('in press', edge.bib)
        recs = records("edge.bib") if gap.id == "raw-date" else records()
        explained = explained_by_gaps(example["pandoc"], example["citeproc_py"], (gap.id,), recs)
        assert explained == (gap.id,), gap.id
        # without the category the example is a real difference
        others = tuple(g for g in known_gap_ids() if g != gap.id)
        assert explained_by_gaps(example["pandoc"], example["citeproc_py"], others, recs) is None, gap.id


@pytest.mark.parametrize(
    "text",
    [
        "schema: 2\ncategories: []\n",
        "schema: 1\ncategories: []\n",
        "schema: 1\ncategories: [x]\n",
        "schema: 1\ncategories:\n  - id: Bad_Id\n",
        "schema: 1\ncategories:\n  - id: raw-date\n    summary: s\n    canonical: c\n",
        "schema: 1\ncategories:\n  - id: raw-date\n    summary: s\n    canonical: c\n    post_fix: p\n    example: [1]\n",
        "schema: 1\ncategories:\n  - id: new-gap\n    summary: s\n    canonical: c\n    post_fix: p\n    example: {a: b}\n",
        (
            "schema: 1\ncategories:\n"
            "  - {id: raw-date, summary: s, canonical: c, post_fix: p, example: {a: b}}\n"
            "  - {id: raw-date, summary: s, canonical: c, post_fix: p, example: {a: b}}\n"
        ),
    ],
)
def test_malformed_gap_files_are_rejected(text: str) -> None:
    with pytest.raises(ValueError):
        _load_gaps(text)


def test_packaged_file_round_trips() -> None:
    assert _load_gaps(packaged.read_text(KNOWN_GAPS_FILE)) == known_gaps()


def test_explained_by_gaps_basics() -> None:
    assert explained_by_gaps("A “b,” c", "A  “b,” c", PLANNED) == ()
    assert explained_by_gaps("O’Brien", "O'Brien", PLANNED) == ()
    assert explained_by_gaps("“Title,” in X", "“Title”, in X", PLANNED) == ("punctuation-in-quote",)
    # a real difference (another title) is never explained
    assert explained_by_gaps("“Title,” in X", "“Other”, in X", PLANNED) is None
    assert explained_by_gaps("J Res. 2020 Mar;21", "J Res. 2021Mar;21", PLANNED) is None
    assert explained_by_gaps("[1]–[3]", "[1], [2], [3]", PLANNED) == ("citation-number-collapsing",)
    assert explained_by_gaps("[1-3]", "[1, 2, 3]", PLANNED) == ("citation-number-collapsing",)
    assert explained_by_gaps("[1]–[3]", "[1], [2], [4]", PLANNED) is None
    with pytest.raises(ValueError):
        gap_canonical("x", ("no-such-gap",))


def test_initialize_false_uses_the_given_names_of_the_records() -> None:
    recs = records()
    pandoc = "Gödel, Kurt, José Müller, and Seán O’Brien. 2020."
    citeproc = "Gödel, K., J. Müller, and S. O'Brien. 2020."
    assert explained_by_gaps(pandoc, citeproc, PLANNED, recs) == ("initialize-false",)
    # without the records the given names are unknown, so nothing is explained
    assert explained_by_gaps(pandoc, citeproc, PLANNED, ()) is None
    # a wrong initial stays a difference
    assert explained_by_gaps(pandoc, "Gödel, K., J. Müller, and T. O'Brien. 2020.", PLANNED, recs) is None
    assert explained_by_gaps("Knuth, Donald E. 1984.", "Knuth, D. E. 1984.", PLANNED, recs) == (
        "initialize-false",
    )


def test_raw_date_removes_unparsed_dates_only() -> None:
    edge = records("edge.bib")
    assert explained_by_gaps("Waals, J. D. (in press). T.", "Waals, J. D. T.", PLANNED, edge) == ("raw-date",)
    assert explained_by_gaps("Roe, J. (2019). T.", "Roe, J. (). T.", PLANNED, edge) is None


def test_findings_in_suppressed_categories_never_surface() -> None:
    findings = (
        EngineFinding(code=GAP_FINDING_PREFIX + "punctuation_in_quote", key="a"),
        EngineFinding(code=GAP_FINDING_PREFIX + "label_separator.space", key="a"),
        EngineFinding(code="citeproc_py.warning.other"),
        EngineFinding(code=GAP_FINDING_PREFIX + "label_separatorx"),
    )
    kept = suppress_gap_findings(findings, PLANNED)
    assert kept == (findings[2], findings[3])
    assert suppress_gap_findings(findings, ()) == findings


class TestEngines:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [
        pytest.mark.integration,
        pytest.mark.sandbox,
        pytest.mark.pandoc,
    ]

    @pytest.mark.parametrize("style", STYLES)
    def test_every_citeproc_py_difference_from_pandoc_is_a_documented_gap(
        self, style: str, tmp_path: Path
    ) -> None:
        """Acceptance: with citeproc-py, findings in the gap categories never surface.

        pandoc's rendering stands in for a correctly formatted manuscript. Every difference
        between it and citeproc-py's rendering of the same items must be explained by the
        categories citeproc-py declares as suppressed, so the style comparison raises no issue
        for them.
        """
        r = runner(tmp_path)
        pandoc = PandocEngine(r).render(request(style))
        citeproc = CiteprocPyEngine(r).render(request(style))
        assert citeproc.suppressed_categories == PLANNED
        expected = {e.key: e for e in pandoc.entries}
        assert set(expected) == {e.key for e in citeproc.entries}
        for entry in citeproc.entries:
            want = expected[entry.key]
            assert entry.label == want.label, (style, entry.key)
            assert want.text is not None and entry.text is not None
            explained = explained_by_gaps(want.text, entry.text, citeproc.suppressed_categories, records())
            assert explained is not None, (style, entry.key, want.text, entry.text)
            assert set(explained) <= set(citeproc.suppressed_categories)
