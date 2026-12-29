"""Cargo, clippy, and rustdoc JSON diagnostic parsers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.languages.rust import tools_messages_helpers as _impl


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
