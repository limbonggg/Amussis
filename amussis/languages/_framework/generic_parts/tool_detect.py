"""Tool invocation and detect-function plumbing for generic language plugins."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import CommandError
from amussis.languages._framework.generic_parts.tool_argv import (
    run_tool_command_argv,
)
from amussis.languages._framework.generic_parts.tool_files import discovered_target_files
from amussis.languages._framework.generic_parts.tool_result import (
    AcceptedExitCodes,
    ToolParser,
    ToolRunResult,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    run_tool_result,
)

FileFinder = Callable[[Path], list[str]]


def run_tool_for_path(
    cmd: str,
    path: Path,
    parser: ToolParser,
    *,
    file_finder: FileFinder | None = None,
    target_files: bool = False,
    run_subprocess: SubprocessRun | None = None,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
    accepted_exit_codes: AcceptedExitCodes = None,
) -> ToolRunResult:
    """Run *cmd* against *path*, using direct argv on target files when declared."""
    if not target_files:
        return run_tool_result(
            cmd,
            path,
            parser,
            run_subprocess=run_subprocess,
            capabilities=capabilities,
            accepted_exit_codes=accepted_exit_codes,
        )
    if not callable(file_finder):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_configuration",
            message="target_files tools require a file finder",
        )
    files = discovered_target_files(file_finder, path)
    if not files:
        return ToolRunResult(entries=[], status="empty")
    return run_tool_command_argv(
        cmd,
        files,
        path,
        parser,
        capabilities=capabilities,
        accepted_exit_codes=accepted_exit_codes,
        run_subprocess=run_subprocess,
    )


def tool_failure_message(cmd: str, result: ToolRunResult) -> str:
    """Explain that a failed tool run is not a clean result."""
    tool = cmd.split()[0] if cmd.split() else cmd
    kind = result.error_kind or "error"
    detail = result.message or "no detail"
    return (
        f"`{tool}` failed ({kind}), so its findings could not be read: {detail}\n"
        f"  Command: {cmd}\n"
        "  This is NOT a clean result. Install or configure the tool, then re-run."
    )


def _coerce_detect_path(path_or_args: Path | Any) -> Path:
    """Accept both generic detector Path calls and cmd_detect Namespace calls."""
    if isinstance(path_or_args, Path):
        return path_or_args
    raw_path = getattr(path_or_args, "path", path_or_args)
    return Path(raw_path)


def make_detect_fn(
    cmd: str,
    parser: ToolParser,
    *,
    run_subprocess: SubprocessRun | None = None,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
    file_finder: FileFinder | None = None,
    target_files: bool = False,
    accepted_exit_codes: AcceptedExitCodes = None,
) -> Callable:
    """Create a detect function that runs a tool with an optional injected runner.

    The returned function does not print: it returns the tool's findings as a
    list of entry dicts, and the caller owns the display (``cmd_detect`` renders
    them through ``display_entries``; fixers re-run it to compare before/after).

    A failed tool run is refused rather than reported as "no findings" -- but
    only on the ``cmd_detect`` call path (an argparse namespace, where the user
    asked for a report). Fixers call it with a ``Path`` and keep the tolerant
    behaviour they need to decide whether a fix worked.
    """

    def detect(path: Path | Any, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        from_command = not isinstance(path, Path)
        scan_path = _coerce_detect_path(path)
        result = run_tool_for_path(
            cmd,
            scan_path,
            parser,
            file_finder=file_finder,
            target_files=target_files,
            run_subprocess=run_subprocess,
            capabilities=capabilities,
            accepted_exit_codes=accepted_exit_codes,
        )
        if from_command and result.status == "error":
            raise CommandError(tool_failure_message(cmd, result))
        return list(result.entries)

    return detect


__all__ = [
    "FileFinder",
    "make_detect_fn",
    "run_tool_for_path",
    "tool_failure_message",
]
