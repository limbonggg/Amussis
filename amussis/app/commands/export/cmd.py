"""export command: write open findings as a SARIF 2.1.0 document.

Stdout carries the document (and nothing else) unless ``--output``
names a file, in which case the file is the artifact and stdout stays
empty. An existing output file is refused with a usage error before
anything is written, matching ``plan --output``.
"""

from __future__ import annotations

import argparse
import json
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as get_version
from pathlib import Path

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import (
    refuse_empty_output_arg,
    refuse_existing_output,
    require_issue_inventory,
)
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize
from amussis.engine.contracts.state_reads import work_items_of

from .sarif import build_sarif_document, is_exportable

SUPPORTED_FORMATS = ("sarif",)


def _tool_version() -> str:
    """Installed amussis version label for the SARIF driver block."""
    try:
        return get_version("amussis")
    except PackageNotFoundError:
        return "unknown"


def _resolve_output_path(args: argparse.Namespace) -> Path | None:
    """Resolve ``--output``, refusing empty or existing targets (exit 2)."""
    refuse_empty_output_arg(args)
    output = getattr(args, "output", None)
    if not output:
        return None
    refuse_existing_output(output)
    return Path(output)


def _validate_export_format(args: argparse.Namespace) -> None:
    output_format = getattr(args, "format", "sarif") or "sarif"
    if output_format not in SUPPORTED_FORMATS:
        raise UsageError(
            f"Unknown export format {output_format!r}. "
            f"Supported formats: {', '.join(SUPPORTED_FORMATS)}."
        )


def _exportable_items(state: dict) -> dict:
    items = work_items_of(state) or {}
    # ``work_items_of`` reads the canonical ``work_items`` mapping; a
    # legacy-shaped state may still carry ``issues`` -- coerce the same
    # way the status surfaces do rather than exporting an empty document
    # for a state every other command reads fine.
    if not items:
        raw_issues = state.get("issues")
        if isinstance(raw_issues, dict):
            return raw_issues
    return items


def _collect_open_issues(items: dict) -> list[dict]:
    return [
        issue
        for issue in items.values()
        if isinstance(issue, dict) and is_exportable(issue)
    ]


def _write_export_output(output_path: Path, text: str, count: int) -> None:
    try:
        safe_write_text(str(output_path), text)
    except OSError as exc:
        raise CommandError(
            f"Could not write SARIF output to {output_path}: {exc}"
        ) from exc
    print(
        colorize(
            f"Wrote {count} results to {output_path}",
            "green",
            stream=sys.stderr,
        ),
        file=sys.stderr,
    )


def cmd_export(args: argparse.Namespace) -> None:
    """Export open findings in the requested format (SARIF only for now)."""
    _validate_export_format(args)

    runtime = command_runtime(args)
    state = runtime.state
    require_issue_inventory(state)
    output_path = _resolve_output_path(args)

    items = _exportable_items(state)
    open_issues = _collect_open_issues(items)

    document = build_sarif_document(open_issues, tool_version=_tool_version())
    text = json.dumps(document, indent=2, sort_keys=False) + "\n"

    if output_path is not None:
        _write_export_output(output_path, text, len(open_issues))
        return

    emit_document(document)


__all__ = ["SUPPORTED_FORMATS", "cmd_export"]
