"""GDScript detect-subcommand wrappers + command registry."""

from __future__ import annotations

from amussis.languages._framework.commands.base import (
    make_cmd_complexity,
    make_cmd_large,
)
from amussis.languages._framework.commands.registry import (
    make_cmd_cycles,
    make_cmd_deps,
    make_cmd_dupes,
    make_cmd_orphaned,
    standard_detect_commands,
)
from amussis.languages.gdscript.detectors.deps import build_dep_graph
from amussis.languages.gdscript.extractors import (
    extract_functions,
    find_gdscript_files,
)
from amussis.languages.gdscript.phases import GDSCRIPT_COMPLEXITY_SIGNALS

cmd_large = make_cmd_large(
    find_gdscript_files,
    default_threshold=500,
    module_name=__name__,
)
cmd_complexity = make_cmd_complexity(
    find_gdscript_files,
    GDSCRIPT_COMPLEXITY_SIGNALS,
    default_threshold=16,
    module_name=__name__,
)
cmd_deps = make_cmd_deps(
    build_dep_graph_fn=build_dep_graph,
    empty_message="No GDScript dependencies detected.",
    import_count_label="Refs",
    top_imports_label="Top refs",
    module_name=__name__,
)
cmd_cycles = make_cmd_cycles(build_dep_graph_fn=build_dep_graph, module_name=__name__)
cmd_orphaned = make_cmd_orphaned(
    build_dep_graph_fn=build_dep_graph,
    extensions=[".gd"],
    extra_entry_patterns=["/main.gd", "/autoload/", "/addons/", "/tests/", "/test/"],
    extra_barrel_names=set(),
    module_name=__name__,
)
cmd_dupes = make_cmd_dupes(
    extract_functions_fn=extract_functions,
    module_name=__name__,
)


def get_detect_commands():
    return standard_detect_commands(
        cmd_deps, cmd_cycles, cmd_orphaned, cmd_dupes, cmd_large, cmd_complexity
    )
