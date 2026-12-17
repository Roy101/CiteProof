"""Entry script of the standalone CiteProof program.

With no arguments (a double-click) it starts the local web UI and opens it in the browser;
with arguments it is the ``citeproof`` command line. See :mod:`citeproof.cli.launcher`.
"""

import multiprocessing
import sys

from citeproof.cli.launcher import frozen_main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(frozen_main())
