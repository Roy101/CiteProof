"""Files reached through ``\\input``/``\\include`` are part of the run: their citations count for
canonical selection and coverage, and key migration rewrites them (proposals only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.errors import InputError
from citeproof.formats.latex.scanner import scan_tex
from citeproof.pipeline.stages import ingest
from citeproof.pipeline.stages.report import file_changes
from tests.integration.style_compare.helpers import pipeline

pytestmark = pytest.mark.integration

BIB = r"""@inproceedings{he2016, title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu}, year = {2016}, booktitle = {CVPR}, doi = {10.1109/CVPR.2016.90}}
@inproceedings{HeZ16, title = {Deep residual learning for image recognition},
  author = {Kaiming He and Xiangyu Zhang}, year = {2016}, booktitle = {CVPR}, doi = {10.1109/cvpr.2016.90}}
@article{p1, title = {A theory of widgets}, author = {Doe, Jane}, year = {2020}, journal = {Journal of Foo}}
@article{p2, title = {Soil microbiology}, author = {Roe, Rick}, year = {2019}, journal = {Soil Biol.}}
"""


def _project(root: Path) -> None:
    (root / "chapters").mkdir()
    (root / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n\\cite{he2016}\n\\input{chapters/one}\n\\include{two}\n"
        "\\bibliography{refs}\\end{document}\n",
        encoding="utf-8",
    )
    (root / "chapters" / "one.tex").write_text("Chapter \\cite{HeZ16} and \\cite{p1}.\n", encoding="utf-8")
    (root / "two.tex").write_text("Again \\cite{HeZ16}.\n\\input{../outside}\n", encoding="utf-8")
    (root / "refs.bib").write_text(BIB, encoding="utf-8")


def test_included_files_count_and_are_migrated(tmp_path: Path) -> None:
    _project(tmp_path)
    out = pipeline(tmp_path, ["main.tex", "refs.bib"], command="dedupe")
    paths = sorted(a.path for a in out.report.manifest.inputs)
    assert paths == ["chapters/one.tex", "main.tex", "refs.bib", "two.tex"]
    (group,) = out.result.duplicate_groups
    counts = {m.key: m.citation_count for m in group.members}
    assert counts == {"he2016": 1, "HeZ16": 2}
    never_cited = sorted(i.key or "" for i in out.result.issues if i.rule_id == "CP-COV-002")
    assert never_cited == ["p2"]
    sources = {a.artifact_id: (tmp_path / a.path).read_bytes() for a in out.report.manifest.inputs}
    changes = {c.path: c for c in file_changes(out.report, sources)}
    assert sorted(changes) == ["main.tex"]  # HeZ16 is canonical (most cited); main.tex cites he2016
    assert b"\\cite{HeZ16}" in changes["main.tex"].after


def test_include_candidates_follow_latex_resolution() -> None:
    scan = scan_tex(
        b"\\input{a}\\include{b}\\input{c.tex}\\subfile{d}\\import{sub/}{e}\\input{/etc/passwd}\\input{../x}",
        path="doc/main.tex",
    )
    got = [ingest.include_candidates("doc/main.tex", "doc", inc) for inc in scan.includes]
    assert got == [
        ("doc/a.tex", "doc/a"),
        ("doc/b.tex",),
        ("doc/c.tex",),
        ("doc/d.tex", "doc/d"),
        ("doc/sub/e.tex", "doc/sub/e"),
        (),
        ("x.tex", "x"),
    ]


def test_include_outside_the_project_root_is_never_read(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (tmp_path / "secret.tex").write_text("\\cite{leak}\n", encoding="utf-8")
    (root / "main.tex").write_text("\\input{../secret}\n", encoding="utf-8")
    out = ingest.run(None, ingest.IngestIn(paths=("main.tex",), root=str(root)))  # type: ignore[arg-type]
    assert [a.path for a in out.artifacts] == ["main.tex"]
    with pytest.raises(InputError):
        ingest.run(None, ingest.IngestIn(paths=("../secret.tex",), root=str(root)))  # type: ignore[arg-type]
