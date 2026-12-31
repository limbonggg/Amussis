"""Execution and output-classification helpers for generic tool runs.

``tool_runner`` keeps the public command-execution API and the argv
resolution helpers; this sibling holds the cohesive stages that interpret
one external-tool invocation: capability policy, spawn errors and timeout
mapping, output parsing, degraded/empty status, parser diagnostics, and
exclusion filtering. Keeping the steps separate lets the runner facade stay
within the module-size convention while each helper keeps a single job.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.file_paths import (
    matches_exclusion,
    rel,
    resolve_scan_file,
)
from amussis.base.discovery.source import get_exclusions
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import DEFAULT_MAX_OUTPUT_BYTES
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.generic_parts.parsers import (
    ToolParser,
    ToolParserError,
)
from amussis.languages._framework.generic_parts.tool_result import (
    ToolRunResult,
    output_preview,
)

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]

TOOL_OUTPUT_CAP_REMEDY = (
    "narrow the scan scope or exclude generated files (--exclude/`amussis exclude`) "
    "to reduce the tool's output"
)


def policy_refusal_result(
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None,
) -> ToolRunResult | None:
    """Return the consent refusal result before any spawn, else ``None``."""
    refusal = tool_execution_refusal(capabilities)
    if refusal is None:
        return None
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind=TOOL_EXECUTION_REFUSED_KIND,
        message=refusal,
    )


def unresolvable_tool_result(argv: list[str], cmd: str) -> ToolRunResult:
    """Return the fail-closed result for an unresolvable leading bare tool."""
    tool = argv[1] if len(argv) > 1 else cmd
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_not_found",
        message=f"tool {tool!r} not found outside the scanned tree",
    )


def execute_tool_command(
    runner: SubprocessRunner,
    argv: list[str],
    path: Path,
    *,
    prepare_spawn: Callable[[list[str]], list[str] | str],
    build_env: Callable[[], dict[str, str]],
) -> ToolRunResult | subprocess.CompletedProcess[str]:
    """Run the resolved argv under the fixed capture and timeout contract.

    Returns either the completed process or the terminal error result for a
    missing tool, expired deadline, or refused batch shim.
    """
    try:
        return runner(
            prepare_spawn(argv),
            shell=False,
            cwd=str(path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env=build_env(),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return _spawn_failure_result(exc)
    except UnsafeToolInvocationError as exc:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="unsafe_tool_invocation",
            message=f"{exc}; use a native executable instead of a .cmd/.bat shim",
        )


def _spawn_failure_result(
    exc: FileNotFoundError | subprocess.TimeoutExpired,
) -> ToolRunResult:
    error_kind = (
        "tool_not_found" if isinstance(exc, FileNotFoundError) else "tool_timeout"
    )
    return ToolRunResult(
        entries=[], status="error", error_kind=error_kind, message=str(exc),
    )


def _missing_tool_result(returncode: int | None, stderr: str) -> ToolRunResult | None:
    """Recognise a wrapper reporting that its inner tool is absent.

    The shellcheck helper exits 127 with a "not found on PATH" diagnostic when
    the binary is missing, so the generic runner sees a completed process
    rather than a spawn ``FileNotFoundError``. Keep the POSIX command-not-found
    convention explicit instead of mislabelling it as an unparsed failure.
    """
    if returncode != 127 or "not found on path" not in stderr.lower():
        return None
    message = stderr.strip() or "tool not found on PATH"
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_not_found",
        message=message,
        returncode=returncode,
    )


def interpret_tool_run(
    result: subprocess.CompletedProcess[str],
    parser: ToolParser,
    path: Path,
    *,
    log: logging.Logger,
) -> ToolRunResult:
    """Classify a completed run into the returned result shape."""
    if getattr(result, "truncated", False):
        return _truncated_output_result(result.returncode)
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    combined = stdout + stderr
    if not combined.strip():
        return _no_output_result(result.returncode)
    missing_tool = _missing_tool_result(result.returncode, stderr)
    if missing_tool is not None:
        return missing_tool
    parse_input = stdout if stdout.strip() else combined
    try:
        parsed = parser(parse_input, path)
    except ToolParserError as exc:
        log.debug("Parser decode error for tool output: %s", exc)
        return _parser_failure_result(
            "parser_error", exc, combined, result.returncode
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        log.debug("Skipping tool output due to parser exception: %s", exc)
        return _parser_failure_result(
            "parser_exception", exc, combined, result.returncode
        )
    return _classify_parsed_output(parsed, combined, result.returncode, path)


def _classify_parsed_output(
    parsed: object,
    combined: str,
    returncode: int | None,
    path: Path,
) -> ToolRunResult:
    meta: dict | None = None
    parsed_entries: object = parsed
    if isinstance(parsed, tuple):
        if (
            len(parsed) != 2
            or not isinstance(parsed[0], list)
            or not isinstance(parsed[1], dict)
        ):
            return _parser_shape_error(
                "parser returned invalid (entries, meta) tuple", returncode
            )
        parsed_entries = parsed[0]
        meta = dict(parsed[1])
    if not isinstance(parsed_entries, list):
        return _parser_shape_error("parser returned non-list output", returncode)
    if not all(isinstance(entry, dict) for entry in parsed_entries):
        return _parser_shape_error("parser returned non-object entries", returncode)
    if not parsed_entries:
        return _empty_entries_result(meta, combined, returncode)
    filtered = _filter_excluded_entries(parsed_entries, path)
    return ToolRunResult(
        entries=filtered,
        status="ok" if filtered else "empty",
        meta=meta,
        returncode=returncode,
    )


def _parser_shape_error(message: str, returncode: int | None) -> ToolRunResult:
    return ToolRunResult(
        entries=[], status="error", error_kind="parser_shape_error",
        message=message, returncode=returncode,
    )


def _parser_failure_result(
    error_kind: str,
    exc: Exception,
    combined: str,
    returncode: int | None,
) -> ToolRunResult:
    preview = output_preview(combined)
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind=error_kind,
        message=f"{exc}" + (f": {preview}" if preview else ""),
        returncode=returncode,
    )


def _empty_entries_result(
    meta: dict | None,
    combined: str,
    returncode: int | None,
) -> ToolRunResult:
    if returncode not in (0, None):
        preview = output_preview(combined)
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


def _filter_excluded_entries(entries: list[dict], path: Path) -> list[dict]:
    exclusions = get_exclusions()
    if not exclusions:
        return entries
    return [
        entry
        for entry in entries
        if not any(
            matches_exclusion(
                rel(resolve_scan_file(entry["file"], scan_root=path)), exclusion
            )
            for exclusion in exclusions
        )
    ]


def _truncated_output_result(returncode: int | None) -> ToolRunResult:
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="output_truncated",
        message=output_truncated_message(),
        returncode=returncode,
    )


def _no_output_result(returncode: int | None) -> ToolRunResult:
    if returncode not in (0, None):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_failed_no_output",
            message=f"tool exited with code {returncode} and produced no output",
            returncode=returncode,
        )
    return ToolRunResult(
        entries=[],
        status="empty",
        returncode=returncode,
    )


def output_truncated_message(
    *, tool: str = "tool", max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
) -> str:
    """Describe truncated output without hiding the bound or its remedy."""
    return (
        f"{tool} output exceeded the {max_output_bytes}-byte cap and was "
        f"truncated; {TOOL_OUTPUT_CAP_REMEDY}"
    )


__all__ = [
    "TOOL_OUTPUT_CAP_REMEDY",
    "SubprocessRunner",
    "execute_tool_command",
    "interpret_tool_run",
    "output_truncated_message",
    "policy_refusal_result",
    "unresolvable_tool_result",
]
