"""Build-time metadata for CiteProof packages: the project URLs.

The URLs come from one setting, the public repository address. It is read, in this order,
from the ``CITEPROOF_REPOSITORY_URL`` environment variable (the release workflow sets it from
the GitHub repository it runs in) and from ``repository`` in ``[tool.citeproof.distribution]``
of ``pyproject.toml``. When neither is set the package simply has no project URLs; that is a
valid build. The value must be an ``https://`` URL without query or fragment; every other
link (source, issues, releases, changelog, documentation) is derived from it, so they can
never disagree.

The documentation link is the GitHub Pages site of a ``https://github.com/<owner>/<repo>``
repository (``https://<owner>.github.io/<repo>/``) unless ``documentation`` is set in the same
table, for example to a custom domain. ``homepage`` in the same table, when set, replaces the
repository as the home page link (the project's own website).
"""

from __future__ import annotations

import os
import re
import tomllib
from typing import Any

from hatchling.metadata.plugin.interface import MetadataHookInterface

ENV_VAR = "CITEPROOF_REPOSITORY_URL"

_URL = re.compile(r"^https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~%-]+)*/?$")
_GITHUB = re.compile(r"^https://github\.com/(?P<owner>[A-Za-z0-9-]+)/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?/?$")


def _clean(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a string")
    text = value.strip()
    if text and not _URL.fullmatch(text):
        raise ValueError(f"{what} must be an https:// URL without query or fragment, got {text!r}")
    return text.rstrip("/").removesuffix(".git")


def _page(url: str) -> str:
    """``url`` as a link: a folder address ends with ``/``; one that names a file
    (``.../quick-start.html``) is kept as it is."""
    last = url.split("://", 1)[-1].partition("/")[2].rsplit("/", 1)[-1]
    return url if "." in last else url + "/"


def project_urls(repository: str, documentation: str = "", homepage: str = "") -> dict[str, str]:
    """The ``[project.urls]`` table derived from the repository address (empty when unset)."""
    repo = _clean(repository, "repository")
    if not repo:
        return {}
    home = _clean(homepage, "homepage")
    docs = _clean(documentation, "documentation")
    if not docs:
        m = _GITHUB.fullmatch(repo)
        if m is not None:
            owner, name = m["owner"].lower(), m["repo"]
            pages = f"https://{owner}.github.io"
            docs = pages if name.lower() == f"{owner}.github.io" else f"{pages}/{name}"
    urls = {
        "Homepage": _page(home) if home else repo,
        "Source": repo,
        "Issues": f"{repo}/issues",
        "Releases": f"{repo}/releases",
        "Changelog": f"{repo}/blob/main/CHANGELOG.md",
    }
    if docs:
        urls["Documentation"] = _page(docs)
    return urls


def read_settings(root: str) -> dict[str, Any]:
    """``[tool.citeproof.distribution]`` of the ``pyproject.toml`` in ``root`` (empty if absent)."""
    with open(os.path.join(root, "pyproject.toml"), "rb") as fh:
        data = tomllib.load(fh)
    table = data.get("tool", {}).get("citeproof", {}).get("distribution", {})
    return table if isinstance(table, dict) else {}


class CustomMetadataHook(MetadataHookInterface):
    """Fills the dynamic ``urls`` field (see the module docstring)."""

    def update(self, metadata: dict[str, Any]) -> None:
        settings = read_settings(self.root)
        repository = os.environ.get(ENV_VAR, "") or str(settings.get("repository", ""))
        documentation = str(settings.get("documentation", ""))
        homepage = str(settings.get("homepage", ""))
        metadata["urls"] = project_urls(repository, documentation, homepage)
