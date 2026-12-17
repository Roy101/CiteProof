"""The committed PDF fixture corpus: manifest, metadata and coverage of the planned cases."""

from __future__ import annotations

import hashlib
import re

import pytest

from tests.integration.pdf_adapters.corpus_support import CORPUS, FIXTURES, NAMES, meta

SRC = FIXTURES / "src"


def _manifest() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (FIXTURES / "MANIFEST.sha256").read_text(encoding="ascii").splitlines():
        digest, name = line.split("  ", 1)
        out[name] = digest
    return out


def test_every_source_has_metadata_and_outputs() -> None:
    sources = sorted(p.stem for p in SRC.glob("*.tex"))
    assert sources == sorted(NAMES)
    for name in sources:
        assert (FIXTURES / f"{name}.pdf").is_file(), name
        assert (FIXTURES / f"{name}.aux").is_file(), name
        if meta(name)["backend"] is not None:
            assert (FIXTURES / f"{name}.bbl").is_file(), name
        if meta(name)["backend"] == "biber":
            assert (FIXTURES / f"{name}.bcf").is_file(), name


def test_manifest_lists_exactly_the_built_files_with_their_hashes() -> None:
    manifest = _manifest()
    built = sorted(p.name for ext in ("pdf", "aux", "bbl", "bcf") for p in FIXTURES.glob(f"*.{ext}"))
    assert sorted(manifest) == built
    assert list(manifest) == sorted(manifest)  # the manifest is sorted by file name
    for name, digest in manifest.items():
        assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == digest, name


def _bbl_items(name: str) -> int:
    text = (FIXTURES / f"{name}.bbl").read_text(encoding="utf-8")
    return len(re.findall(r"\\bibitem|\\harvarditem|\\entry\{", text))


@pytest.mark.parametrize("name", [f["name"] for f in CORPUS if f["backend"] is not None])
def test_reference_counts_match_the_bbl(name: str) -> None:
    assert _bbl_items(name) == meta(name)["references"]


def test_corpus_covers_the_planned_styles_and_cases() -> None:
    styles = {f["style"] for f in CORPUS}
    for required in (
        "IEEEtran",
        "unsrt",
        "splncs04",
        "elsarticle-num",
        "ACM-Reference-Format",
        "vancouver",
        "plainnat",
        "apalike",
        "biblatex authoryear",
        "chicago",
        "agsm (harvard package)",
    ):
        assert required in styles, required
    features = {feat for f in CORPUS for feat in f["features"]}
    for required in (
        "two_columns",
        "references_across_page_break",
        "fullwidth_float_on_reference_page",
        "superscript_citations",
        "footnote_marker",
        "unicode_names",
        "greek_names",
        "cjk_names",
        "doi_broken_across_lines",
        "roman_page_labels",
        "no_hyperref",
        "cite_ranges",
        "separate_accent_glyphs",
        "outside_page_box",
        "rotated_page",
        "no_text_layer",
    ):
        assert required in features, required
    assert {f["columns"] for f in CORPUS} == {1, 2}
    assert {f["citation_mode"] for f in CORPUS} >= {"numeric", "author_year", "superscript"}
    assert any(f["hyperref"] for f in CORPUS) and any(not f["hyperref"] for f in CORPUS)


def test_sources_use_only_the_shared_bibliographies() -> None:
    for tex in SRC.glob("*.tex"):
        text = tex.read_text(encoding="utf-8")
        for bib in re.findall(r"\\(?:bibliography|addbibresource)\{([^}]*)\}", text):
            stem = bib.removesuffix(".bib")
            assert (SRC / f"{stem}.bib").is_file(), (tex.name, bib)
            assert meta(tex.stem)["bib"] == f"{stem}.bib"


def test_cited_keys_exist_in_the_bibliography() -> None:
    for f in CORPUS:
        if f["bib"] is None:
            continue
        bib = (SRC / f["bib"]).read_text(encoding="utf-8")
        keys = set(re.findall(r"@\w+\{([^,\s]+),", bib))
        tex = (SRC / f"{f['name']}.tex").read_text(encoding="utf-8")
        cited: set[str] = set()
        for group in re.findall(
            r"\\(?:cite[a-z]*|citeasnoun|textcite|parencite)(?:\[[^]]*\])?\{([^}]*)\}", tex
        ):
            cited.update(k.strip() for k in group.split(","))
        assert cited, f["name"]
        assert cited <= keys, (f["name"], sorted(cited - keys))
