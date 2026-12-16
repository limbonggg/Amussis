"""Direct-argv execution shared by generic and C/C++ external tools.

The shared string runner (:func:`run_tool_result`) tokenizes a command
string, but a shell-metacharacter routes it through a shell. This module
spawns a real argv list instead: the tool is resolved outside the scanned
tree, and the list reaches the bounded runner with no shell parsing the
arguments. On Windows a ``.cmd``/``.bat`` shim still routes through
``cmd.exe`` via :func:`prepare_spawn_command`; because no literal-argv
guarantee exists there, a shim invocation whose arguments carry cmd.exe
metacharacters is refused instead of spawned. ``%`` is included because
``cmd.exe`` expands ``%VAR%`` even inside double quotes.
"""

from __future__ import annotations

import ntpath
import subprocess  # nosec B404
from collections.abc import Iterable
from pathlib import Path

from amussis.base.exec_resolution import build_child_env
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.generic_parts import tool_runner as _tool_runner
from amussis.languages._framework.generic_parts.tool_result import (
    AcceptedExitCodes,
    ToolParser,
    ToolRunResult,
    result_from_completed_run,
)

_CMD_META_CHARS = frozenset('&|<>^%"\r\n')


def _is_batch_shim(path: str) -> bool:
    return ntpath.splitext(path)[1].lower() in {".cmd", ".bat"}


def _shim_refusal(tool_name: str, argv: list[str]) -> ToolRunResult | None:
    if not argv or not _is_batch_shim(argv[0]):
        return None
    if not any(char in _CMD_META_CHARS for arg in argv for char in arg):
        return None
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="unsafe_tool_invocation",
        message=(
            f"tool {tool_name!r} resolves to a batch shim and an argument "
            "contains cmd.exe metacharacters; refusing to spawn it "
            "through cmd.exe"
        ),
    )


def _spawn_argv(
    argv: list[str],
    scan_root: Path,
    parser: ToolParser,
    *,
    run_subprocess,
    accepted_exit_codes: AcceptedExitCodes,
) -> ToolRunResult:
    runner = run_subprocess or _tool_runner.run_bounded
    try:
        result = runner(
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
    return result_from_completed_run(
        result,
        parser,
        scan_root,
        accepted_exit_codes=accepted_exit_codes,
    )


def run_tool_argv(
    tool: str,
    args: list[str],
    scan_root: Path,
    parser: ToolParser,
    *,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
    accepted_exit_codes: AcceptedExitCodes = None,
    run_subprocess=None,
) -> ToolRunResult:
    """Run bare *tool* with *args* as a literal argv list, no shell string."""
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
    refusal_result = _shim_refusal(resolved, argv)
    if refusal_result is not None:
        return refusal_result
    return _spawn_argv(
        argv,
        scan_root,
        parser,
        run_subprocess=run_subprocess,
        accepted_exit_codes=accepted_exit_codes,
    )


def run_tool_command_argv(
    cmd: str,
    target_files: Iterable[Path | str],
    scan_root: Path,
    parser: ToolParser,
    *,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
    accepted_exit_codes: AcceptedExitCodes = None,
    run_subprocess=None,
) -> ToolRunResult:
    """Run a direct-argv *cmd* with absolute *target_files* appended.

    Shell syntax in *cmd* is refused: file arguments are only safe when the
    command reaches the spawn as a literal list. With no target files the
    tool is neither resolved nor spawned.
    """
    root = Path(scan_root).resolve()
    files: list[str] = []
    for filepath in target_files:
        candidate = Path(filepath)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (root / candidate).resolve()
        )
        files.append(str(resolved))
    if not files:
        return ToolRunResult(entries=[], status="empty")
    refusal = tool_execution_refusal(capabilities)
    if refusal is not None:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind=TOOL_EXECUTION_REFUSED_KIND,
            message=refusal,
        )
    direct = _tool_runner.resolve_direct_command_argv(cmd, scan_root=scan_root)
    if direct is None:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="unsafe_tool_invocation",
            message=(
                "target_files tools require a direct argv command without shell "
                "syntax; refusing to invoke a shell with file arguments"
            ),
        )
    if _tool_runner.is_unresolvable_argv(direct):
        tool_name = direct[1] if len(direct) > 1 else cmd
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_not_found",
            message=f"tool {tool_name!r} not found outside the scanned tree",
        )
    argv = [*direct, *files]
    refusal_result = _shim_refusal(direct[0], argv)
    if refusal_result is not None:
        return refusal_result
    return _spawn_argv(
        argv,
        scan_root,
        parser,
        run_subprocess=run_subprocess,
        accepted_exit_codes=accepted_exit_codes,
    )


__all__ = ["run_tool_argv", "run_tool_command_argv"]
