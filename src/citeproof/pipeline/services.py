"""Application services: the ONLY entry points that ``cli``, ``api`` and ``web`` call.

Keeping one facade prevents the REST API and the web views from drifting apart and stops
delivery code from reaching into adapters. Each service is a Protocol here; the
implementations live next to the orchestrator and receive stores/transports by injection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from citeproof.config.models import RunOptions
from citeproof.model.correction import Correction
from citeproof.model.issue import Issue, SuppressionRecord
from citeproof.model.manifest import Report, RunManifest

if TYPE_CHECKING:
    from citeproof.pipeline.service_impl import LocalServices

__all__ = ["ApprovalService", "ProjectService", "RunQueryService", "SuppressionService", "open_services"]


class ProjectService(Protocol):
    def add_inputs(self, project_id: str, paths: tuple[str, ...]) -> tuple[str, ...]: ...

    def start_run(self, project_id: str, options: RunOptions) -> str: ...


class RunQueryService(Protocol):
    def manifest(self, run_id: str) -> RunManifest: ...

    def report(self, run_id: str) -> Report: ...

    def issues(
        self, run_id: str, *, severity: str | None = None, rule: str | None = None
    ) -> tuple[Issue, ...]: ...


class ApprovalService(Protocol):
    def corrections(self, run_id: str) -> tuple[Correction, ...]: ...

    def decide(self, correction_id: str, state: str, note: str) -> None: ...


class SuppressionService(Protocol):
    def list(self, project_id: str) -> tuple[SuppressionRecord, ...]: ...

    def add(self, project_id: str, record: SuppressionRecord) -> None: ...

    def remove(self, project_id: str, rule_id: str, identity: str) -> None: ...


def open_services(**kwargs: Any) -> LocalServices:
    """The local implementations of the four services (``pipeline.service_impl.LocalServices``).

    Keyword arguments are those of :meth:`LocalServices.open` (``roots``, ``workspace``,
    ``env``). Errors about unknown projects, runs, corrections or suppressions carry the code
    ``not_found`` (a :class:`~citeproof.errors.UsageError`).
    """
    from citeproof.pipeline.service_impl import LocalServices

    return LocalServices.open(**kwargs)
