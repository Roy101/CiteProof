"""Style comparison end to end with the real engines over the PDF fixture corpus.

* Every corpus PDF compiled with style S and checked against S has no CP-STYLE-001 finding.
* Formatting errors planted in a ``.bbl`` (a missing en dash, a wrong "and others", swapped
  authors) are each found exactly once, with rule CP-STYLE-001.
* A PDF checked against another style gives findings and no crash, for ``.bst`` and CSL styles.
* A run replays its own recorded renderings to the same result hash.

These tests run bibtex (and pandoc or citeproc-py) in the sandbox.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.config.models import CiteProofConfig, StyleConfig
from citeproof.model.enums import RenderStatus
from tests.integration.style_compare.helpers import (
    CORPUS,
    PDF_FIXTURES,
    corpus_project,
    issues,
    pipeline,
)

BST_FIXTURES = sorted(f["name"] for f in CORPUS if f["references"] > 0 and f["backend"] == "bibtex")
EN_DASH = "\N{EN DASH}"

#: (original text in unsrt_cite.bbl, planted text, key)
PLANTED = (
    ("pages 770--778, 2016.", "pages 770-778, 2016.", "he2016deep"),
    ("Michael Figurnov,\n  et~al.", "Michael Figurnov,\n  and others.", "jumper2021highly"),
    ("Ashish Vaswani, Noam Shazeer,", "Noam Shazeer, Ashish Vaswani,", "vaswani2017attention"),
)


def planted_project(tmp: Path) -> list[str]:
    """unsrt_cite's ``.aux`` and ``.bib`` with a ``.bbl`` carrying the planted errors."""
    paths = corpus_project(tmp, "unsrt_cite", ["aux"])
    bbl = (PDF_FIXTURES / "unsrt_cite.bbl").read_text(encoding="utf-8")
    for original, planted, _key in PLANTED:
        assert bbl.count(original) == 1, original
        bbl = bbl.replace(original, planted)
    (tmp / "unsrt_cite.bbl").write_text(bbl, encoding="utf-8")
    return [*paths, "unsrt_cite.bbl"]


class TestCorpus:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [
        pytest.mark.integration,
        pytest.mark.tex,
        pytest.mark.sandbox,
    ]

    @pytest.mark.parametrize("name", BST_FIXTURES)
    def test_same_style_gives_no_rendered_difference(self, tmp_path: Path, name: str) -> None:
        out = pipeline(tmp_path, corpus_project(tmp_path, name, ["pdf", "aux"]))
        result = out.result
        (render,) = result.renders
        assert render.status in (RenderStatus.OK, RenderStatus.OK_WITH_WARNINGS), render.reason
        assert render.engine is not None and render.engine.name == "bibtex"
        assert out.manifest.style is not None and out.manifest.style.sha256 is not None
        assert result.style_comparisons, "no reference was compared"
        differing = [
            (c.key, [(o.op, o.expected, o.actual) for o in c.ops])
            for c in result.style_comparisons
            if c.token_ratio < 1
        ]
        assert differing == []
        assert issues(result.issues, "CP-STYLE-001") == []
        assert issues(result.issues, "CP-STYLE-004") == []
        assert issues(result.issues, "CP-STYLE-011") == []

    @pytest.mark.parametrize("name", ["unsrt_cite", "chicago", "ieeetran_conf"])
    def test_same_style_with_bbl_and_tex(self, tmp_path: Path, name: str) -> None:
        out = pipeline(tmp_path, corpus_project(tmp_path, name, ["pdf", "tex", "bbl"]))
        comps = out.result.style_comparisons
        assert {c.link_method for c in comps} >= {"key"}
        assert all(c.token_ratio == 1.0 for c in comps)
        assert issues(out.result.issues, "CP-STYLE-001") == []

    def test_planted_errors_are_each_found_once(self, tmp_path: Path) -> None:
        out = pipeline(tmp_path, planted_project(tmp_path))
        found = issues(out.result.issues, "CP-STYLE-001")
        keys = sorted(i.key or "" for i in found)
        assert keys == sorted(k for _o, _p, k in PLANTED)
        by_key = {c.key: c for c in out.result.style_comparisons if c.token_ratio < 1}
        assert sorted(k or "" for k in by_key) == keys
        assert [(o.op, o.expected, o.actual) for o in by_key["he2016deep"].ops] == [
            ("replace", f"770 {EN_DASH} 778", "770-778")
        ]
        assert [(o.op, o.expected, o.actual) for o in by_key["jumper2021highly"].ops] == [
            ("replace", "et al", "and others")
        ]
        assert by_key["vaswani2017attention"].ops
        # each finding sits on the printed item, not on the .bib entry
        assert all(i.location is not None and i.location.path == "unsrt_cite.bbl" for i in found)

    @pytest.mark.pandoc
    def test_ieee_pdf_against_apa_gives_findings(self, tmp_path: Path) -> None:
        out = pipeline(tmp_path, corpus_project(tmp_path, "ieeetran_conf", ["pdf"]), style="csl:apa")
        (render,) = out.result.renders
        assert render.status is RenderStatus.OK
        assert render.engine is not None and render.engine.name in ("pandoc", "citeproc_py")
        found = issues(out.result.issues, "CP-STYLE-001")
        assert len(found) == len(out.result.style_comparisons) > 0
        assert all(c.token_ratio < 1 for c in out.result.style_comparisons)

    def test_ieee_pdf_against_another_bst_gives_findings(self, tmp_path: Path) -> None:
        out = pipeline(tmp_path, corpus_project(tmp_path, "ieeetran_conf", ["pdf"]), style="plain")
        assert len(issues(out.result.issues, "CP-STYLE-001")) > 0
        assert out.manifest.style is not None and out.manifest.style.name == "plain"

    def test_run_replays_its_renderings(self, tmp_path: Path) -> None:
        out = pipeline(tmp_path, planted_project(tmp_path), self_check=True)
        kinds = {e.kind.value for e in out.snapshot.entries}
        assert "render" in kinds  # the bibtex run is in the snapshot the self-check replayed
        assert out.result.renders[0].status is RenderStatus.OK

    def test_broken_user_style_is_a_failed_render(self, tmp_path: Path) -> None:
        paths = corpus_project(tmp_path, "unsrt_cite", ["bbl"])
        (tmp_path / "broken.bst").write_text(
            "ENTRY { title } {} {}\nFUNCTION {oops} { title undefined.function$ }\nREAD\nITERATE {oops}\n",
            encoding="utf-8",
        )
        config = CiteProofConfig(style=StyleConfig(file="broken.bst"))
        out = pipeline(tmp_path, paths, config=config)
        (render,) = out.result.renders
        assert render.status is RenderStatus.ERROR
        (failed,) = issues(out.result.issues, "CP-STYLE-011")
        assert failed.message.startswith("Rendering with the selected style failed: bibtex ended with status")
        assert out.result.style_comparisons == ()


def test_missing_style_is_reported_and_the_run_continues(tmp_path: Path) -> None:
    out = pipeline(tmp_path, corpus_project(tmp_path, "unsrt_cite", ["bbl"]), style="nosuchstyle")
    (render,) = out.result.renders
    assert render.status is RenderStatus.UNAVAILABLE
    (found,) = issues(out.result.issues, "CP-STYLE-004")
    assert "nosuchstyle" in found.message
    assert out.result.style_comparisons == ()
    assert out.manifest.style is None


def test_verify_command_does_not_render(tmp_path: Path) -> None:
    out: Any = pipeline(tmp_path, corpus_project(tmp_path, "unsrt_cite", ["bbl", "aux"]), command="extract")
    assert out.result.renders == () and out.result.style_comparisons == ()
    assert "render" not in out.manifest.stages_run
