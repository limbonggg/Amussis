"""External command execution helpers for generic language plugins."""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess  # nosec B404
import sys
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

SubprocessRun = Callable[..., subprocess.CompletedProcess[str]]
ToolParser = Callable[[str, Path], list[dict] | tuple[list[dict], dict]]

_SHELL_META_CHARS = re.compile(r"[|&;<>()$`\n]")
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


def _shell_argv(cmd: str) -> list[str]:
    """Return a platform-appropriate shell argv for shell-meta commands."""
    if os.name == "nt":
        return ["cmd.exe", "/d", "/s", "/c", cmd]
    return ["/bin/sh", "-c", cmd]


def resolve_command_argv(cmd: str) -> list[str]:
    """Return argv for subprocess.run without relying on shell=True."""
    if _SHELL_META_CHARS.search(cmd):
        return _shell_argv(cmd)
    try:
        argv = shlex.split(cmd, posix=os.name != "nt")
    except ValueError:
        return _shell_argv(cmd)
    if os.name == "nt":
        # Non-POSIX splitting keeps surrounding quotes inside the token, so
        # callers that quote a path with shlex.quote (POSIX single quotes) or
        # with double quotes would hand the quote characters to the tool as
        # part of the argument. Strip both forms; Windows command lines quote
        # with double quotes and shlex.quote produces single ones.
        argv = [
            arg[1:-1] if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "\"'" else arg
            for arg in argv
        ]
        if argv:
            # Resolve Windows shims (npx.CMD, yarn.CMD, ...) to their full
            # path: subprocess.run(shell=False) does not perform PATHEXT
            # lookup, so a bare "npx" would raise FileNotFoundError even
            # when the shim is on PATH (#714).
            resolved = shutil.which(argv[0])
            if resolved:
                argv = [resolved, *argv[1:]]
    return argv if argv else _shell_argv(cmd)


def python_module_launcher(module: str) -> list[str]:
    """argv prefix that runs an installed *module* under this interpreter.

    ``python -m`` puts the current directory first on ``sys.path``, and every
    caller of this helper runs the tool with ``cwd`` set to the *scanned*
    project root. A repository that ships ``<module>.py`` (or a ``<module>/``
    package) at its root was therefore *imported and executed* by the scan
    instead of the installed tool: arbitrary code execution from repository
    content, reachable from a plain clone with no flag and no trust prompt.
    ``-P`` (Python 3.11+, the floor declared in ``pyproject.toml``) keeps the
    current directory off ``sys.path`` while leaving ``PYTHONPATH`` and
    site-packages resolution alone, so a venv-local install is still found.

    Use this for every ``python -m <third-party tool>`` launch. A module that
    is *meant* to resolve from the project (``-m amussis``) is not a tool
    launch and does not belong here.
    """
    return [sys.executable, "-P", "-m", module]


def _output_preview(output: str, *, limit: int = 160) -> str:
    """Return a compact one-line preview of tool output for diagnostics."""
    text = " ".join(output.split())
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}..."


def run_tool_result(
    cmd: str,
    path: Path,
    parser: ToolParser,
    *,
    run_subprocess: SubprocessRun | None = None,
) -> ToolRunResult:
    """Run an external tool and parse its output with explicit failure status."""
    runner = run_subprocess or subprocess.run
    try:
        result = runner(
            resolve_command_argv(cmd),
            shell=False,
            cwd=str(path),
            capture_output=True,
            text=True,
            # Linters emit UTF-8 regardless of platform. Without an explicit
            # encoding, text mode decodes with the locale codec, which raises
            # UnicodeDecodeError on a non-ASCII byte (cp1252 on Windows) and
            # kills the reader thread mid-scan.
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except FileNotFoundError as exc:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_not_found",
            message=str(exc),
        )
    except subprocess.TimeoutExpired as exc:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_timeout",
            message=str(exc),
        )
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    # Parse stdout when it has content (structured JSON tools always write
    # there).  Fall back to combined stdout+stderr only when stdout is empty,
    # so that tools which emit diagnostics to stderr don't corrupt the JSON
    # parse input while still being treated as "no output" when truly silent.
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
        return ToolRunResult(
            entries=[],
            status="empty",
            returncode=result.returncode,
        )
    try:
        parsed = parser(parse_input, path)
    except ToolParserError as exc:
        logger.debug("Parser decode error for tool output: %s", exc)
        # The raw decode error ("could not decode JSON") hides the real cause,
        # which is in the tool's own output (a missing config file, a bad flag).
        # Name it, bounded the same way `tool_failed_unparsed_output` does.
        preview = _output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_error",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=result.returncode,
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.debug("Skipping tool output due to parser exception: %s", exc)
        preview = _output_preview(combined)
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
    if not parsed_entries:
        if result.returncode not in (0, None):
            preview = _output_preview(combined)
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_unparsed_output",
                message=(
                    f"tool exited with code {result.returncode} and produced no parseable entries"
                    + (f": {preview}" if preview else "")
                ),
                returncode=result.returncode,
            )
        return ToolRunResult(
            entries=[],
            status="empty",
            meta=meta,
            returncode=result.returncode,
        )
    # External tools discover their own files and may ignore our exclusions.
    # Filter only after validating parsed output: a nonzero lint result whose
    # diagnostics are all excluded is still a successful, empty detector run.
    exclusions = get_exclusions()
    if exclusions:
        parsed_entries = [
            entry
            for entry in parsed_entries
            if not any(
                matches_exclusion(
                    rel(resolve_scan_file(entry["file"], scan_root=path)), exclusion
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


__all__ = [
    "SubprocessRun",
    "ToolRunResult",
    "python_module_launcher",
    "resolve_command_argv",
    "run_tool_result",
]
