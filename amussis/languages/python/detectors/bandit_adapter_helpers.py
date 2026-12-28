"""Pure helpers and result models extracted from the Bandit adapter."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages.python.detectors.bandit_identity import identity_content
from amussis.languages.python.detectors.bandit_noqa import NoqaIndex
from amussis.languages.python.detectors.bandit_run_helpers import (
    BanditRunState,
    collect_bandit_entries,
    resolve_bandit_status,
)

logger = logging.getLogger(__name__)

_BANDIT_IMPACT_TEXT = (
    "Python-specific security checks were skipped; this can miss shell injection, "
    "unsafe deserialization, and risky SQL/subprocess patterns."
)
_SEVERITY_TO_TIER = {"HIGH": 4, "MEDIUM": 3, "LOW": 3}
_SEVERITY_TO_CONFIDENCE = {"HIGH": "high", "MEDIUM": "medium", "LOW": "low"}


def _zone_excludes_security_result(
    rel_path: str, zone_map: FileZoneMap | None
) -> bool:
    if zone_map is None:
        return False
    return zone_map.get(rel_path) in (
        Zone.TEST,
        Zone.CONFIG,
        Zone.GENERATED,
        Zone.VENDOR,
    )


def _result_filename(result: dict) -> str:
    return str(result.get("filename", "") or "")


def _ignored_low_confidence(result: dict) -> bool:
    raw_severity = result.get("issue_severity", "MEDIUM").upper()
    raw_confidence = result.get("issue_confidence", "MEDIUM").upper()
    return raw_confidence == "LOW" and raw_severity in ("LOW", "MEDIUM")


def _security_entry_payload(result: dict, rel_path: str) -> dict:
    test_id = result.get("test_id", "")
    line = result.get("line_number", 0)
    raw_severity = result.get("issue_severity", "MEDIUM").upper()
    tier = _SEVERITY_TO_TIER.get(raw_severity, 3)
    confidence = _SEVERITY_TO_CONFIDENCE.get(raw_severity, "medium")
    summary, test_name = result.get("issue_text", ""), result.get("test_name", test_id)
    # Select the finding's line from the untruncated block first: truncating
    # the numbered block up front can cut the line out of the window, and the
    # fallback digest then depends on the surrounding position again.
    content = identity_content(str(result.get("code", "")), line)[:200]
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    column = result.get("col_offset", 0)
    if not isinstance(column, int) or isinstance(column, bool):
        column = 0
    return {
        "file": rel_path,
        "name": f"security::{test_id}::{digest}",
        "tier": tier,
        "confidence": confidence,
        "summary": f"[{test_id}] {summary}",
        "detail": {
            "kind": test_id,
            "severity": raw_severity.lower(),
            "line": line,
            "col": column,
            "content": content,
            "remediation": result.get("more_info", ""),
            "test_name": test_name,
            "source": "bandit",
        },
    }


@dataclass(frozen=True)
class BanditRunStatus:
    """Typed execution status for a Bandit adapter invocation."""

    state: BanditRunState
    detail: str = ""
    tool: str = "bandit"
    partial: bool = False

    def coverage(self) -> DetectorCoverageStatus | None:
        """Convert non-success statuses into detector coverage metadata."""
        if self.state == "ok":
            return None

        detail = f" ({self.detail})" if self.detail else ""

        def record(
            *,
            confidence,
            summary,
            remediation,
            reason,
            impact=_BANDIT_IMPACT_TEXT,
        ):
            return DetectorCoverageStatus(
                detector="security", status="reduced", confidence=confidence,
                summary=summary, impact=impact, remediation=remediation,
                tool=self.tool, reason=reason,
            )

        # Refused precedes partial: a batch-refused run keeps prior entries
        # (partial=True) but its coverage still names consent, not execution.
        if self.state == "refused":
            return record(
                confidence=0.0,
                summary="bandit was refused under --untrusted-project consent — "
                "Python-specific security checks were not run and no "
                "Python inputs were measured.",
                remediation=self.detail
                or "Rerun with --allow-tool-execution executes_project_tool "
                "to allow bandit in --untrusted-project mode.",
                reason=TOOL_EXECUTION_REFUSED_KIND,
            )
        if self.state == "missing_tool":
            return record(
                confidence=0.6,
                summary="bandit is not installed — Python-specific security checks were skipped.",
                remediation="Install Bandit: pip install bandit",
                reason="missing_dependency",
            )
        if self.partial:
            return record(
                confidence=0.8,
                summary=f"bandit produced partial results{detail} — some Python files were not scanned.",
                remediation="Rerun scan or run `bandit -r -f json --quiet <path>` manually.",
                reason="execution_error",
                impact="Some Python files were not scanned; shell injection, unsafe "
                "deserialization, and risky SQL/subprocess patterns in those files can be missed.",
            )
        if self.state == "timeout":
            return record(
                confidence=0.75,
                summary="bandit timed out — Python-specific security checks were skipped this scan.",
                remediation="Rerun scan or run `bandit -r -f json --quiet <path>` manually.",
                reason="timeout",
            )
        if self.state == "parse_error":
            return record(
                confidence=0.75,
                summary=f"bandit output could not be parsed — Python-specific security checks were skipped this scan{detail}.",
                remediation="Update/reinstall Bandit and rerun scan.",
                reason="parse_error",
            )
        return record(
            confidence=0.75,
            summary="bandit failed to execute — Python-specific security checks were skipped this scan.",
            remediation="Verify Bandit is runnable and rerun scan.",
            reason="execution_error",
        )


@dataclass(frozen=True)
class BanditScanResult:
    """Bandit issues plus typed execution status."""

    entries: list[dict]
    files_scanned: int
    status: BanditRunStatus


def _owned_ini_error_result(exc: OSError) -> BanditScanResult:
    logger.warning(
        "bandit: could not create the owned ini (%s); refusing to run with "
        "repository-controlled configuration",
        exc,
    )
    return BanditScanResult(
        entries=[],
        files_scanned=0,
        status=BanditRunStatus(
            state="error",
            detail=f"amussis could not create its bandit ini: {exc}",
        ),
    )


def _finalize_bandit_result(
    report: Any,
    *,
    returncode: object,
    fatal_returncode: bool,
    targets: list[Path],
    zone_map: FileZoneMap | None,
    require_target_metrics: bool,
    noqa_index: NoqaIndex | None,
    entry_builder: Callable[[dict, FileZoneMap | None, NoqaIndex], dict | None],
    get_root: Callable[[], Path],
) -> BanditScanResult:
    if noqa_index is None:
        noqa_index = NoqaIndex()
    entries = collect_bandit_entries(
        report.results, zone_map, noqa_index, entry_builder
    )
    state, detail, partial = resolve_bandit_status(
        returncode=returncode,
        fatal_returncode=fatal_returncode,
        errors=report.errors,
        metrics=report.metrics,
        targets=targets,
        require_target_metrics=require_target_metrics,
        get_root=get_root,
    )
    status = BanditRunStatus(state=state, detail=detail, partial=partial)
    logger.debug(
        "bandit: %d issues from %d files (%s)",
        len(entries),
        report.files_scanned,
        status.state,
    )
    return BanditScanResult(
        entries=entries,
        files_scanned=report.files_scanned,
        status=status,
    )


def _batch_timeout_result(
    entries_by_name: dict[str, dict],
    files_scanned: int,
    *,
    timeout: int,
    batch_number: int,
    batch_count: int,
) -> BanditScanResult:
    return BanditScanResult(
        list(entries_by_name.values()),
        files_scanned,
        BanditRunStatus(
            state="timeout",
            detail=f"total timeout={timeout}s before batch {batch_number}/{batch_count}",
            partial=bool(entries_by_name or files_scanned),
        ),
    )


def _batch_failure_detail(
    status: BanditRunStatus, batch_number: int, batch_count: int
) -> str:
    if status.state == "missing_tool":
        return status.detail
    detail = status.detail or status.state
    if status.state != "refused":
        detail = f"batch {batch_number}/{batch_count}: {detail}"
    return detail


def _batch_failure_result(
    result: BanditScanResult,
    entries_by_name: dict[str, dict],
    files_scanned: int,
    *,
    batch_number: int,
    batch_count: int,
) -> BanditScanResult:
    return BanditScanResult(
        list(entries_by_name.values()),
        files_scanned,
        BanditRunStatus(
            state=result.status.state,
            detail=_batch_failure_detail(
                result.status, batch_number, batch_count
            ),
            partial=result.status.partial or bool(entries_by_name or files_scanned),
        ),
    )


def _merge_bandit_entries(
    entries_by_name: dict[str, dict], entries: list[dict]
) -> None:
    for entry in entries:
        raw_detail = entry.get("detail")
        detail = raw_detail if isinstance(raw_detail, dict) else {}
        key = (
            f"{entry.get('file', '')}::{entry.get('name', '')}::"
            f"{int(detail.get('line') or 0)}"
        )
        entries_by_name.setdefault(key, entry)
