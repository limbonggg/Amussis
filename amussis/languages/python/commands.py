"""Python detect-subcommand wrappers + command registry."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from amussis.base.discovery.file_paths import rel, rel_to_project

from amussis.base.discovery.source import find_py_files
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, display_entries, print_table
from amussis.engine.detectors import dupes as dupes_detector_mod
from amussis.engine.detectors import gods as gods_detector_mod
from amussis.engine.detectors import graph as graph_detector_mod
from amussis.engine.detectors import orphaned as orphaned_detector_mod
from amussis.languages.python.detectors import deps as deps_detector_mod
from amussis.languages.python.detectors import facade as facade_detector_mod
from amussis.languages.python.detectors import smells as smells_detector_mod
from amussis.languages.python.detectors import unused as unused_detector_mod
from amussis.languages.python.extractors import (
    detect_passthrough_functions,
    extract_py_functions,
)
from amussis.languages.python.extractors_classes import extract_py_classes

if TYPE_CHECKING:
    import argparse

from amussis.languages._framework.commands.base import (
    make_cmd_complexity,
    make_cmd_facade,
    make_cmd_large,
    make_cmd_naming,
    make_cmd_passthrough,
    make_cmd_single_use,
    make_cmd_smells,
)
from amussis.languages._framework.commands.registry import (
    build_standard_detect_registry,
    compose_detect_registry,
)
from amussis.languages.python.phases import (
    PY_COMPLEXITY_SIGNALS,
    PY_ENTRY_PATTERNS,
    PY_GOD_RULES,
    PY_SKIP_NAMES,
)

cmd_large = make_cmd_large(find_py_files, default_threshold=300, module_name=__name__)
cmd_complexity = make_cmd_complexity(
    find_py_files, PY_COMPLEXITY_SIGNALS, default_threshold=25, module_name=__name__
)
cmd_single_use = make_cmd_single_use(
    deps_detector_mod.build_dep_graph, barrel_names={"__init__.py"}, module_name=__name__
)
cmd_passthrough = make_cmd_passthrough(
    detect_passthrough_functions,
    noun="function",
    name_key="function",
    total_key="total_params",
    module_name=__name__,
)
cmd_naming = make_cmd_naming(find_py_files, skip_names=PY_SKIP_NAMES, module_name=__name__)


def cmd_gods(args: argparse.Namespace) -> None:
    entries, _ = gods_detector_mod.detect_gods(
        extract_py_classes(Path(args.path)), PY_GOD_RULES
    )
    display_entries(
        args,
        entries,
        label="God classes",
        empty_msg="No god classes found.",
        columns=["File", "Class", "LOC", "Why"],
        widths=[50, 20, 5, 40],
        row_fn=lambda e: [
            rel(e["file"]),
            e["name"],
            str(e["loc"]),
            ", ".join(e["reasons"]),
        ],
    )


def cmd_orphaned(args: argparse.Namespace) -> None:
    graph = deps_detector_mod.build_dep_graph(Path(args.path))
    entries, _ = orphaned_detector_mod.detect_orphaned_files(
        Path(args.path),
        graph,
        extensions=[".py"],
        options=orphaned_detector_mod.OrphanedDetectionOptions(
            extra_entry_patterns=PY_ENTRY_PATTERNS,
            extra_barrel_names={"__init__.py"},
        ),
    )
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "count": len(entries),
                    "entries": [
                        {"file": rel(e["file"]), "loc": e["loc"]} for e in entries
                    ],
                },
                indent=2,
            )
        )
        return
    if not entries:
        print(colorize("\nNo orphaned files found.", "green"))
        return
    total_loc = sum(e["loc"] for e in entries)
    print(colorize(f"\nOrphaned files: {len(entries)} files, {total_loc} LOC\n", "bold"))
    top = getattr(args, "top", 20)
    rows = [[rel(e["file"]), str(e["loc"])] for e in entries[:top]]
    print_table(["File", "LOC"], rows, [80, 6])


def cmd_unused(args: argparse.Namespace) -> None:
    # `--category` is declared for every language, so a detector that ignores it
    # still accepted it. Python's unused detector selects ruff codes by
    # category; pass the flag through instead of silently scanning everything.
    entries, _, reason = unused_detector_mod.detect_unused_checked(
        Path(args.path), getattr(args, "category", None) or "all"
    )
    if reason is not None:
        # Printing "No unused symbols found." here read as a clean tree when
        # nothing had checked it. The scan keeps the tolerant return; only the
        # explicit `detect` command refuses.
        raise CommandError(
            f"`detect unused` could not check this tree: {reason}.\n"
            "  This is NOT a clean result."
        )
    if getattr(args, "json", False):
        # The detector speaks its tool's spelling: ruff reports absolute
        # paths, pyflakes whatever directory it ran under. The machine
        # channel must speak the same project-root-relative path as the
        # human channel and TypeScript, so normalize here, at the
        # serialization boundary only, and never inside the detector (the
        # scan consumes the same entries). Each entry is copied, so a
        # consumer of the payload cannot mutate the detector's dict and the
        # other fields -- line/col/category/name -- pass through untouched.
        normalized = [
            {**entry, "file": rel_to_project(entry["file"])} for entry in entries
        ]
        print(json.dumps({"count": len(entries), "entries": normalized}, indent=2))
        return
    if not entries:
        print(colorize("No unused symbols found.", "green"))
        return
    print(colorize(f"\nUnused symbols: {len(entries)}\n", "bold"))
    for e in entries[: getattr(args, "top", 20)]:
        print(f"  {rel(e['file'])}:{e['line']}  {e['category']}: {e['name']}")


def cmd_deps(args: argparse.Namespace) -> None:
    """Show the Python import graph.

    ``--json`` emits the canonical detector payload ``{"count": N,
    "entries": [...]}``: one entry per file, shaped like the framework's
    ``detect deps`` entries (``file``, ``import_count``, ``importer_count``,
    ``imports``), most-imported first. ``count`` is the number of entries in
    the payload and ``files`` stays as a legacy alias of it -- the payload
    used to carry the file count and nothing else, which made it useless to
    a script. ``--top`` limits the rows shown in the human output.
    """
    graph = deps_detector_mod.build_dep_graph(Path(args.path))
    rows = [
        {
            "file": rel(filepath),
            "import_count": entry.get("import_count", 0),
            "importer_count": entry.get("importer_count", 0),
            "imports": [rel(imp) for imp in sorted(entry.get("imports", set()))],
        }
        for filepath, entry in graph.items()
    ]
    by_importers = sorted(rows, key=lambda row: (-row["importer_count"], row["file"]))
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "count": len(by_importers),
                    "entries": by_importers,
                    # Legacy alias of "count": the payload used to be the file
                    # count alone.
                    "files": len(by_importers),
                },
                indent=2,
            )
        )
        return
    print(colorize(f"\nPython dependency graph: {len(graph)} files\n", "bold"))
    print(colorize("Most imported:", "bold"))
    top = getattr(args, "top", 20)
    for row in by_importers[:top]:
        print(
            f"  {row['file']:60s}  {row['importer_count']:3d} importers  {len(row['imports']):3d} imports"
        )


def cmd_cycles(args: argparse.Namespace) -> None:
    """Show import cycles.

    ``--json`` emits the canonical detector payload ``{"count": N,
    "entries": [...]}`` -- one entry per cycle (``length``, ``files``) --
    with ``cycles`` kept as a legacy alias of ``entries`` so a consumer of
    the old key keeps working. ``--top`` limits the rows shown in the human
    output.
    """
    graph = deps_detector_mod.build_dep_graph(Path(args.path))
    cycles, _ = graph_detector_mod.detect_cycles(graph)
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "count": len(cycles),
                    "entries": cycles,
                    # Legacy alias of "entries": the payload used to carry the
                    # cycles under this key only.
                    "cycles": cycles,
                },
                indent=2,
            )
        )
        return
    if not cycles:
        print(colorize("No import cycles found.", "green"))
        return
    print(colorize(f"\nImport cycles: {len(cycles)}\n", "bold"))
    for cy in cycles[: getattr(args, "top", 20)]:
        files = [rel(f) for f in cy["files"]]
        print(
            f"  [{cy['length']} files] {' -> '.join(files[:6])}"
            + (f" -> +{len(files) - 6}" if len(files) > 6 else "")
        )


cmd_smells = make_cmd_smells(smells_detector_mod.detect_smells, module_name=__name__)
cmd_facade = make_cmd_facade(
    deps_detector_mod.build_dep_graph,
    detect_facades_fn=facade_detector_mod.detect_reexport_facades,
    module_name=__name__,
)


def cmd_dupes(args: argparse.Namespace) -> None:
    functions = []
    for filepath in find_py_files(Path(args.path)):
        functions.extend(extract_py_functions(filepath))
    entries, _ = dupes_detector_mod.detect_duplicates(
        functions, threshold=getattr(args, "threshold", None) or 0.8
    )
    if getattr(args, "json", False):
        print(json.dumps({"count": len(entries), "entries": entries}, indent=2))
        return
    if not entries:
        print(colorize("No duplicate functions found.", "green"))
        return
    print(colorize(f"\nDuplicate functions: {len(entries)} pairs\n", "bold"))
    rows = []
    for e in entries[: getattr(args, "top", 20)]:
        a, b = e["fn_a"], e["fn_b"]
        rows.append(
            [
                f"{a['name']} ({rel(a['file'])}:{a['line']})",
                f"{b['name']} ({rel(b['file'])}:{b['line']})",
                f"{e['similarity']:.0%}",
                e["kind"],
            ]
        )
    print_table(["Function A", "Function B", "Sim", "Kind"], rows, [40, 40, 5, 14])


# ── Command registry ──────────────────────────────────────


def get_detect_commands() -> dict[str, Callable[..., None]]:
    """Build the Python detector command registry."""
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
            "unused": cmd_unused,
            "gods": cmd_gods,
            "props": cmd_passthrough,
            "smells": cmd_smells,
            "single_use": cmd_single_use,
            "naming": cmd_naming,
            "facade": cmd_facade,
        },
    )
