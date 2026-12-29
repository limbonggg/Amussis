"""TypeScript-specific security detectors."""

from __future__ import annotations

import logging

from amussis.base.discovery.source import read_file_text_result
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.runtime_state import FileTextReadResult
from amussis.base.discovery.file_paths import is_server_only_path
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages.typescript.detectors.contracts import DetectorResult
from amussis.languages.typescript.detectors.security.entries import (
    _make_security_entry,
)
from amussis.languages.typescript.detectors.security.file_checks import (
    _file_level_security_issues,
)
from amussis.languages.typescript.detectors.security.line_checks import (
    _line_security_issues,
)

logger = logging.getLogger(__name__)


_SKIPPED_ZONES = (Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR)


def _is_skipped_zone(filepath: str, zone_map: FileZoneMap | None) -> bool:
    if zone_map is None:
        return False
    return zone_map.get(filepath) in _SKIPPED_ZONES


def _unreadable_entry(filepath: str, result: FileTextReadResult) -> dict:
    error_kind = result.error_kind or "unreadable"
    log_best_effort_failure(
        logger,
        f"read TypeScript security source {filepath}",
        OSError(error_kind),
    )
    return _make_security_entry(
        filepath,
        1,
        f"<unreadable: {error_kind}>",
        check_id="scan_read_error",
        summary="Failed to read file during TypeScript security scan",
        severity="low",
        confidence="high",
        remediation="Ensure file is readable and rerun security scan.",
    )


def _line_issues_for_file(
    *,
    filepath: str,
    normalized_path: str,
    lines: list[str],
    is_server_only: bool,
    has_dev_guard: bool,
) -> list[dict]:
    entries: list[dict] = []
    in_block_comment = False
    for line_num, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if in_block_comment:
            if "*/" in line:
                in_block_comment = False
            continue
        if stripped.startswith("//"):
            continue
        if stripped.startswith("/*"):
            in_block_comment = "*/" not in stripped[2:]
            continue
        entries.extend(
            _line_security_issues(
                filepath=filepath,
                normalized_path=normalized_path,
                lines=lines,
                line_num=line_num,
                line=line,
                is_server_only=is_server_only,
                has_dev_guard=has_dev_guard,
            )
        )
    return entries


def detect_ts_security_result(
    files: list[str],
    zone_map: FileZoneMap | None,
) -> DetectorResult[dict]:
    """Detect TypeScript-specific security issues with explicit population semantics."""
    entries: list[dict] = []
    scanned = 0

    for filepath in files:
        if _is_skipped_zone(filepath, zone_map):
            continue

        result = read_file_text_result(filepath)
        if not result.ok:
            entries.append(_unreadable_entry(filepath, result))
            continue

        content = result.content or ""
        scanned += 1
        normalized_path = filepath.replace("\\", "/")
        is_server_only = is_server_only_path(normalized_path)
        lines = content.splitlines()
        has_dev_guard = "__IS_DEV_ENV__" in content or "isDev" in content

        if not normalized_path.endswith(".sql"):
            entries.extend(
                _line_issues_for_file(
                    filepath=filepath,
                    normalized_path=normalized_path,
                    lines=lines,
                    is_server_only=is_server_only,
                    has_dev_guard=has_dev_guard,
                )
            )

        entries.extend(
            _file_level_security_issues(
                filepath=filepath,
                normalized_path=normalized_path,
                lines=lines,
                content=content,
            )
        )

    return DetectorResult(entries=entries, population_kind="files", population_size=scanned)


__all__ = [
    "detect_ts_security_result",
]
