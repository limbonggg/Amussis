"""Callback protocols for Rust cargo and rustdoc tool runs."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    ToolRunResult,
)


class _MetadataRunner(Protocol):
    def __call__(
        self,
        scan_path: Path,
        *,
        run_subprocess: SubprocessRun | None = None,
        timeout_seconds: float = 120,
    ) -> tuple[ToolRunResult | None, list[str], list[str], dict[str, str]]: ...


class _CargoRunner(Protocol):
    def __call__(
        self,
        command: str,
        scan_path: Path,
        parser: Callable[[str, Path], Any],
        *,
        run_subprocess: SubprocessRun | None = None,
        timeout_seconds: float | None = None,
        env_overlay: dict[str, str] | None = None,
    ) -> ToolRunResult: ...


class _ConsolidatedRunner(Protocol):
    def __call__(
        self,
        scan_path: Path,
        id_to_name: dict[str, str],
        *,
        timeout_seconds: float,
        run_subprocess: SubprocessRun | None = None,
    ) -> ToolRunResult: ...


class _PerPackageRunner(Protocol):
    def __call__(
        self,
        scan_path: Path,
        packages: list[str],
        *,
        deadline: float,
        budget: float,
        tool_timeout: float,
        run_subprocess: SubprocessRun | None = None,
    ) -> ToolRunResult: ...
