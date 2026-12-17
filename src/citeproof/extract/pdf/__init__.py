"""Rule-based PDF pipeline (research note 08 section 5): chars -> words -> layout -> lines ->
sections -> entries -> fields -> citations.

The entry point is ``extract.pdf.selfcheck.extract_pdf``. Imports follow the layering rules in
tests/test_architecture.py.
"""
