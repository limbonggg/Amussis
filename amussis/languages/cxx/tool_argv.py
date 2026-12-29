"""Direct-argv execution for C/C++ external tools on Windows.

The shared string runner (:func:`run_tool_result`) tokenizes a command
string, but any shell-metacharacter anywhere in that string routes it
through a shell. On POSIX the shell honours the single-quote dialect
the cxx producers build, so a hostile filename such as
``x&calc.exe&.cpp`` stays one literal argument. ``cmd.exe`` does not
honour single quotes, so the same string would run ``calc.exe``.
This runner therefore spawns a real argv list on Windows: the tool is
resolved outside the scanned tree, and the list reaches
``CreateProcess`` (via the bounded runner) with no shell parsing the
arguments — for a PE executable an ``&`` inside an argument is data.

The one shell-mediated subcase is a ``.cmd``/``.bat`` shim, which
:func:`prepare_spawn_command` must route through ``cmd.exe``. No
literal-argv guarantee exists there, so a shim invocation whose
arguments carry cmd.exe syntax is refused instead of spawned: ``% ! "``
and control characters are hazardous even inside double quotes, while
``& | < > ^`` are hazardous when unquoted; ``; , =`` batch-parameter
delimiters and ``( )`` parentheses are double-quoted by the shim builders.
The rule is shared with :mod:`amussis.base.exec_resolution` through
:func:`shim_argv_hazard` and :func:`is_batch_shim`.

Before (Windows, hostile filename ``x&calc.exe&.cpp``): the string
runner produced ``cmd.exe /d /s /c "... 'x&calc.exe&.cpp'"`` — the
single quotes are inert to ``cmd.exe``, so ``calc.exe`` would run.
After: the spawn is the list ``[<resolved cppcheck>, ..., 'x&calc.exe&.cpp']``
with ``shell=False`` and the hostile name as exactly one element.

Residual trust boundary (not covered by this module): generic shell
pipelines in other language adapters — e.g. bash ``find ... | xargs
shellcheck ...`` — still route through the platform shell with only the
leading token resolved outside the scanned tree. Secondary bare tokens
(``find``, ``xargs``, ``shellcheck``) are looked up by the shell; on
Windows ``cmd.exe`` searches the scanned root first, so a repo-planted
secondary executable could be selected. Those pipelines still require
operational trust in the scanned tree (and their declared consent);
resolving every bare pipeline token belongs to the shared runner.
"""

from __future__ import annotations

import logging
import subprocess  # nosec B404
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import (
    matches_exclusion,
    rel,
    resolve_scan_file,
)
from amussis.base.discovery.source import get_exclusions
from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    is_batch_shim,
    shim_argv_hazard,
)
from amussis.base.process_runner import DEFAULT_MAX_OUTPUT_BYTES
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.generic_parts.parsers import ToolParserError
from amussis.languages._framework.generic_parts.tool_result import (
    ToolRunResult,
    output_preview,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    output_truncated_message,
)
# Spawn seam is looked up on the shared runner module at call time, so
# fakes patching ``tool_runner.run_bounded``/``resolve_tool_path`` (the
# seam ``run_tool_result`` tests use) intercept this argv route too.
from amussis.languages._framework.generic_parts import tool_runner as _tool_runner

ToolParser = Callable[[str, Path], list[dict] | tuple[list[dict], dict]]
logger = logging.getLogger(__name__)


def run_tool_argv(
    tool: str,
    args: list[str],
    scan_root: Path,
    parser: ToolParser,
    *,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
) -> ToolRunResult:
    """Run *tool* with *args* as a literal argv list, no shell string.

    Mirrors :func:`run_tool_result` result semantics (consent gate,
    outside-tree resolution, bounded spawn, parse/error mapping) for
    the argv form; see the module docstring for the shim refusal.
    """
    refusal = tool_execution_refusal(capabilities)
    if refusal is not None:
        return _error_result(TOOL_EXECUTION_REFUSED_KIND, refusal)
    argv = _resolve_spawn_argv(tool, args, scan_root)
    if isinstance(argv, ToolRunResult):
        return argv
    spawned = _spawn_tool(argv, scan_root)
    if isinstance(spawned, ToolRunResult):
        return spawned
    result = spawned
    if getattr(result, "truncated", False):
        return _error_result(
            "output_truncated",
            output_truncated_message(
                tool=tool, max_output_bytes=DEFAULT_MAX_OUTPUT_BYTES
            ),
            returncode=result.returncode,
        )
    output = _tool_output(result)
    if not output.combined.strip():
        return _empty_output_result(output.returncode)
    parsed, parse_error = _parse_output(parser, output, scan_root)
    if parse_error is not None:
        return parse_error
    entries, meta, shape_error = _normalize_parsed(parsed, output.returncode)
    if shape_error is not None:
        return shape_error
    return _final_result(entries, meta, output.returncode, output.combined, scan_root)


def _error_result(
    error_kind: str,
    message: str,
    *,
    meta: dict | None = None,
    returncode: int | None = None,
) -> ToolRunResult:
    """Build an error result with the runner's common shape."""
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind=error_kind,
        message=message,
        meta=meta,
        returncode=returncode,
    )


def _resolve_spawn_argv(
    tool: str, args: list[str], scan_root: Path
) -> list[str] | ToolRunResult:
    """Resolve *tool* outside the tree and reject hazardous shim argv."""
    resolved = _tool_runner.resolve_tool_path(tool, scan_root)
    if resolved is None:
        return _error_result(
            "tool_not_found", f"tool {tool!r} not found outside the scanned tree"
        )
    argv = [resolved, *args]
    if is_batch_shim(resolved) and shim_argv_hazard(argv) is not None:
        return _error_result(
            "unsafe_tool_invocation",
            f"tool {tool!r} resolves to a batch shim and an argument "
            "contains cmd.exe metacharacters; refusing to spawn it "
            "through cmd.exe",
        )
    return argv


def _spawn_tool(
    argv: list[str], scan_root: Path
) -> subprocess.CompletedProcess[str] | ToolRunResult:
    """Spawn *argv* bounded with no shell, mapping spawn failures."""
    try:
        return _tool_runner.run_bounded(
            _tool_runner.prepare_spawn_command(argv),
            shell=False,
            cwd=str(scan_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env=build_child_env(),
        )
    except FileNotFoundError as exc:
        return _error_result("tool_not_found", str(exc))
    except subprocess.TimeoutExpired as exc:
        return _error_result("tool_timeout", str(exc))
    except UnsafeToolInvocationError as exc:
        return _error_result(
            "unsafe_tool_invocation",
            f"{exc}; use a native executable instead of a .cmd/.bat shim",
        )


@dataclass(frozen=True)
class _ToolOutput:
    """Captured text streams and exit status of one bounded tool run."""

    parse_input: str
    combined: str
    returncode: int | None


def _tool_output(result: subprocess.CompletedProcess[str]) -> _ToolOutput:
    """Bundle *result*'s parse input, combined output and exit status."""
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    parse_input = stdout if stdout.strip() else (stdout + stderr)
    combined = stdout + stderr
    return _ToolOutput(parse_input, combined, result.returncode)


def _empty_output_result(returncode: int | None) -> ToolRunResult:
    """Return the outcome for a tool run that produced no output."""
    if returncode not in (0, None):
        return _error_result(
            "tool_failed_no_output",
            f"tool exited with code {returncode} and produced no output",
            returncode=returncode,
        )
    return ToolRunResult(entries=[], status="empty", returncode=returncode)


def _parse_output(
    parser: ToolParser,
    output: _ToolOutput,
    scan_root: Path,
) -> tuple[object, ToolRunResult | None]:
    """Parse tool output, mapping parser failures to error results."""
    try:
        return parser(output.parse_input, scan_root), None
    except ToolParserError as exc:
        logger.debug("Parser decode error for tool output: %s", exc)
        preview = output_preview(output.combined)
        return None, _error_result(
            "parser_error",
            f"{exc}" + (f": {preview}" if preview else ""),
            returncode=output.returncode,
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.debug("Skipping tool output due to parser exception: %s", exc)
        preview = output_preview(output.combined)
        return None, _error_result(
            "parser_exception",
            f"{exc}" + (f": {preview}" if preview else ""),
            returncode=output.returncode,
        )


def _normalize_parsed(
    parsed: object, returncode: int | None
) -> tuple[list[dict], dict | None, ToolRunResult | None]:
    """Validate parser output shape and split optional metadata."""
    meta: dict | None = None
    parsed_entries = parsed
    if isinstance(parsed, tuple):
        if (
            len(parsed) != 2
            or not isinstance(parsed[0], list)
            or not isinstance(parsed[1], dict)
        ):
            return (
                [],
                None,
                _error_result(
                    "parser_shape_error",
                    "parser returned invalid (entries, meta) tuple",
                    returncode=returncode,
                ),
            )
        parsed_entries = parsed[0]
        meta = dict(parsed[1])
    if not isinstance(parsed_entries, list):
        return (
            [],
            meta,
            _error_result(
                "parser_shape_error",
                "parser returned non-list output",
                returncode=returncode,
            ),
        )
    if not all(isinstance(entry, dict) for entry in parsed_entries):
        return (
            [],
            meta,
            _error_result(
                "parser_shape_error",
                "parser returned non-object entries",
                returncode=returncode,
            ),
        )
    return parsed_entries, meta, None


def _final_result(
    entries: list[dict],
    meta: dict | None,
    returncode: int | None,
    combined: str,
    scan_root: Path,
) -> ToolRunResult:
    """Apply exclusions and build the terminal result for parsed entries."""
    if not entries:
        return _empty_parsed_result(returncode, combined, meta)
    entries = _filter_excluded_entries(entries, scan_root)
    return ToolRunResult(
        entries=entries,
        status="ok" if entries else "empty",
        meta=meta,
        returncode=returncode,
    )


def _empty_parsed_result(
    returncode: int | None, combined: str, meta: dict | None
) -> ToolRunResult:
    """Return the outcome for a parser that found no entries."""
    if returncode not in (0, None):
        preview = output_preview(combined)
        return _error_result(
            "tool_failed_unparsed_output",
            f"tool exited with code {returncode} and produced no parseable entries"
            + (f": {preview}" if preview else ""),
            meta=meta,
            returncode=returncode,
        )
    return ToolRunResult(entries=[], status="empty", meta=meta, returncode=returncode)


def _filter_excluded_entries(
    entries: list[dict], scan_root: Path
) -> list[dict]:
    """Drop findings whose resolved path matches a scan exclusion."""
    exclusions = get_exclusions()
    if not exclusions:
        return entries
    return [
        entry
        for entry in entries
        if not any(
            matches_exclusion(
                rel(resolve_scan_file(entry["file"], scan_root=scan_root)),
                exclusion,
            )
            for exclusion in exclusions
        )
    ]
