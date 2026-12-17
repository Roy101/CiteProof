"""The browser edition: CiteProof running entirely in the user's browser (Pyodide/WebAssembly).

:mod:`citeproof.browser.runner` is the entry point the page's Web Worker calls. It is a
delivery layer like the command line and the web UI: it prepares the run (inputs, project
folder, configuration, run options) the way ``citeproof check`` and ``citeproof verify`` do,
runs the same pipeline, and returns the same report files, so a run in the browser and the same
run on the command line give the same ``result_hash``.
"""
