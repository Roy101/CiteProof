"""Reference grammars (pure, shared): authors FSM, numeric and author-year grammars, style
detection, and the uncertainty reason-code registry.

Used by :mod:`citeproof.extract.pdf` (PDF references) and :mod:`citeproof.formats.bbl`
(hand-written ``thebibliography`` / ``\\bibitem`` text). Input: text plus a span map back to
the source; output: fields with (value, text span, rule id, confidence).
"""
