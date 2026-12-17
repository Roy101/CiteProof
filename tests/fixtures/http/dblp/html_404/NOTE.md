kind: html_404
expect: unavailable
reason: unexpected_response
synthetic: true
recorded: 2026-12-12
source: synthetic, derived from case not_found

A 404 that is not DBLP's own 'dblp: error 404' page: the generic Apache error page of the front-end server (same format as the recorded 503 page, Apache/2.4.52, observed live). It mentions dblp.org only in its server signature, so it is UNAVAILABLE(unexpected_response), never a documented absence.
