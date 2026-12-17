"""Write the release copy of ``compose.yaml``: the published image instead of a local build.

The ``compose.yaml`` of the repository builds the image from the checkout. The copy attached to
a release uses the image published for that release, so that it works on its own in an empty
folder (``docker compose up``)::

    python docker/release_compose.py ghcr.io/owner/citeproof:1.0.0 compose.yaml release/compose.yaml

Image references are written in lower case (registries require it). Every change must apply
exactly once; otherwise the script stops, so a changed ``compose.yaml`` is noticed.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path

LOCAL_IMAGE_LINE = "    image: ${CITEPROOF_IMAGE:-citeproof:local}\n"
BUILD_BLOCK = "    build:\n      context: .\n"
LOCAL_HEADER = (
    "# Set CITEPROOF_IMAGE to use a published image instead of building from this folder, e.g.\n"
    "#   CITEPROOF_IMAGE=ghcr.io/OWNER/citeproof:latest docker compose up --no-build\n"
)
_IMAGE_RE = re.compile(
    r"[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]+)?"  # registry host and optional port
    r"(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)+"  # one or more path components
    r":\w[\w.-]{0,127}"  # tag
)


class ComposeError(ValueError):
    """The repository's compose file does not have the expected shape."""


def _replace_once(text: str, old: str, new: str) -> str:
    count = text.count(old)
    if count != 1:
        raise ComposeError(f"expected exactly one {old.strip()!r} in compose.yaml, found {count}")
    return text.replace(old, new)


def release_compose(text: str, image: str) -> str:
    """``text`` (the repository's compose file) rewritten to run the published ``image``."""
    ref = image.strip().lower()
    if not _IMAGE_RE.fullmatch(ref):
        raise ComposeError(f"not an image reference with a registry, a name and a tag: {image!r}")
    text = _replace_once(text, LOCAL_IMAGE_LINE, f"    image: ${{CITEPROOF_IMAGE:-{ref}}}\n")
    text = _replace_once(text, BUILD_BLOCK, "")
    text = _replace_once(
        text,
        LOCAL_HEADER,
        f"# This file runs the published image {ref}.\n# Set CITEPROOF_IMAGE to run another one.\n",
    )
    return text


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        print("usage: release_compose.py IMAGE SOURCE TARGET", file=sys.stderr)
        return 2
    image, source, target = args
    text = Path(source).read_text(encoding="utf-8")
    try:
        out = release_compose(text, image)
    except ComposeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    Path(target).write_bytes(out.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
