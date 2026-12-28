"""Shared command factories for graph-backed detect commands.

Every command built here emits the canonical ``detect --json`` envelope
``{"count": N, "entries": [...]}`` with ``count == len(entries)``, so a
consumer reads ``.count``/``.entries`` the same way for every language
instead of branching on which plugin produced the payload. ``--top`` limits
the rows shown in the human output; the JSON payload carries the complete
result set.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.discovery.file_paths import rel
from amussis.base.output.terminal import colorize, print_table
from amussis.engine.detectors.dupes import DuplicateEntry, detect_duplicates
from amussis.engine.detectors.graph import detect_cycles
from amussis.engine.detectors.orphaned import (
    OrphanedDetectionOptions,
    detect_orphaned_files,
)
from amussis.languages._framework.commands._shared import (
    emit_json_envelope,
    set_module,
)

if TYPE_CHECKING:
    import argparse


def _print_orphaned_table(
    entries: list[dict],
    *,
    table_widths: list[int],
    top: int,
    show_remaining: bool,
) -> None:
    total_loc = sum(entry["loc"] for entry in entries)
    print(colorize(f"\nOrphaned files: {len(entries)} files, {total_loc} LOC\n", "bold"))
    rows = [[rel(entry["file"]), str(entry["loc"])] for entry in entries[:top]]
    print_table(["File", "LOC"], rows, table_widths)
    if show_remaining and len(entries) > top:
        print(f"\n  ... and {len(entries) - top} more")


def _dupe_pair_labels(entry: DuplicateEntry) -> tuple[str, str]:
    fn_a, fn_b = entry["fn_a"], entry["fn_b"]
    return (
        f"{fn_a['name']} ({rel(fn_a['file'])}:{fn_a['line']})",
        f"{fn_b['name']} ({rel(fn_b['file'])}:{fn_b['line']})",
    )


def _exact_dupe_rows(entries: list[DuplicateEntry], top: int) -> list[list[str]]:
    rows: list[list[str]] = []
    for entry in entries[:top]:
        label_a, label_b = _dupe_pair_labels(entry)
        rows.append([label_a, label_b, str(entry["fn_a"]["loc"])])
    return rows


def _scored_dupe_rows(
    entries: list[DuplicateEntry], top: int, *, include_kind: bool
) -> list[list[str]]:
    rows: list[list[str]] = []
    for entry in entries[:top]:
        label_a, label_b = _dupe_pair_labels(entry)
        row = [label_a, label_b, f"{entry['similarity']:.0%}"]
        if include_kind:
            row.append(entry["kind"])
        rows.append(row)
    return rows


def _print_grouped_dupes(
    entries: list[DuplicateEntry], args: argparse.Namespace, top: int
) -> None:
    exact = [entry for entry in entries if entry["kind"] == "exact"]
    near = [entry for entry in entries if entry["kind"] == "near-duplicate"]
    if exact:
        print(colorize(f"\nExact duplicates: {len(exact)} pairs\n", "bold"))
        print_table(
            ["Function A", "Function B", "LOC"],
            _exact_dupe_rows(exact, top),
            [50, 50, 5],
        )
    if near:
        print(
            colorize(
                f"\nNear-duplicates (>={getattr(args, 'threshold', 0.8):.0%} similar): {len(near)} pairs\n",
                "bold",
            )
        )
        print_table(
            ["Function A", "Function B", "Sim"],
            _scored_dupe_rows(near, top, include_kind=False),
            [50, 50, 5],
        )


def build_standard_detect_registry(
    *,
    cmd_deps: Callable[[argparse.Namespace], None],
    cmd_cycles: Callable[[argparse.Namespace], None],
    cmd_orphaned: Callable[[argparse.Namespace], None],
    cmd_dupes: Callable[[argparse.Namespace], None],
    cmd_large: Callable[[argparse.Namespace], None],
    cmd_complexity: Callable[[argparse.Namespace], None],
) -> dict[str, Callable[[argparse.Namespace], None]]:
    """Build the shared detect command mapping used by language plugins."""
    return {
        "deps": cmd_deps,
        "cycles": cmd_cycles,
        "orphaned": cmd_orphaned,
        "dupes": cmd_dupes,
        "large": cmd_large,
        "complexity": cmd_complexity,
    }


def standard_detect_commands(
    cmd_deps: Callable[[argparse.Namespace], None],
    cmd_cycles: Callable[[argparse.Namespace], None],
    cmd_orphaned: Callable[[argparse.Namespace], None],
    cmd_dupes: Callable[[argparse.Namespace], None],
    cmd_large: Callable[[argparse.Namespace], None],
    cmd_complexity: Callable[[argparse.Namespace], None],
) -> dict[str, Callable[[argparse.Namespace], None]]:
    """Build the standard detect registry from a plugin's six commands.

    Positional order is the shared mapping: deps, cycles, orphaned, dupes,
    large, complexity. Plugins shipping exactly the standard set return this
    from ``get_detect_commands`` without repeating the keyword wiring.
    """
    return build_standard_detect_registry(
        cmd_deps=cmd_deps,
        cmd_cycles=cmd_cycles,
        cmd_orphaned=cmd_orphaned,
        cmd_dupes=cmd_dupes,
        cmd_large=cmd_large,
        cmd_complexity=cmd_complexity,
    )


def compose_detect_registry(
    *,
    base_registry: dict[str, Callable[[argparse.Namespace], None]],
    extra_registry: dict[str, Callable[[argparse.Namespace], None]] | None = None,
) -> dict[str, Callable[[argparse.Namespace], None]]:
    """Compose a plugin detect registry from standard base + language extras."""
    registry = dict(base_registry)
    if extra_registry:
        registry.update(extra_registry)
    return registry


def build_composed_detect_registry(
    *,
    cmd_deps: Callable[[argparse.Namespace], None],
    cmd_cycles: Callable[[argparse.Namespace], None],
    cmd_orphaned: Callable[[argparse.Namespace], None],
    cmd_dupes: Callable[[argparse.Namespace], None],
    cmd_large: Callable[[argparse.Namespace], None],
    cmd_complexity: Callable[[argparse.Namespace], None],
    extra_registry: dict[str, Callable[[argparse.Namespace], None]] | None = None,
) -> dict[str, Callable[[argparse.Namespace], None]]:
    """Build the standard detect registry and apply optional extras."""
    return compose_detect_registry(
        base_registry=build_standard_detect_registry(
            cmd_deps=cmd_deps,
            cmd_cycles=cmd_cycles,
            cmd_orphaned=cmd_orphaned,
            cmd_dupes=cmd_dupes,
            cmd_large=cmd_large,
            cmd_complexity=cmd_complexity,
        ),
        extra_registry=extra_registry,
    )


def make_cmd_deps(
    *,
    build_dep_graph_fn: Callable[..., Any],
    empty_message: str,
    import_count_label: str,
    top_imports_label: str,
    module_name: str | None = None,
) -> Callable[[argparse.Namespace], None]:
    """Build a deps command for lightweight graph-backed languages.

    ``--json`` emits ``{"count": N, "entries": [...]}``: one entry per file
    (``file``, ``import_count``, ``importer_count``, ``imports``), ``count``
    being the number of entries in the payload. ``--top`` limits the rows
    shown in the human table.
    """

    def cmd_deps(args: argparse.Namespace) -> None:
        graph = build_dep_graph_fn(Path(args.path))
        rows = [
            {
                "file": rel(filepath),
                "import_count": entry.get("import_count", 0),
                "importer_count": entry.get("importer_count", 0),
                "imports": [rel(imp) for imp in sorted(entry.get("imports", set()))],
            }
            for filepath, entry in graph.items()
        ]
        rows.sort(key=lambda row: (-row["import_count"], row["file"]))

        if emit_json_envelope(args, rows):
            return

        if not rows:
            print(colorize(f"\n{empty_message}", "green"))
            return

        print(colorize(f"\nDependency graph: {len(rows)} files\n", "bold"))
        top = getattr(args, "top", 20)
        table_rows = [
            [
                row["file"],
                str(row["import_count"]),
                str(row["importer_count"]),
                ", ".join(row["imports"][:3]) + (" ..." if len(row["imports"]) > 3 else ""),
            ]
            for row in rows[:top]
        ]
        print_table(
            ["File", import_count_label, "Importers", top_imports_label],
            table_rows,
            [56, 8, 9, 45],
        )

    return set_module(cmd_deps, module_name)


def make_cmd_cycles(
    *, build_dep_graph_fn, module_name: str | None = None
) -> Callable[[argparse.Namespace], None]:
    """Build a cycles command using a dependency graph builder.

    ``--json`` emits ``{"count": N, "entries": [...]}``: one entry per cycle
    (``length``, ``files``), ``count`` being the number of entries in the
    payload. ``--top`` limits the rows shown in the human table.
    """

    def cmd_cycles(args: argparse.Namespace) -> None:
        graph = build_dep_graph_fn(Path(args.path))
        entries, _ = detect_cycles(graph)

        if emit_json_envelope(args, entries):
            return

        if not entries:
            print(colorize("\nNo dependency cycles found.", "green"))
            return

        print(colorize(f"\nCycles: {len(entries)}\n", "bold"))
        top = getattr(args, "top", 20)
        rows = [
            [str(entry["length"]), ", ".join(rel(path) for path in entry["files"][:4])]
            for entry in entries[:top]
        ]
        print_table(["Length", "Files"], rows, [8, 95])

    return set_module(cmd_cycles, module_name)


def make_cmd_orphaned(
    *,
    build_dep_graph_fn: Callable[..., Any],
    extensions: list[str],
    extra_entry_patterns: list[str] | None = None,
    extra_barrel_names: set[str] | None = None,
    options_kwargs: dict[str, Any] | None = None,
    build_kwargs_fn: Callable[[argparse.Namespace], dict[str, Any]] | None = None,
    show_remaining: bool = False,
    widths: list[int] | None = None,
    module_name: str | None = None,
) -> Callable[[argparse.Namespace], None]:
    """Build an orphaned-file command for language-specific roots/barrels."""
    table_widths = widths or [85, 6]

    def cmd_orphaned(args: argparse.Namespace) -> None:
        path = Path(args.path)
        build_kwargs = build_kwargs_fn(args) if build_kwargs_fn else {}
        graph = build_dep_graph_fn(path, **build_kwargs)
        entries, _ = detect_orphaned_files(
            path,
            graph,
            extensions=extensions,
            options=OrphanedDetectionOptions(
                extra_entry_patterns=extra_entry_patterns or [],
                extra_barrel_names=extra_barrel_names or set(),
                **(options_kwargs or {}),
            ),
        )

        if emit_json_envelope(
            args,
            entries,
            map_entry=lambda entry: {
                "file": rel(entry["file"]),
                "loc": entry["loc"],
            },
        ):
            return

        if not entries:
            print(colorize("\nNo orphaned files found.", "green"))
            return

        _print_orphaned_table(
            entries,
            table_widths=table_widths,
            top=getattr(args, "top", 20),
            show_remaining=show_remaining,
        )

    return set_module(cmd_orphaned, module_name)


def make_cmd_dupes(
    *,
    extract_functions_fn: Callable[[Path], list[Any]],
    group_near_duplicates: bool = False,
    module_name: str | None = None,
) -> Callable[[argparse.Namespace], None]:
    """Build a duplicate-function command from an extractor."""

    def cmd_dupes(args: argparse.Namespace) -> None:
        functions = extract_functions_fn(Path(args.path))
        entries, _ = detect_duplicates(
            functions,
            threshold=getattr(args, "threshold", None) or 0.8,
        )

        if emit_json_envelope(args, entries):
            return

        if not entries:
            print(colorize("No duplicate functions found.", "green"))
            return

        top = getattr(args, "top", 20)
        if group_near_duplicates:
            _print_grouped_dupes(entries, args, top)
            return

        print(colorize(f"\nDuplicate functions: {len(entries)} pairs\n", "bold"))
        print_table(
            ["Function A", "Function B", "Sim", "Kind"],
            _scored_dupe_rows(entries, top, include_kind=True),
            [40, 40, 5, 14],
        )

    return set_module(cmd_dupes, module_name)


__all__ = [
    "build_composed_detect_registry",
    "build_standard_detect_registry",
    "compose_detect_registry",
    "make_cmd_cycles",
    "make_cmd_deps",
    "make_cmd_dupes",
    "make_cmd_orphaned",
    "standard_detect_commands",
]
