"""Inputs of the running example of docs/STATISTICS.md section 4.1 (eight entries, ``paper.tex``,
one confirmed and one probable group, one related link)."""

from __future__ import annotations

from citeproof.model.enums import Outcome, RelatedKind, RetractionStatus, Verdict
from citeproof.model.manifest import AnalysisResult
from citeproof.model.person import Person
from citeproof.model.record import BibRecord
from tests.unit.stats import helpers as h

BIB = r"""
@inproceedings{vaswani17, author = {Vaswani, A. and Shazeer, N. and others}, title = {Attention Is All You Need}, booktitle = {Advances in Neural Information Processing Systems}, year = {2017}}
@inproceedings{vaswani17b, author = {Vaswani, Ashish and Shazeer, Noam}, title = {Attention is all you need}, booktitle = {NeurIPS}, year = {2017}}
@article{doe20, author = {Doe, J. and Smith, A.}, title = {Sparse Models}, journal = {J. Mach. Learn. Res.}, year = {2020}, doi = {10.5555/jmlr.1}}
@article{doe20x, author = {Doe, Jane and Smith, Alan}, title = {Sparse models}, journal = {Journal of Machine Learning Research}, year = {2020}, doi = {10.5555/jmlr.1}}
@misc{roe19, author = {Roe, R.}, title = {Patterns (preprint)}, eprinttype = {arXiv}, eprint = {1901.00001}, year = {2019}}
@article{roe21, author = {Roe, Richard and Poe, A.}, title = {Patterns}, journal = {IEEE Trans. Pattern Anal. Mach. Intell.}, year = {2021}, doi = {10.5555/tpami.2}}
@book{knuth84, author = {Knuth, Donald E.}, title = {The TeXbook}, publisher = {Addison-Wesley}, year = {1984}}
@article{smith, author = {Smith, A. and Doe}, title = {Untitled Work}, journal = {Nature}}
"""

MANUSCRIPT_AUTHORS: tuple[Person, ...] = (h.person("Doe", "Jane"), h.person("Roe", "Richard"))
STYLE_RULES = {
    "CP-STYLE-001": "entry",
    "CP-STYLE-002": "citation",
    "CP-STYLE-003": "entry",
    "CP-STYLE-004": "document",
    "CP-STYLE-005": "entry",
}


def build() -> tuple[AnalysisResult, dict[str, BibRecord]]:
    recs = h.records(BIB)
    k = h.by_key(recs)
    citations = (
        h.cite(0, [k["vaswani17"]]),
        h.cite(1, [k["vaswani17"], k["doe20"]]),
        h.cite(2, [k["vaswani17"]], command="citep"),
        h.cite(3, [k["vaswani17b"], k["roe19"]]),
        h.cite(4, [k["doe20"], k["roe21"]]),
        h.cite(5, [k["roe21"], k["knuth84"]]),
        h.cite(6, [k["smith"]], command="nocite"),
    )
    verdicts = {
        "vaswani17": Verdict.VERIFIED,
        "vaswani17b": Verdict.VERIFIED_WITH_CORRECTIONS,
        "doe20": Verdict.VERIFIED,
        "doe20x": Verdict.VERIFIED,
        "roe19": Verdict.VERIFIED,
        "roe21": Verdict.VERIFIED,
        "knuth84": Verdict.VERIFIED,
        "smith": Verdict.UNRESOLVED,
    }
    crossref = {"roe19": Outcome.NOT_FOUND, "smith": Outcome.UNAVAILABLE}
    verifications = [
        h.verification(
            k[key],
            verdict,
            rows=[h.coverage("crossref", crossref.get(key, Outcome.FOUND))],
            status=RetractionStatus.NOT_CHECKED if key == "smith" else RetractionStatus.NONE_FOUND,
        )
        for key, verdict in verdicts.items()
    ]
    groups = (
        h.group("confirmed", [k["doe20"], k["doe20x"]], k["doe20"]),
        h.group("probable", [k["vaswani17"], k["vaswani17b"]], k["vaswani17"]),
    )
    related = (h.related(k["roe19"].record_id, k["roe21"].record_id, RelatedKind.PREPRINT_OF),)
    issues = (
        h.issue("CP-STYLE-001", k["vaswani17b"]),
        h.issue("CP-STYLE-001", k["smith"]),
        h.issue("CP-STYLE-005", k["doe20"]),
        h.issue("CP-STYLE-005", k["doe20x"]),
        h.issue("CP-STYLE-005", k["roe21"]),
    )
    applicability = (
        h.applicability("CP-STYLE-001", not_evaluable=1, passed=5, findings=2),
        h.applicability("CP-STYLE-002", passed=6),
        h.applicability("CP-STYLE-003", passed=8),
        h.applicability("CP-STYLE-005", passed=5, findings=3),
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
