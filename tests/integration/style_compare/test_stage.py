"""The render stage with recording fake engines: style selection, unavailable and failed
engines, what is rendered in which order, the comparisons and the known-gap suppression.

The front stages run for real over corpus projects (``.bbl`` + ``.aux`` + ``.bib``); only the
engines are replaced, so these tests need no TeX installation."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig, StyleConfig
from citeproof.errors import EngineUnavailableError
from citeproof.formats.bbl.thebibliography import read_bbl
from citeproof.model.enums import RecordSourceFormat, RenderStatus, StyleKind
from citeproof.model.render import EngineFinding, RenderedEntry
from citeproof.pipeline.engines import RenderEngines
from citeproof.pipeline.stages import render
from citeproof.render.base import RenderRequest
from tests.integration.style_compare.helpers import (
    PDF_FIXTURES,
    FakeBibtex,
    FakeCsl,
    Front,
    corpus_project,
    entries_from,
    fake_engines,
    fake_resolver,
    run_context,
    run_front,
)

UNSRT_BST = b"""ENTRY { author title journal year pages volume number booktitle publisher address edition doi } {} { label }
FUNCTION {format.title} { title "t" change.case$ }
READ
ITERATE {call.type$}
"""
EN_DASH = "\N{EN DASH}"


def printed_texts(name: str) -> tuple[dict[str, str], dict[str, str]]:
    """Key -> decoded text and printed label of the fixture's ``.bbl`` (what bibtex printed)."""
    texts: dict[str, str] = {}
    labels: dict[str, str] = {}
    for item in read_bbl((PDF_FIXTURES / f"{name}.bbl").read_bytes()).items:
        texts[item.key] = item.text
        labels[item.key] = item.printed_label
    return texts, labels


@pytest.fixture
def unsrt(tmp_path: Path) -> Front:
    return run_front(tmp_path, corpus_project(tmp_path, "unsrt_cite", ["bbl", "aux"]))


def run_stage(
    front: Front,
    engines: RenderEngines | None,
    *,
    config: CiteProofConfig | None = None,
    style_inputs: Mapping[str, tuple[str, bytes]] | None = None,
    root: str = ".",
) -> render.RenderOut:
    ctx = run_context(config)
    return render.run(
        ctx,
        render.RenderIn(
            front.document,
            front.aligned.links,
            engines=engines,
            style_inputs=style_inputs or {},
            project_root=root,
        ),
    )


def unsrt_engines(tmp: Path, renderer: object) -> tuple[RenderEngines, FakeBibtex]:
    fake = FakeBibtex(renderer)  # type: ignore[arg-type]
    return fake_engines(bibtex=fake, resolver=fake_resolver({"unsrt": UNSRT_BST}, tmp)), fake


# --------------------------------------------------------------------------- nothing to do
def test_without_engines_nothing_is_rendered(unsrt: Front) -> None:
    out = run_stage(unsrt, None)
    assert (out.renders, out.comparisons, dict(out.findings), out.style_facts) == ((), (), {}, None)


def test_without_a_style_nothing_is_rendered(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "unsrt_cite", ["bbl"]))
    assert front.document.detected_style is None
    engines, fake = unsrt_engines(tmp_path, entries_from({}))
    out = run_stage(front, engines)
    assert out.renders == () and out.style is None and out.style_facts is None
    assert fake.requests == []


# --------------------------------------------------------------------------- unavailable / failed
def test_unresolvable_style_is_unavailable(unsrt: Front, tmp_path: Path) -> None:
    engines, fake = unsrt_engines(tmp_path, entries_from({}))
    config = CiteProofConfig(style=StyleConfig(style="nosuchstyle"))
    out = run_stage(unsrt, engines, config=config)
    (result,) = out.renders
    assert result.status is RenderStatus.UNAVAILABLE
    assert result.entries == () and result.engine is None
    (finding,) = out.findings["render.unavailable"]
    assert finding.discriminator == "nosuchstyle"
    assert "nosuchstyle" in finding.message_args["detail"]
    assert out.comparisons == () and fake.requests == []
    assert out.style is None
    assert out.style_facts is not None and out.style_facts.style == "nosuchstyle"


def test_unavailable_engine_is_reported_never_substituted(unsrt: Front, tmp_path: Path) -> None:
    fake = FakeBibtex(None, unavailable="bubblewrap not installed")
    engines = fake_engines(bibtex=fake, resolver=fake_resolver({"unsrt": UNSRT_BST}, tmp_path))
    out = run_stage(unsrt, engines)
    (result,) = out.renders
    assert result.status is RenderStatus.UNAVAILABLE
    (finding,) = out.findings["render.unavailable"]
    assert (
        finding.message_args["detail"] == "the style unsrt could not be rendered (bubblewrap not installed)"
    )
    assert out.comparisons == ()
    assert out.style is not None and out.style.sha256 is not None
    assert engines.csl.requests == []  # type: ignore[attr-defined]


def test_require_engine_stops_the_run(unsrt: Front, tmp_path: Path) -> None:
    fake = FakeBibtex(None, unavailable="bibtex not found (TeX Live not installed)")
    engines = fake_engines(bibtex=fake, resolver=fake_resolver({"unsrt": UNSRT_BST}, tmp_path))
    with pytest.raises(EngineUnavailableError, match="bibtex not found"):
        run_stage(unsrt, engines, config=CiteProofConfig(style=StyleConfig(require_engine=True)))
    with pytest.raises(EngineUnavailableError):
        run_stage(
            unsrt, engines, config=CiteProofConfig(style=StyleConfig(style="nosuch", require_engine=True))
        )


@pytest.mark.parametrize("status", [RenderStatus.ERROR, RenderStatus.TIMEOUT, RenderStatus.RESOURCE_LIMIT])
def test_failed_engine_gives_render_error_and_no_comparison(
    unsrt: Front, tmp_path: Path, status: RenderStatus
) -> None:
    texts, _labels = printed_texts("unsrt_cite")

    def renderer(
        request: RenderRequest,
    ) -> tuple[RenderStatus, tuple[RenderedEntry, ...], tuple[EngineFinding, ...]]:
        return status, tuple(RenderedEntry(key=k, text=texts[k]) for k in request.cite_keys), ()

    engines, _fake = unsrt_engines(tmp_path, renderer)
    out = run_stage(unsrt, engines)
    (finding,) = out.findings["render.error"]
    assert finding.discriminator == f"unsrt:{status.value}"
    assert f"status '{status.value}'" in finding.message_args["detail"]
    assert out.comparisons == ()
    assert "render.unavailable" not in out.findings


# --------------------------------------------------------------------------- what is rendered
def test_cited_entries_are_rendered_in_order_of_first_citation(unsrt: Front, tmp_path: Path) -> None:
    texts, labels = printed_texts("unsrt_cite")
    engines, fake = unsrt_engines(tmp_path, entries_from(texts, labels))
    run_stage(unsrt, engines)
    (request,) = fake.requests
    order = [r.key for r in read_bbl((PDF_FIXTURES / "unsrt_cite.bbl").read_bytes()).records]
    assert list(request.cite_keys) == order  # unsrt prints in citation order
    assert all(r.source_format is RecordSourceFormat.BIBTEX_ENTRY for r in request.records)
    assert request.style.ref.name == "unsrt"
    # the @string macros of the .bib are handed to bibtex
    (macros,) = fake.macros
    assert isinstance(macros, tuple)


def test_cite_order_without_citations_follows_the_printed_list(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "unsrt_cite", ["bbl"]))
    printed = [r.key for r in read_bbl((PDF_FIXTURES / "unsrt_cite.bbl").read_bytes()).records]
    assert list(render.cite_order(front.document, front.aligned.links)) == printed


def test_cite_order_bib_only_is_file_order(tmp_path: Path) -> None:
    front = run_front(tmp_path, corpus_project(tmp_path, "unsrt_cite", []))
    keys = [r.key for r in front.document.records if r.key]
    assert list(render.cite_order(front.document, ())) == list(dict.fromkeys(keys))


# --------------------------------------------------------------------------- comparisons
def test_identical_renderings_compare_equal(unsrt: Front, tmp_path: Path) -> None:
    texts, labels = printed_texts("unsrt_cite")
    engines, _fake = unsrt_engines(tmp_path, entries_from(texts, labels))
    out = run_stage(unsrt, engines)
    assert len(out.comparisons) == 16
    assert all(c.token_ratio == 1.0 and c.ops == () for c in out.comparisons)
    assert {c.link_method for c in out.comparisons} == {"key"}
    assert all(c.level == "strict" for c in out.comparisons)
    assert all(c.expected.startswith("[") for c in out.comparisons)  # numeric labels compared
    assert out.style_facts is not None
    assert (out.style_facts.style_class, out.style_facts.reference_order) == ("numeric", "citation")
    assert "doi" in out.style_facts.style_fields
    assert out.findings == {}
    assert [c.expected_record_id for c in out.comparisons] == sorted(
        c.expected_record_id for c in out.comparisons
    )


def test_planted_differences_are_found_once_each(unsrt: Front, tmp_path: Path) -> None:
    texts, labels = printed_texts("unsrt_cite")
    planted = dict(texts)
    # the rendering differs from the printed .bbl: an en dash, the author order, the label
    planted["he2016deep"] = texts["he2016deep"].replace(f"770{EN_DASH}778", "770-778")
    assert planted["he2016deep"] != texts["he2016deep"]
    planted["vaswani2017attention"] = texts["vaswani2017attention"].replace(
        "Ashish Vaswani, Noam Shazeer", "Noam Shazeer, Ashish Vaswani"
    )
    assert planted["vaswani2017attention"] != texts["vaswani2017attention"]
    wrong_labels = dict(labels)
    wrong_labels["lecun2015deep"] = "[99]"
    engines, _fake = unsrt_engines(tmp_path, entries_from(planted, wrong_labels))
    out = run_stage(unsrt, engines)
    differing = {c.key: c for c in out.comparisons if c.token_ratio < 1}
    assert sorted(k or "" for k in differing) == ["he2016deep", "lecun2015deep", "vaswani2017attention"]
    assert [(o.op, o.expected, o.actual) for o in differing["he2016deep"].ops] == [
        ("replace", "770-778", f"770 {EN_DASH} 778")
    ]
    assert [(o.expected, o.actual) for o in differing["lecun2015deep"].ops] == [
        ("99", labels["lecun2015deep"].strip("[]"))
    ]


def test_records_without_a_rendering_are_not_compared(unsrt: Front, tmp_path: Path) -> None:
    texts, labels = printed_texts("unsrt_cite")
    partial = {k: v for k, v in texts.items() if k != "he2016deep"}
    engines, _fake = unsrt_engines(tmp_path, entries_from(partial, labels))
    out = run_stage(unsrt, engines)
    assert "he2016deep" not in {c.key for c in out.comparisons}
    assert len(out.comparisons) == 15


def test_stage_is_deterministic(unsrt: Front, tmp_path: Path) -> None:
    texts, labels = printed_texts("unsrt_cite")
    planted = dict(texts, he2016deep=texts["he2016deep"].upper())
    a = run_stage(unsrt, unsrt_engines(tmp_path, entries_from(planted, labels))[0])
    b = run_stage(unsrt, unsrt_engines(tmp_path, entries_from(planted, labels))[0])
    assert [c.stable_json() for c in a.comparisons] == [c.stable_json() for c in b.comparisons]
    assert [r.stable_json() for r in a.renders] == [r.stable_json() for r in b.renders]


# --------------------------------------------------------------------------- CSL and engine gaps
def test_csl_style_uses_the_csl_engine(unsrt: Front, tmp_path: Path) -> None:
    texts, _labels = printed_texts("unsrt_cite")
    csl = FakeCsl(entries_from(texts))
    bib = FakeBibtex(entries_from(texts))
    engines = fake_engines(bibtex=bib, csl=csl)
    out = run_stage(unsrt, engines, config=CiteProofConfig(style=StyleConfig(style="csl:ieee")))
    assert bib.requests == [] and len(csl.requests) == 1
    (result,) = out.renders
    assert result.style.kind is StyleKind.CSL
    assert out.style_facts is not None and out.style_facts.style == "csl:ieee"
    assert len(out.comparisons) == 16


def test_differences_explained_by_engine_gaps_are_not_compared(unsrt: Front, tmp_path: Path) -> None:
    texts, _labels = printed_texts("unsrt_cite")
    planted = dict(texts)
    # citeproc-py leaves the citation number in the entry text (a documented engine gap)
    planted["he2016deep"] = "[2] " + texts["he2016deep"]
    planted["devlin2019bert"] = texts["devlin2019bert"].replace("BERT", "Bert")
    csl = FakeCsl(entries_from(planted), gaps=("label-separator",))
    engines = fake_engines(csl=csl)
    out = run_stage(unsrt, engines, config=CiteProofConfig(style=StyleConfig(style="csl:ieee")))
    keys = {c.key for c in out.comparisons}
    assert "he2016deep" not in keys  # quotes only: an engine limitation, not checked
    assert "devlin2019bert" in keys  # a real difference is still compared
    (note,) = [d for d in out.diagnostics if d.code == "engine.message"]
    assert note.args["engine"] == "citeproc_py"
    assert "'he2016deep' was not checked" in note.args["text"]
    assert "label-separator" in note.args["text"]


# --------------------------------------------------------------------------- style given as an input
def test_style_file_given_as_input_is_used(tmp_path: Path) -> None:
    paths = corpus_project(tmp_path, "unsrt_cite", ["bbl"])
    (tmp_path / "mystyle.bst").write_bytes(UNSRT_BST)
    front = run_front(tmp_path, [*paths, "mystyle.bst"])
    style_art = next(a for a in front.document.artifacts if a.path == "mystyle.bst")
    texts, labels = printed_texts("unsrt_cite")
    fake = FakeBibtex(entries_from(texts, labels))
    engines = fake_engines(bibtex=fake)
    out = run_stage(front, engines, style_inputs={style_art.artifact_id: ("mystyle.bst", UNSRT_BST)})
    assert out.style is not None
    assert (out.style.name, out.style.source, out.style.artifact_id) == (
        "mystyle",
        "user",
        style_art.artifact_id,
    )
    assert out.style_facts is not None and out.style_facts.style_class == "numeric"
    assert len(out.comparisons) == 16


def test_style_file_in_the_configuration(unsrt: Front, tmp_path: Path) -> None:
    (tmp_path / "lab.bst").write_bytes(UNSRT_BST)
    texts, labels = printed_texts("unsrt_cite")
    fake = FakeBibtex(entries_from(texts, labels))
    out = run_stage(
        unsrt,
        fake_engines(bibtex=fake),
        config=CiteProofConfig(style=StyleConfig(file="lab.bst")),
        root=str(tmp_path),
    )
    assert out.style is not None and out.style.name == "lab"
    assert fake.requests and fake.requests[0].style.data == UNSRT_BST
