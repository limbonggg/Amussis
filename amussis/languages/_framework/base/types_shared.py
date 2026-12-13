"""Shared dataclasses and typed records for language framework configs."""

from __future__ import annotations

from amussis.base.enums import Confidence

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NotRequired, Protocol, TypedDict

from amussis.engine.contracts.coverage_types import (
    CoverageStatus,
    DetectorCoverageRecord,
    ScanCoverageRecord,
)

PHASE_FAILURE_REASON = "phase_error"


class DetectorEntry(TypedDict):
    """Shared normalized detector-entry shape across framework boundaries."""

    file: str
    tier: int
    confidence: Confidence
    summary: str
    line: NotRequired[int]
    detail: NotRequired[dict[str, Any]]
    name: NotRequired[str]


@dataclass(frozen=True)
class DetectorCoverageStatus:
    """Coverage-confidence metadata for a detector in the current scan.

    Input shape accepted by the shared recorder; it is normalized onto the
    canonical :class:`DetectorCoverageRecord` shape before the write.
    """

    detector: str
    status: CoverageStatus
    confidence: float = 1.0
    summary: str = ""
    impact: str = ""
    remediation: str = ""
    tool: str = ""
    reason: str = ""


@dataclass(frozen=True)
class LangSecurityResult:
    """Normalized return shape for language-specific security hooks."""

    entries: list[DetectorEntry]
    files_scanned: int
    coverage: DetectorCoverageStatus | None = None


@dataclass
class FixResult:
    """Return type for fixer wrappers that need to carry metadata."""

    entries: list[dict]
    skip_reasons: dict[str, int] = field(default_factory=dict)


class Fixer(Protocol):
    """Callable contract every auto-fixer implements.

    ``path`` is the scan root when the fixer needs it (tool-backed fixers run
    their external tool there); entry-driven fixers ignore it.
    """

    def __call__(
        self,
        entries: list[dict],
        *,
        dry_run: bool,
        path: Path | None = None,
    ) -> FixResult: ...


@dataclass
class FixerConfig:
    """Configuration for an auto-fixer."""

    label: str
    detect: Callable[[Path], list[dict]]
    fix: Fixer
    detector: str
    verb: str = "Fixed"
    dry_verb: str = "Would fix"
    # May return an unmatched-symbol count for post-save reporting;
    # hooks that only mutate state return None.
    post_fix: Callable[..., int | None] | None = None


@dataclass
class BoundaryRule:
    """A coupling boundary: `protected` dir should not be imported from `forbidden_from`."""

    protected: str
    forbidden_from: str
    label: str


@dataclass(frozen=True)
class LangValueSpec:
    """Typed language option/setting schema entry."""

    type: type
    default: object
    description: str = ""


__all__ = [
    "BoundaryRule",
    "CoverageStatus",
    "DetectorEntry",
    "DetectorCoverageRecord",
    "DetectorCoverageStatus",
    "Fixer",
    "FixerConfig",
    "FixResult",
    "LangSecurityResult",
    "LangValueSpec",
    "PHASE_FAILURE_REASON",
    "ScanCoverageRecord",
]
