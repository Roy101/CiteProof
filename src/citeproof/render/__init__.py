"""Style rendering engines (layer L3): official .bst through real bibtex in the sandbox; CSL
through pandoc (preferred) or citeproc-py (fallback). Missing engine =>
RenderStatus.UNAVAILABLE, never substituted.

Modules: ``base`` (engine protocol), ``styles`` (style resolution), ``bibtex``, ``pandoc`` and
``citeproc_py``. Imports follow the layering rules in tests/test_architecture.py.
"""
