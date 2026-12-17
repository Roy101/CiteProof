"""Scoring of benchmark runs (EVALUATION.md section 6).

Each module scores one family of metrics from the run *projections* written by
:mod:`citeproof_bench.runner` (compact, canonical extracts of CiteProof's JSON reports) and the
gold files:

* :mod:`~citeproof_bench.score.common`: metric rows, normalization, gold loading, the run
  projection and the alignment of PDF-track records to gold entries;
* :mod:`~citeproof_bench.score.identity`: identity resolution (P, R, F1, F0.5);
* :mod:`~citeproof_bench.score.verdict`: verdict grading, FAR, FIER, FVR, unsafe verdicts,
  operating points and the unresolved rate;
* :mod:`~citeproof_bench.score.fabricated`: fabricated-reference detection;
* :mod:`~citeproof_bench.score.correction`: field correction accuracy and entry integrity;
* :mod:`~citeproof_bench.score.style`, :mod:`~citeproof_bench.score.consistency`,
  :mod:`~citeproof_bench.score.duplicates`: issue-level and pair-level detection;
* :mod:`~citeproof_bench.score.requests`, :mod:`~citeproof_bench.score.privacy`,
  :mod:`~citeproof_bench.score.repro`: requests, the privacy audit and reproducibility;
* :mod:`~citeproof_bench.score.external`: the Badalova & Mayr comparison;
* :mod:`~citeproof_bench.score.extraction`: PDF extraction (suite E).
"""
