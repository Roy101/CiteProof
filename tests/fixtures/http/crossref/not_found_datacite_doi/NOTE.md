kind: routing_404
expect: not_found
not_found_rule: crossref.404_text_plain@1
call: lookup_by_id
synthetic: false
recorded: 2026-12-12
source: live 2026-12-12 via scripts/record_fixtures.py (CiteProof/0.1 (+https://github.com/citeproof/citeproof))

A DataCite (arXiv) DOI: Crossref answers the same 404. NOT_FOUND for Crossref only, a routing fact (VERIFICATION_PROTOCOL.md section 6); the pipeline never routes this DOI to Crossref.
