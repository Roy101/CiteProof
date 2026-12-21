"""Error taxonomy (ARCHITECTURE.md section 16).

Exceptions are for conditions that stop an operation. Remote failures are NOT exceptions:
they become ``Outcome.UNAVAILABLE`` results. Each class has a stable ``code`` (shown to
users, used in API problem+json ``type``) and a CLI ``exit_code``.

CLI exit codes: 0 success / no gating findings; 1 gate failed (findings at/above the
threshold or regression); 2 usage or configuration error; 3 input error; 4 engine or
sandbox failure that the user asked to be fatal; 5 snapshot/replay error; 6 storage error;
70 internal error (bug, including determinism and privacy invariant violations).
"""

from __future__ import annotations

from typing import ClassVar, Final

__all__ = [
    "LEGACY_DOCUMENT_HINT",
    "CiteProofError",
    "ConfigError",
    "DeterminismViolation",
    "EngineUnavailableError",
    "ExtractionError",
    "GateFailed",
    "InputError",
    "IntegrityError",
    "InternalError",
    "ParseError",
    "PrivacyViolation",
    "RuleLoadError",
    "SandboxError",
    "SnapshotError",
    "SnapshotMissError",
    "StorageError",
    "UnsupportedFormatError",
    "UsageError",
]

#: What to do with a word-processor file that is not read (``.doc``, ``.rtf``, ``.pages``).
LEGACY_DOCUMENT_HINT: Final = "Save the file as .docx, or paste the reference list as text."


class CiteProofError(Exception):
    """Base class. ``hint`` optionally says what to do next; without it the command line shows
    a generic hint for the error class."""

    code: ClassVar[str] = "citeproof"
    exit_code: ClassVar[int] = 70

    def __init__(self, *args: object, hint: str | None = None) -> None:
        super().__init__(*args)
        self.hint = hint


class UsageError(CiteProofError):
    code = "usage"
    exit_code = 2


class ConfigError(CiteProofError):
    code = "config"
    exit_code = 2


class RuleLoadError(ConfigError):
    """Invalid rule YAML; message lines are 'file:line:col: path: message'."""

    code = "rules.load"


class InputError(CiteProofError):
    code = "input"
    exit_code = 3


class UnsupportedFormatError(InputError):
    code = "input.unsupported_format"


class ParseError(InputError):
    """Input cannot be parsed at all (partial failures are Diagnostics/Issues instead)."""

    code = "input.parse"


class ExtractionError(InputError):
    """PDF cannot be processed (encrypted, no text layer, corrupt xref beyond recovery)."""

    code = "input.extraction"


class SandboxError(CiteProofError):
    code = "sandbox"
    exit_code = 4


class EngineUnavailableError(SandboxError):
    """Raised only when the user demanded an engine (``--require-engine``); otherwise status 'unavailable'."""

    code = "engine.unavailable"


class SnapshotError(CiteProofError):
    code = "snapshot"
    exit_code = 5


class SnapshotMissError(SnapshotError):
    """Strict replay requested a fingerprint that the snapshot does not contain."""

    code = "snapshot.miss"


class IntegrityError(SnapshotError):
    """Content hash mismatch in an imported bundle or the evidence store."""

    code = "snapshot.integrity"


class StorageError(CiteProofError):
    code = "storage"
    exit_code = 6


class GateFailed(CiteProofError):
    """Findings at/above the configured severity threshold, or a regression vs. the baseline."""

    code = "gate.failed"
    exit_code = 1


class InternalError(CiteProofError):
    code = "internal"
    exit_code = 70


class PrivacyViolation(InternalError):
    """An attempt to send data outside the permitted outbound fields; always a bug."""

    code = "internal.privacy"


class DeterminismViolation(InternalError):
    """E.g. an unsorted collection reached a serializer, or a replay produced a different hash."""

    code = "internal.determinism"
