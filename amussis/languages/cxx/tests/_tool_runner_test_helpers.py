"""Shared helpers for CXX tool-runner tests."""

from __future__ import annotations

import shlex
import time
from typing import Any

from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult


def route_argv_through_result(monkeypatch: Any, module: Any) -> None:
    """Route the Windows argv seam through *module*'s result seam."""

    def _fake_argv(tool, args, path, parser, **kwargs):
        return module.run_tool_result(
            shlex.join([tool, *args]), path, parser, **kwargs
        )

    monkeypatch.setattr(module, "run_tool_argv", _fake_argv, raising=True)


def patch_run_tool_result(monkeypatch: Any, module: Any, fake: Any) -> None:
    """Replace *module*'s tool-result seam with *fake*."""
    monkeypatch.setattr(module, "run_tool_result", fake, raising=True)


def ok_result(entries: list[dict[str, Any]], *, returncode: int = 0) -> ToolRunResult:
    return ToolRunResult(entries=entries, status="ok", returncode=returncode)


def empty_result() -> ToolRunResult:
    return ToolRunResult(entries=[], status="empty", returncode=0)


def timeout_result(*, message: str = "timeout") -> ToolRunResult:
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_timeout",
        message=message,
        returncode=1,
    )


def failure_result(
    error_kind: str, message: str, *, returncode: int = 1
) -> ToolRunResult:
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind=error_kind,
        message=message,
        returncode=returncode,
    )


def deadline_flip_fake(runtime: Any, calls: list[str], result: ToolRunResult) -> Any:
    """Build a tool-result fake that expires *runtime*'s deadline on call."""

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        runtime.child_process_deadline = time.monotonic() - 1
        return result

    return _fake_run_tool_result


__all__ = [
    "deadline_flip_fake",
    "empty_result",
    "failure_result",
    "ok_result",
    "patch_run_tool_result",
    "route_argv_through_result",
    "timeout_result",
]
