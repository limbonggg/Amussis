"""Post-import follow-up scan re-entry for the review import flow.

Salvaged from the removed external-runner layer: the follow-up scan is a
plain ``amussis scan`` subprocess, not an LLM runner. It just runs — a
plain scan is never gated on queue contents — pinned to the imported state
file, and a child failure never becomes the review command's own exit code
— it surfaces as exit 1 with ``details.child_exit_code``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.exec_resolution import UnsafeToolInvocationError, build_child_env
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.base.runtime_state import current_runtime_context

FOLLOWUP_SCAN_TIMEOUT_SECONDS = 45 * 60


@dataclass(frozen=True)
class FollowupScanDeps:
    project_root: Path
    timeout_seconds: int
    python_executable: str
    subprocess_run: Callable[..., Any]
    timeout_error: type[BaseException]
    colorize_fn: Callable[[str, str], str]


def run_followup_scan(
    *,
    lang_name: str,
    scan_path: str,
    deps: FollowupScanDeps,
    state_file: str | Path | None = None,
) -> int:
    """Run an eligible follow-up scan."""
    scan_cmd = [
        deps.python_executable,
        "-P",
        "-m",
        "amussis",
        "--lang",
        lang_name,
        "scan",
        "--path",
        scan_path,
    ]
    if state_file is not None:
        scan_cmd.extend(["--state", str(Path(state_file).resolve())])
    # The child is a fresh process: CLI-only consent from the parent
    # review invocation lives in this process's ambient RuntimeContext
    # (env-based consent also inherits via build_child_env below), so
    # forward the established decision explicitly or the child scan
    # would run trusted and execute the very tools the parent refused.
    consent = current_runtime_context()
    if consent.untrusted_project:
        scan_cmd.append("--untrusted-project")
        for capability in sorted(consent.allowed_tool_capabilities):
            scan_cmd.extend(["--allow-tool-execution", capability])
    print(deps.colorize_fn("\n  Running follow-up scan...", "bold"), file=sys.stderr)
    try:
        result = deps.subprocess_run(
            scan_cmd,
            cwd=str(deps.project_root),
            timeout=deps.timeout_seconds,
            env=build_child_env(),
            capture_output=False,
        )
    except deps.timeout_error:
        print(
            deps.colorize_fn(
                f"  Follow-up scan timed out after {deps.timeout_seconds}s.",
                "yellow",
            ),
            file=sys.stderr,
        )
        return 124
    except (OSError, UnsafeToolInvocationError) as exc:
        print(
            deps.colorize_fn(f"  Follow-up scan failed: {exc}", "red"),
            file=sys.stderr,
        )
        return 1
    return int(getattr(result, "returncode", 0) or 0)


def run_followup_scan_or_raise(
    *,
    lang_name: str,
    scan_path: str,
    state_file: str | Path | None,
    deps: FollowupScanDeps,
    error_message: str,
) -> None:
    """Run the post-import follow-up scan; raise CommandError on child failure."""
    code = run_followup_scan(
        lang_name=lang_name,
        scan_path=scan_path,
        state_file=state_file,
        deps=deps,
    )
    if code != 0:
        raise CommandError(
            error_message.format(code=code),
            exit_code=EXIT_FAILURE,
            details={"child_exit_code": code},
        )


__all__ = [
    "FOLLOWUP_SCAN_TIMEOUT_SECONDS",
    "FollowupScanDeps",
    "run_followup_scan",
    "run_followup_scan_or_raise",
]
