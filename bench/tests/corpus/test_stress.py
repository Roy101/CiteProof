"""``stress@1.0``: the reader stress set of the paste path (EVALUATION.md section 2.18).

The pinned stress styles and their mapping, the 70/30 split by work, every noise profile (spans
and lines agree with the text), the per-list scoring, determinism of the whole output on a quick
subset, the real-dev reader report on synthetic strings, the paste diagnosis on hand-made
outcomes and the measurement script's dry run.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from citeproof_bench import stress
from citeproof_bench.generators import paste
from citeproof_bench.seeds import derive

BENCH = Path(__file__).resolve().parents[2]
CSL = BENCH / "data" / "csl"


def _sources() -> list[dict[str, Any]]:
    return [
        f
        for f in tomllib.loads((CSL / "SOURCES.toml").read_text(encoding="utf-8"))["file"]
        if f.get("use") == "stress"
    ]


def _grammars() -> set[str]:
    from citeproof.core.refparse.author_year import AUTHOR_YEAR_GRAMMARS
    from citeproof.core.refparse.numeric import NUMERIC_GRAMMARS

    return {*NUMERIC_GRAMMARS, *AUTHOR_YEAR_GRAMMARS, "generic-numeric", "generic-author-year"}


# ---------------------------------------------------------------------------------- pinned styles


def test_at_least_forty_stress_styles_are_pinned_with_url_licence_commit_and_sha256() -> None:
    meta = tomllib.loads((CSL / "SOURCES.toml").read_text(encoding="utf-8"))["meta"]
    files = _sources()
    assert len(files) >= 40
    ids = [f["style"] for f in files]
    assert len(set(ids)) == len(ids)
    assert not set(ids) & set(paste.STYLE_BY_ID)
    on_disk = {p.name for p in CSL.glob("*.csl")}
    for f in files:
        data = (CSL / f["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == f["sha256"], f["path"]
        assert len(data) == f["bytes"]
        assert f["license"] == "CC-BY-SA-3.0"
        assert f["upstream_revision"] == meta["styles_commit"]
        assert f["url"] == (
            f"https://raw.githubusercontent.com/citation-style-language/styles/{meta['styles_commit']}/{f['path']}"
        )
        assert b"creativecommons.org/licenses/by-sa/3.0" in data
        assert f["path"] in on_disk
    # every CSL file of the folder is listed
    assert on_disk == {
        f["path"] for f in tomllib.loads((CSL / "SOURCES.toml").read_text(encoding="utf-8"))["file"]
    }


def test_every_stress_style_maps_to_a_grammar_of_citeproof_and_a_paste_style() -> None:
    grammars = _grammars()
    for f in _sources():
        assert f["grammar"] in grammars, f["style"]
        assert f["base_style"] in paste.STYLE_BY_ID, f["style"]
        assert f["family"] in ("numeric", "author-date", "author-first")
        assert isinstance(f["numbered"], bool)
    styles = stress.stress_styles()
    assert [s.style_id for s in styles[:10]] == [s.style_id for s in paste.STYLES]
    assert {s.grammar for s in styles[:10]} <= grammars
    assert len(styles) == 10 + len(_sources())


def test_numbered_flag_agrees_with_the_rendering() -> None:
    """A numbered style prints the entry's number on every entry; an unnumbered one on none."""
    entries = paste.parse_bib(_BIB)
    for s in stress.stress_styles()[10:]:
        out = stress.render_style(s, entries)
        labels = [r.label for r in out]
        if s.spec.numbered:
            assert all(labels), s.style_id
            assert [int("".join(c for c in lab if c.isdigit())) for lab in labels if lab] == list(
                range(1, len(out) + 1)
            ), s.style_id
        else:
            assert not any(labels), s.style_id
        assert all(r.body and r.body == " ".join(r.body.split()) for r in out)


@pytest.mark.parametrize(
    ("text", "number", "expected"),
    [
        ("[3]A. Family, Title.", 3, ("[3]", "A. Family, Title.")),
        ("(3)Family, A.; Title.", 3, ("(3)", "Family, A.; Title.")),
        ("3. Family A. Title.", 3, ("3.", "Family A. Title.")),
        ("3Family A. Title.", 3, ("3", "Family A. Title.")),
        ("1M. Family, Title.", 1, ("1", "M. Family, Title.")),
        ("2019 Family, Title.", 3, (None, "2019 Family, Title.")),  # not the entry's number
    ],
)
def test_numbered_labels_are_cleaned_only_when_they_carry_the_number(
    text: str, number: int, expected: tuple[str | None, str]
) -> None:
    assert stress._clean_numbered(text, number, us_quotes=False) == expected


# ---------------------------------------------------------------------------------- split


def test_parts_split_works_70_30_by_sha256_and_are_disjoint() -> None:
    works = stress.load_works()
    assert len(works) > 1000
    assert len({w.work_id for w in works}) == len(works)
    assert all(w.gold_class.startswith("genuine") for w in works)
    assert {w.corpus for w in works} == {"corpus", "corpus-v2"}
    parts = [stress.part_of(w.work_id) for w in works]
    tune = parts.count("stress-tune") / len(parts)
    assert 0.65 < tune < 0.75
    assert stress.part_of("x") == stress.part_of("x")
    n = int.from_bytes(hashlib.sha256(b"x").digest()[:8], "big") % 100
    assert stress.part_of("x") == ("stress-tune" if n < 70 else "stress-check")
    lists = stress.build_lists(stress.stress_styles()[0], works)
    for part in stress.PARTS:
        mine = [w.work_id for lst in lists if lst.part == part for w in lst.works]
        assert len(mine) == len(set(mine)) == sum(1 for p in parts if p == part)
        assert all(stress.part_of(w) == part for w in mine)


def test_every_noise_profile_is_used_for_every_style() -> None:
    works = stress.load_works()
    for s in (stress.stress_styles()[0], stress.stress_styles()[-1]):
        used = {n for lst in stress.build_lists(s, works) for n in lst.noises()}
        assert used == set(stress.ALL_NOISES)


# ---------------------------------------------------------------------------------- noise

_BIB = """@article{alpha2019abcd,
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

@article{delta2014mnop,
  author = {Baroni, Paolo and Kuusi, Tuomo and Urbano, José Miguel},
  title = {A Quantitative Modulus of Continuity for the Two-Phase Stefan Problem},
  journal = {Archive for Rational Mechanics \\& Analysis},
  volume = {214},
  number = {2},
  pages = {545--573},
  year = {2014},
  doi = {https://doi.org/10.1007/s00205-014-0762-9},
}

@incollection{epsilon2007qrst,
  author = {Dawson, MK and Schell, Anne M. and Filion, Diane L.},
  title = {The electrodermal system: a long title with difficult hyphenation opportunities},
  booktitle = {Handbook of Psychophysiology},
  publisher = {Cambridge University Press},
  pages = {200--223},
  year = {2007},
  doi = {10.1017/CBO9780511546396.007},
}
"""


def _assemble(style_id: str, noise: str, seed: int = 1) -> tuple[str, list[dict[str, Any]]]:
    style = next(s for s in stress.stress_styles() if s.style_id == style_id)
    entries = paste.parse_bib(_BIB)

    def rendered_of(spec: paste.StyleSpec, with_doi: bool) -> list[paste.Rendered]:
        st = next((s for s in stress.stress_styles() if s.style_id == spec.style_id), None)
        assert st is not None
        return stress.render_style(st, entries, with_doi=with_doi)

    text, spans, _encoding = stress.assemble(
        style, entries, noise, derive("t", style_id, noise, seed), rendered_of
    )
    gold = stress._gold_entries(text, spans, {e.key: e for e in entries}, noise)
    return text, gold


@pytest.mark.parametrize("noise", stress.ALL_NOISES)
@pytest.mark.parametrize(
    "style_id", ["apa7", "nature", "the-lancet", "chicago-notes-bibliography-17th-edition"]
)
def test_noise_profiles_keep_spans_lines_and_titles(style_id: str, noise: str) -> None:
    text, gold = _assemble(style_id, noise)
    assert text == _assemble(style_id, noise)[0]  # deterministic
    assert len(gold) == 4
    for e in gold:
        piece = text[e["start"] : e["end"]]
        assert piece
        assert text.count("\n", 0, e["start"]) + 1 == e["line"]
        assert text.count("\n", 0, max(e["start"], e["end"] - 1)) + 1 == e["end_line"]
        if e["damaged"] != "truncated":
            flat = paste.fold(piece.replace("-\n", "").replace("­\n", ""))
            assert paste.fold(" ".join(e["fields"]["title"].split()[:2]))[:8] in flat, (noise, e["key"])
    # printed-doi@3: the resolver URL of a doi field is never the gold
    for e in gold:
        assert not (e["fields"]["doi"] or "").startswith("http")


def test_extra_noise_profiles_do_what_they_say() -> None:
    text, _ = _assemble("apa7", "softhyphen", seed=3)
    assert "­\n" in text
    text, _ = _assemble("apa7", "relabel")
    assert text.split("\n")[0][:3] in ("[1]", "1. ", "1.\t", "1) ", "1)\t", "[1]")
    text, gold = _assemble("nature", "noperiod")
    # the final full stop goes, except after a DOI (where it may belong to the DOI)
    ends = [text[e["start"] : e["end"]] for e in gold]
    assert not any(t.endswith(".") for t in ends if "10." not in t.rsplit(" ", 1)[-1])
    assert any(not t.endswith(".") for t in ends)
    text, _ = _assemble("apa7", "ligatures")
    assert any(c in text for c in "ﬀﬁﬂﬃﬄ")
    text, _ = _assemble("apa7", "nbsp", seed=2)
    assert any(c in text for c in "\u00a0\u202f\u2009\u2007")
    forms = set()
    for seed in range(12):
        text, _ = _assemble("apa7", "dashes", seed=seed)
        i = text.index("78")
        forms.add(text[i + 2 : text.index("98", i)])
    assert len(forms) >= 3  # several dash forms between 78 and 98
    headed = 0
    for seed in range(6):
        text, gold = _assemble("vancouver", "pdfheader", seed=seed)
        lines = text.splitlines()
        owned = {n for e in gold for n in range(e["line"], e["end_line"] + 1)}
        headed += sum(1 for n, ln in enumerate(lines, 1) if n not in owned and ln.strip())
        headed += sum(
            1
            for e in gold
            for ln in text[e["start"] : e["end"]].splitlines()
            if ln[:1].isdigit() or ln.startswith(("Page", "REFERENCES", "A. Author"))
        )
    assert headed > 0


def test_quotes_modes() -> None:
    assert stress._quotes('A "b" c', "curly") == "A “b” c"
    assert stress._quotes("A “b” c", "straight") == 'A "b" c'
    assert stress._quotes('A "b" c', "single") == "A \u2018b\u2019 c"
    # links are left alone
    assert stress._quotes('"x" https://doi.org/10.1/"a"', "curly").endswith('https://doi.org/10.1/"a"')


def test_soft_wrap_breaks_long_words_with_a_soft_hyphen() -> None:
    rng = random.Random(1)  # noqa: S311 - deterministic test input
    lines = stress._soft_wrap("word " * 5 + "extraordinarily " * 6, 30, rng)
    assert all(len(ln) <= 31 for ln in lines)
    assert any(ln.endswith("­") for ln in lines)
    assert "".join(ln.removesuffix("­") + ("" if ln.endswith("­") else " ") for ln in lines).split() == (
        ("word " * 5 + "extraordinarily " * 6).split()
    )


# ---------------------------------------------------------------------------------- scoring


def _rec(rid: str, line: int, title: str, tier: str = "readable", **fields: Any) -> dict[str, Any]:
    f = {"title": [title, "high"], "author": ["Appan, R. and Bolton, D.", "high"], "year": ["2017", "high"]}
    f.update(fields)
    return {
        "record_id": rid,
        "ordinal": line,
        "title": title,
        "raw": title,
        "text": {"line": line, "end_line": line, "read_tier": tier, "fields": f},
    }


def _gold(key: str, line: int, title: str, doi: str | None = None) -> dict[str, Any]:
    return {
        "order": line,
        "key": key,
        "line": line,
        "end_line": line,
        "doi_input": doi is not None,
        "damaged": None,
        "fields": {
            "title": title,
            "authors": [{"family": "Appan"}, {"family": "Bolton"}],
            "year": 2017,
            "container": "Journal of Things",
            "doi": doi,
        },
    }


def test_score_list_counts_tiers_core_wrong_fields_and_missing() -> None:
    t1 = "A privacy preserving framework for scheduling"
    t2 = "Another long title about sensor networks"
    t3 = "A third title that nobody read at all"
    gold = [_gold("a", 1, t1, "10.1/a"), _gold("b", 3, t2), _gold("c", 5, t3)]
    recs = [
        _rec("r1", 1, t1, doi=["10.1/a", "high"], journal=["Journal of Things, 8", "high"]),
        _rec("r2", 3, "Another long title", year=["2018", "high"]),
    ]
    counts, findings = stress.score_list(gold, recs)
    assert counts["entries"] == 3
    assert counts["readable"] == 2 and counts["missing"] == 1 and counts["unreadable_all"] == 1
    assert counts["core_wrong"] == 1  # b: title and year wrong
    assert counts["wrong_title"] == 1 and counts["wrong_year"] == 1
    assert counts["wrong_container"] == 1  # a: container read with the volume
    assert counts["core5_wrong"] == 2
    assert counts["silent_doi"] == 0 and counts["strict"] == 2
    kinds = {f["key"]: f["kind"] for f in findings}
    assert kinds == {"a": ["container_or_first_author_wrong"], "b": ["core_wrong"], "c": ["missing"]}


def test_quick_subset_is_byte_identical_twice(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    for out in (a, b):
        stress.run_stress(out, styles=["apa7", "nature"], size=8, max_works=40)
    names = sorted(p.name for p in a.iterdir())
    assert names == [
        "cells.json",
        "failures-stress-check.jsonl",
        "failures-stress-tune.jsonl",
        "manifest.json",
        "tables.md",
    ]
    for n in names:
        assert (a / n).read_bytes() == (b / n).read_bytes(), n
    cells = json.loads((a / "cells.json").read_text(encoding="utf-8"))
    assert {c["style"] for c in cells} == {"apa7", "nature"}
    assert sum(c["entries"] for c in cells if c["noise"] == "clean") == 2 * 40
    manifest = json.loads((a / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["gold_rules"].startswith("printed-doi@4")
    assert "stress-tune" in (a / "tables.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------------- real-dev


def test_real_dev_report_on_synthetic_strings(tmp_path: Path) -> None:
    from citeproof_bench.real_dev import run_real_dev

    src = tmp_path / "in"
    src.mkdir()
    rows = [
        {
            "id": "s1",
            "unstructured": "Appan R, Bolton D. A privacy preserving framework for scheduling in "
            "sensor networks. Int J Strateg Decis Sci. 2017;8(3):78-98. doi:10.4018/ijsds.2017070105",
            "doi": "10.4018/IJSDS.2017070105",
            "citing_doi": "10.9999/citing",
            "position": 1,
            "record": {
                "title": "A privacy preserving framework for scheduling in sensor networks",
                "authors": [{"family": "Appan"}],
                "year": 2017,
            },
        },
        {
            "id": "s2",
            "unstructured": "Baroni P, Kuusi T. A quantitative modulus of continuity for the "
            "two-phase Stefan problem. Arch Ration Mech Anal. 2014;214(2):545-73.",
            "doi": "10.1007/s00205-014-0762-9",
            "citing_doi": "10.9999/citing",
            "position": 2,
        },
    ]
    (src / "crossref.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    s = run_real_dev(src, out1)
    run_real_dev(src, out2)
    for n in ("summary.json", "tables.md", "failures.jsonl"):
        assert (out1 / n).read_bytes() == (out2 / n).read_bytes()
    c = s["counts"]["all"]
    assert c["strings"] == 2 and c["with_record"] == 1 and c["doi_printed"] == 1
    assert c.get("doi_disagree", 0) == 0
    assert c["strings"] == c.get("readable", 0) + c.get("identifier_only", 0) + c.get(
        "unreadable", 0
    ) + c.get("missing", 0)


# ---------------------------------------------------------------------------------- measure-all


def _fake_deposit(root: Path) -> Path:
    dep = root / "deposit"
    for rel, pid in (
        ("snapshots-paste-v1.6", "R-dev-001.paste-apa7"),
        ("snapshots-paste-v2.3", "R-test-201.docx-acm"),
        ("snapshots-paste-v3.1", "R-test-301.paste-ieee-word"),
        ("snapshots-test-real.1", "RS-test-001.paste-real"),
    ):
        (dep / rel).mkdir(parents=True)
        (dep / rel / "release.json").write_text(
            json.dumps({"recordings": {"public": {"partitions": {pid: {}, "R-dev-001.bib": {}}}}}),
            encoding="utf-8",
        )
    return dep


def test_measure_all_dry_run_runs_every_step_in_order(tmp_path: Path) -> None:
    script = BENCH / "devtools" / "measure_all.sh"
    text = script.read_text(encoding="utf-8")
    assert "/tmp/" not in text  # noqa: S108 - asserting the script holds no scratch path
    assert subprocess.run(["bash", "-n", str(script)], check=False)  # noqa: S603, S607 - fixed argv.returncode == 0
    out = tmp_path / "out"
    env = {
        **os.environ,
        "DEPOSIT": str(_fake_deposit(tmp_path)),
        "PY": sys.executable,
        "DRY_RUN": "1",
        "JOBS": "2",
    }
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["bash", str(script), str(BENCH.parent), str(out)],  # noqa: S607 - bash on PATH
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert "measure_summary" in done.stdout
    v1 = (out / "runs" / "v1.log").read_text(encoding="utf-8")
    assert "citeproof_bench.cli run" in v1 and "--strict" in v1 and "--track paste-apa7 " in v1
    # each deposit is replayed on its own tracks
    assert "--track docx-acm " in (out / "runs" / "v2.log").read_text(encoding="utf-8")
    assert "full_reading" in (out / "citeproof-full").read_text(encoding="utf-8")
    assert "paste-diagnose" in (out / "v2-diag.log").read_text(encoding="utf-8")
    assert "citeproof_bench.cli stress" in (out / "stress.log").read_text(encoding="utf-8")
    assert "devtools.house_styles" in (out / "house.log").read_text(encoding="utf-8")
    v3 = (out / "runs" / "v3.log").read_text(encoding="utf-8")
    assert "--track paste-ieee-word " in v3 and "corpus-v3" in v3 and "snapshots-paste-v3" in v3
    tr = (out / "runs" / "tr.log").read_text(encoding="utf-8")
    assert "--track paste-real " in tr and "realstrings-v3/test-real" in tr
    assert "paste-diagnose" in (out / "v3-diag.log").read_text(encoding="utf-8")
    assert "paste-diagnose" in (out / "tr-diag.log").read_text(encoding="utf-8")
    assert not (out / "tr-score.log").exists()  # a real set is diagnosed, not scored
    assert "--real-set test-real" in done.stdout and "v3-paste-dev=" in done.stdout
    # no real-dev folder given: those sets are left out
    assert not (out / "runs" / "rd.log").exists() and not (out / "runs" / "rd2.log").exists()
    bad = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["bash", str(script), "x"],  # noqa: S607 - bash on PATH
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2


def test_measure_all_dry_run_takes_the_real_sets_and_a_subset(tmp_path: Path) -> None:
    script = BENCH / "devtools" / "measure_all.sh"
    rd2 = tmp_path / "rd2"
    (rd2 / "snapshots").mkdir(parents=True)
    # recorded with OpenAlex answering nothing only: replayed with the variant openalex-gap
    (rd2 / "snapshots" / "release.json").write_text(
        json.dumps({"recordings": {"a5-gap-openalex": {"partitions": {"RD2-0001.paste-real": {}}}}}),
        encoding="utf-8",
    )
    (rd2 / "real-dev-input").mkdir()
    (rd2 / "real-dev-input" / "springer.jsonl").write_text("{}\n", encoding="utf-8")
    out = tmp_path / "out"
    env = {
        **os.environ,
        "DEPOSIT": str(_fake_deposit(tmp_path)),
        "PY": sys.executable,
        "DRY_RUN": "1",
        "JOBS": "3",
        "REALDEV2_SET": str(rd2),
        "SETS": "real-dev-2,v1",
    }
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["bash", str(script), str(BENCH.parent), str(out)],  # noqa: S607 - bash on PATH
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    rd2_log = (out / "runs" / "rd2.log").read_text(encoding="utf-8")
    assert "--track paste-real " in rd2_log and "--jobs 3 " in rd2_log and "--strict" in rd2_log
    assert "--variant openalex-gap " in rd2_log
    assert "--variant default " in (out / "runs" / "v1.log").read_text(encoding="utf-8")
    assert "cli real-dev --input" in (out / "real-dev-2.log").read_text(encoding="utf-8")
    assert "--real-set real-dev-2" in done.stdout and "real-dev-2=" in done.stdout
    assert (out / "runs" / "v1.log").exists()
    for left_out in ("v2", "v3", "tr"):
        assert not (out / "runs" / f"{left_out}.log").exists()
    assert not (out / "stress.log").exists()
