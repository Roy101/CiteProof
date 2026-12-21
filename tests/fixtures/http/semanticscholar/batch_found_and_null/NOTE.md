kind: batch
expect: found,not_found,found
not_found_rule: semanticscholar.404_paper@1
call: lookup_batch
synthetic: false
recorded: 2026-12-12
source: live 2026-12-12 via scripts/record_fixtures.py (CiteProof/0.1 (+https://github.com/citeproof/citeproof))

POST /paper/batch: an array aligned with the sorted ids, null for 10.1038/nature14539 (a real S2 coverage gap, see docs/research/03). The null is never NOT_FOUND by itself: the id is re-tried singly, and that singleton 404 is the documented NOT_FOUND.
