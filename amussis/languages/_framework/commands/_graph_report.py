"""Shared report rendering for language detect graph commands."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from amussis.base.discovery.file_paths import rel
from amussis.base.output.terminal import colorize

if TYPE_CHECKING:
    import argparse


def render_cycle_report(
    args: argparse.Namespace,
    cycles: list[dict[str, Any]],
    *,
    rel_fn: Callable[[str], str] = rel,
    encode_entries: (
        Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None
    ) = None,
    empty_message: str = "No import cycles found.",
    header: str = "Import cycles",
) -> None:
    """Render cycle entries as the JSON envelope or a human-readable list."""
    if getattr(args, "json", False):
        entries = cycles if encode_entries is None else encode_entries(cycles)
        print(
            json.dumps(
                {
                    "count": len(entries),
                    "entries": entries,
                    "cycles": entries,
                },
                indent=2,
            )
        )
        return

    if not cycles:
        print(colorize(empty_message, "green"))
        return

    print(colorize(f"\n{header}: {len(cycles)}\n", "bold"))
    for cycle in cycles[: getattr(args, "top", 20)]:
        files = [rel_fn(path) for path in cycle["files"]]
        print(
            f"  [{cycle['length']} files] {' -> '.join(files[:6])}"
            + (f" -> +{len(files) - 6}" if len(files) > 6 else "")
        )


def emit_dependency_json(
    args: argparse.Namespace,
    entries: list[dict[str, Any]],
    *,
    files: int | None = None,
) -> bool:
    """Print the canonical dependency-graph JSON envelope when ``--json`` is set.

    ``count`` is the number of entries; ``files`` keeps the legacy alias the
    dependency payload has always carried. Returns ``True`` when it printed.
    """
    if not getattr(args, "json", False):
        return False
    print(
        json.dumps(
            {
                "count": len(entries),
                "entries": entries,
                "files": len(entries) if files is None else files,
            },
            indent=2,
        )
    )
    return True


__all__ = ["emit_dependency_json", "render_cycle_report"]
