# ruff: noqa: RUF001
"""Regression tests of the full paste check (0.2.0): names, venues and annotated DOIs.

Each test pins a general rule with made-up works of the unassigned prefix ``10.9999`` (no real
publication, no benchmark reference) and runs the real pipeline against
:class:`~tests.support.paste_world.PasteWorld` (no network).

* A reference glued to a title-first reference (short title, ``&``, a subtitle left out, a typo,
  a second locator block) never lends one reference the other's DOI (``verdict.text_merged@2``,
  ``gate.second_locator@1``).
* Names stored with given and family swapped, or whole in the family part, are the same persons
  (``authors.swapped_name@1``, both tracks).
* A venue printed as an acronym, a contraction, without its leading article or with a country
  tag is the same venue (``venue.written_form@3``).
* ``Journal V, P (Year)`` reads P as the page, below high (``numeric.physics_first_page@1``).
* Locator changes anchored by the identifier need another printed locator that agrees
  (``reflist.locator_doubt@2``): an erratum's DOI never rewrites issue and pages, a single
  printed page is only reported, a supplement prefix is only reported.
* A DOI after ``Dataset:``, ``Reprinted from`` and similar cues is not the reference's own
  (``gate.identifier_annotated@2``).
* A one-letter slip in a registry family name is never written into the list; an alias DOI
  answered by a DOI registry is no identity difference (``verdict.doi_alias@1``).
* Direction marks in the user's text make the line unreadable (``normalize.direction_marks@2``).
* Reader caps: unquoted numbered titles cut at a comma or an abbreviation, two-letter initials,
  given-first compound names, an editor clause in a container, a patent number and a part label
  inside a title are never read at high confidence.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.model.enums import ReadTier, RunMode, Verdict
from citeproof.model.verdict import ACCUSING_VERDICTS
from citeproof.pipeline.orchestrator import Runtime, run_pipeline
from citeproof.report.reflist_exports import plan_changes, reference_lists
from tests.integration.paste_safety.test_unreliable_reading import _pairs, _run
from tests.support.full_reading import full_reading
from tests.support.paste_world import WORKS, PasteWorld, Work, _words_of

pytestmark = [pytest.mark.integration, pytest.mark.slow]

NEVER = ACCUSING_VERDICTS | {Verdict.METADATA_MISMATCH}
OK = {Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS}


@pytest.fixture(autouse=True)
def _read_in_full() -> object:
    with full_reading():
        yield


def _w(
    title: str,
    authors: list[tuple[str, str]],
    year: int,
    journal: str = "",
    vol: str = "",
    iss: str = "",
    pages: str = "",
    **kw: object,
) -> Work:
    return Work(title, tuple(authors), year, journal, vol, iss, pages, **kw)  # type: ignore[arg-type]


def _results(
    tmp_path: Path, text: str, extra: dict[str, Work] | None = None, world: PasteWorld | None = None
):  # type: ignore[no-untyped-def]
    w = world or PasteWorld({**WORKS, **(extra or {})})
    return _pairs(_run(tmp_path, text if text.endswith("\n") else text + "\n", w))


def _applied(record, v):  # type: ignore[no-untyped-def]
    return [(c.field, c.before, c.after) for c in plan_changes(record, v) if c.applied]


def _conf(record, name: str) -> str | None:  # type: ignore[no-untyped-def]
    f = record.fields.get(name)
    return None if f is None else f.uncertainty.confidence.value


def _bib(tmp_path: Path, bib: str, world: PasteWorld):  # type: ignore[no-untyped-def]
    (tmp_path / "refs.bib").write_text(bib, encoding="utf-8")
    base = CiteProofConfig()
    config = base.model_copy(
        update={
            "providers": {
                n: ProviderConfig(enabled=n in {"crossref", "openalex", "doi_ra"}) for n in base.providers
            },
            "report": ReportConfig(formats=("json",), output_dir="citeproof-out"),
        }
    )
    clock = FakeClock(datetime(2026, 12, 12, 9, 0, tzinfo=UTC))
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of="2026-12-12", dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(tmp_path), network=world)
    return run_pipeline(("refs.bib",), config=config, options=options, runtime=runtime)


NEXT_AD = (
    "Haddad, Fatima, and Owen Pritchard. 2016. “Groundwater Recharge beneath Irrigated Orchards.” "
    "Journal of Hydrological Exchange 21 (2): 33–51.\n"
)
NEXT_APA = (
    "Haddad, F., & Pritchard, O. (2016). Groundwater recharge beneath irrigated orchards. "
    "Journal of Hydrological Exchange, 21(2), 33–51.\n"
)

# -- a genuine reference glued to a title-first reference ---------------------------------------

_FIRST_AD = (
    "Brandt, Klara, and Pablo Moreno. 2019. “Sediment Transport in Braided River Channels.” "
    "Journal of Fluvial Dynamics 12 (3): 145–167. "
)
_FIRST_APA = (
    "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. "
    "Journal of Fluvial Dynamics, 12(3), 145–167. "
)
_GLUE_FIRST = {
    "10.9999/fl.2019.0145": _w(
        "Sediment transport in braided river channels",
        [("Klara", "Brandt"), ("Pablo", "Moreno")],
        2019,
        "Journal of Fluvial Dynamics",
        "12",
        "3",
        "145-167",
    )
}


def _second(title: str) -> dict[str, Work]:
    return {
        "10.9999/lq.2021.0007": _w(
            title, [("Rosa", "Ibarlucea")], 2021, "Littoral Ecology Quarterly", "3", "1", "7-15"
        )
    }


@pytest.mark.parametrize(
    ("text", "record_title"),
    [
        # a three-word title
        (
            _FIRST_AD + "“Limpet Heat Tolerance.” 2021. Littoral Ecology Quarterly 3 (1): 7–15. "
            "https://doi.org/10.9999/lq.2021.0007.\n" + NEXT_AD,
            "Limpet heat tolerance",
        ),
        # ``&`` printed where the record has ``and``
        (
            _FIRST_AD + "“Heat & Desiccation in Rocky Shore Limpets.” 2021. Littoral Ecology Quarterly "
            "3 (1): 7–15. https://doi.org/10.9999/lq.2021.0007.\n" + NEXT_AD,
            "Heat and desiccation in rocky shore limpets",
        ),
        # a subtitle left out
        (
            _FIRST_AD + "“Limpet Heat Tolerance Thresholds.” 2021. Littoral Ecology Quarterly 3 (1): 7–15. "
            "https://doi.org/10.9999/lq.2021.0007.\n" + NEXT_AD,
            "Limpet heat tolerance thresholds: a field study on rocky shores",
        ),
        # a typo in the glued title
        (
            _FIRST_AD + "“Heat and Dessication in Rocky Shore Limpets.” 2021. Littoral Ecology Quarterly "
            "3 (1): 7–15. https://doi.org/10.9999/lq.2021.0007.\n" + NEXT_AD,
            "Heat and desiccation in rocky shore limpets",
        ),
        # Harvard, title first
        (
            "Brandt, K. and Moreno, P. (2019) 'Sediment transport in braided river channels', Journal of "
            "Fluvial Dynamics, 12(3), pp. 145–167. 'Limpet heat tolerance' (2021) Littoral Ecology "
            "Quarterly, 3(1), pp. 7–15. doi:10.9999/lq.2021.0007.\n"
            "Haddad, F. and Pritchard, O. (2016) 'Groundwater recharge beneath irrigated orchards', Journal of "
            "Hydrological Exchange, 21(2), pp. 33–51.\n",
            "Limpet heat tolerance",
        ),
        # APA, title first, no year
        (
            _FIRST_APA + "Limpet heat tolerance. Littoral Ecology Quarterly, 3(1), 7–15. "
            "https://doi.org/10.9999/lq.2021.0007\n" + NEXT_APA,
            "Limpet heat tolerance",
        ),
    ],
)
def test_a_glued_title_first_reference_never_lends_its_doi(
    tmp_path: Path, text: str, record_title: str
) -> None:
    pairs = _results(tmp_path, text, {**_GLUE_FIRST, **_second(record_title)})
    for record, v in pairs:
        assert v.verdict not in NEVER, (record.entry_text, v.verdict)
        assert not [c for c in _applied(record, v) if c[0] == "doi"], record.entry_text


# -- given and family swapped in the registry --------------------------------------------------

_T_NAMES = "Ripple migration and bedform hierarchy in braided channel beds"
_D_NAMES = "10.9999/au.2019.0145"


def _names_world(authors: list[tuple[str, str]]) -> PasteWorld:
    return PasteWorld(
        {**WORKS, _D_NAMES: _w(_T_NAMES, authors, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")}
    )


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        ("Nguyen, T. L., & Tran, V. M.", [("Nguyen", "Thi Lan"), ("Tran", "Van Minh")]),
        ("Nguyen, T. L., & Tran, V. M.", [("", "Nguyen Thi Lan"), ("", "Tran Van Minh")]),
        ("Nguyen, T. L.", [("Nguyen", "Thi Lan")]),
        ("Zhang, W. M.", [("Zhang", "Wei Ming")]),
        ("Nguyen, T. L., & Tran, V. M.", [("Thi Lan", "Nguyen"), ("Tran", "Van Minh")]),
    ],
)
@pytest.mark.parametrize("doi", [True, False])
def test_swapped_multi_word_names_are_the_same_persons(
    tmp_path: Path, printed: str, registry: list[tuple[str, str]], doi: bool
) -> None:
    tail = f" https://doi.org/{_D_NAMES}" if doi else ""
    text = f"{printed} (2019). {_T_NAMES}. Journal of Fluvial Dynamics, 12(3), 145–167.{tail}\n" + NEXT_APA
    pairs = _results(tmp_path, text, world=_names_world(registry))
    record, v = pairs[0]
    assert v.verdict in OK, v.verdict
    assert not [c for c in _applied(record, v) if c[0] == "author"]


@pytest.mark.parametrize("doi", [True, False])
def test_swapped_multi_word_names_on_the_bib_track(tmp_path: Path, doi: bool) -> None:
    field = f", doi={{{_D_NAMES}}}" if doi else ""
    bib = (
        "@article{k1, author={Nguyen, Thi Lan and Tran, Van Minh}, "
        f"title={{{_T_NAMES}}}, journal={{Journal of Fluvial Dynamics}}, year={{2019}}, volume={{12}}, "
        f"number={{3}}, pages={{145--167}}{field}}}\n"
    )
    out = _bib(tmp_path, bib, _names_world([("Nguyen", "Thi Lan"), ("Tran", "Van Minh")]))
    (v,) = out.result.verifications
    # on the .bib track the view only withdraws the statement (no hybrid, no mismatch); matching
    # is unchanged there, so the entry may stay unverified
    assert v.verdict not in NEVER, v.verdict


def test_a_different_person_is_still_a_difference(tmp_path: Path) -> None:
    text = (
        f"Okafor, B. (2019). {_T_NAMES}. Journal of Fluvial Dynamics, 12(3), 145–167. "
        f"https://doi.org/{_D_NAMES}\n" + NEXT_APA
    )
    pairs = _results(tmp_path, text, world=_names_world([("Nguyen", "Thi Lan")]))
    _, v = pairs[0]
    assert v.verdict not in OK


# -- venue written forms ------------------------------------------------------------------------

_D_VEN = "10.9999/ven.2019.0145"


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        ("PNFS", "Proceedings of the Northern Fluvial Society"),
        ("Proc. North. Fluv. Soc.", "Proceedings of the Northern Fluvial Society"),
        ("Proc. North. Fluv. Soc. USA", "Proceedings of the Northern Fluvial Society"),
        ("Giornale Fluv.", "Il Giornale Fluviale"),
        ("Flussarchiv", "Der Flussarchiv"),
    ],
)
def test_a_venue_short_form_is_no_mismatch(tmp_path: Path, printed: str, registry: str) -> None:
    work = _w(
        "Ripple migration in braided channel beds",
        [("Klara", "Brandt"), ("Pablo", "Moreno")],
        2019,
        registry,
        "12",
        "3",
        "145-167",
    )
    text = (
        f"1. Brandt K, Moreno P. Ripple migration in braided channel beds. {printed}. "
        f"2019;12(3):145-67. doi:{_D_VEN}\n"
        "2. Haddad F, Pritchard O. Groundwater recharge beneath irrigated orchards. J Hydrol Exch. "
        "2016;21(2):33-51.\n"
    )
    pairs = _results(tmp_path, text, {_D_VEN: work})
    record, v = pairs[0]
    assert v.verdict not in NEVER, (printed, v.verdict)
    assert not [c for c in _applied(record, v) if c[0] in ("journal", "booktitle")]


# -- physics first-page form and identifier-anchored locator changes -------------------------

_PHYS = {
    "10.9999/pn.34.6": _w(
        "Spectral lines of hydrogen in strong crossed fields",
        [("Valter", "Holmqvist"), ("Edda", "Strandberg")],
        1948,
        "Proceedings of the Northern Academy",
        "34",
        "6",
        "",
    ),
    "10.9999/cp.12.3": _w(
        "Vibrational relaxation of small molecules in dense argon",
        [("Lena", "Mossberg")],
        1980,
        "Journal of Chemical Kinetics",
        "12",
        "3",
        "",
    ),
}


@pytest.mark.parametrize(
    "line",
    [
        "V. Holmqvist, E. Strandberg, Spectral lines of hydrogen in strong crossed fields. Proceedings of "
        "the Northern Academy 34, 211 (1948). https://doi.org/10.9999/pn.34.6",
        "[4] L. Mossberg, Vibrational relaxation of small molecules in dense argon, J. Chem. Kinet. 12, 45 "
        "(1980), doi:10.9999/cp.12.3.",
    ],
)
def test_a_physics_first_page_is_not_read_as_the_issue(tmp_path: Path, line: str) -> None:
    pairs = _results(tmp_path, line, _PHYS)
    record, v = pairs[0]
    assert _applied(record, v) == []
    assert _conf(record, "number") != "high"
    assert _conf(record, "pages") != "high"


_T_ERR = "Sediment sorting in gravel bed rivers under unsteady flow"
_ERRATA = {
    "10.9999/art.1": _w(
        _T_ERR,
        [("Nora", "Lundqvist"), ("Elif", "Kayaoglu")],
        2018,
        "Journal of River Morphology",
        "14",
        "2",
        "101-120",
    ),
    "10.9999/err.1": _w(
        _T_ERR,
        [("Nora", "Lundqvist"), ("Elif", "Kayaoglu")],
        2018,
        "Journal of River Morphology",
        "14",
        "6",
        "640",
    ),
    "10.9999/err.2": _w(
        _T_ERR,
        [("Nora", "Lundqvist"), ("Elif", "Kayaoglu")],
        2018,
        "Journal of River Morphology",
        "14",
        "6",
        "640-640",
    ),
}


@pytest.mark.parametrize("doi", ["10.9999/err.1", "10.9999/err.2"])
def test_an_erratum_doi_never_rewrites_issue_and_pages(tmp_path: Path, doi: str) -> None:
    line = (
        f"Lundqvist, N., & Kayaoglu, E. (2018). {_T_ERR}. Journal of River Morphology, 14(2), 101–120. "
        f"https://doi.org/{doi}"
    )
    record, v = _results(tmp_path, line, _ERRATA)[0]
    assert _applied(record, v) == []


_RANGE = {
    "10.9999/fl.2019.0145": _w(
        "Sediment transport in braided river channels",
        [("Klara", "Brandt"), ("Pablo", "Moreno")],
        2019,
        "Journal of Fluvial Dynamics",
        "12",
        "3",
        "145-167",
    )
}


@pytest.mark.parametrize(
    "line",
    [
        # MLA pinpoint page
        "Brandt, Klara, and Pablo Moreno. “Sediment Transport in Braided River Channels.” Journal of "
        "Fluvial Dynamics, vol. 12, no. 3, 2019, p. 150, https://doi.org/10.9999/fl.2019.0145.",
        # APA single page inside the range
        "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 150. https://doi.org/10.9999/fl.2019.0145",
        # supplement prefix on the printed range
        "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), S145–S167. https://doi.org/10.9999/fl.2019.0145",
    ],
)
def test_single_pages_and_supplement_prefixes_are_only_reported(tmp_path: Path, line: str) -> None:
    record, v = _results(tmp_path, line, _RANGE)[0]
    assert v.verdict not in NEVER
    assert not [c for c in _applied(record, v) if c[0] == "pages"]


def test_a_wrong_page_range_overlapping_the_record_is_still_written(tmp_path: Path) -> None:
    line = (
        "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–176. https://doi.org/10.9999/fl.2019.0145"
    )
    record, v = _results(tmp_path, line, _RANGE)[0]
    assert ("pages", "145–176", "145–167") in _applied(record, v)


# -- annotation identifiers, registry slips, alias DOIs -----------------------------------------

_SEASONAL = {
    "10.9999/lr.2015.0040": _w(
        "Seasonal mixing in shallow crater lakes",
        [("Taro", "Nakashima"), ("Bola", "Oyewole")],
        2015,
        "Limnology Reports",
        "9",
        "2",
        "40-52",
    ),
    **_second("Limpet heat tolerance thresholds"),
}


@pytest.mark.parametrize(
    "cue",
    ["Dataset:", "Data available at", "Reprinted from Limnology Reports, 9(2).", "Supplementary material:"],
)
def test_a_doi_after_an_annotation_cue_is_not_the_references_own(tmp_path: Path, cue: str) -> None:
    line = (
        "Nakashima, T., & Oyewole, B. (2015). Seasonal mixing in shallow crater lakes. Limnology Reports, "
        f"9(2), 40–52. {cue} https://doi.org/10.9999/lq.2021.0007\n" + NEXT_APA
    )
    record, v = _results(tmp_path, line, _SEASONAL)[0]
    assert v.verdict not in NEVER, v.verdict
    assert not [c for c in _applied(record, v) if c[0] == "doi"]


def test_a_one_letter_slip_in_the_registry_name_is_never_written(tmp_path: Path) -> None:
    world = PasteWorld(
        {
            **WORKS,
            "10.9999/fl.2019.0145": _w(
                "Sediment transport in braided river channels",
                [("Klara", "Brnadt"), ("Pablo", "Moreno")],
                2019,
                "Journal of Fluvial Dynamics",
                "12",
                "3",
                "145-167",
            ),
        }
    )
    line = (
        "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–167. https://doi.org/10.9999/fl.2019.0145\n" + NEXT_APA
    )
    record, v = _results(tmp_path, line, world=world)[0]
    # which side holds the slip is not known (a misspelt printed name is the commoner case):
    # the difference stays, but the registry's spelling is never written
    assert not [c for c in _applied(record, v) if c[0] == "author"]


class _AliasWorld(PasteWorld):
    """``10.9999/old.0145`` is an alias: the lookup answers with the record of the primary DOI."""

    ALIAS: ClassVar[dict[str, str]] = {"10.9999/old.0145": "10.9999/fl.2019.0145"}

    def _knows(self, provider: str, doi: str) -> bool:
        return super()._knows(provider, self.ALIAS.get(doi, doi))

    def _crossref(self, doi: str) -> dict[str, object]:
        return super()._crossref(self.ALIAS.get(doi, doi))

    def _openalex(self, doi: str) -> dict[str, object]:
        return super()._openalex(self.ALIAS.get(doi, doi))


def test_an_alias_doi_is_no_identity_difference(tmp_path: Path) -> None:
    line = (
        "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–167. https://doi.org/10.9999/old.0145\n" + NEXT_APA
    )
    record, v = _results(tmp_path, line, world=_AliasWorld({**WORKS, **_RANGE}))[0]
    assert v.verdict not in NEVER, v.verdict
    assert not [c for c in _applied(record, v) if c[0] == "doi"]


class _SurnameSearchWorld(PasteWorld):
    """A bibliographic search that, like Crossref's, also returns works whose author surnames and
    year are in the query."""

    def _search(self, query: str) -> list[str]:
        words = _words_of(query)
        out = []
        for doi, w in sorted(self.works.items()):
            by_title = len(words & _words_of(w.title)) >= max(2, len(_words_of(w.title)) // 2)
            fam = {f.casefold() for _, f in w.authors if f}
            by_names = bool(fam) and fam <= words and str(w.year) in words
            if by_title or by_names:
                out.append(doi)
        return out


def test_an_original_language_title_with_a_mistyped_doi_is_not_called_fabricated(tmp_path: Path) -> None:
    """The record holds the English title; the citation prints the original one and a DOI that is
    not registered. A search by surnames and year finds the work, so it is not fabricated."""
    world = _SurnameSearchWorld(
        {
            **WORKS,
            "10.9999/rg.2019.0011": _w(
                "Soil erosion on cultivated slopes of the southern highlands",
                [("Marta", "Souzinha"), ("Joaquim", "Pereirinha")],
                2019,
                "Revista de Geomorfologia Austral",
                "20",
                "2",
                "11-29",
            ),
        }
    )
    line = (
        "Souzinha, M., & Pereirinha, J. (2019). Erosão do solo em encostas cultivadas do planalto "
        "meridional. Revista de Geomorfologia Austral, 20(2), 11–29. https://doi.org/10.9999/rg.2019.0101\n"
        + NEXT_APA
    )
    _, v = _results(tmp_path, line, world=world)[0]
    assert v.verdict is not Verdict.LIKELY_FABRICATED


def test_direction_marks_make_the_line_unreadable_and_unchanged(tmp_path: Path) -> None:
    line = (
        "Brandt, K., & Moreno, P. (2019). Sediment transport ‏in braided river channels. Journal of "
        "Fluvial Dynamics, 12(3), 145–176. https://doi.org/10.9999/fl.2019.0145\n" + NEXT_APA
    )
    w = PasteWorld({**WORKS, **_RANGE})
    out = _run(tmp_path, line, w)
    pairs = _pairs(out)
    record, v = pairs[0]
    assert record.read_tier is ReadTier.UNREADABLE
    assert _applied(record, v) == []
    (rl,) = reference_lists(out.report)
    assert rl.items[0].corrected is None or rl.items[0].corrected == rl.items[0].text


# -- reader caps ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "[2] C. Halloran and E. Rahimova, What counts as evidence? Policy-making in national health "
        "ministries, Comput. Stat. Lett. 51 (1989), no. 4, 756–783.",
        "[4] S. Vandermeer, Nurses' perceptions of rapid-response teams. A qualitative study, Rev. Dev. "
        "Stud. 130 (2016), no. 7, 2110–2124.",
        "[3] L. Fontanelli and T. Uchimura, Riparian shading and stream temperature, J. Hydro-Environ. "
        "Res. 12 (2016), no. 1, 45–58.",
    ],
)
def test_an_unquoted_numbered_title_cut_at_a_comma_is_not_high(tmp_path: Path, line: str) -> None:
    record, _ = _results(tmp_path, line)[0]
    assert record.read_tier is not ReadTier.READABLE or _conf(record, "title") != "high"


@pytest.mark.parametrize("second", ["McAllister Fi", "DuBois Ch", "May Sy"])
def test_two_letter_initials_do_not_push_names_into_the_title(tmp_path: Path, second: str) -> None:
    line = (
        f"4. Laurentin B, {second}, de Oliveira M. Thermal comfort in naturally ventilated classrooms. "
        "Sci Built Environ. 2016;12(3):45-58."
    )
    record, _ = _results(tmp_path, line)[0]
    assert record.read_tier is not ReadTier.READABLE or _conf(record, "title") != "high"


@pytest.mark.parametrize(
    "line",
    [
        "Helen Bonhamley Carterson & Adaeze Vasquez (1989) Who reads the fine print? Journal of "
        "Consumer Habits, 4(2), 11–19.",
        "Luis Miguel Pachecho & Inés Rodríguez de la Fuentes (2012) Long-read sequencing of soil "
        "microbiomes. Journal of Soil Genomics, 7(1), 1–9.",
    ],
)
def test_given_first_compound_names_are_not_high(tmp_path: Path, line: str) -> None:
    record, _ = _results(tmp_path, line)[0]
    assert record.read_tier is not ReadTier.READABLE or _conf(record, "author") != "high"


def test_an_editor_clause_is_not_read_into_the_booktitle_at_high(tmp_path: Path) -> None:
    line = (
        "Bishopston, T., Olumide Yamada, and Tariq Haugland. 2011. “Deep reinforcement learning for "
        "traffic signal control: a survey.” In The economics of urban transport, edited by Greta "
        "Bergholm, 143–164. Edinburgh: Quillon & Marsh."
    )
    record, _ = _results(tmp_path, line)[0]
    for name in ("booktitle", "journal"):
        if name in record.fields and "edited by" in str(record.fields[name].value):
            assert _conf(record, name) != "high"


def test_a_patent_number_is_no_journal_volume_or_issue(tmp_path: Path) -> None:
    line = (
        "Bosworth, B., Xu, U., & Lovell, K. (2004). Adaptive valve for irrigation lines. U.S. Patent No. "
        "8,236,310. Washington, DC: U.S. Patent and Trademark Office."
    )
    record, _ = _results(tmp_path, line)[0]
    for name in ("journal", "volume", "number"):
        assert _conf(record, name) != "high", name


def test_a_part_label_inside_a_title_is_not_the_issue(tmp_path: Path) -> None:
    line = (
        "Brandt, K., & Moreno, P. (2019). Sediment transport in braided river channels. No. 2: field "
        "data. Journal of Fluvial Dynamics, 12, 145–167. https://doi.org/10.9999/fl.2019.0145"
    )
    record, v = _results(tmp_path, line, _RANGE)[0]
    assert _conf(record, "number") != "high" and _conf(record, "title") != "high"
    assert v.verdict not in NEVER


_PART_TITLE = {
    "10.9999/pt.2020.0031": _w(
        "Kolmar widths. Part I: Discrete flux analysis",
        [("Svenja", "Wolkowicz")],
        2020,
        "Journal of Fluvial Dynamics",
        "8",
        "2",
        "31-58",
    )
}


@pytest.mark.parametrize(
    "line",
    [
        "Wolkowicz, S. (2020). Kolmar widths. Part I: Discrete flux analysis. Journal of Fluvial Dynamics, "
        "8(2), 31–58. https://doi.org/10.9999/pt.2020.0031",
        "Wolkowicz, Svenja. 2020. “Kolmar Widths. Part I: Discrete Flux Analysis.” Journal of Fluvial "
        "Dynamics 8 (2): 31–58. https://doi.org/10.9999/pt.2020.0031.",
    ],
)
def test_a_part_label_read_inside_the_title_keeps_the_reading(tmp_path: Path, line: str) -> None:
    # ``caps.title_part_label@2``: the label is where it belongs, so nothing is lowered
    record, v = _results(tmp_path, line, _PART_TITLE)[0]
    assert "Part I" in str(record.fields["title"].value)
    assert _conf(record, "title") == "high"
    assert record.read_tier is ReadTier.READABLE
    assert v.verdict in OK, v.verdict


_DATA_TITLE = {
    "10.9999/dr.2011.0040": _w(
        "Data from: Grazing pressure on upland heath mosses",
        [("Jonas", "Koellner"), ("Anouk", "Sadler")],
        2011,
        "Quillon Data Repository",
    )
}


def test_a_cue_inside_the_title_does_not_disown_the_doi(tmp_path: Path) -> None:
    # ``gate.identifier_annotated@2``: ``Data from: ...`` is the dataset's own title
    line = (
        "Koellner, J., & Sadler, A. (2011). Data from: Grazing pressure on upland heath mosses. Quillon "
        "Data Repository. https://doi.org/10.9999/dr.2011.0040"
    )
    record, v = _results(tmp_path, line, _DATA_TITLE)[0]
    assert "identifier_annotated" not in record.uncertainty.reasons
    assert v.verdict not in NEVER, v.verdict
