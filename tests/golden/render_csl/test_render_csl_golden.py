# Typographic quotes and dashes in engine output are the subject matter here.
# ruff: noqa: RUF001
"""Golden renderings of the 12 CSL styles of the SPEC style table, with pandoc and citeproc-py.

The items are the three test entries of research note 09 (``refs.bib``) in the note's
citation order. Each golden file holds the stable part of the ``RenderResult`` (engine name
and version, status, entries with label, plain text and engine markup, findings and the
suppressed gap categories). Rewrite with ``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.model.enums import RenderStatus
from citeproof.render.citeproc_py import CiteprocPyEngine, known_gap_ids
from citeproof.render.pandoc import PandocEngine
from tests.integration.render_csl.helpers import STYLES, golden_view, request, runner
from tests.support.golden import assert_golden

EXPECTED = Path(__file__).parent / "expected"

#: pandoc 3.9 output of research note 09 section 5.3 ("label text" for numeric styles).
NOTE_PANDOC: dict[str, tuple[str, ...]] = {
    "association-for-computing-machinery": (
        "[1] Kurt Gödel, José Müller, and Seán O’Brien. 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 4 (March 2020), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7",
        "[2] Donald E. Knuth. 1984. The TeXbook. Addison-Wesley, Reading, MA.",
        "[3] Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Łukasz Kaiser, and Illia Polosukhin. 2017. Attention is all you need. In Advances in Neural Information Processing Systems, 2017. Curran Associates, Inc., Red Hook, NY, 5998–6008.",
    ),
    "springer-basic-brackets": (
        "1. Vaswani A, Shazeer N, Parmar N, et al (2017) Attention is all you need. In: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp 5998–6008",
        "2. Gödel K, Müller J, O’Brien S (2020) On Bayesian inference for sorting & search. J Mach Learn Res 21:101–115. https://doi.org/10.1007/978-3-030-00000-0_7",
        "3. Knuth DE (1984) The TeXbook. Addison-Wesley, Reading, MA",
    ),
    "elsevier-harvard": (
        "Gödel, K., Müller, J., O’Brien, S., 2020. On Bayesian inference for sorting & search. J. Mach. Learn. Res. 21, 101–115. https://doi.org/10.1007/978-3-030-00000-0_7",
        "Knuth, D.E., 1984. The TeXbook. Addison-Wesley, Reading, MA.",
        "Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A.N., Kaiser, Ł., Polosukhin, I., 2017. Attention is all you need, in: Advances in Neural Information Processing Systems. Curran Associates, Inc., Red Hook, NY, pp. 5998–6008.",
    ),
    "apa": (
        "Gödel, K., Müller, J., & O’Brien, S. (2020). On Bayesian inference for sorting & search. Journal of Machine Learning Research, 21(4), 101–115. https://doi.org/10.1007/978-3-030-00000-0_7",
        "Knuth, D. E. (1984). The TeXbook. Addison-Wesley.",
        "Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., Kaiser, Ł., & Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing Systems, 30, 5998–6008.",
    ),
    "chicago-author-date": (
        "Gödel, Kurt, José Müller, and Seán O’Brien. 2020. “On Bayesian Inference for Sorting & Search.” Journal of Machine Learning Research 21 (4): 101–15. https://doi.org/10.1007/978-3-030-00000-0_7.",
        "Knuth, Donald E. 1984. The TeXbook. Addison-Wesley.",
        "Vaswani, Ashish, Noam Shazeer, Niki Parmar, et al. 2017. “Attention Is All You Need.” Advances in Neural Information Processing Systems (Red Hook, NY) 30: 5998–6008.",
    ),
    "harvard-cite-them-right": (
        "Gödel, K., Müller, J. and O’Brien, S. (2020) “On Bayesian inference for sorting & search,” Journal of Machine Learning Research, 21(4), pp. 101–115. Available at: https://doi.org/10.1007/978-3-030-00000-0_7.",
        "Knuth, D.E. (1984) The TeXbook. Reading, MA: Addison-Wesley.",
        "Vaswani, A. et al. (2017) “Attention is all you need,” Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc., pp. 5998–6008.",
    ),
    "nlm-citation-sequence": (
        "1. Vaswani A, Shazeer N, Parmar N, Uszkoreit J, Jones L, Gomez AN, et al. Attention is all you need. In: Advances in Neural Information Processing Systems. Red Hook, NY: Curran Associates, Inc.; 2017. p. 5998–6008.",
        "2. Gödel K, Müller J, O’Brien S. On Bayesian inference for sorting & search. J Mach Learn Res. 2020 Mar;21(4):101–15. doi:10.1007/978-3-030-00000-0_7",
        "3. Knuth DE. The TeXbook. Reading, MA: Addison-Wesley; 1984.",
    ),
}


@pytest.mark.golden
@pytest.mark.integration
@pytest.mark.sandbox
@pytest.mark.pandoc
@pytest.mark.parametrize("style", STYLES)
def test_pandoc_golden(style: str, tmp_path: Path) -> None:
    result = PandocEngine(runner(tmp_path)).render(request(style))
    assert result.status is RenderStatus.OK, (result.reason, result.engine_messages)
    assert result.suppressed_categories == ()
    assert_golden(golden_view(result), EXPECTED / "pandoc" / f"{style}.json")


@pytest.mark.golden
@pytest.mark.integration
@pytest.mark.sandbox
@pytest.mark.parametrize("style", STYLES)
def test_citeproc_py_golden(style: str, tmp_path: Path) -> None:
    result = CiteprocPyEngine(runner(tmp_path)).render(request(style))
    assert result.status is RenderStatus.OK, (result.reason, result.engine_messages)
    assert result.suppressed_categories == known_gap_ids()
    assert_golden(golden_view(result), EXPECTED / "citeproc_py" / f"{style}.json")


@pytest.mark.golden
@pytest.mark.integration
@pytest.mark.sandbox
@pytest.mark.pandoc
@pytest.mark.parametrize("style", sorted(NOTE_PANDOC))
def test_pandoc_matches_the_research_note(style: str, tmp_path: Path) -> None:
    result = PandocEngine(runner(tmp_path)).render(request(style))
    lines = tuple(f"{e.label} {e.text}" if e.label else str(e.text) for e in result.entries)
    assert lines == NOTE_PANDOC[style]
