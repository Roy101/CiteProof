"""The names of the verdicts shown to people, the same on every page and in every export."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from citeproof.model.enums import Verdict

__all__ = ["VERDICT_LABEL"]

VERDICT_LABEL: Final[Mapping[Verdict, str]] = {
    Verdict.LIKELY_FABRICATED: "Likely fabricated",
    Verdict.ID_POINTS_ELSEWHERE: "Identifier points elsewhere",
    Verdict.IDENTIFIER_CONFLICT: "Identifier conflict",
    Verdict.HYBRID_SUSPECTED: "Hybrid suspected",
    Verdict.AMBIGUOUS: "Ambiguous",
    Verdict.METADATA_MISMATCH: "Metadata mismatch",
    Verdict.VERIFIED_WITH_CORRECTIONS: "Verified with corrections",
    Verdict.VERIFIED: "Verified",
    Verdict.UNVERIFIED: "Unverified",
    Verdict.UNRESOLVED: "Unresolved",
    Verdict.NOT_CHECKED: "Not checked",
}
