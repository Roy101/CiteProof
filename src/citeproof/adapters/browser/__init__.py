"""Adapters of the browser edition (CiteProof running on Pyodide/WebAssembly in a Web Worker).

* :mod:`citeproof.adapters.browser.fetch`: :class:`~citeproof.adapters.browser.fetch.FetchTransport`,
  the network transport over the browser's own HTTP stack (synchronous ``XMLHttpRequest``,
  allowed in a worker). The privacy guard, the rate limits, the retries, the cache and the
  recorder wrap it exactly as they wrap the httpx transport of the native editions.
* :mod:`citeproof.adapters.browser.storage`: :class:`~citeproof.adapters.browser.storage.BrowserStore`,
  the user store (cache, evidence, snapshots) as an in-memory SQLite database whose image the
  page keeps in the browser's IndexedDB between visits.

Nothing here imports the Pyodide modules (``js``, ``pyodide``) at import time, so the package
imports and is tested on every platform; the JavaScript side is injected.
"""
