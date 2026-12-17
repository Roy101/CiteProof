"""Style rendering results and rendered-vs-extracted comparison."""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import VOLATILE, CPModel, Score
from citeproof.model.document import StyleRef
from citeproof.model.enums import RenderStatus
from citeproof.model.evidence import EngineInfo, EvidenceRef

__all__ = ["EngineFinding", "RenderResult", "RenderedEntry", "StyleComparison", "TokenOp"]


class EngineFinding(CPModel):
    """A parsed engine message (.blg warning/error, pandoc warning): hashed, deterministic.

    ``code`` is a fixed id from the engine-message parser (e.g. 'bibtex.warning.empty_field');
    raw engine text is kept only in the VOLATILE ``RenderResult.engine_messages``.
    """

    code: str = Field(pattern=r"^[a-z][a-z0-9_.]*$")
    key: str | None = None
    field: str | None = None
    line: int | None = Field(default=None, ge=1)


class RenderedEntry(CPModel):
    key: str
    label: str | None = None
    latex: str | None = Field(default=None, description="Engine output (bbl item / CSL markup) verbatim.")
    text: str | None = Field(
        default=None, description="Plain text after deterministic LaTeX->Unicode conversion."
    )
    unknown_macros: tuple[str, ...] = ()


class RenderResult(CPModel):
    style: StyleRef
    status: RenderStatus
    engine: EngineInfo | None = Field(default=None, description="None only when status is 'unavailable'.")
    reason: str | None = Field(
        default=None, description="Required for 'unavailable'/'error'/'timeout'/'resource_limit'."
    )
    entries: tuple[RenderedEntry, ...] = ()
    findings: tuple[EngineFinding, ...] = Field(
        default=(), description="Parsed engine messages, sorted; these feed rules and the hash."
    )
    engine_messages: tuple[str, ...] = Field(
        default=(),
        json_schema_extra=VOLATILE,
        description="Raw .blg/stderr lines, work dir replaced by '/work', timings stripped. Display only.",
    )
    suppressed_categories: tuple[str, ...] = Field(
        default=(), description="Style-finding categories not checked due to known engine gaps (citeproc-py)."
    )
    evidence: EvidenceRef | None = None

    @model_validator(mode="after")
    def _never_fake(self) -> RenderResult:
        if self.status is RenderStatus.UNAVAILABLE and (self.entries or not self.reason):
            raise ValueError("'unavailable' renders carry a reason and no output")
        if self.status is not RenderStatus.UNAVAILABLE and (self.engine is None or self.evidence is None):
            raise ValueError("every produced rendering records its engine and evidence")
        if self.status in (RenderStatus.TIMEOUT, RenderStatus.RESOURCE_LIMIT) and self.entries:
            raise ValueError("output of killed engine runs is discarded")
        return self


class TokenOp(CPModel):
    op: str = Field(pattern=r"^(equal|replace|insert|delete)$")
    expected: str
    actual: str


class StyleComparison(CPModel):
    """Rendered (expected, from a .bib record) vs extracted (actual, from the PDF/.bbl) text.

    The two sides are different records; the :class:`~citeproof.model.links.RecordLink`
    that aligned them is named by ``link_method``.
    """

    expected_record_id: str
    actual_record_id: str
    key: str | None
    link_method: str = Field(pattern=r"^(key|hyperref_anchor|label|order|metadata)$")
    style: StyleRef
    level: str = Field(pattern=r"^(strict|loose)$")
    expected: str
    actual: str
    token_ratio: Score
    ops: tuple[TokenOp, ...] = ()
