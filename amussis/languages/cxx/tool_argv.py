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
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind=TOOL_EXECUTION_REFUSED_KIND,
            message=refusal,
        )
    resolved = _tool_runner.resolve_tool_path(tool, scan_root)
    if resolved is None:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_not_found",
            message=f"tool {tool!r} not found outside the scanned tree",
        )
    argv = [resolved, *args]
    if is_batch_shim(resolved) and shim_argv_hazard(argv) is not None:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="unsafe_tool_invocation",
            message=(
                f"tool {tool!r} resolves to a batch shim and an argument "
                "contains cmd.exe metacharacters; refusing to spawn it "
                "through cmd.exe"
            ),
        )
    try:
        result = _tool_runner.run_bounded(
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
        return ToolRunResult(
            entries=[], status="error", error_kind="tool_not_found", message=str(exc)
        )
    except subprocess.TimeoutExpired as exc:
        return ToolRunResult(
            entries=[], status="error", error_kind="tool_timeout", message=str(exc)
        )
    except UnsafeToolInvocationError as exc:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="unsafe_tool_invocation",
            message=(
                f"{exc}; use a native executable instead of a .cmd/.bat shim"
            ),
        )
    if getattr(result, "truncated", False):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="output_truncated",
            message=output_truncated_message(
                tool=tool, max_output_bytes=DEFAULT_MAX_OUTPUT_BYTES
            ),
            returncode=result.returncode,
        )
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    parse_input = stdout if stdout.strip() else (stdout + stderr)
    combined = stdout + stderr
    if not combined.strip():
        if result.returncode not in (0, None):
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_no_output",
                message=f"tool exited with code {result.returncode} and produced no output",
                returncode=result.returncode,
            )
        return ToolRunResult(entries=[], status="empty", returncode=result.returncode)
    try:
        parsed: object = parser(parse_input, scan_root)
    except ToolParserError as exc:
        logger.debug("Parser decode error for tool output: %s", exc)
        preview = output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_error",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=result.returncode,
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.debug("Skipping tool output due to parser exception: %s", exc)
        preview = output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_exception",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=result.returncode,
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
                returncode=result.returncode,
            )
        parsed_entries = parsed[0]
        meta = dict(parsed[1])
    if not isinstance(parsed_entries, list):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_shape_error",
            message="parser returned non-list output",
            returncode=result.returncode,
        )
    if not all(isinstance(entry, dict) for entry in parsed_entries):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_shape_error",
            message="parser returned non-object entries",
            returncode=result.returncode,
        )
    if not parsed_entries:
        if result.returncode not in (0, None):
            preview = output_preview(combined)
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_unparsed_output",
                message=(
                    f"tool exited with code {result.returncode} and produced no parseable entries"
                    + (f": {preview}" if preview else "")
                ),
                meta=meta,
                returncode=result.returncode,
            )
        return ToolRunResult(entries=[], status="empty", meta=meta, returncode=result.returncode)
    exclusions = get_exclusions()
    if exclusions:
        parsed_entries = [
            entry
            for entry in parsed_entries
            if not any(
                matches_exclusion(
                    rel(resolve_scan_file(entry["file"], scan_root=scan_root)), exclusion
                )
                for exclusion in exclusions
            )
        ]
    return ToolRunResult(
        entries=parsed_entries,
        status="ok" if parsed_entries else "empty",
        meta=meta,
        returncode=result.returncode,
    )
