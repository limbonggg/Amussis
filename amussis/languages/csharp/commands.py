"""C# detect-subcommand wrappers + command registry."""

from __future__ import annotations

import argparse

from amussis.languages._framework.commands.base import (
    make_cmd_complexity,
    make_cmd_large,
)
from amussis.languages._framework.commands.registry import (
    build_standard_detect_registry,
    make_cmd_dupes,
    make_cmd_orphaned,
)
from amussis.languages.csharp._helpers import extract_all_csharp_functions
from amussis.languages.csharp.detectors.deps import (
    build_dep_graph,
    resolve_roslyn_cmd_from_args,
)
from amussis.languages.csharp.detectors.deps import cmd_cycles as cmd_cycles_deps
from amussis.languages.csharp.detectors.deps import cmd_deps as cmd_deps_direct
from amussis.languages.csharp.extractors import find_csharp_files
from amussis.languages.csharp.phases import CSHARP_COMPLEXITY_SIGNALS

_cmd_large_impl = make_cmd_large(find_csharp_files, default_threshold=500)
_cmd_complexity_impl = make_cmd_complexity(
    find_csharp_files, CSHARP_COMPLEXITY_SIGNALS, default_threshold=20
)


def cmd_large(args: argparse.Namespace) -> None:
    _cmd_large_impl(args)


def cmd_complexity(args: argparse.Namespace) -> None:
    _cmd_complexity_impl(args)


def cmd_deps(args: argparse.Namespace) -> None:
    cmd_deps_direct(args)


def cmd_cycles(args: argparse.Namespace) -> None:
    cmd_cycles_deps(args)


cmd_orphaned = make_cmd_orphaned(
    build_dep_graph_fn=build_dep_graph,
    build_kwargs_fn=lambda args: {"roslyn_cmd": resolve_roslyn_cmd_from_args(args)},
    extensions=[".cs"],
    extra_entry_patterns=[
        "/Program.cs",
        "/Startup.cs",
        "/Main.cs",
        "/Properties/",
    ],
    extra_barrel_names={"Program.cs"},
    widths=[80, 6],
    module_name=__name__,
)
cmd_dupes = make_cmd_dupes(
    extract_functions_fn=extract_all_csharp_functions,
    module_name=__name__,
)


def get_detect_commands():
    return build_standard_detect_registry(
        cmd_deps=cmd_deps,
        cmd_cycles=cmd_cycles,
        cmd_orphaned=cmd_orphaned,
        cmd_dupes=cmd_dupes,
        cmd_large=cmd_large,
        cmd_complexity=cmd_complexity,
    )
