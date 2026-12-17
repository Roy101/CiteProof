"""The 30-entry statistics fixture: a BibTeX bibliography with one confirmed and one probable
duplicate group, related links, citations, verification results and style rule outcomes.

The expected values in ``test_fixture30.py`` were computed by hand from the tables in its
module docstring; this module only builds the inputs.
"""

from __future__ import annotations

from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    Outcome,
    RelatedKind,
    RetractionStatus,
    RuleCategory,
    UnavailableReason,
    Verdict,
)
from citeproof.model.manifest import AnalysisResult
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from tests.unit.stats import helpers as h

BIB = r"""
@article{a01, author = {Doe, Jane and Smith, Alan}, title = {Sparse Models}, journal = {Journal of Machine Learning Research}, year = {2020}, doi = {10.5555/jmlr.1}}
@article{a02, author = {Doe, J. and Smith, A.}, title = {Sparse models}, journal = {J. Mach. Learn. Res.}, year = {2020}, doi = {10.5555/jmlr.1}}
@inproceedings{p01, author = {Vaswani, Ashish and Shazeer, Noam}, title = {Attention Is All You Need}, booktitle = {Advances in Neural Information Processing Systems}, year = {2017}}
@inproceedings{p02, author = {Vaswani, A. and Shazeer, N. and others}, title = {Attention is all you need}, booktitle = {NeurIPS}, year = {2017}}
@inproceedings{p03, author = {Vaswani, Ashish and Shazeer, Noam}, title = {Attention is All you Need}, booktitle = {Advances in Neural Information Processing Systems}, year = {2017}}
@misc{r01, author = {Doe, Jane}, title = {Sparse Models (preprint)}, eprinttype = {arXiv}, eprint = {1901.00001}, year = {2019}}
@book{b01, author = {Knuth, Donald E.}, title = {The TeXbook}, publisher = {Addison-Wesley}, year = {1984}}
@book{b02, editor = {Roe, Richard}, title = {Collected Essays}, publisher = {Springer-Verlag}, year = {2001}}
@book{b03, author = {Poe, Edgar}, title = {Tales}, year = {2005}}
@incollection{c01, author = {Lee, Ann}, title = {A Chapter}, booktitle = {Handbook of Things}, publisher = {Springer}, year = {2010}}
@phdthesis{t01, author = {Roe, R.}, title = {A Thesis}, school = {MIT}, year = {2015}}
@techreport{t02, author = {Doe, Mark}, title = {A Report}, institution = {NIST}, year = {2018}}
@misc{m01, author = {{World Health Organization}}, title = {Guidance}, howpublished = {Web page}, year = {2022}}
@misc{m02, title = {Untitled Note}}
@article{x01, author = {Smith, A. and Doe}, title = {On Things}, journal = {Nature}, year = {2021}}
@article{x02, author = {Zhang, Wei}, title = {On Other Things}, journal = {Nature}, year = {2021}, doi = {not a doi}}
@article{x03, author = {Kim, Y.}, title = {No Journal Here}, year = {2019}, doi = {10.5555/x3}}
@article{x04, author = {Roe, Richard and Poe, A.}, title = {Retracted Work}, journal = {Science}, year = {2018}, doi = {10.5555/x4}}
@article{x05, author = {Brown, B.}, title = {Vision}, journal = {IEEE Trans. Pattern Anal. Mach. Intell.}, year = {2023}, doi = {10.5555/x5}}
@article{x06, author = {Brown, Bob}, title = {More Vision}, journal = {IEEE Transactions on Pattern Analysis and Machine Intelligence}, year = {2023}}
@inproceedings{i01, author = {He, Kaiming}, title = {Deep Things}, booktitle = {Workshop on Synthetic Data}, year = {2016}, doi = {10.5555/ws.1}}
@inproceedings{i02, author = {He, K.}, title = {Deeper Things}, year = {2016}}
@inproceedings{i03, author = {Garcia, Maria}, title = {Future Things}, booktitle = {Workshop on Synthetic Data}, year = {in press}}
@unpublished{u01, author = {Doe, Jane}, title = {Draft}, note = {Manuscript}, year = {2024}}
@mastersthesis{ma01, author = {M{\"u}ller, Hans}, title = {Masterarbeit}, school = {ETH}, year = {2012}}
@mastersthesis{ma02, author = {Mueller, H.}, title = {Masterarbeit II}, year = {2012}}
@proceedings{pr01, editor = {Roe, Richard}, title = {Proceedings of Things}, publisher = {ACM}, year = {2015}}
@booklet{bk01, author = {Doe, Jane}, title = {A Booklet}, year = {2011}}
@manual{mn01, title = {A Manual}, organization = {Org}, year = {2020}}
@article{o01, author = {van Beethoven, Ludwig}, title = {Ode}, journal = {Nature}, year = {2022}, doi = {https://doi.org/10.5555/o1}}
"""

MANUSCRIPT_AUTHORS: tuple[Person, ...] = (h.person("Doe", "Jane"), h.person("Roe", "Richard"))

#: Verdicts of entries 1-24 in file order; entries 25-30 have no verification result.
VERDICTS: dict[str, Verdict] = {
    "a01": Verdict.VERIFIED,
    "a02": Verdict.VERIFIED_WITH_CORRECTIONS,
    "p01": Verdict.VERIFIED,
    "p02": Verdict.UNRESOLVED,
    "p03": Verdict.VERIFIED,
    "r01": Verdict.VERIFIED,
    "b01": Verdict.VERIFIED,
    "b02": Verdict.NOT_CHECKED,
    "b03": Verdict.METADATA_MISMATCH,
    "c01": Verdict.UNVERIFIED,
    "t01": Verdict.UNRESOLVED,
    "t02": Verdict.VERIFIED,
    "m01": Verdict.NOT_CHECKED,
    "m02": Verdict.UNRESOLVED,
    "x01": Verdict.VERIFIED,
    "x02": Verdict.ID_POINTS_ELSEWHERE,
    "x03": Verdict.VERIFIED,
    "x04": Verdict.VERIFIED,
    "x05": Verdict.VERIFIED_WITH_CORRECTIONS,
    "x06": Verdict.UNVERIFIED,
    "i01": Verdict.VERIFIED,
    "i02": Verdict.UNRESOLVED,
    "i03": Verdict.VERIFIED,
    "u01": Verdict.UNVERIFIED,
}

RETRACTION: dict[str, RetractionStatus] = {
    "a01": RetractionStatus.NONE_FOUND,
    "p02": RetractionStatus.NONE_FOUND,
    "x04": RetractionStatus.RETRACTED,
    "x05": RetractionStatus.CORRECTED,
}

STYLE_RULES: dict[str, str] = {
    "CP-STYLE-001": "entry",
    "CP-STYLE-002": "citation",
    "CP-STYLE-004": "document",
    "CP-STYLE-006": "document",
}


def _crossref(verdict: Verdict) -> Outcome:
    if verdict in (
        Verdict.VERIFIED,
        Verdict.VERIFIED_WITH_CORRECTIONS,
        Verdict.METADATA_MISMATCH,
        Verdict.ID_POINTS_ELSEWHERE,
    ):
        return Outcome.FOUND
    if verdict is Verdict.UNVERIFIED:
        return Outcome.NOT_FOUND
    return Outcome.UNAVAILABLE


def build(bib: str = BIB) -> tuple[AnalysisResult, dict[str, BibRecord]]:
    """The analysis result of the fixture (records parsed from ``bib``)."""
    recs = h.records(bib)
    k = h.by_key(recs)
    assert len(recs) == 30
    citations = (
        h.cite(0, [k["a01"]]),
        h.cite(1, [k["a01"], k["a02"]]),
        h.cite(2, [k["p01"], k["p02"]]),
        h.cite(3, [k["p03"]]),
        h.cite(4, [k["r01"], k["b01"]]),
        h.cite(5, [k["x01"], k["x01"]]),
        h.cite(6, [k["x04"]], command="citep"),
        h.cite(7, [k["m02"]], command="nocite"),
        h.cite(8, [], keys=["missing"]),
        h.cite(9, [k["o01"]]),
        h.cite(10, [k["t01"]], via=CitationVia.AUX, command=None),
    )
    verifications = []
    for i, (key, verdict) in enumerate(VERDICTS.items()):
        rows = [h.coverage("crossref", _crossref(verdict))]
        if i < 4:
            rows.append(h.coverage("openalex", Outcome.UNAVAILABLE, UnavailableReason.DISABLED))
        if key in ("i01", "i02", "i03"):
            rows.append(h.coverage("dblp", Outcome.FOUND))
        verifications.append(
            h.verification(
                k[key], verdict, rows=rows, status=RETRACTION.get(key, RetractionStatus.NOT_CHECKED)
            )
        )
    groups = (
        h.group("confirmed", [k["a01"], k["a02"]], k["a01"]),
        h.group("probable", [k["p01"], k["p02"], k["p03"]], k["p02"]),
    )
    g2 = groups[1].group_id
    related = (
        h.related(k["r01"].record_id, k["a01"].record_id, RelatedKind.PREPRINT_OF),
        h.related(k["a01"].record_id, k["a02"].record_id, RelatedKind.ERRATUM),
        h.related(k["i01"].record_id, f"group:{g2}", RelatedKind.OTHER_VERSION),
    )
    issues = (
        h.issue("CP-STYLE-001", k["a01"]),
        h.issue("CP-STYLE-001", k["x01"]),
        h.issue("CP-STYLE-001", k["x02"]),
        h.issue("CP-STYLE-001", k["x02"], discriminator="second", suppressed=True),
        h.issue("CP-STYLE-001", k["o01"], baseline=BaselineState.ABSENT),
        h.issue("CP-STYLE-002", k["p02"]),
        h.issue("CP-STYLE-006", None),
        h.issue("CP-STYLE-004", None),
        h.issue("CP-SYN-004", k["x03"], category=RuleCategory.SYNTAX),
    )
    applicability = (
        h.applicability("CP-STYLE-001", not_evaluable=2, passed=25, findings=3),
        h.applicability("CP-STYLE-002", passed=8, findings=1),
        h.applicability("CP-STYLE-004", passed=1),
        h.applicability("CP-STYLE-006", findings=1),
        h.applicability("CP-SYN-004", na=3, passed=23, findings=4),
    )
    result = AnalysisResult.canonical(
        records=recs,
        citations=citations,
        verifications=verifications,
        duplicate_groups=groups,
        related_links=related,
        issues=issues,
        rule_applicability=applicability,
        renders=(h.render_result(),),
    )
    return result, k
