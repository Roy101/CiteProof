kind: batch_absence
expect: found,found,unavailable
reason: unexpected_response
synthetic: true
recorded: 2026-12-12
source: synthetic, derived from case mixed_batch

A well-formed answer that omits one sent DOI. doi.org answers every DOI it is sent (a nonexistent one with status 'DOI does not exist'), so the omitted DOI is UNAVAILABLE(unexpected_response), never NOT_FOUND.
