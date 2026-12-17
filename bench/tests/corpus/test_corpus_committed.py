"""The committed corpus: integrity, sizes and (with TeX Live and the sandbox) a byte-identical rebuild."""

from __future__ import annotations

import pathlib
import shutil
from typing import Any

import pytest
from citeproof_bench.generators import compile as tex
from citeproof_bench.generators.verify import verify_corpus

CORPUS = pathlib.Path(__file__).resolve().parents[2] / "data" / "corpus"


def test_committed_corpus_is_intact(data_dir: pathlib.Path, manifest: dict[str, Any]) -> None:
    report = verify_corpus(data_dir, CORPUS, rebuild=False)
    assert report.errors == [], report.errors[:10]


def test_committed_corpus_meets_the_minimum_sizes(manifest: dict[str, Any]) -> None:
    c = manifest["counts"]
    assert c["G.with_doi"] >= 500
    assert c["G.without_doi"] >= 150
    for suite in ("F", "C"):
        assert c[f"refs.suite.{suite}"] >= 200
    for suite in ("W", "H"):
        assert c[f"refs.suite.{suite}"] >= 100
    assert c["D.groups"] >= 100
    assert c["refs.code.W-TYPO-UNREG"] >= 1
    assert c["D.pair_type.same_doi"] >= 1
    assert c["issues.S.expected"] >= 1 and c["issues.K.expected"] >= 1
    assert c["E.synthetic_pdfs"] >= 14
    assert manifest["tex"] is not None


def test_committed_corpus_has_no_pending_probes() -> None:
    assert not (CORPUS / "probe-requests.txt").exists()


@pytest.mark.tex
@pytest.mark.sandbox
def test_committed_corpus_rebuilds_byte_for_byte(data_dir: pathlib.Path, manifest: dict[str, Any]) -> None:
    if shutil.which("bwrap") is None and not pathlib.Path("/usr/bin/bwrap").exists():
        pytest.skip("bubblewrap is not installed")
    tools = tex.TexTools()
    if not tools.available:
        pytest.skip("TeX Live or the sandbox is unavailable")
    if tex.tex_version(tools) != manifest["tex"]:
        pytest.skip("another TeX Live version than the one that built the corpus")
    report = verify_corpus(data_dir, CORPUS, rebuild=True)
    assert report.errors == [] and report.determinism_errors == [], report.lines()[-20:]
    assert "byte-identical rebuild" in report.checked
