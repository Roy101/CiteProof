kind: server_error_then_ok
expect: unavailable
reason: server_error
synthetic: true
recorded: 2026-12-11
source: synthetic, derived from case found

Sequence 503 then 200: one request sees the 503 (the transport, not the provider, retries).
