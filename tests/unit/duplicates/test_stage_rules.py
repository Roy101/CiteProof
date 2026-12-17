"""The duplicates stage inside offline pipeline runs, and positive / negative fixtures for every
CP-DUP rule (RULE_SPECIFICATION.md section 15)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from citeproof.core.duplicates.engine import key_comparison_for, populations
from citeproof.model.document import Document, InputArtifact
from citeproof.model.enums import InputFormat, InputRole, RecordSourceFormat
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.pipeline.stages import duplicates as duplicates_stage
from citeproof.pipeline.stages.duplicates import DuplicatesIn
from tests.integration.extraction.helpers import run_context
from tests.integration.style_compare.helpers import pipeline
from tests.unit.duplicates.helpers import records

pytestmark = pytest.mark.integration

POSITIVE_BIB = r"""
@inproceedings{he2016deep,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  booktitle = {Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition},
  pages = {770--778}, year = {2016}, doi = {10.1109/CVPR.2016.90}
}
@inproceedings{HeZRS16,
  title = {Deep {R}esidual {L}earning for {I}mage {R}ecognition},
  author = {Kaiming He and Xiangyu Zhang and Shaoqing Ren and Jian Sun},
  booktitle = {CVPR}, pages = {770-778}, year = {2016}, doi = {https://doi.org/10.1109/cvpr.2016.90}
}
@article{He2015resnet,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, K. and Zhang, X. and Ren, S. and Sun, J.},
  journal = {arXiv preprint arXiv:1512.03385}, year = {2015}, eprint = {1512.03385}, archivePrefix = {arXiv}
}
@article{bogus2016,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  journal = {Journal of Imaginary Results}, year = {2016}, pages = {770--778}, doi = {10.9999/fake.2016.1}
}
@inproceedings{ren2015faster,
  title = {Faster {R-CNN}: Towards Real-Time Object Detection with Region Proposal Networks},
  author = {Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian},
  booktitle = {Advances in Neural Information Processing Systems}, pages = {91--99}, year = {2015}
}
@article{ren2017faster,
  title = {Faster {R-CNN}: Towards Real-Time Object Detection with Region Proposal Networks},
  author = {Ren, Shaoqing and He, Kaiming and Girshick, Ross and Sun, Jian},
  journal = {IEEE Transactions on Pattern Analysis and Machine Intelligence},
  volume = {39}, number = {6}, pages = {1137--1149}, year = {2017}, doi = {10.1109/TPAMI.2016.2577031}
}
@article{kriz2017,
  title = {ImageNet Classification with Deep Convolutional Neural Networks},
  author = {Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.},
  journal = {Communications of the ACM}, volume = {60}, number = {6}, pages = {84--90}, year = {2017},
  doi = {10.1145/3065386}
}
@article{kriz2017erratum,
  title = {Erratum: ImageNet Classification with Deep Convolutional Neural Networks},
  author = {Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.},
  journal = {Communications of the ACM}, year = {2017}, doi = {10.1145/3065386.erratum}
}
@article{smith2017soil, title = {A Survey of Soil Microbiology}, author = {Smith, Jane},
  journal = {Soil Biology}, year = {2017}, doi = {https://doi.org/10.1145/3065386}}
@book{vanbeethoven, title = {Symphonie Nr. 9 in d-Moll}, author = {van Beethoven, Ludwig},
  publisher = {Schott}, year = {1826}}
@book{beethovenL, title = {Symphonie {N}r. 9 in d-moll}, author = {Ludwig van Beethoven},
  publisher = {Schott}, year = {1826}, address = {Mainz}}
"""

POSITIVE_TEX = r"""\documentclass{article}
\begin{document}
ResNets \cite{he2016deep} and \citep{HeZRS16}. Again \cite{HeZRS16}.
Symphony \cite{vanbeethoven}.
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""

NEGATIVE_BIB = r"""
@inproceedings{he2016deep,
  title = {Deep Residual Learning for Image Recognition},
  author = {He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian},
  booktitle = {CVPR}, pages = {770--778}, year = {2016}, doi = {10.1109/CVPR.2016.90}
}
@article{vaswani2017,
  title = {Attention Is All You Need}, author = {Vaswani, Ashish and Shazeer, Noam},
  journal = {Advances in Neural Information Processing Systems}, year = {2017}
}
@article{bahdanau2015,
  title = {Neural Machine Translation by Jointly Learning to Align and Translate},
  author = {Bahdanau, Dzmitry and Cho, Kyunghyun and Bengio, Yoshua}, journal = {ICLR}, year = {2015}
}
"""

NEGATIVE_TEX = r"""\documentclass{article}
\begin{document}
\cite{he2016deep,vaswani2017,bahdanau2015}
\bibliography{refs}
\end{document}
"""

DUP_RULES = [f"CP-DUP-00{i}" for i in range(1, 10)]


def _run(tmp: Path, bib: str, tex: str | None, command: str = "dedupe") -> RunOutcome:
    (tmp / "refs.bib").write_text(bib, encoding="utf-8")
    paths = ["refs.bib"]
    if tex is not None:
        (tmp / "paper.tex").write_text(tex, encoding="utf-8")
        paths.append("paper.tex")
    return pipeline(tmp, paths, command=command)


def _issues(outcome: RunOutcome) -> dict[str, list[str | None]]:
    found: dict[str, list[str | None]] = {}
    for i in outcome.result.issues:
        if i.rule_id.startswith("CP-DUP-"):
            found.setdefault(i.rule_id, []).append(i.key)
    return found


@pytest.fixture(scope="module")
def positive(tmp_path_factory: pytest.TempPathFactory) -> RunOutcome:
    return _run(tmp_path_factory.mktemp("pos"), POSITIVE_BIB, POSITIVE_TEX)


def test_every_duplicate_rule_fires_on_the_planted_fixture(positive: RunOutcome) -> None:
    found = _issues(positive)
    assert sorted(found) == DUP_RULES
    assert found["CP-DUP-003"] == ["he2016deep"]
    assert sorted(k or "" for k in found["CP-DUP-005"]) == ["He2015resnet"] * 3
    assert sorted(k or "" for k in found["CP-DUP-006"]) == ["ren2015faster", "ren2017faster"]
    assert sorted(k or "" for k in found["CP-DUP-007"]) == ["kriz2017", "kriz2017erratum"]
    assert sorted(k or "" for k in found["CP-DUP-008"]) == ["HeZRS16", "bogus2016", "he2016deep"]
    assert sorted(k or "" for k in found["CP-DUP-009"]) == ["kriz2017", "smith2017soil"]
    assert Counter(
        i.rule_id for i in positive.result.issues if i.rule_id in ("CP-DUP-001", "CP-DUP-002")
    ) == {
        "CP-DUP-001": 1,
        "CP-DUP-002": 1,
    }


def test_no_duplicate_rule_fires_on_the_clean_fixture(tmp_path: Path) -> None:
    outcome = _run(tmp_path, NEGATIVE_BIB, NEGATIVE_TEX)
    assert _issues(outcome) == {}
    assert outcome.result.duplicate_groups == ()
    assert outcome.result.related_links == ()
    assert outcome.result.key_migration_map is None


def test_group_contents_for_the_spec(positive: RunOutcome) -> None:
    result = positive.result
    keys = {r.record_id: r.key for r in result.records}
    confirmed = next(g for g in result.duplicate_groups if g.cls.value == "confirmed")
    assert sorted(m.key or "" for m in confirmed.members) == ["HeZRS16", "he2016deep"]
    assert keys[confirmed.canonical_record_id] == "HeZRS16"  # most cited
    assert confirmed.canonical_reason == ("most_cited=decided",)
    assert {m.key: m.citation_count for m in confirmed.members} == {"he2016deep": 1, "HeZRS16": 2}
    assert all(m.raw_text.startswith("@inproceedings{") for m in confirmed.members)
    assert confirmed.triggered_rule_ids == ("CP-DUP-001", "CP-DUP-003", "CP-DUP-004")
    assert confirmed.pairs and confirmed.pairs[0].rule_ids == ("dup.same_doi@1",)
    assert confirmed.consolidation
    mmap = result.key_migration_map
    assert mmap is not None
    assert [(m.from_key, m.to_key) for m in mmap.migrations] == [
        ("beethovenL", "vanbeethoven"),  # vanbeethoven is cited, beethovenL is not
        ("he2016deep", "HeZRS16"),
    ]
    assert mmap.config_hash == positive.manifest.config_hash
    # entries are never removed
    assert len(result.records) == 11


def test_identical_keys_and_renames_in_a_run(tmp_path: Path) -> None:
    bib = NEGATIVE_BIB + NEGATIVE_BIB.split("@article{vaswani2017")[0].replace(
        "Deep Residual Learning for Image Recognition", "Identity Mappings in Deep Residual Networks"
    ).replace("10.1109/CVPR.2016.90", "10.1007/978-3-319-46493-0_38")
    outcome = _run(tmp_path, bib, None)
    (rename,) = outcome.result.key_renames
    assert (rename.from_key, rename.to_key) == ("he2016deep", "he2016deep_2")
    assert "CP-SYN-002" in {i.rule_id for i in outcome.result.issues}


def test_stage_runs_on_a_document_and_reports_pairs() -> None:
    recs = records(POSITIVE_BIB)
    artifact = InputArtifact(
        artifact_id="ab" * 32, path="refs.bib", format=InputFormat.BIBTEX, role=InputRole.BIBLIOGRAPHY, size=1
    )
    out = duplicates_stage.run(run_context(), DuplicatesIn(Document(artifacts=(artifact,), records=recs), ()))
    assert len(out.groups) == 2
    assert {li.kind.value for li in out.related} == {"preprint_of", "extended_version", "erratum"}
    assert len(out.near_duplicates) == 3  # two identifier conflicts, one shared-DOI conflict
    assert sorted(p.diagnostics for p in out.near_duplicates) == [
        ("identifier-conflict",),
        ("identifier-conflict",),
        ("shared-identifier-conflict",),
    ]
    assert set(out.near_duplicates) <= set(out.pairs)
    # without citations, the canonical member is chosen without the citation criterion
    assert all(not g.canonical_reason[0].startswith("most_cited") for g in out.groups)


def test_populations_keep_representations_apart() -> None:
    bib = records(NEGATIVE_BIB)
    bbl = tuple(
        r.model_copy(update={"source_format": RecordSourceFormat.BBL_BIBITEM})
        for r in records(NEGATIVE_BIB, artifact="cd" * 32, path="paper.bbl")
    )
    other = tuple(
        r.model_copy(update={"source_format": RecordSourceFormat.BBL_BIBITEM})
        for r in records(NEGATIVE_BIB, artifact="ef" * 32, path="other.bbl")
    )
    artifacts = tuple(
        InputArtifact(artifact_id=a * 32, path=p, format=f, role=InputRole.BIBLIOGRAPHY, size=1)
        for a, p, f in (
            ("ab", "refs.bib", InputFormat.BIBTEX),
            ("cd", "paper.bbl", InputFormat.BBL),
            ("ef", "other.bbl", InputFormat.BBL),
        )
    )
    with_bib = Document(artifacts=artifacts, records=bib + bbl + other)
    assert populations(with_bib) == (bib,)
    without_bib = Document(artifacts=artifacts, records=bbl + other)
    assert populations(without_bib) == (bbl, other)
    assert key_comparison_for(with_bib) == "bibtex_casefold"


def test_runs_are_deterministic(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    first = _run(a, POSITIVE_BIB, POSITIVE_TEX)
    second = _run(b, POSITIVE_BIB, POSITIVE_TEX)
    assert first.result_hash == second.result_hash
