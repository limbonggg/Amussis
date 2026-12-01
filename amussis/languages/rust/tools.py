"""Shared Rust tool command strings and run orchestration."""

from __future__ import annotations

import json
import math
import os
import shlex
import subprocess  # nosec B404
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    ToolRunResult,
    resolve_command_argv,
    run_tool_result,
)
from amussis.languages.rust.support_manifest import (
    find_manifest_dir,
    find_workspace_root,
)
from amussis.languages.rust.tools_cfg_parser import (
    _block_comment_end as _block_comment_end,
)
from amussis.languages.rust.tools_cfg_parser import (
    _find_matching_delimiter as _find_matching_delimiter,
)
from amussis.languages.rust.tools_cfg_parser import (
    _line_end as _line_end,
)
from amussis.languages.rust.tools_cfg_parser import (
    _looks_like_char_literal_start as _looks_like_char_literal_start,
)
from amussis.languages.rust.tools_cfg_parser import (
    _looks_like_raw_string_start as _looks_like_raw_string_start,
)
from amussis.languages.rust.tools_cfg_parser import (
    _quoted_string_end as _quoted_string_end,
)
from amussis.languages.rust.tools_cfg_parser import (
    _raw_string_end as _raw_string_end,
)
from amussis.languages.rust.tools_messages import (
    parse_cargo_errors,
    parse_clippy_messages,
    parse_rustdoc_messages,
)

CLIPPY_WARNING_CMD = (
    "cargo clippy --workspace --all-targets --all-features --message-format=json --no-deps "
    "-- -W clippy::pedantic -W clippy::cargo -W clippy::unwrap_used "
    "-W clippy::expect_used -W clippy::panic -W clippy::todo -W clippy::unimplemented "
    "2>&1"
)

CARGO_ERROR_CMD = (
    "cargo check --workspace --all-targets --all-features --message-format=json 2>&1"
)

RUSTDOC_WARNING_CMD = (
    "cargo rustdoc --package {package} --all-features --lib --message-format=json "
    "-- -D rustdoc::broken_intra_doc_links "
    "-D rustdoc::private_intra_doc_links "
    "-W rustdoc::missing_crate_level_docs 2>&1"
)

_CARGO_METADATA_CMD = "cargo metadata --format-version=1 --no-deps"

_LIB_TARGET_KINDS = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}


def build_rustdoc_warning_cmd(package: str) -> str:
    """Build a `cargo rustdoc` command for one workspace package."""
    return RUSTDOC_WARNING_CMD.format(package=shlex.quote(package))


def scope_cargo_command(command: str, scan_path: Path) -> str:
    """Select the enclosing member for a member scan, not every workspace crate."""
    manifest_dir = find_manifest_dir(scan_path)
    if manifest_dir is None or manifest_dir.resolve() == find_workspace_root(scan_path):
        return command
    manifest = shlex.quote(str((manifest_dir / "Cargo.toml").resolve()))
    return command.replace("--workspace", f"--manifest-path {manifest}", 1)


def run_cargo_result(
    command: str,
    scan_path: Path,
    parser: Callable[[str, Path], list[dict]],
    *,
    run_subprocess: SubprocessRun | None = None,
) -> ToolRunResult:
    """Run scoped Cargo without mistaking partial diagnostics for full coverage."""
    try:
        timeout = float(os.environ.get("AMUSSIS_RUST_TOOL_TIMEOUT", "120"))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
    except ValueError:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_configuration",
            message="AMUSSIS_RUST_TOOL_TIMEOUT must be a positive number of seconds",
        )

    runner = run_subprocess or subprocess.run
    partial_output = ""

    def run(args, **kwargs):
        nonlocal partial_output
        kwargs["timeout"] = timeout
        try:
            return runner(args, **kwargs)
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or ""
            partial_output = (
                output.decode(errors="replace") if isinstance(output, bytes) else output
            )
            raise

    command = scope_cargo_command(command, scan_path).removesuffix(" 2>&1")
    result = run_tool_result(
        command,
        find_workspace_root(scan_path),
        lambda output, _: parser(output, scan_path),
        run_subprocess=run,
    )
    if result.error_kind == "tool_timeout" and partial_output:
        return replace(result, entries=parser(partial_output, scan_path))
    if result.returncode not in (0, None) and result.status != "error":
        return replace(
            result,
            status="error",
            error_kind="tool_failed",
            message=f"Cargo exited with code {result.returncode}; diagnostics are partial",
        )
    return result


def _entry_file_exists(entry: dict[str, Any], workspace_root: Path) -> bool:
    file_name = entry.get("file")
    if not isinstance(file_name, str) or not file_name.strip():
        return False
    path = Path(file_name)
    if path.is_absolute():
        return path.is_file()
    return (workspace_root / path).is_file()


def _filter_existing_rustdoc_entries(
    entries: list[dict[str, Any]],
    workspace_root: Path,
) -> list[dict[str, Any]]:
    """Keep rustdoc diagnostics only when their primary span exists on disk."""
    return [entry for entry in entries if _entry_file_exists(entry, workspace_root)]


def _extract_workspace_rustdoc_packages(
    payload: dict[str, Any], scan_path: Path | None = None
) -> list[str]:
    workspace_members = set(payload.get("workspace_members") or [])
    packages: list[str] = []
    for package in payload.get("packages") or []:
        if not isinstance(package, dict) or package.get("id") not in workspace_members:
            continue
        if scan_path is not None:
            manifest_path = package.get("manifest_path")
            if not isinstance(manifest_path, str):
                continue
            package_root = Path(manifest_path).resolve().parent
            scan_root = scan_path.resolve()
            if not (
                package_root.is_relative_to(scan_root)
                or scan_root.is_relative_to(package_root)
            ):
                continue
        name = package.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        targets = package.get("targets") or []
        has_lib_target = False
        for target in targets:
            if not isinstance(target, dict):
                continue
            kinds = {str(kind) for kind in target.get("kind") or []}
            crate_types = {str(kind) for kind in target.get("crate_types") or []}
            if kinds & _LIB_TARGET_KINDS or crate_types & _LIB_TARGET_KINDS:
                has_lib_target = True
                break
        if has_lib_target:
            packages.append(name.strip())
    return sorted(dict.fromkeys(packages))


def _run_cargo_metadata(
    scan_path: Path,
    *,
    run_subprocess: SubprocessRun | None = None,
) -> tuple[ToolRunResult | None, list[str]]:
    runner: Callable[..., subprocess.CompletedProcess[str]] = run_subprocess or subprocess.run
    workspace_root = find_workspace_root(scan_path)
    try:
        result = runner(
            resolve_command_argv(_CARGO_METADATA_CMD),
            shell=False,
            cwd=str(workspace_root),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except FileNotFoundError as exc:
        return (
            ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_not_found",
                message=str(exc),
            ),
            [],
        )
    except subprocess.TimeoutExpired as exc:
        return (
            ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_timeout",
                message=str(exc),
            ),
            [],
        )

    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode not in (0, None):
        preview = " ".join(output.split())
        return (
            ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_unparsed_output",
                message=(
                    f"cargo metadata exited with code {result.returncode}"
                    + (f": {preview[:160].rstrip()}..." if len(preview) > 160 else f": {preview}" if preview else "")
                ),
                returncode=result.returncode,
            ),
            [],
        )
    try:
        data = json.loads(result.stdout or "")
    except json.JSONDecodeError as exc:
        return (
            ToolRunResult(
                entries=[],
                status="error",
                error_kind="parser_error",
                message=str(exc),
                returncode=result.returncode,
            ),
            [],
        )
    if not isinstance(data, dict):
        return (
            ToolRunResult(
                entries=[],
                status="error",
                error_kind="parser_shape_error",
                message="cargo metadata returned non-object JSON",
                returncode=result.returncode,
            ),
            [],
        )
    scoped_path = scan_path if scan_path.resolve() != workspace_root else None
    return None, _extract_workspace_rustdoc_packages(data, scoped_path)


def run_rustdoc_result(
    scan_path: Path,
    *,
    run_subprocess: SubprocessRun | None = None,
) -> ToolRunResult:
    """Run `cargo rustdoc` once per workspace library package."""
    metadata_error, packages = _run_cargo_metadata(scan_path, run_subprocess=run_subprocess)
    if metadata_error is not None:
        return metadata_error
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

    entries: list[dict[str, Any]] = []
    failure: ToolRunResult | None = None
    returncode = 0
    for package in packages:
        result = run_cargo_result(
            build_rustdoc_warning_cmd(package),
            scan_path,
            parse_rustdoc_messages,
            run_subprocess=run_subprocess,
        )
        entries.extend(_filter_existing_rustdoc_entries(result.entries, scan_path))
        if result.status == "error":
            message = result.message or "cargo rustdoc failed"
            if failure is None:
                failure = replace(result, message=f"{package}: {message}")
        if result.status == "ok":
            if result.returncode not in (0, None):
                returncode = result.returncode
    if failure is not None:
        return replace(failure, entries=entries)
    if not entries:
        return ToolRunResult(entries=[], status="empty", returncode=returncode)
    return ToolRunResult(entries=entries, status="ok", returncode=returncode)


__all__ = [
    "build_rustdoc_warning_cmd",
    "CARGO_ERROR_CMD",
    "CLIPPY_WARNING_CMD",
    "RUSTDOC_WARNING_CMD",
    "parse_cargo_errors",
    "parse_clippy_messages",
    "parse_rustdoc_messages",
    "run_cargo_result",
    "run_rustdoc_result",
]
