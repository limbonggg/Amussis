"""Framework spec contracts (detection + scanners + tool integrations)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.state_io import Issue

FrameworkEvidence = dict[str, Any]


@dataclass(frozen=True)
class DetectionConfig:
    """Deterministic framework presence detection hints for an ecosystem."""

    dependencies: tuple[str, ...] = ()
    dev_dependencies: tuple[str, ...] = ()
    config_files: tuple[str, ...] = ()
    marker_files: tuple[str, ...] = ()
    marker_dirs: tuple[str, ...] = ()
    script_pattern: str | None = None

    marker_dirs_imply_presence: bool = False


@dataclass(frozen=True)
class ScannerRule:
    """A single scanner rule within a FrameworkSpec."""

    id: str
    requires: tuple[str, ...] = ()
    scan: Callable[[Path, LangRuntimeContract], tuple[list[dict[str, Any]], int]] | None = None
    issue_factory: Callable[[dict[str, Any]], Issue] | None = None
    log_message: Callable[[int], str] | None = None


@dataclass(frozen=True)
class ToolIntegration:
    """Framework tool integration (ToolSpec-like + phase semantics)."""

    id: str
    label: str
    cmd: str
    fmt: str
    tier: int
    slow: bool = False
    confidence: str = "medium"
    cmd_resolver: Callable[[Path], str | None] | None = None
    capabilities: tuple[str, ...] | None = None
    accepted_exit_codes: tuple[int, ...] = ()


@dataclass(frozen=True)
class FrameworkSpec:
    """A framework "horizontal layer" spec, analogous to tree-sitter specs."""

    id: str
    label: str
    ecosystem: str
    detection: DetectionConfig

    excludes: tuple[str, ...] = ()
    scanners: tuple[ScannerRule, ...] = ()
    tools: tuple[ToolIntegration, ...] = ()
    source_extensions: tuple[str, ...] = ()


@dataclass(frozen=True)
class EcosystemFrameworkDetection:
    """Framework presence detection result for a scan path within an ecosystem.

    ``manifest_error`` is set when a package.json exists but could not be
    read, parsed, or shaped as a manifest. In that case framework absence is
    not proven and framework phases must not report measured-zero coverage.
    """

    ecosystem: str
    package_root: Path
    package_json_relpath: str | None
    present: dict[str, FrameworkEvidence]
    manifest_error: str | None = None


__all__ = [
    "DetectionConfig",
    "EcosystemFrameworkDetection",
    "FrameworkEvidence",
    "FrameworkSpec",
    "ScannerRule",
    "ToolIntegration",
]
