"""Shared Rust tool command strings and run orchestration."""

from __future__ import annotations

import math
import os
import shlex
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from amussis.base.exec_resolution import prepare_spawn_command
from amussis.base.process_runner import run_bounded
from amussis.base.runtime_state import (
    ChildProcessDeadlineExceeded,
    cap_child_process_timeout,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    SubprocessRun,
    ToolRunResult,
    is_unresolvable_argv,
    resolve_command_argv,
)
from amussis.languages.rust.tools_helpers import (
    _run_cargo_metadata_impl,
    _run_cargo_result_impl,
)
from amussis.languages.rust.tools_rustdoc import (
    _run_rustdoc_per_package_impl,
    _run_rustdoc_result_impl,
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
    parse_clippy_backlog_messages,
    parse_clippy_messages,
    parse_rustdoc_messages,
    parse_rustdoc_messages_with_failures,
)

# Scored clippy runs the project's own lint configuration: no forced
# pedantic/cargo/restriction groups override `[lints]` intent. The forced
# groups live in the zero-weight backlog run below.
CLIPPY_WARNING_CMD = (
    "cargo clippy --workspace --all-targets --all-features --message-format=json --no-deps"
)

# Backlog run: force ONLY the pedantic/cargo/restriction groups by
# first silencing every clippy lint (`-A clippy::all`), then re-warning the
# groups. The scored run above keeps the project's own `[lints]` config
# verbatim, so an operator `allow` there is never overridden on the scored
# path (validated live against a 68k-LOC consumer workspace: `-W clippy::cargo` reopened a justified
# `multiple_crate_versions = "allow"` — the scored detector must match what
# the project's own `cargo clippy` emits). The backlog pass still forces,
# but only into the zero-weight detector, so its inventory is exactly the
# forced-group set: pedantic lints like `doc_markdown` cluster per-lint
# there and never double-file, because `-A clippy::all` silences every
# default-warn lint the scored run already reported.
CLIPPY_BACKLOG_CMD = (
    "cargo clippy --workspace --all-targets --all-features --message-format=json --no-deps "
    "-- -A clippy::all -W clippy::pedantic -W clippy::cargo -W clippy::unwrap_used "
    "-W clippy::expect_used -W clippy::panic -W clippy::todo -W clippy::unimplemented"
)

# `cargo check` intentionally lacks `--no-deps` (unlike clippy): it must
# typecheck dependency code paths so an unbuildable dependency fails the
# phase honestly instead of reading clean. Dependency errors then filter
# out by scan-root scope and surface as reduced coverage (§6 adjacent).
CARGO_ERROR_CMD = (
    "cargo check --workspace --all-targets --all-features --message-format=json"
)

# Default-features classification run (§6): re-checks without feature union
# so entries that vanish are flagged feature-union-only, not scored as
# top-tier compile errors for a configuration nobody ships.
CARGO_ERROR_DEFAULT_FEATURES_CMD = (
    "cargo check --workspace --all-targets --message-format=json"
)

RUSTDOC_WARNING_CMD = (
    "cargo rustdoc --package {package} --all-features --lib --message-format=json "
    "-- -W rustdoc::broken_intra_doc_links "
    "-W rustdoc::private_intra_doc_links "
    "-W rustdoc::missing_crate_level_docs"
)

# Consolidated whole-workspace form. `cargo rustdoc` on stable Cargo has no
# `--workspace` flag and rejects repeated `--package` (verified on 1.100.1),
# so one invocation documenting every lib package rides `cargo doc`; the
# rustdoc lints travel via RUSTDOCFLAGS (see _run_rustdoc_consolidated).
# The literal `--workspace` token must survive for scope_cargo_command.
RUSTDOC_CONSOLIDATED_CMD = (
    "cargo doc --workspace --no-deps --lib --all-features --message-format=json "
    "--keep-going"
)

_RUSTDOC_LINT_FLAGS = (
    "-W rustdoc::broken_intra_doc_links "
    "-W rustdoc::private_intra_doc_links "
    "-W rustdoc::missing_crate_level_docs"
)

_RUSTDOC_PHASE_BUDGET_ENV = "AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS"
_DEFAULT_RUSTDOC_PHASE_BUDGET_SECONDS = 600.0

_CARGO_METADATA_CMD = "cargo metadata --format-version=1 --no-deps"
CARGO_METADATA_CAPABILITIES = ("reads_project_config",)
CARGO_BUILD_CAPABILITIES = ("reads_project_config", "executes_project_build")


def build_rustdoc_warning_cmd(package: str) -> str:
    """Build a `cargo rustdoc` command for one workspace package."""
    return RUSTDOC_WARNING_CMD.format(package=shlex.quote(package))


def has_enclosing_manifest(scan_path: Path) -> bool:
    """Whether an ancestor ``Cargo.toml`` encloses the scan path (§2-scope)."""
    return find_manifest_dir(scan_path) is not None


def no_manifest_failure(scan_path: Path) -> ToolRunResult:
    """Reduced-coverage result: no enclosing manifest, not a clean zero."""
    return ToolRunResult(
        entries=[],
        status="error",
        error_kind="tool_failed",
        message=(
            f"no enclosing Cargo.toml for {scan_path}; "
            "cargo tools cannot scope this scan honestly"
        ),
    )


def scope_cargo_command(command: str, scan_path: Path) -> str:
    """Select the enclosing member for a member scan, not every workspace crate.

    With no enclosing manifest the command is returned unchanged and the
    caller must treat the run as reduced coverage (see `run_cargo_result`):
    running `--workspace` from the workspace root and filtering every span
    by scan root would read as a false clean zero (§2-scope).
    """
    manifest_dir = find_manifest_dir(scan_path)
    if manifest_dir is None or manifest_dir.resolve() == find_workspace_root(scan_path):
        return command
    manifest = shlex.quote(str((manifest_dir / "Cargo.toml").resolve()))
    return command.replace("--workspace", f"--manifest-path {manifest}", 1)


def _resolve_cargo_timeout(
    override: float | None,
) -> tuple[float | None, ToolRunResult | None]:
    """Resolve the per-invocation Cargo timeout; an explicit override wins.

    Capped to the remaining scan budget; exhaustion is ``tool_timeout``.
    """
    if override is not None:
        if not math.isfinite(override) or override <= 0:
            return None, ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_configuration",
                message="cargo timeout must be a positive number of seconds",
            )
        timeout = float(override)
    else:
        try:
            timeout = float(os.environ.get("AMUSSIS_RUST_TOOL_TIMEOUT", "120"))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout must be finite and positive")
        except ValueError:
            return None, ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_configuration",
                message="AMUSSIS_RUST_TOOL_TIMEOUT must be a positive number of seconds",
            )
    try:
        timeout = cap_child_process_timeout(timeout)
    except ChildProcessDeadlineExceeded:
        return None, ToolRunResult(
            entries=[], status="error", error_kind="tool_timeout",
            message="scan child-process deadline exhausted before cargo",
        )
    return timeout, None


def run_cargo_result(
    command: str,
    scan_path: Path,
    parser: Callable[[str, Path], Any],
    *,
    run_subprocess: SubprocessRun | None = None,
    timeout_seconds: float | None = None,
    env_overlay: dict[str, str] | None = None,
) -> ToolRunResult:
    """Run scoped Cargo without mistaking partial diagnostics for full coverage."""
    return _run_cargo_result_impl(
        command,
        scan_path,
        parser,
        run_subprocess=run_subprocess,
        timeout_seconds=timeout_seconds,
        env_overlay=env_overlay,
        runner_fallback=run_bounded,
        has_manifest_fn=has_enclosing_manifest,
        no_manifest_fn=no_manifest_failure,
        scope_command_fn=scope_cargo_command,
        resolve_timeout_fn=_resolve_cargo_timeout,
        workspace_root_fn=find_workspace_root,
        capabilities=CARGO_BUILD_CAPABILITIES,
    )


def _entry_file_exists(entry: dict[str, Any], workspace_root: Path) -> bool:
    """Single join root (§7.4): parser entries are scan-relative; joined
    against the workspace root they resolve only when scan==workspace.
    Member scans therefore probe the scan root as their one join root —
    no ancestor walk that could let a wrong-root entry survive."""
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
    """Keep rustdoc diagnostics only when their span exists under the
    single join root (the scan root; §7.4). Parser entries are
    scan-relative by construction — a future workspace-relative parser
    change would drop here loudly in tests rather than silently pass."""
    return [entry for entry in entries if _entry_file_exists(entry, workspace_root)]


def _run_cargo_metadata(
    scan_path: Path,
    *,
    run_subprocess: SubprocessRun | None = None,
    timeout_seconds: float = 120,
) -> tuple[ToolRunResult | None, list[str], list[str], dict[str, str]]:
    return _run_cargo_metadata_impl(
        scan_path,
        run_subprocess=run_subprocess,
        timeout_seconds=timeout_seconds,
        runner_fallback=run_bounded,
        workspace_root_fn=find_workspace_root,
        resolve_argv_fn=resolve_command_argv,
        argv_unresolvable_fn=is_unresolvable_argv,
        spawn_prep_fn=prepare_spawn_command,
        metadata_command=_CARGO_METADATA_CMD,
        capabilities=CARGO_METADATA_CAPABILITIES,
    )


def _rustdoc_phase_budget_seconds(
    tool_timeout: float,
) -> tuple[float | None, ToolRunResult | None]:
    """Resolve the whole-phase rustdoc budget (seconds).

    Default `max(tool_timeout, 600)`: at a 68k-LOC consumer scale the entire cold scan
    (all phases) took 62s, so 600s cannot false-fire on legitimate work at
    known scales, while bounding the old 120s-per-package worst case
    (120*N). (The E2E 805s rescan was clippy burning a user-raised 600s
    timeout under load — direct warm afterwards took 0.23s; a phase budget
    is what stops the rustdoc phase from burning its per-call allowance
    N times over the same way.) Invalid env values are a
    tool_configuration error, mirroring AMUSSIS_RUST_TOOL_TIMEOUT.
    When the operator explicitly set ``AMUSSIS_RUST_TOOL_TIMEOUT`` the
    consolidated budget honors it as the floor instead of the 600s
    default (§7.2/§12): an explicit 30s knob must not still allow 600s.
    """
    raw = os.environ.get(_RUSTDOC_PHASE_BUDGET_ENV)
    if raw is None:
        if "AMUSSIS_RUST_TOOL_TIMEOUT" in os.environ:
            return max(tool_timeout, tool_timeout), None
        return max(tool_timeout, _DEFAULT_RUSTDOC_PHASE_BUDGET_SECONDS), None
    try:
        budget = float(raw)
        if not math.isfinite(budget) or budget <= 0:
            raise ValueError("budget must be finite and positive")
    except ValueError:
        return None, ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_configuration",
            message=(
                f"{_RUSTDOC_PHASE_BUDGET_ENV} must be a positive number of seconds"
            ),
        )
    return budget, None


def _run_rustdoc_consolidated(
    scan_path: Path,
    id_to_name: dict[str, str],
    *,
    timeout_seconds: float,
    run_subprocess: SubprocessRun | None = None,
) -> ToolRunResult:
    """Document every workspace library package in one `cargo doc` run.

    The rustdoc lints are appended to any user `RUSTDOCFLAGS` (never
    overwritten). Per-package failure attribution survives via each
    error-level message's `package_id`, mapped through metadata ids: the
    first failing package prefixes the failure message, exactly as the
    per-package loop did. Entries from healthy packages are preserved when
    another package fails (`--keep-going`).
    """
    existing_flags = os.environ.get("RUSTDOCFLAGS", "").strip()
    rustdocflags = f"{existing_flags} {_RUSTDOC_LINT_FLAGS}".strip()
    result = run_cargo_result(
        RUSTDOC_CONSOLIDATED_CMD,
        scan_path,
        parse_rustdoc_messages_with_failures,
        run_subprocess=run_subprocess,
        timeout_seconds=timeout_seconds,
        env_overlay={"RUSTDOCFLAGS": rustdocflags},
    )
    # Single join root = scan root (§7.4); parser entries are scan-relative.
    entries = _filter_existing_rustdoc_entries(result.entries, scan_path.resolve())
    if result.status == "error":
        message = result.message or "cargo rustdoc failed"
        failed_ids = (result.meta or {}).get("failed_package_ids") or []
        failed_names = [
            id_to_name.get(str(package_id))
            for package_id in failed_ids
            if id_to_name.get(str(package_id))
        ]
        if failed_names:
            # Multi-failure attribution (§7.3): name every failing package.
            message = f"{', '.join(failed_names)}: {message}"
        return replace(result, entries=entries, message=message)
    if not entries:
        return ToolRunResult(entries=[], status="empty", returncode=result.returncode)
    return replace(result, entries=entries)


def _run_rustdoc_per_package(
    scan_path: Path,
    packages: list[str],
    *,
    deadline: float,
    budget: float,
    tool_timeout: float,
    run_subprocess: SubprocessRun | None = None,
) -> ToolRunResult:
    return _run_rustdoc_per_package_impl(
        scan_path,
        packages,
        deadline=deadline,
        budget=budget,
        tool_timeout=tool_timeout,
        run_subprocess=run_subprocess,
        run_cargo_fn=run_cargo_result,
        build_command_fn=build_rustdoc_warning_cmd,
        filter_entries_fn=_filter_existing_rustdoc_entries,
        parse_messages_fn=parse_rustdoc_messages,
    )


def run_rustdoc_result(
    scan_path: Path,
    *,
    run_subprocess: SubprocessRun | None = None,
) -> ToolRunResult:
    """Run rustdoc for the in-scope library packages under one phase budget.

    Whole-workspace scopes consolidate into a single `cargo doc` invocation;
    subset scopes (member/subdirectory scans) keep the per-package loop so
    out-of-scope packages are neither documented nor blamed. The deadline
    starts before `cargo metadata` and metadata time is deducted, so the
    budget caps the entire phase: exhaustion is a `tool_timeout` error
    result (reduced coverage downstream), never a crash or a silent zero.
    """
    return _run_rustdoc_result_impl(
        scan_path,
        run_subprocess=run_subprocess,
        resolve_timeout_fn=_resolve_cargo_timeout,
        phase_budget_fn=_rustdoc_phase_budget_seconds,
        run_metadata_fn=_run_cargo_metadata,
        consolidated_fn=_run_rustdoc_consolidated,
        per_package_fn=_run_rustdoc_per_package,
    )


__all__ = [
    "build_rustdoc_warning_cmd",
    "CARGO_ERROR_CMD",
    "CARGO_ERROR_DEFAULT_FEATURES_CMD",
    "CLIPPY_BACKLOG_CMD",
    "CLIPPY_WARNING_CMD",
    "RUSTDOC_CONSOLIDATED_CMD",
    "RUSTDOC_WARNING_CMD",
    "has_enclosing_manifest",
    "no_manifest_failure",
    "parse_cargo_errors",
    "parse_clippy_backlog_messages",
    "parse_clippy_messages",
    "parse_rustdoc_messages",
    "run_cargo_result",
    "run_rustdoc_result",
]
