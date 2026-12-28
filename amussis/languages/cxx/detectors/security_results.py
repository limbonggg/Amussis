"""Normalized C/C++ security-tool results, merging, and deadline breaks.

Split out of :mod:`security_tools` so that module stays under the
size convention; ``security_tools`` re-exports these names for its
existing callers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from amussis.base.runtime_state import current_runtime_context

ToolState = Literal[
    "ok",
    "empty",
    "missing_tool",
    "timeout",
    "error",
    "parse_error",
]


@dataclass(frozen=True)
class CxxToolScanResult:
    """Normalized execution result for one C/C++ security tool."""

    tool: str
    state: ToolState
    entries: list[dict]
    detail: str = ""
    covered_files: tuple[str, ...] = ()

    def is_success(self) -> bool:
        return self.state in {"ok", "empty"}


def _scan_deadline_exhausted() -> bool:
    """True when the ambient scan child-process deadline has run out."""
    remaining = current_runtime_context().remaining_child_process_seconds()
    return remaining is not None and remaining <= 0


def _scan_deadline_result(tool: str) -> CxxToolScanResult:
    """The single timeout result recording batches skipped by the deadline."""
    return CxxToolScanResult(
        tool=tool,
        state="timeout",
        entries=[],
        detail=f"scan child-process deadline exhausted before {tool}",
        covered_files=(),
    )


def _is_deadline_failure(result: CxxToolScanResult) -> bool:
    return (
        result.state == "timeout"
        and result.detail.startswith("scan child-process deadline exhausted")
    )


def _deadline_failure(
    failed: list[CxxToolScanResult],
) -> CxxToolScanResult | None:
    # A deadline-stopped remainder is the failure that stopped the
    # scan: it takes precedence so reduced coverage reasons as
    # timeout (exactly once, from this one merged result).
    return next((result for result in failed if _is_deadline_failure(result)), None)


def _first_failure(
    failed: list[CxxToolScanResult],
    deadline_failure: CxxToolScanResult | None,
    fallback: CxxToolScanResult,
) -> CxxToolScanResult:
    if deadline_failure is not None:
        return deadline_failure
    return next((result for result in failed if result.detail), fallback)


def _merge_tool_scan_results(tool: str, results: list[CxxToolScanResult]) -> CxxToolScanResult:
    successful = [result for result in results if result.is_success()]
    failed = [result for result in results if not result.is_success()]
    deadline_failure = _deadline_failure(failed)
    if successful:
        entries = [entry for result in successful for entry in result.entries]
        covered_files = tuple(
            filepath for result in successful for filepath in result.covered_files
        )
        if failed:
            first_failure = _first_failure(failed, deadline_failure, failed[0])
            return CxxToolScanResult(
                tool=tool,
                state=first_failure.state,
                entries=entries,
                detail=first_failure.detail,
                covered_files=covered_files,
            )
        return CxxToolScanResult(
            tool=tool,
            state="ok" if entries else "empty",
            entries=entries,
            detail="",
            covered_files=covered_files,
        )

    first_failure = _first_failure(failed, deadline_failure, results[0])
    return CxxToolScanResult(
        tool=tool,
        state=first_failure.state,
        entries=[],
        detail=first_failure.detail,
        covered_files=(),
    )
