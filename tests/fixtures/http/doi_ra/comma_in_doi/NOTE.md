kind: comma_in_doi
expect: not_found,found
not_found_rule: doi_ra.does_not_exist@1
synthetic: false
recorded: 2026-12-12
source: live 2026-12-12 via scripts/record_fixtures.py (CiteProof/0.1 (+https://github.com/citeproof/citeproof))

A comma inside a DOI is sent as %2C and cannot split the list; doi.org echoes it decoded.
