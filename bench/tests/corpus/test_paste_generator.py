"""``paste@1.0``: the paste-track generator (EVALUATION.md section 2.17).

Determinism (two builds byte-identical), the bib -> CSL mapper, every noise profile and layout
(spans, lines and printed fields agree with the text the reader reads), the Word writer (fixed
zip timestamps, CiteProof's own reader gives the gold text) and the deal of noisy renderings.
"""

from __future__ import annotations

import hashlib
import io
import re
import tomllib
import zipfile
from collections import Counter
from pathlib import Path

import pytest
from citeproof_bench.generators import paste
from citeproof_bench.seeds import derive

BENCH = Path(__file__).resolve().parents[2]
CORPUS = BENCH / "data" / "corpus"

#: Six entries of the generator's .bib format: a literal name, initials without dots, an arXiv
#: e-print, a book, a chapter and a journal article with a DOI and a page range.
BIB = """@article{alpha2019abcd,
  author = {Appan, Rohit and Bolton, Dawn E. and Madhavaram, Sreedhar},
  title = {A privacy-preserving framework for scheduling in wireless sensor networks},
  journal = {International Journal of Strategic Decision Sciences},
  volume = {8},
  number = {3},
  pages = {78--98},
  year = {2017},
  doi = {10.4018/IJSDS.2017070105},
}

@book{beta1990efgh,
  author = {{Gallistel Randy Charles}},
  title = {The organization of learning},
  publisher = {MIT Press},
  year = {1990},
}

@misc{gamma2023ijkl,
  author = {Sihag, Saurabh and Mateos, Gonzalo and Ribeiro, Alejandro},
  title = {Explainable Brain Age Prediction using coVariance Neural Networks},
  year = {2023},
  eprint = {2305.18370},
  archiveprefix = {arXiv},
}

@article{delta2014mnop,
  author = {Baroni, Paolo and Kuusi, Tuomo and Urbano, Jos\u00e9 Miguel},
  title = {A Quantitative Modulus of Continuity for the Two-Phase Stefan Problem},
  journal = {Archive for Rational Mechanics \\& Analysis},
  volume = {214},
  number = {2},
  pages = {545--573},
  year = {2014},
  doi = {10.1007/s00205-014-0762-9},
}

@incollection{epsilon2007qrst,
  author = {Dawson, MK and Schell, Anne M. and Filion, Diane L.},
  title = {The electrodermal system},
  booktitle = {Handbook of Psychophysiology},
  publisher = {Cambridge University Press},
  pages = {200--223},
  year = {2007},
  doi = {10.1017/CBO9780511546396.007},
}

@article{zeta2021uvwx,
  author = {Chen, Yu-Kai and Shen, Li and Alemi, Farrokh and Torra, Vicen\u00e7 and Li, Jun and Wu, Qi},
  title = {Graph Learning for Fraud Detection: A Survey},
  journal = {Machine Learning},
  volume = {110},
  pages = {1--30},
  year = {2021},
  doi = {10.1007/s10994-021-06001-1},
}
"""


def _items(*items: tuple[str, str, str, str]) -> paste.CaseItems:
    return paste.CaseItems("R-dev-900", tuple(items))


def _build(*items: tuple[str, str, str, str], seed: int = 7) -> list[paste.PasteFile]:
    return paste.build_case_files("R-dev-900", "dev", BIB, _items(*items), seed)


def _text(f: paste.PasteFile) -> str:
    from citeproof_bench.generators.build import _paste_reader_text

    return _paste_reader_text(f)


def _check_spans(f: paste.PasteFile) -> str:
    """Every entry's span and lines agree with the text the reader reads."""
    text = _text(f)
    for e in f.gold.entries:
        piece = text[e.start : e.end]
        assert piece, e.key
        assert text.count("\n", 0, e.start) + 1 == e.line
        assert text.count("\n", 0, max(e.start, e.end - 1)) + 1 == e.end_line
        if e.damaged != "truncated" and e.fields.title:
            # the title's first words are printed inside the span (case, hyphenation and
            # ligatures aside)
            words = paste.fold(" ".join(e.fields.title.split()[:2]))
            assert words[:8] in paste.fold(piece.replace("-\n", "").replace("\u00ad", "")), (f.name, e.key)
    return text


# ---------------------------------------------------------------------------------- pinned data


def test_mla_style_is_pinned_by_sha256() -> None:
    sources = tomllib.loads((BENCH / "data" / "csl" / "SOURCES.toml").read_text(encoding="utf-8"))
    (entry,) = [f for f in sources["file"] if f.get("use") != "stress"]
    data = (BENCH / "data" / "csl" / entry["path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    assert len(data) == entry["bytes"]
    assert entry["style"] == "mla9"


def test_ten_styles_with_their_labels() -> None:
    assert [s.style_id for s in paste.STYLES] == [
        "acm",
        "apa7",
        "chicago-ad",
        "chicago-nb",
        "elsevier-harv",
        "harvard",
        "ieee",
        "mla9",
        "springer",
        "vancouver",
    ]
    entries = paste.parse_bib(BIB)
    for spec in paste.STYLES:
        rendered = paste.render(spec, entries)
        assert len(rendered) == len(entries)
        for r in rendered:
            assert "<" not in r.body and "&amp;" not in r.body, (spec.style_id, r.body)
            if spec.numbered:
                assert r.label is not None and re.fullmatch(r"\[\d+\]|\d+\.", r.label)
            else:
                assert r.label is None


# ---------------------------------------------------------------------------------- mapper


def test_parse_bib_keeps_literal_names_and_undoes_latex() -> None:
    by_key = {e.key: e for e in paste.parse_bib(BIB)}
    beta = by_key["beta1990efgh"].authors[0]
    assert beta.literal and beta.family == "Gallistel Randy Charles"
    assert by_key["delta2014mnop"].authors[2].given == "Jos\u00e9 Miguel"
    assert by_key["delta2014mnop"].values["journal"] == "Archive for Rational Mechanics & Analysis"
    assert by_key["alpha2019abcd"].values["pages"] == "78\u201398"


def test_csl_mapper() -> None:
    by_key = {e.key: e for e in paste.parse_bib(BIB)}
    chapter = paste.csl_item(by_key["epsilon2007qrst"])
    assert chapter["type"] == "chapter"
    assert chapter["author"][0] == {"family": "Dawson", "given": "M. K."}
    assert chapter["DOI"] == "10.1017/CBO9780511546396.007"
    assert "DOI" not in paste.csl_item(by_key["epsilon2007qrst"], with_doi=False)
    book = paste.csl_item(by_key["beta1990efgh"])
    assert book["author"] == [{"literal": "Gallistel Randy Charles"}]
    eprint = paste.csl_item(by_key["gamma2023ijkl"])
    assert eprint["publisher"] == "arXiv" and eprint["number"] == "arXiv:2305.18370"


def test_printed_fields_carry_the_doi_only_when_printed() -> None:
    e = {x.key: x for x in paste.parse_bib(BIB)}["alpha2019abcd"]
    assert paste.printed_fields(e, doi=True).doi == "10.4018/ijsds.2017070105"
    assert paste.printed_fields(e, doi=False).doi is None


# ---------------------------------------------------------------------------------- determinism


def test_two_builds_are_byte_identical() -> None:
    items = (
        ("paste-apa7", "apa7", "clean", "list"),
        ("paste-ieee-pdfcopy", "ieee", "pdfcopy", "list"),
        ("paste-mla9-damaged", "mla9", "damaged", "list"),
        ("paste-harvard-essay", "harvard", "clean", "essay"),
        ("paste-vancouver-single", "vancouver", "clean", "single"),
        ("docx-ieee", "ieee", "clean", "list"),
    )
    a, b = _build(*items), _build(*items)
    assert [(f.name, f.data, f.gold) for f in a] == [(f.name, f.data, f.gold) for f in b]
    assert _build(*items, seed=8)[1].data != a[1].data


# ---------------------------------------------------------------------------------- noise profiles


@pytest.mark.parametrize("noise", paste.PROFILES)
@pytest.mark.parametrize("style", ["ieee", "apa7"])
def test_every_profile_records_consistent_spans(noise: str, style: str) -> None:
    (f,) = _build((f"paste-{style}-{noise}", style, noise, "list"))
    assert [e.order for e in f.gold.entries] == list(range(1, 7))
    assert {e.noise for e in f.gold.entries} == {noise}
    _check_spans(f)


def test_word_profile() -> None:
    (f,) = _build(("paste-apa7-word", "apa7", "word", "list"))
    text = _text(f)
    assert text.startswith("References\n")
    assert "\u00a0" in text or "\u00ad" in text
    for e in f.gold.entries:
        if e.doi_input:
            assert e.fields.doi is not None
            assert e.fields.doi.lower() in text[e.start : e.end].lower()  # DOIs keep their hyphens


def test_pdfcopy_profile_wraps_lines() -> None:
    for seed in range(6):
        (f,) = _build(("paste-apa7-pdfcopy", "apa7", "pdfcopy", "list"), seed=seed)
        text = _text(f)
        # lines break at 60 to 95 characters; only a single unbreakable token may be longer
        assert all(len(line) <= 96 or " " not in line for line in text.splitlines()), seed
        assert any(e.end_line > e.line for e in f.gold.entries)


def test_web_nodoi_doiforms_and_glued_profiles() -> None:
    (web,) = _build(("paste-apa7-web", "apa7", "web", "list"))
    assert "dx.doi.org" in _text(web)
    (nodoi,) = _build(("paste-apa7-nodoi", "apa7", "nodoi", "list"))
    assert "10." not in _text(nodoi)
    assert not any(e.doi_input for e in nodoi.gold.entries)
    (forms,) = _build(("paste-ieee-doiforms", "ieee", "doiforms", "list"))
    shown = [e for e in forms.gold.entries if e.doi_input]
    assert shown and all(e.fields.doi for e in shown)
    (glued,) = _build(("paste-ieee-glued", "ieee", "glued", "list"))
    text = _text(glued)
    assert all(re.match(r"(\[\d+\]|\d+\.)\S", text[e.start : e.end]) for e in glued.gold.entries)


def test_damaged_profile_truncates_one_and_merges_two() -> None:
    (f,) = _build(("paste-apa7-damaged", "apa7", "damaged", "list"))
    damage = Counter(e.damaged for e in f.gold.entries)
    assert damage["truncated"] == 1 and damage["merged"] == 2
    merged = [e for e in f.gold.entries if e.damaged == "merged"]
    assert merged[0].line == merged[1].line
    assert merged[1].order == merged[0].order + 1


def test_encoding_profile_round_trips() -> None:
    seen: set[str] = set()
    for seed in range(12):
        (f,) = _build(("paste-apa7-enc", "apa7", "enc", "list"), seed=seed)
        seen.add(f.gold.encoding)
        assert f.gold.encoding in paste.ENCODINGS
        if f.gold.encoding == "utf-8-sig":
            assert f.data.startswith(b"\xef\xbb\xbf")
        if f.gold.encoding == "utf-8-crlf":
            assert b"\r\n" in f.data
        _check_spans(f)
    assert len(seen) >= 3


def test_essay_and_single_layouts() -> None:
    (essay,) = _build(("paste-apa7-essay", "apa7", "clean", "essay"))
    text = _check_spans(essay)
    first = essay.gold.entries[0]
    assert "References" in text[: first.start]
    assert len(text[: first.start].split()) > 40  # prose before the list
    (single,) = _build(("paste-ieee-single", "ieee", "clean", "single"))
    assert len(single.gold.entries) == 1 and single.gold.entries[0].label is None
    assert not _text(single).startswith("[")


# ---------------------------------------------------------------------------------- docx


def test_docx_is_deterministic_and_reads_back_as_the_gold_text() -> None:
    (a,) = _build(("docx-ieee", "ieee", "clean", "list"))
    (b,) = _build(("docx-ieee", "ieee", "clean", "list"))
    assert a.data == b.data
    with zipfile.ZipFile(io.BytesIO(a.data)) as z:
        infos = z.infolist()
        assert {i.date_time for i in infos} == {(1980, 1, 1, 0, 0, 0)}
        assert {i.compress_type for i in infos} == {zipfile.ZIP_STORED}
        assert "word/numbering.xml" in z.namelist()
    text = _check_spans(a)
    for e in a.gold.entries:
        assert text[e.start : e.end].startswith(f"[{e.order}]\t")
    (apa,) = _build(("docx-apa7", "apa7", "clean", "list"))
    with zipfile.ZipFile(io.BytesIO(apa.data)) as z:
        assert "word/numbering.xml" not in z.namelist()
    _check_spans(apa)


# ---------------------------------------------------------------------------------- the deal


def test_plan_deals_every_pair_without_duplicates() -> None:
    dev = [f"R-dev-{i:03d}" for i in range(1, 16)]
    val = [f"R-validation-{i:03d}" for i in range(1, 10)]
    plan = paste.plan_items({"dev": dev, "validation": val}, 11)
    pairs = Counter()
    for case, ci in plan.items():
        tracks = [t for t, *_ in ci.items]
        assert len(tracks) == len(set(tracks)), case
        assert sum(1 for t in tracks if t.startswith("docx-")) == 2
        assert sum(1 for t in tracks if t.endswith("-essay")) == 1
        assert sum(1 for t in tracks if t.endswith("-single")) <= 2
        assert {
            s for _, s, n, lay in ci.items if n == "clean" and lay == "list" and _.startswith("paste-")
        } == {s.style_id for s in paste.STYLES}
        for _, style, noise, _layout in ci.items:
            if noise != "clean":
                pairs[(case.split("-")[1], style, noise)] += 1
    n_pairs = len(paste.STYLES) * len(paste.NOISY)
    assert sum(v for k, v in pairs.items() if k[0] == "dev") == 2 * n_pairs
    assert sum(v for k, v in pairs.items() if k[0] == "validation") == n_pairs
    sizes = [sum(1 for _, _, n, _ in plan[c].items if n != "clean") for c in dev]
    assert max(sizes) - min(sizes) <= 1
    assert plan == paste.plan_items({"dev": dev, "validation": val}, 11)


def test_reader_text_and_fold() -> None:
    assert paste.reader_text("\ufeffa\r\nb\rc".encode(), "utf-8-sig") == "a\nb\nc"
    assert paste.reader_text("x\ny".encode("utf-16"), "utf-16") == "x\ny"
    assert paste.fold("Jos\u00e9 M. \u2013 A-B") == "josemab"
    rng = derive("t", 1)
    assert 0 <= rng.random() < 1


def test_committed_corpus_case_renders(tmp_path: Path) -> None:
    """One real case through every style clean (the corpus .bib parses and renders)."""
    bib = (CORPUS / "cases" / "R-dev-001" / "refs.bib").read_text(encoding="utf-8")
    entries = paste.parse_bib(bib)
    assert len(entries) == 38
    items = paste.CaseItems(
        "R-dev-001", tuple((f"paste-{s.style_id}", s.style_id, "clean", "list") for s in paste.STYLES)
    )
    files = paste.build_case_files("R-dev-001", "dev", bib, items, 3)
    for f in files:
        assert len(f.gold.entries) == 38
        _check_spans(f)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"doi": "10.3847/2041-8205/818/1/L14."}, "10.3847/2041-8205/818/1/l14"),  # sentence full stop
        ({"url": "https://doi.org/10.1007/978-3-319-95933-7_72"}, "10.1007/978-3-319-95933-7_72"),
        ({"doi": "10.1/a", "url": "https://doi.org/10.1/b"}, "10.1/a"),  # the doi field wins
        ({"url": "https://example.org/paper.pdf"}, None),
        ({}, None),
        # printed-doi@3: a doi field holding a resolver URL prints the bare DOI
        ({"doi": "https://doi.org/10.1109/TIP.2004.840685"}, "10.1109/tip.2004.840685"),
        ({"doi": "http://dx.doi.org/10.1000/abc."}, "10.1000/abc"),
        ({"doi": "doi:10.1000/abc"}, "10.1000/abc"),
    ],
)
def test_the_printed_doi_comes_from_the_doi_field_or_a_doi_url(
    values: dict[str, str], expected: str | None
) -> None:
    entry = paste.BibEntry(key="k", entry_type="article", values=values)
    assert paste.gold_doi(entry) == expected
    fields = paste.printed_fields(entry, doi=True)
    assert fields.doi == expected
    assert paste.printed_fields(entry, doi=False).doi is None


def test_gold_rules_name_printed_doi_3() -> None:
    assert paste.GOLD_RULES.split(",")[0] == "printed-doi@4"
    assert paste.bare_doi(" https://doi.org/10.1/x ") == "10.1/x"
    assert paste.bare_doi("https://example.org/10.1/x") == "https://example.org/10.1/x"
