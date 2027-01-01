"""Rustdoc orchestration helpers for Rust tool runs."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from amussis.base.runtime_state import (
    ChildProcessDeadlineExceeded,
    cap_child_process_timeout,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    ToolRunResult,
)
from amussis.languages.rust.tools_callbacks import (
    _CargoRunner,
    _ConsolidatedRunner,
    _MetadataRunner,
    _PerPackageRunner,
)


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
    run_cargo_fn: _CargoRunner,
    build_command_fn: Callable[[str], str],
    filter_entries_fn: Callable[[list[dict[str, Any]], Path], list[dict[str, Any]]],
    parse_messages_fn: Callable[[str, Path], Any],
) -> ToolRunResult:
    """Subset-scope fallback: one `cargo rustdoc` per package, deadline-bounded.

    On budget exhaustion the loop stops and reports `tool_timeout` with the
    entries collected so far — the same reduced-coverage shape as a
    mid-loop tool failure, never a crash or a silent clean zero.
    """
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
    consolidated_fn: _ConsolidatedRunner,
    per_package_fn: _PerPackageRunner,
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
    run_metadata_fn: _MetadataRunner,
    consolidated_fn: _ConsolidatedRunner,
    per_package_fn: _PerPackageRunner,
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
