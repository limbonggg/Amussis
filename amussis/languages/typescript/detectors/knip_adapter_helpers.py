"""Coverage-status mapping kept beside :mod:`knip_adapter`.

Split out so the adapter module stays within its size ratchet.
"""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from amussis.languages.typescript.detectors.knip_adapter import KnipRunState

from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages._framework.generic_parts.tool_runner import (
    TOOL_OUTPUT_CAP_REMEDY,
)

_EXPORTS_IMPACT = (
    "Dead exports are missing from this scan, so an empty exports result does "
    "not mean the tree's exports are all used."
)


def _reduced_coverage(
    *,
    summary: str,
    confidence: float,
    remediation: str,
    tool: str,
    reason: str,
) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="exports",
        status="reduced",
        confidence=confidence,
        summary=summary,
        impact=_EXPORTS_IMPACT,
        remediation=remediation,
        tool=tool,
        reason=reason,
    )


def _describe_detail(detail: str) -> str:
    return f" ({detail})" if detail else ""


def _missing_tool_coverage(
    state: KnipRunState, detail: str, tool: str
) -> DetectorCoverageStatus:
    if state == "refused":
        return _reduced_coverage(
            summary=(
                "knip was not run in --untrusted-project mode because its "
                "required tool capabilities are not allowed — this tree's "
                "dead exports were not checked."
            ),
            confidence=0.6,
            remediation=detail,
            tool=tool,
            reason=TOOL_EXECUTION_REFUSED_KIND,
        )
    if state == "missing_tool":
        return _reduced_coverage(
            summary=(
                "knip is not installed — this tree's dead exports were not checked."
            ),
            confidence=0.6,
            remediation="Install knip: npm install --save-dev knip",
            tool=tool,
            reason="missing_dependency",
        )
    return _reduced_coverage(
        summary=(
            "`npx` is unavailable, so knip could not be launched and this "
            "tree's dead exports were not checked."
        ),
        confidence=0.6,
        remediation="Install Node.js (which provides npx), then rerun the scan.",
        tool=tool,
        reason="missing_dependency",
    )


def _failed_run_coverage(
    state: KnipRunState, detail: str, tool: str
) -> DetectorCoverageStatus:
    if state == "timeout":
        return _reduced_coverage(
            summary=(
                f"knip timed out — this tree's dead exports were not checked "
                f"this scan ({detail})."
            ),
            confidence=0.75,
            remediation=(
                "Run `npx knip` manually to see why it is slow, then rerun the scan."
            ),
            tool=tool,
            reason="timeout",
        )
    suffix = _describe_detail(detail)
    if state == "parse_error":
        return _reduced_coverage(
            summary=(
                "knip produced output that could not be parsed — dead exports "
                f"may exist and were not reported{suffix}."
            ),
            confidence=0.75,
            remediation="Run `npx knip --reporter json` manually and inspect its output.",
            tool=tool,
            reason="parse_error",
        )
    return _reduced_coverage(
        summary=(
            "knip returned no JSON report — this tree's dead exports were "
            f"not checked{suffix}."
        ),
        confidence=0.75,
        remediation="Run `npx knip --reporter json` manually to see its error output.",
        tool=tool,
        reason="empty_output",
    )


def _generic_failure_coverage(
    state: KnipRunState, detail: str, tool: str
) -> DetectorCoverageStatus:
    if state == "output_truncated":
        lead = detail or "knip output was truncated"
        return _reduced_coverage(
            summary=f"{lead} — this tree's dead exports were not checked.",
            confidence=0.75,
            remediation=TOOL_OUTPUT_CAP_REMEDY,
            tool=tool,
            reason="output_truncated",
        )
    return _reduced_coverage(
        summary=(
            "knip failed to execute — dead exports were not checked"
            f"{_describe_detail(detail)}."
        ),
        confidence=0.75,
        remediation="Run `npx knip` manually, then rerun the scan.",
        tool=tool,
        reason="execution_error",
    )


def knip_coverage(
    state: KnipRunState, detail: str, tool: str
) -> DetectorCoverageStatus | None:
    """Coverage gap for a run that did not check this tree's exports.

    ``None`` for ``ok`` (a clean result) and ``scan_path_missing`` (no tree);
    every other state means the tree was never read.
    """
    if state in ("ok", "scan_path_missing"):
        return None
    if state in ("refused", "missing_tool", "missing_npx"):
        return _missing_tool_coverage(state, detail, tool)
    if state in ("timeout", "parse_error", "empty_output"):
        return _failed_run_coverage(state, detail, tool)
    return _generic_failure_coverage(state, detail, tool)
