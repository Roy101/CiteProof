kind: batch_drift
expect: unavailable,unavailable,unavailable
reason: unexpected_response,unexpected_response,unexpected_response
call: lookup_batch
synthetic: true
recorded: 2026-12-12
source: synthetic, derived from case batch_found_and_null

A batch array that is not aligned with the ids (2 entries for 3 ids): every id is UNAVAILABLE(unexpected_response); nothing is re-tried singly.
