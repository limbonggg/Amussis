"""Shared result type and output-to-result finalization for external tools."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from amussis.base.discovery.file_paths import (
    matches_exclusion,
    rel,
    resolve_scan_file,
)
from amussis.base.discovery.source import get_exclusions
from amussis.languages._framework.generic_parts.parsers import ToolParserError

ToolParser = Callable[[str, Path], list[dict] | tuple[list[dict], dict]]
AcceptedExitCodes = (
    tuple[int, ...] | list[int] | set[int] | frozenset[int] | None
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolRunResult:
    """Structured execution result for generic-tool detector commands."""

    entries: list[dict]
    status: Literal["ok", "empty", "error"]
    meta: dict | None = None
    error_kind: str | None = None
    message: str | None = None
    returncode: int | None = None


def _accepted_returncodes(accepted_exit_codes: AcceptedExitCodes) -> frozenset[int | None]:
    """Return the completed-outcome return codes: clean plus declared extras."""
    extra = frozenset(accepted_exit_codes or ())
    return frozenset({0, None, *extra})


def _output_preview(output: str, *, limit: int = 160) -> str:
    """Return a compact one-line preview of tool output for diagnostics."""
    text = " ".join(output.split())
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}..."


def result_from_completed_run(
    result,
    parser: ToolParser,
    scan_root: Path,
    *,
    accepted_exit_codes: AcceptedExitCodes = None,
    log: logging.Logger | None = None,
) -> ToolRunResult:
    """Convert a completed subprocess outcome into a :class:`ToolRunResult`.

    ``accepted_exit_codes`` declares return codes that are completed tool
    outcomes (a linter exiting 1 when it found findings, for example).
    Zero and ``None`` are always completed; every other nonzero code is an
    error/reduced-coverage outcome, even when diagnostics still parse from a
    partial run.
    """
    active_logger = log or logger
    accepted = _accepted_returncodes(accepted_exit_codes)
    returncode = result.returncode
    if getattr(result, "truncated", False):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="output_truncated",
            message="tool output exceeded the size cap and was truncated",
            returncode=returncode,
        )
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    parse_input = stdout if stdout.strip() else (stdout + stderr)
    combined = stdout + stderr
    if not combined.strip():
        if returncode not in accepted:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_no_output",
                message=f"tool exited with code {returncode} and produced no output",
                returncode=returncode,
            )
        return ToolRunResult(entries=[], status="empty", returncode=returncode)
    try:
        parsed: object = parser(parse_input, scan_root)
    except ToolParserError as exc:
        active_logger.debug("Parser decode error for tool output: %s", exc)
        preview = _output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_error",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=returncode,
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        active_logger.debug("Skipping tool output due to parser exception: %s", exc)
        preview = _output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_exception",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=returncode,
        )
    meta: dict | None = None
    parsed_entries = parsed
    if isinstance(parsed, tuple):
        if (
            len(parsed) != 2
            or not isinstance(parsed[0], list)
            or not isinstance(parsed[1], dict)
        ):
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="parser_shape_error",
                message="parser returned invalid (entries, meta) tuple",
                returncode=returncode,
            )
        parsed_entries = parsed[0]
        meta = dict(parsed[1])

    if not isinstance(parsed_entries, list):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_shape_error",
            message="parser returned non-list output",
            returncode=returncode,
        )
    if not parsed_entries:
        if returncode not in accepted:
            preview = _output_preview(combined)
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_unparsed_output",
                message=(
                    f"tool exited with code {returncode} and produced no parseable entries"
                    + (f": {preview}" if preview else "")
                ),
                # Parser meta must survive here too: tuple parsers use it
                # for failure attribution even when no entries parsed.
                meta=meta,
                returncode=returncode,
            )
        return ToolRunResult(
            entries=[],
            status="empty",
            meta=meta,
            returncode=returncode,
        )
    printed_count = len(parsed_entries)
    exclusions = get_exclusions()
    if exclusions:
        parsed_entries = [
            entry
            for entry in parsed_entries
            if not any(
                matches_exclusion(
                    rel(resolve_scan_file(entry["file"], scan_root=scan_root)),
                    exclusion,
                )
                for exclusion in exclusions
            )
        ]
    if returncode not in accepted:
        return ToolRunResult(
            entries=parsed_entries,
            status="error",
            error_kind="tool_failed",
            message=(
                f"tool exited with code {returncode} after printing "
                f"{printed_count} diagnostics"
            ),
            meta=meta,
            returncode=returncode,
        )
    return ToolRunResult(
        entries=parsed_entries,
        status="ok" if parsed_entries else "empty",
        meta=meta,
        returncode=returncode,
    )


__all__ = ["AcceptedExitCodes", "ToolParser", "ToolRunResult", "result_from_completed_run"]
