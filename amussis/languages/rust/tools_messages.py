"""Cargo, clippy, and rustdoc JSON diagnostic parsers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.engine.contracts.zones import Zone
from amussis.languages.rust import tools_messages_helpers as _impl
from amussis.languages.rust.tools_messages_helpers import (
    _DEPENDENCY_RE as _DEPENDENCY_RE,
    _DEPENDENCY_VERSIONS_RE as _DEPENDENCY_VERSIONS_RE,
    _MISSING_FIELD_RE as _MISSING_FIELD_RE,
    _MISSING_PACKAGE_METADATA_RE as _MISSING_PACKAGE_METADATA_RE,
    _SNIPPET_LIMIT as _SNIPPET_LIMIT,
    _SUGGESTION_LIMIT as _SUGGESTION_LIMIT,
    _TEST_ZONE_EXEMPT_LINTS as _TEST_ZONE_EXEMPT_LINTS,
    _WORKSPACE_DEDUP_LINTS as _WORKSPACE_DEDUP_LINTS,
)


def _workspace_fact_slug(
    code: str, message: dict[str, Any]
) -> str:
    return _impl.workspace_fact_slug(code, message)


def _rust_zone(filename: str) -> Zone:
    return _impl._rust_zone(filename)


def _is_test_zone_file(filename: str) -> bool:
    return _impl._is_test_zone_file(filename)


def _is_non_production_zone_file(filename: str) -> bool:
    return _impl._is_non_production_zone_file(filename)


def _span_text(span: dict[str, Any]) -> str:
    return _impl._span_text(span)


def _help_suggestion(
    message: dict[str, Any], span: dict[str, Any]
) -> str:
    return _impl.help_suggestion(message, span)


def _diagnostic_detail(
    message: dict[str, Any],
    span: dict[str, Any],
    code: str,
    line_no: int,
) -> dict[str, Any]:
    return _impl.diagnostic_detail(message, span, code, line_no)


def _workspace_lint_file(
    code: str,
    message: dict[str, Any],
    data: dict[str, Any],
    workspace_root: Path,
    package_index: dict[str, Path] | None,
    scan_root: Path | None = None,
) -> Path | None:
    return _impl.workspace_lint_file(
        code,
        message,
        data,
        workspace_root,
        package_index,
        scan_root,
    )


def _parse_cargo_messages(
    output: str,
    scan_path: Path,
    *,
    allowed_levels: set[str],
    skip_inline_cfg_test_modules: bool = False,
    code_filter: str = "all",
) -> list[dict[str, Any]]:
    return _impl.parse_cargo_messages(
        output,
        scan_path,
        allowed_levels=allowed_levels,
        skip_inline_cfg_test_modules=skip_inline_cfg_test_modules,
        code_filter=code_filter,
    )


def parse_clippy_messages(
    output: str, scan_path: Path
) -> list[dict[str, Any]]:
    """Parse cargo-clippy diagnostics (`clippy::*` only, §2 partition).

    Rustc diagnostics ride ``parse_cargo_errors`` instead; rustdoc
    diagnostics ride ``parse_rustdoc_messages``. Forced-group lints
    (pedantic/cargo/restriction) go to the backlog parser.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        skip_inline_cfg_test_modules=True,
        code_filter="clippy",
    )


def parse_clippy_backlog_messages(
    output: str, scan_path: Path
) -> list[dict[str, Any]]:
    """Parse the forced-group backlog run (zero-weight detector).

    Routes by run: the backlog command (`-A clippy::all` + forced groups)
    already limited output to the forced set, so every `clippy::*`
    diagnostic here is kept — pedantic lints like `doc_markdown` survive
    with per-lint `kind` for clustering. Default-warn lints cannot
    double-file because `-A clippy::all` silenced them in this run.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        skip_inline_cfg_test_modules=True,
        code_filter="clippy",
    )


def _should_skip_inline_cfg_test_module_diagnostic(
    scan_path: Path,
    filename: str,
    line_no: int,
    inline_test_cache: dict[str, tuple[tuple[int, int], ...]],
) -> bool:
    return _impl.should_skip_inline_cfg_test_module_diagnostic(
        scan_path, filename, line_no, inline_test_cache
    )


def _resolve_rust_source_file(
    scan_path: Path, filename: str
) -> Path | None:
    return _impl.resolve_rust_source_file(scan_path, filename)


def _read_source_text(path: Path) -> str | None:
    return _impl.read_source_text(path)


def parse_cargo_errors(
    output: str, scan_path: Path
) -> list[dict[str, Any]]:
    """Parse rustc diagnostics (warning+error, non-clippy/non-rustdoc).

    Single home for rustc output (§2): errors and warnings alike.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        code_filter="rustc",
    )


def parse_rustdoc_messages(
    output: str, scan_path: Path
) -> list[dict[str, Any]]:
    """Parse rustdoc diagnostics (`rustdoc::*` only, §2 partition).

    Compiler errors during `cargo doc` mint no items here; they drive
    the phase's tool_failed status via failure attribution instead.
    """
    return _parse_cargo_messages(
        output,
        scan_path,
        allowed_levels={"warning", "error"},
        code_filter="rustdoc",
    )


def parse_rustdoc_messages_with_failures(
    output: str, scan_path: Path
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse rustdoc diagnostics plus the package ids that failed.

    Consolidated `cargo doc --workspace` runs attribute every
    compiler-message to its emitting package via `package_id`; collecting
    the error-level ids preserves per-package failure attribution (the
    first failing package prefixes the failure message) without a
    per-package invocation fan-out.
    """
    entries = parse_rustdoc_messages(output, scan_path)
    return entries, {"failed_package_ids": _impl.failed_package_ids(output)}
