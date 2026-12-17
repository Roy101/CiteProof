"""The rendering engine port and the value types shared by every style engine.

* :class:`ResolvedStyle` is a style file that :mod:`citeproof.render.styles` located and
  hashed: a ``.bst`` from the TeX installation (``kpsewhich``), a CSL style from the vendored,
  pinned snapshot in ``citeproof/data/csl``, or a user / plugin file. ``data`` holds the exact
  bytes the engine must use; engines write them into their work directory under a fixed name
  and never read the original location again, so the hash in ``ref.sha256`` always describes
  what was rendered.
* :class:`StyleUnavailable` is the result of a resolution that failed (style not installed,
  ``kpsewhich`` missing, vendored file altered, unknown locale). It turns into a
  ``RenderStatus.UNAVAILABLE`` :class:`~citeproof.model.render.RenderResult` with a reason; a
  missing style is never replaced by another one.
* :class:`RenderEngine` is the protocol implemented by the bibtex, pandoc and citeproc-py
  engines: ``probe()`` reports availability (name and version), ``render()`` turns a
  :class:`RenderRequest` into a ``RenderResult`` with evidence, and ``suppressed_categories()``
  declares the style-finding categories the engine cannot check reliably (known engine gaps).
  Each engine renders exactly one :class:`~citeproof.model.enums.StyleKind`;
  :func:`check_style_kind` refuses a CSL style for a ``.bst`` engine and the reverse, so a CSL
  rendering can never be presented as ``.bst`` output.

Reasons are fixed, deterministic sentences (no paths, no engine output), because
``RenderResult.reason`` is part of the hashed result.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from citeproof.model.document import StyleRef
from citeproof.model.enums import RenderStatus, StyleKind
from citeproof.model.evidence import EngineInfo
from citeproof.model.record import BibRecord
from citeproof.model.render import RenderResult

__all__ = [
    "EngineStatus",
    "RenderEngine",
    "RenderRequest",
    "ResolvedLocale",
    "ResolvedStyle",
    "StyleUnavailable",
    "check_style_kind",
    "unavailable_result",
]


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True, slots=True)
class ResolvedLocale:
    """A CSL locale file from the pinned snapshot.

    ``requested`` is the tag that was asked for (``"de"``, ``"de-LU"``), ``tag`` the locale
    actually used (``"de-DE"``); they differ when the CSL primary-dialect fallback applied.
    """

    tag: str
    requested: str
    data: bytes = field(repr=False)
    sha256: str
    source: str

    def __post_init__(self) -> None:
        if not _is_sha256(self.sha256):
            raise ValueError("ResolvedLocale.sha256 must be a lower-case SHA-256 hex digest")
        if hashlib.sha256(self.data).hexdigest() != self.sha256:
            raise ValueError("ResolvedLocale.data does not match its sha256")

    @property
    def file_name(self) -> str:
        return f"locales-{self.tag}.xml"


@dataclass(frozen=True, slots=True)
class ResolvedStyle:
    """A located, hashed style ready for an engine.

    * ``ref``: the :class:`StyleRef` recorded in results and ``RunManifest.style``;
      ``ref.sha256`` is the hash of the file that was named (the user file itself for a
      dependent CSL style).
    * ``data``: the bytes the engine renders with. For a dependent CSL style these are the
      bytes of its independent parent, whose reference is ``parent``.
    * ``requested``: the name as given (``"vancouver"`` when ``renamed-styles.json`` mapped
      it to ``nlm-citation-sequence``).
    * ``location``: where the file came from (TeX tree path, packaged data name, project
      relative path or plugin name). Display and evidence detail only; never hashed.
    * ``locale``: CSL styles only; the pinned locale to render with.
    """

    ref: StyleRef
    data: bytes = field(repr=False)
    requested: str
    location: str
    title: str | None = None
    license: str | None = None
    default_locale: str | None = None
    locale: ResolvedLocale | None = None
    parent: StyleRef | None = None

    def __post_init__(self) -> None:
        if self.ref.sha256 is None:
            raise ValueError("a resolved style records its sha256")
        if self.ref.kind is StyleKind.BST and (self.locale is not None or self.parent is not None):
            raise ValueError(".bst styles have no CSL locale or parent")
        if self.ref.kind is StyleKind.CSL and self.locale is None:
            raise ValueError("a resolved CSL style carries its pinned locale")
        if self.parent is not None and (self.parent.sha256 is None or self.parent.kind is not StyleKind.CSL):
            raise ValueError("the parent of a dependent CSL style is a resolved CSL style")
        if hashlib.sha256(self.data).hexdigest() != self.render_sha256:
            raise ValueError("ResolvedStyle.data does not match the recorded sha256")

    @property
    def kind(self) -> StyleKind:
        return self.ref.kind

    @property
    def render_sha256(self) -> str:
        """SHA-256 of ``data`` (the parent's hash for a dependent CSL style)."""
        if self.parent is not None and self.parent.sha256 is not None:
            return self.parent.sha256
        sha = self.ref.sha256
        assert sha is not None  # guaranteed by __post_init__
        return sha

    def detail(self) -> dict[str, str]:
        """Style and locale identity for ``EngineInfo.detail`` / RENDER evidence (sorted keys)."""
        out: dict[str, str] = {
            "style": self.ref.name,
            "style_kind": self.ref.kind.value,
            "style_sha256": str(self.ref.sha256),
            "style_source": self.ref.source,
        }
        if self.parent is not None:
            out["style_parent"] = self.parent.name
            out["style_parent_sha256"] = self.render_sha256
        if self.locale is not None:
            out["locale"] = self.locale.tag
            out["locale_sha256"] = self.locale.sha256
            out["locale_source"] = self.locale.source
        return dict(sorted(out.items()))


@dataclass(frozen=True, slots=True)
class StyleUnavailable:
    """A style that could not be resolved; ``ref.sha256`` is ``None``."""

    ref: StyleRef
    reason: str

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("an unavailable style carries a reason")

    def to_result(self) -> RenderResult:
        return unavailable_result(self.ref, self.reason)


def unavailable_result(style: StyleRef, reason: str) -> RenderResult:
    """The ``unavailable`` render result: a reason, no engine, no output."""
    return RenderResult(style=style, status=RenderStatus.UNAVAILABLE, reason=reason)


@dataclass(frozen=True, slots=True)
class EngineStatus:
    """Outcome of :meth:`RenderEngine.probe`.

    Available engines report their :class:`EngineInfo` (name, version, executable hash,
    isolation); unavailable ones report a reason and may still name the engine.
    """

    name: str
    available: bool
    engine: EngineInfo | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.available and self.engine is None:
            raise ValueError("an available engine reports its EngineInfo")
        if not self.available and not self.reason:
            raise ValueError("an unavailable engine reports a reason")


@dataclass(frozen=True, slots=True)
class RenderRequest:
    """Everything an engine needs for one rendering.

    ``cite_keys`` is the citation order (``\\citation`` order for bibtex, item order for CSL);
    every key must belong to one of ``records``. ``options`` holds engine options that change
    the output (they enter ``RenderRun.options_sha256``).
    """

    records: tuple[BibRecord, ...]
    style: ResolvedStyle
    cite_keys: tuple[str, ...]
    options: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        keys = {r.key for r in self.records if r.key is not None}
        missing = sorted(k for k in self.cite_keys if k not in keys)
        if missing:
            raise ValueError(f"cite keys without a record: {', '.join(missing)}")
        if len(set(self.cite_keys)) != len(self.cite_keys):
            raise ValueError("cite keys must be unique")


@runtime_checkable
class RenderEngine(Protocol):
    """A style engine (bibtex in the sandbox, pandoc, citeproc-py)."""

    @property
    def name(self) -> str:
        """Engine family recorded in evidence (``"bibtex"``, ``"pandoc"``, ``"citeproc_py"``)."""
        ...

    @property
    def style_kind(self) -> StyleKind:
        """The only style kind this engine renders."""
        ...

    def probe(self) -> EngineStatus:
        """Availability, name and version; never raises for a missing engine."""
        ...

    def render(self, request: RenderRequest) -> RenderResult:
        """Render ``request``; a missing engine gives ``RenderStatus.UNAVAILABLE``."""
        ...

    def suppressed_categories(self) -> tuple[str, ...]:
        """Sorted style-finding categories not checked because of known engine gaps."""
        ...


def check_style_kind(engine: RenderEngine, style: ResolvedStyle) -> None:
    """Refuse to render a style with an engine of the other kind (CSL vs ``.bst``)."""
    if engine.style_kind is not style.kind:
        raise ValueError(
            f"engine {engine.name!r} renders {engine.style_kind.value} styles, "
            f"not the {style.kind.value} style {style.ref.name!r}"
        )
