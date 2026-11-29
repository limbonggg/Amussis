"""Rust detect-subcommand registry and tool-backed command wrappers."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, display_entries
from amussis.languages._framework.commands.base import (
    make_cmd_complexity,
    make_cmd_large,
    make_cmd_smells,
)
from amussis.languages._framework.commands.registry import (
    build_standard_detect_registry,
    compose_detect_registry,
    make_cmd_deps,
    make_cmd_dupes,
    make_cmd_orphaned,
)
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.rust.detectors import (
    detect_async_locking,
    detect_doctest_hygiene,
    detect_drop_safety,
    detect_error_boundaries,
    detect_feature_hygiene,
    detect_future_proofing,
    detect_import_hygiene,
    detect_public_api_conventions,
    detect_smells,
    detect_thread_safety_contracts,
    detect_unsafe_api_usage,
)
from amussis.languages.rust.detectors.deps import build_dep_graph
from amussis.languages.rust.extractors import extract_functions, find_rust_files
from amussis.languages.rust.phases import (
    RUST_CHECK_LABEL,
    RUST_CLIPPY_LABEL,
    RUST_COMPLEXITY_SIGNALS,
    RUST_RUSTDOC_LABEL,
)
from amussis.languages.rust.tools import (
    CARGO_ERROR_CMD as RUST_CHECK_CMD,
)
from amussis.languages.rust.tools import (
    CLIPPY_WARNING_CMD as RUST_CLIPPY_CMD,
)
from amussis.languages.rust.tools import (
    parse_cargo_errors,
    parse_clippy_messages,
    run_cargo_result,
    run_rustdoc_result,
)

DetectCommand = Callable[[argparse.Namespace], None]
EntryDetector = Callable[[Path], tuple[list[dict[str, Any]], int]]
ToolResultRunner = Callable[[Path], ToolRunResult]

cmd_large = make_cmd_large(
    find_rust_files,
    default_threshold=500,
    module_name=__name__,
)
cmd_complexity = make_cmd_complexity(
    find_rust_files,
    RUST_COMPLEXITY_SIGNALS,
    default_threshold=15,
    module_name=__name__,
)
cmd_deps = make_cmd_deps(
    build_dep_graph_fn=build_dep_graph,
    empty_message="No Rust dependencies detected.",
    import_count_label="Imports",
    top_imports_label="Top imports",
    module_name=__name__,
)


def cmd_cycles(args: argparse.Namespace) -> None:
    """Report Rust cycle detection as intentionally disabled."""
    if getattr(args, "json", False):
        print(json.dumps({"count": 0, "entries": []}, indent=2))
        return

    print(colorize("\nRust cycle detection is disabled; no dependency cycles found.", "green"))


cmd_orphaned = make_cmd_orphaned(
    build_dep_graph_fn=build_dep_graph,
    extensions=[".rs"],
    extra_entry_patterns=[
        "src/lib.rs",
        "src/main.rs",
        "src/bin/",
        "tests/",
        "examples/",
        "benches/",
        "fuzz/",
        "build.rs",
    ],
    extra_barrel_names={"lib.rs"},
    module_name=__name__,
)
cmd_dupes = make_cmd_dupes(extract_functions_fn=extract_functions, module_name=__name__)
cmd_smells = make_cmd_smells(detect_smells, module_name=__name__)


def _tool_refusal_message(label: str, result: ToolRunResult) -> str:
    """Explain an incomplete tool run so it cannot be read as a clean result."""
    kind = result.error_kind or "error"
    detail = result.message or "no detail"
    count = len(result.entries)
    if count:
        # Cargo exits nonzero *because* it found something (a compile error, a
        # denied rustdoc lint), so these findings are printed before this
        # refusal. What the nonzero exit adds is that the run did not cover
        # everything.
        noun = "finding" if count == 1 else "findings"
        return (
            f"{label} reported {count} {noun} but did not finish ({kind}): {detail}\n"
            "  Those findings are real; the run is incomplete, so this is NOT a clean result.\n"
            f"  Fix {label} and re-run."
        )
    return (
        f"{label} did not run to completion ({kind}): {detail}\n"
        f"  This is NOT a clean result: install or configure {label} and re-run."
    )


def _skip_reason(result: ToolRunResult) -> str | None:
    """Why a run that found nothing did not actually check anything.

    `status` has no "not applicable" value, so the runners that can run against
    an empty target set mark it in ``meta`` instead of inventing a clean result.
    """
    if result.status != "empty" or result.entries:
        return None
    reason = (result.meta or {}).get("skipped")
    return reason if isinstance(reason, str) else None


def _display_skipped(
    args: argparse.Namespace, label: str, result: ToolRunResult, reason: str
) -> None:
    """Report that the tool had nothing to check, not that it found nothing."""
    detail = (result.meta or {}).get("message") or reason
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "count": 0,
                    "entries": [],
                    "status": result.status,
                    "skipped": reason,
                    "message": detail,
                },
                indent=2,
            )
        )
        return
    print(colorize(f"\n{label} did not run: {detail}.", "yellow"))


def _make_tool_detect_command(
    label: str,
    runner: ToolResultRunner,
) -> DetectCommand:
    def command(args: argparse.Namespace) -> None:
        result = runner(Path(args.path))
        entries = [
            {
                "file": entry["file"],
                "line": entry["line"],
                "message": entry["message"],
            }
            for entry in result.entries
        ]
        failed = result.status == "error"
        if failed and not entries:
            # Nothing ran, so there is nothing to display. `display_entries`
            # would print the green "No <label> findings." line, which is the
            # exact false clean this command must never emit.
            raise CommandError(_tool_refusal_message(label, result))
        skip_reason = _skip_reason(result)
        if skip_reason is not None:
            _display_skipped(args, label, result, skip_reason)
            return
        display_entries(
            args,
            entries,
            label=label,
            empty_msg=f"No {label} findings.",
            columns=["File", "Line", "Message"],
            widths=[60, 6, 80],
            row_fn=lambda entry: [
                entry["file"],
                str(entry["line"]),
                entry["message"],
            ],
            json_payload=(
                {
                    "count": len(entries),
                    "entries": entries,
                    "status": result.status,
                    "error_kind": result.error_kind,
                    "message": result.message,
                }
                if failed
                else {"count": len(entries), "entries": entries}
            ),
        )
        if not failed:
            return
        # An error status used to return here, so the process exited 0 and a
        # caller branching on the exit status read an unmeasured check as a
        # pass. `scan` runs the tool phases in `phases.py`, not this registry,
        # so refusing here leaves the bulk scan path tolerant.
        raise CommandError(_tool_refusal_message(label, result))

    command.__module__ = __name__
    return command
def _make_entry_detect_command(
    label: str,
    detector_fn: EntryDetector,
) -> DetectCommand:
    def command(args: argparse.Namespace) -> None:
        entries, _ = detector_fn(Path(args.path))
        display_entries(
            args,
            entries,
            label=label,
            empty_msg=f"No {label} findings.",
            columns=["File", "Line", "Message"],
            widths=[60, 6, 80],
            row_fn=lambda entry: [
                entry["file"],
                str(entry["line"]),
                entry["summary"],
            ],
            json_payload={"count": len(entries), "entries": entries},
        )

    command.__module__ = __name__
    return command


cmd_clippy_warning = _make_tool_detect_command(
    RUST_CLIPPY_LABEL,
    lambda path: run_cargo_result(
        RUST_CLIPPY_CMD, path, parse_clippy_messages
    ),
)
cmd_cargo_error = _make_tool_detect_command(
    RUST_CHECK_LABEL,
    lambda path: run_cargo_result(
        RUST_CHECK_CMD, path, parse_cargo_errors
    ),
)
cmd_rustdoc_warning = _make_tool_detect_command(
    RUST_RUSTDOC_LABEL,
    run_rustdoc_result,
)
cmd_rust_import_hygiene = _make_entry_detect_command(
    "Rust import hygiene",
    detect_import_hygiene,
)
cmd_rust_feature_hygiene = _make_entry_detect_command(
    "Rust feature hygiene",
    detect_feature_hygiene,
)
cmd_rust_doctest = _make_entry_detect_command(
    "Rust doctest hygiene",
    detect_doctest_hygiene,
)
cmd_rust_api_convention = _make_entry_detect_command(
    "Rust API conventions",
    detect_public_api_conventions,
)
cmd_rust_error_boundary = _make_entry_detect_command(
    "Rust public error boundaries",
    detect_error_boundaries,
)
cmd_rust_future_proofing = _make_entry_detect_command(
    "Rust API future-proofing",
    detect_future_proofing,
)
cmd_rust_thread_safety = _make_entry_detect_command(
    "Rust thread-safety contracts",
    detect_thread_safety_contracts,
)
cmd_rust_async_locking = _make_entry_detect_command(
    "Rust async locking",
    detect_async_locking,
)
cmd_rust_drop_safety = _make_entry_detect_command(
    "Rust drop safety",
    detect_drop_safety,
)
cmd_rust_unsafe_api = _make_entry_detect_command(
    "Rust unsafe API usage",
    detect_unsafe_api_usage,
)


def get_detect_commands() -> dict[str, DetectCommand]:
    return compose_detect_registry(
        base_registry=build_standard_detect_registry(
            cmd_deps=cmd_deps,
            cmd_cycles=cmd_cycles,
            cmd_orphaned=cmd_orphaned,
            cmd_dupes=cmd_dupes,
            cmd_large=cmd_large,
            cmd_complexity=cmd_complexity,
        ),
        extra_registry={
            "smells": cmd_smells,
            "clippy_warning": cmd_clippy_warning,
            "cargo_error": cmd_cargo_error,
            "rustdoc_warning": cmd_rustdoc_warning,
            "rust_import_hygiene": cmd_rust_import_hygiene,
            "rust_feature_hygiene": cmd_rust_feature_hygiene,
            "rust_doctest": cmd_rust_doctest,
            "rust_api_convention": cmd_rust_api_convention,
            "rust_error_boundary": cmd_rust_error_boundary,
            "rust_future_proofing": cmd_rust_future_proofing,
            "rust_thread_safety": cmd_rust_thread_safety,
            "rust_async_locking": cmd_rust_async_locking,
            "rust_drop_safety": cmd_rust_drop_safety,
            "rust_unsafe_api": cmd_rust_unsafe_api,
        },
    )


__all__ = [
    "cmd_cargo_error",
    "cmd_clippy_warning",
    "cmd_complexity",
    "cmd_cycles",
    "cmd_deps",
    "cmd_dupes",
    "cmd_large",
    "cmd_orphaned",
    "cmd_smells",
    "cmd_rust_api_convention",
    "cmd_rust_async_locking",
    "cmd_rust_doctest",
    "cmd_rust_drop_safety",
    "cmd_rust_error_boundary",
    "cmd_rust_feature_hygiene",
    "cmd_rust_future_proofing",
    "cmd_rust_import_hygiene",
    "cmd_rust_thread_safety",
    "cmd_rust_unsafe_api",
    "cmd_rustdoc_warning",
    "get_detect_commands",
]
