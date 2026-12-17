"""The rendering engine port: value-type invariants, the unavailable result and the style-kind
guard that keeps CSL output from being presented as ``.bst`` output and the reverse.
"""

from __future__ import annotations

import hashlib

import pytest

from citeproof.model.document import StyleRef
from citeproof.model.enums import RenderStatus, StyleKind
from citeproof.model.evidence import EngineInfo
from citeproof.model.render import RenderResult
from citeproof.render.base import (
    EngineStatus,
    RenderEngine,
    RenderRequest,
    ResolvedLocale,
    ResolvedStyle,
    StyleUnavailable,
    check_style_kind,
    unavailable_result,
)
from citeproof.render.styles import StyleResolver
from tests.support.factories import make_bib_record

BST = b"ENTRY {} {} {}\n"
SHA = hashlib.sha256(BST).hexdigest()


def _bst_style() -> ResolvedStyle:
    ref = StyleRef(kind=StyleKind.BST, name="plain", sha256=SHA, source="kpsewhich")
    return ResolvedStyle(ref=ref, data=BST, requested="plain", location="/tex/plain.bst")


def _csl_style() -> ResolvedStyle:
    result = StyleResolver().resolve("csl:ieee")
    assert isinstance(result, ResolvedStyle)
    return result


class _Engine:
    def __init__(self, kind: StyleKind) -> None:
        self._kind = kind

    @property
    def name(self) -> str:
        return "fake"

    @property
    def style_kind(self) -> StyleKind:
        return self._kind

    def probe(self) -> EngineStatus:
        return EngineStatus(name="fake", available=False, reason="not installed")

    def render(self, request: RenderRequest) -> RenderResult:
        check_style_kind(self, request.style)
        return unavailable_result(request.style.ref, "not installed")

    def suppressed_categories(self) -> tuple[str, ...]:
        return ()


def test_engine_protocol_is_runtime_checkable() -> None:
    assert isinstance(_Engine(StyleKind.BST), RenderEngine)
    assert not isinstance(object(), RenderEngine)


def test_style_kind_guard_refuses_mixing_csl_and_bst() -> None:
    check_style_kind(_Engine(StyleKind.BST), _bst_style())
    check_style_kind(_Engine(StyleKind.CSL), _csl_style())
    with pytest.raises(ValueError, match="renders bst styles"):
        check_style_kind(_Engine(StyleKind.BST), _csl_style())
    with pytest.raises(ValueError, match="renders csl styles"):
        check_style_kind(_Engine(StyleKind.CSL), _bst_style())


def test_unavailable_result_has_a_reason_and_no_output() -> None:
    ref = StyleRef(kind=StyleKind.BST, name="IEEEtran", source="kpsewhich")
    out = unavailable_result(ref, "bibtex is not installed")
    assert out.status is RenderStatus.UNAVAILABLE and out.engine is None and out.entries == ()
    assert StyleUnavailable(ref, "x").to_result().reason == "x"
    with pytest.raises(ValueError):
        StyleUnavailable(ref, "")


def test_resolved_style_invariants() -> None:
    ref = StyleRef(kind=StyleKind.BST, name="plain", sha256=SHA, source="kpsewhich")
    with pytest.raises(ValueError, match="sha256"):
        ResolvedStyle(ref=ref.model_copy(update={"sha256": None}), data=BST, requested="p", location="x")
    with pytest.raises(ValueError, match="does not match"):
        ResolvedStyle(ref=ref, data=BST + b"x", requested="p", location="x")
    csl = _csl_style()
    with pytest.raises(ValueError, match="locale"):
        ResolvedStyle(ref=csl.ref, data=csl.data, requested="ieee", location="x")
    with pytest.raises(ValueError, match="no CSL locale"):
        ResolvedStyle(ref=ref, data=BST, requested="p", location="x", locale=csl.locale)
    with pytest.raises(ValueError, match="parent"):
        ResolvedStyle(
            ref=csl.ref,
            data=csl.data,
            requested="i",
            location="x",
            locale=csl.locale,
            parent=ref.model_copy(),
        )
    assert _bst_style().kind is StyleKind.BST and _bst_style().render_sha256 == SHA


def test_resolved_locale_checks_its_hash() -> None:
    with pytest.raises(ValueError):
        ResolvedLocale(tag="en-US", requested="en-US", data=b"x", sha256="0" * 64, source="s")
    with pytest.raises(ValueError):
        ResolvedLocale(tag="en-US", requested="en-US", data=b"x", sha256="nothex", source="s")


def test_engine_status_invariants() -> None:
    info = EngineInfo(name="bibtex", version="0.99e")
    assert EngineStatus(name="bibtex", available=True, engine=info).engine == info
    with pytest.raises(ValueError):
        EngineStatus(name="bibtex", available=True)
    with pytest.raises(ValueError):
        EngineStatus(name="bibtex", available=False)


def test_render_request_checks_cite_keys() -> None:
    records = (make_bib_record(0, key="a"), make_bib_record(1, key="b"))
    req = RenderRequest(records=records, style=_bst_style(), cite_keys=("b", "a"))
    assert req.cite_keys == ("b", "a") and dict(req.options) == {}
    with pytest.raises(ValueError, match="without a record"):
        RenderRequest(records=records, style=_bst_style(), cite_keys=("a", "zz"))
    with pytest.raises(ValueError, match="unique"):
        RenderRequest(records=records, style=_bst_style(), cite_keys=("a", "a"))
    out = _Engine(StyleKind.BST).render(req)
    assert out.status is RenderStatus.UNAVAILABLE
