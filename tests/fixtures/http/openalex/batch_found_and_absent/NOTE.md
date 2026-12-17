kind: batch_found_and_absent
expect: found,not_found
not_found_rule: openalex.404_singleton@1
call: lookup_batch
synthetic: false
recorded: 2026-12-12
source: live 2026-12-12 via scripts/record_fixtures.py (CiteProof/0.1 (+https://github.com/citeproof/citeproof))

filter=doi:a|b batch: the unregistered DOI is simply absent from the answer, which is never NOT_FOUND; the provider re-tries it singly and the singleton 404 decides.
