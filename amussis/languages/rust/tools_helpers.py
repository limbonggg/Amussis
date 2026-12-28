"""Execution helpers for Rust cargo and rustdoc tool runs."""

from __future__ import annotations

import json
import subprocess
import time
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


def _rustdoc_budget_exhausted(package: str, budget: float) -> ToolRunResult:
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_timeout",
        message=f"rustdoc phase budget of {budget:g}s exhausted before {package}",
    )


def _resolve_rustdoc_phase(
    resolve_timeout_fn: Callable[
        [float | None], tuple[float | None, ToolRunResult | None]
    ],
    phase_budget_fn: Callable[[float], tuple[float | None, ToolRunResult | None]],
) -> tuple[tuple[float, float] | None, ToolRunResult | None]:
    tool_timeout, timeout_error = resolve_timeout_fn(None)
    if timeout_error is not None or tool_timeout is None:
        assert timeout_error is not None
        return None, timeout_error
    budget, budget_error = phase_budget_fn(tool_timeout)
    if budget_error is not None or budget is None:
        assert budget_error is not None
        return None, budget_error
    try:
        budget = cap_child_process_timeout(budget)
    except ChildProcessDeadlineExceeded:
        return None, ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_timeout",
            message="scan child-process deadline exhausted before cargo metadata",
        )
    return (tool_timeout, budget), None


def _record_package_failure(
    failure: ToolRunResult | None,
    result: ToolRunResult,
    package: str,
) -> ToolRunResult | None:
    if result.status != "error" or failure is not None:
        return failure
    message = result.message or "cargo rustdoc failed"
    return replace(result, message=f"{package}: {message}")


def _record_package_returncode(result: ToolRunResult, returncode: int) -> int:
    if result.status == "ok" and result.returncode not in (0, None):
        return result.returncode
    return returncode


def _finish_per_package_result(
    entries: list[dict[str, Any]],
    failure: ToolRunResult | None,
    returncode: int,
) -> ToolRunResult:
    if failure is not None:
        return replace(failure, entries=entries)
    if not entries:
        return ToolRunResult(entries=[], status="empty", returncode=returncode)
    return ToolRunResult(entries=entries, status="ok", returncode=returncode)


def _run_rustdoc_per_package_impl(
    scan_path: Path,
    packages: list[str],
    *,
    deadline: float,
    budget: float,
    tool_timeout: float,
    run_subprocess: SubprocessRun | None,
    run_cargo_fn: Callable[..., ToolRunResult],
    build_command_fn: Callable[[str], str],
    filter_entries_fn: Callable[[list[dict[str, Any]], Path], list[dict[str, Any]]],
    parse_messages_fn: Callable[[str, Path], Any],
) -> ToolRunResult:
    entries: list[dict[str, Any]] = []
    failure: ToolRunResult | None = None
    returncode = 0
    for package in packages:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if failure is None:
                failure = _rustdoc_budget_exhausted(package, budget)
            break
        result = run_cargo_fn(
            build_command_fn(package),
            scan_path,
            parse_messages_fn,
            run_subprocess=run_subprocess,
            timeout_seconds=min(tool_timeout, remaining),
        )
        entries.extend(filter_entries_fn(result.entries, scan_path.resolve()))
        failure = _record_package_failure(failure, result, package)
        returncode = _record_package_returncode(result, returncode)
    return _finish_per_package_result(entries, failure, returncode)


def _dispatch_rustdoc_scope(
    scan_path: Path,
    packages: list[str],
    all_packages: list[str],
    id_to_name: dict[str, str],
    *,
    deadline: float,
    budget: float,
    tool_timeout: float,
    run_subprocess: SubprocessRun | None,
    consolidated_fn: Callable[..., ToolRunResult],
    per_package_fn: Callable[..., ToolRunResult],
) -> ToolRunResult:
    if not packages:
        return ToolRunResult(
            entries=[],
            status="empty",
            meta={
                "skipped": "no_library_packages",
                "message": "no library package in scope",
            },
            returncode=0,
        )
    if packages == all_packages:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return _rustdoc_budget_exhausted("cargo doc", budget)
        return consolidated_fn(
            scan_path,
            id_to_name,
            timeout_seconds=remaining,
            run_subprocess=run_subprocess,
        )
    return per_package_fn(
        scan_path,
        packages,
        deadline=deadline,
        budget=budget,
        tool_timeout=tool_timeout,
        run_subprocess=run_subprocess,
    )


def _run_rustdoc_result_impl(
    scan_path: Path,
    *,
    run_subprocess: SubprocessRun | None,
    resolve_timeout_fn: Callable[
        [float | None], tuple[float | None, ToolRunResult | None]
    ],
    phase_budget_fn: Callable[[float], tuple[float | None, ToolRunResult | None]],
    run_metadata_fn: Callable[..., Any],
    consolidated_fn: Callable[..., ToolRunResult],
    per_package_fn: Callable[..., ToolRunResult],
) -> ToolRunResult:
    phase, phase_error = _resolve_rustdoc_phase(resolve_timeout_fn, phase_budget_fn)
    if phase_error is not None or phase is None:
        assert phase_error is not None
        return phase_error
    tool_timeout, budget = phase
    deadline = time.monotonic() + budget
    metadata_remaining = deadline - time.monotonic()
    if metadata_remaining <= 0:
        return _rustdoc_budget_exhausted("cargo metadata", budget)
    metadata_error, packages, all_packages, id_to_name = run_metadata_fn(
        scan_path,
        run_subprocess=run_subprocess,
        timeout_seconds=min(120.0, metadata_remaining),
    )
    if metadata_error is not None:
        return metadata_error
    return _dispatch_rustdoc_scope(
        scan_path,
        packages,
        all_packages,
        id_to_name,
        deadline=deadline,
        budget=budget,
        tool_timeout=tool_timeout,
        run_subprocess=run_subprocess,
        consolidated_fn=consolidated_fn,
        per_package_fn=per_package_fn,
    )
