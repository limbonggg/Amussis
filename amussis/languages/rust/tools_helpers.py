"""Execution helpers for Rust cargo tool runs."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
)
from amussis.base.runtime_state import (
    ChildProcessDeadlineExceeded,
    cap_child_process_timeout,
)
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    ToolRunResult,
    output_truncated_message,
    run_tool_result,
)
from amussis.languages.rust.support_manifest import (
    _extract_workspace_rustdoc_packages,
)


def _metadata_failure(
    result: ToolRunResult,
) -> tuple[ToolRunResult, list[str], list[str], dict[str, str]]:
    return result, [], [], {}


def _metadata_spawn_failure(exc: BaseException) -> ToolRunResult:
    if isinstance(exc, UnsafeToolInvocationError):
        error_kind = "unsafe_tool_invocation"
    elif isinstance(exc, FileNotFoundError):
        error_kind = "tool_not_found"
    else:
        error_kind = "tool_timeout"
    return ToolRunResult(
        entries=[], status="error", error_kind=error_kind, message=str(exc)
    )


def _metadata_timeout_and_refusal(
    timeout_seconds: float, capabilities: tuple[str, ...]
) -> tuple[float | None, ToolRunResult | None]:
    try:
        timeout = cap_child_process_timeout(timeout_seconds)
    except ChildProcessDeadlineExceeded:
        return None, ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_timeout",
            message="scan child-process deadline exhausted before cargo metadata",
        )
    refusal = tool_execution_refusal(capabilities)
    if refusal is not None:
        return None, ToolRunResult(
            entries=[],
            status="error",
            error_kind=TOOL_EXECUTION_REFUSED_KIND,
            message=refusal,
        )
    return timeout, None


def _spawn_metadata_process(
    runner: Callable[..., Any],
    metadata_argv: list[str],
    workspace_root: Path,
    timeout_seconds: float,
    *,
    spawn_prep_fn: Callable[[list[str]], Any],
) -> tuple[Any, ToolRunResult | None]:
    try:
        result = runner(
            spawn_prep_fn(metadata_argv),
            shell=False,
            cwd=str(workspace_root),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=build_child_env(),
        )
    except (
        FileNotFoundError,
        subprocess.TimeoutExpired,
        UnsafeToolInvocationError,
    ) as exc:
        return None, _metadata_spawn_failure(exc)
    return result, None


def _metadata_nonzero_failure(result: Any, output: str) -> ToolRunResult:
    preview = " ".join(output.split())
    suffix = (
        f": {preview[:160].rstrip()}..."
        if len(preview) > 160
        else f": {preview}"
        if preview
        else ""
    )
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_failed_unparsed_output",
        message=f"cargo metadata exited with code {result.returncode}{suffix}",
        returncode=result.returncode,
    )


def _metadata_result_error(result: Any) -> ToolRunResult | None:
    if getattr(result, "truncated", False):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="output_truncated",
            message=output_truncated_message(tool="cargo metadata"),
            returncode=result.returncode,
        )
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode not in (0, None):
        return _metadata_nonzero_failure(result, output)
    return None


def _parse_metadata_json(
    result: Any,
) -> tuple[dict[str, Any] | None, ToolRunResult | None]:
    try:
        data = json.loads(result.stdout or "")
    except json.JSONDecodeError as exc:
        return None, ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_error",
            message=str(exc),
            returncode=result.returncode,
        )
    if not isinstance(data, dict):
        return None, ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_shape_error",
            message="cargo metadata returned non-object JSON",
            returncode=result.returncode,
        )
    return data, None


def _workspace_id_to_name(
    data: dict[str, Any], workspace_members: set[Any]
) -> dict[str, str]:
    id_to_name: dict[str, str] = {}
    for package in data.get("packages") or []:
        if not isinstance(package, dict):
            continue
        if package.get("id") not in workspace_members:
            continue
        if not isinstance(package.get("name"), str):
            continue
        id_to_name[str(package["id"])] = str(package["name"])
    return id_to_name


def _metadata_package_results(
    data: dict[str, Any], scan_path: Path, workspace_root: Path
) -> tuple[list[str], list[str], dict[str, str]]:
    scoped_path = scan_path if scan_path.resolve() != workspace_root else None
    workspace_members = set(data.get("workspace_members") or [])
    id_to_name = _workspace_id_to_name(data, workspace_members)
    return (
        _extract_workspace_rustdoc_packages(data, scoped_path),
        _extract_workspace_rustdoc_packages(data, None),
        id_to_name,
    )


def _timeout_output_text(exc: subprocess.TimeoutExpired) -> str:
    output = exc.stdout or ""
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output


def _run_cargo_metadata_impl(
    scan_path: Path,
    *,
    run_subprocess: SubprocessRun | None,
    timeout_seconds: float,
    runner_fallback: Callable[..., Any],
    workspace_root_fn: Callable[[Path], Path],
    resolve_argv_fn: Callable[..., list[str]],
    argv_unresolvable_fn: Callable[[list[str]], bool],
    spawn_prep_fn: Callable[[list[str]], Any],
    metadata_command: str,
    capabilities: tuple[str, ...],
) -> tuple[ToolRunResult | None, list[str], list[str], dict[str, str]]:
    runner = run_subprocess if run_subprocess is not None else runner_fallback
    workspace_root = workspace_root_fn(scan_path)
    metadata_argv = resolve_argv_fn(metadata_command, scan_root=workspace_root)
    if argv_unresolvable_fn(metadata_argv):
        return _metadata_failure(
            ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_not_found",
                message="cargo not found outside the scanned tree",
            )
        )
    timeout, precondition_error = _metadata_timeout_and_refusal(
        timeout_seconds, capabilities
    )
    if precondition_error is not None or timeout is None:
        assert precondition_error is not None
        return _metadata_failure(precondition_error)
    result, spawn_error = _spawn_metadata_process(
        runner,
        metadata_argv,
        workspace_root,
        timeout,
        spawn_prep_fn=spawn_prep_fn,
    )
    if spawn_error is not None:
        return _metadata_failure(spawn_error)
    result_error = _metadata_result_error(result)
    if result_error is not None:
        return _metadata_failure(result_error)
    data, parse_error = _parse_metadata_json(result)
    if parse_error is not None:
        return _metadata_failure(parse_error)
    assert data is not None
    packages, all_packages, id_to_name = _metadata_package_results(
        data, scan_path, workspace_root
    )
    return None, packages, all_packages, id_to_name


def _finalize_cargo_result(
    result: ToolRunResult,
    partial_output: str,
    parser: Callable[[str, Path], Any],
    scan_path: Path,
) -> ToolRunResult:
    if result.error_kind == "tool_timeout" and partial_output:
        parsed = parser(partial_output, scan_path)
        parsed_entries, parsed_meta = (
            parsed if isinstance(parsed, tuple) else (parsed, result.meta)
        )
        return replace(result, entries=parsed_entries, meta=parsed_meta)
    if result.returncode not in (0, None) and result.status != "error":
        return replace(
            result,
            status="error",
            error_kind="tool_failed",
            message=f"Cargo exited with code {result.returncode}; diagnostics are partial",
        )
    return result


def _run_cargo_result_impl(
    command: str,
    scan_path: Path,
    parser: Callable[[str, Path], Any],
    *,
    run_subprocess: SubprocessRun | None,
    timeout_seconds: float | None,
    env_overlay: dict[str, str] | None,
    runner_fallback: Callable[..., Any],
    has_manifest_fn: Callable[[Path], bool],
    no_manifest_fn: Callable[[Path], ToolRunResult],
    scope_command_fn: Callable[[str, Path], str],
    resolve_timeout_fn: Callable[
        [float | None], tuple[float | None, ToolRunResult | None]
    ],
    workspace_root_fn: Callable[[Path], Path],
    capabilities: tuple[str, ...],
) -> ToolRunResult:
    if not has_manifest_fn(scan_path):
        return no_manifest_fn(scan_path)
    timeout, timeout_error = resolve_timeout_fn(timeout_seconds)
    if timeout_error is not None or timeout is None:
        assert timeout_error is not None
        return timeout_error
    runner = run_subprocess if run_subprocess is not None else runner_fallback
    partial_output = ""

    def run(args: Any, **kwargs: Any) -> Any:
        nonlocal partial_output
        kwargs["timeout"] = timeout
        kwargs["env"] = build_child_env(env_overlay)
        try:
            return runner(args, **kwargs)
        except subprocess.TimeoutExpired as exc:
            partial_output = _timeout_output_text(exc)
            raise

    command = scope_command_fn(command, scan_path)
    result = run_tool_result(
        command,
        workspace_root_fn(scan_path),
        lambda output, _: parser(output, scan_path),
        run_subprocess=run,
        capabilities=capabilities,
    )
    return _finalize_cargo_result(result, partial_output, parser, scan_path)
