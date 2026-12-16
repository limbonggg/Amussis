"""Registration and phase-assembly helpers for generic language plugins."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from amussis.base.registry import DETECTORS, DetectorMeta, register_detector
from amussis.engine.contracts.zones import ZoneRule
from amussis.languages._framework.base.types import (
    DepGraphBuilder,
    DetectorPhase,
    FixerConfig,
    FunctionExtractor,
)
from .capabilities import (
    empty_dep_graph,
    make_file_finder,
    noop_extract_functions,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    make_generic_fixer,
    make_tool_phase,
)
from amussis.languages._framework.generic_parts.tool_spec import ToolSpec
from .structural import (
    _make_coupling_phase,
    _make_structural_phase,
)


@dataclass(frozen=True)
class GenericLangOptions:
    """Optional configuration bundle for generic language registration."""

    exclude: list[str] | None = None
    depth: str = "shallow"
    detect_markers: list[str] | None = None
    default_src: str = "."
    treesitter_spec: Any | None = None
    zone_rules: list[ZoneRule] | None = None
    test_coverage_module: Any | None = None
    entry_patterns: list[str] | None = None
    external_test_dirs: list[str] | None = None
    test_file_extensions: list[str] | None = None
    custom_phases: list[DetectorPhase] | None = None
    dep_graph_builder: Callable[[Path, list[str]], dict[str, dict[str, Any]]] | None = None


def _register_generic_tool_specs(
    tool_specs: list[ToolSpec],
    *,
    file_finder: Callable[[Path], list[str]] | None = None,
) -> dict[str, FixerConfig]:
    fixers: dict[str, FixerConfig] = {}
    for tool in tool_specs:
        has_fixer = tool.get("fix_cmd") is not None
        fixer_name = tool["id"].replace("_", "-") if has_fixer else ""
        # No scoring-policy call here: the policy table (L4) materializes
        # the policy from this registration via its on_detector_registered
        # sync, so the framework (L2) never imports upward into engine.
        register_detector(
            DetectorMeta(
                name=tool["id"],
                display=tool["label"],
                dimension="Code quality",
                action_type="auto_fix" if has_fixer else "manual_fix",
                guidance=f"review and fix {tool['label']} issues",
                fixers=(fixer_name,) if has_fixer else (),
                tier=tool["tier"],
                file_based=True,
            )
        )
        if has_fixer:
            fixers[fixer_name] = (
                make_generic_fixer(tool, file_finder=file_finder)
                if file_finder is not None
                else make_generic_fixer(tool)
            )
    return fixers


def declare_tool_fixer(tool_id: str, fixer_name: str) -> None:
    """Advertise a plugin-supplied fixer for a registered tool detector.

    Generic specs derive ``action_type``/``fixers`` from ``fix_cmd``. A plugin
    that ships its own fixer for the tool declares no ``fix_cmd``, so without
    this the detector stays ``manual_fix`` and the queue never offers
    ``amussis autofix <fixer_name>``.
    """
    meta = DETECTORS.get(tool_id)
    if meta is None:
        raise ValueError(f"unknown tool detector: {tool_id}")
    register_detector(replace(meta, action_type="auto_fix", fixers=(fixer_name,)))


def _resolve_generic_extractors(
    *,
    path_extensions: list[str],
    opts: GenericLangOptions,
    frameworks: bool = False,
) -> tuple[Any, Any, Any, bool, Any]:
    file_finder = make_file_finder(path_extensions, opts.exclude)
    extract_fn: FunctionExtractor = noop_extract_functions
    dep_graph_fn: DepGraphBuilder = empty_dep_graph
    ts_spec = opts.treesitter_spec
    has_treesitter = False
    if opts.dep_graph_builder is not None:
        dep_graph_fn = _bind_dep_graph_builder(opts.dep_graph_builder, file_finder)
    if ts_spec is None:
        return file_finder, extract_fn, dep_graph_fn, has_treesitter, ts_spec

    from amussis.languages._framework.treesitter import is_available

    if not is_available():
        return file_finder, extract_fn, dep_graph_fn, has_treesitter, ts_spec

    from amussis.languages._framework.frameworks.registry import (
        framework_source_extensions,
    )
    from amussis.languages._framework.treesitter.analysis.extractors import make_ts_extractor
    from amussis.languages._framework.treesitter.imports.graph import make_ts_dep_builder

    has_treesitter = True
    extract_fn = make_ts_extractor(ts_spec, file_finder)
    if dep_graph_fn is empty_dep_graph and ts_spec.import_query and ts_spec.resolve_import:
        framework_extensions = (
            framework_source_extensions(ecosystem="node") if frameworks else None
        )
        framework_file_finder = (
            make_file_finder(list(framework_extensions), opts.exclude)
            if framework_extensions
            else None
        )
        dep_graph_fn = make_ts_dep_builder(
            ts_spec,
            file_finder,
            framework_extensions=framework_extensions,
            framework_file_finder=framework_file_finder,
        )
    return file_finder, extract_fn, dep_graph_fn, has_treesitter, ts_spec


def _bind_dep_graph_builder(
    builder: Callable[[Path, list[str]], dict[str, dict[str, Any]]],
    file_finder: Callable[[Path], list[str]],
) -> Callable[[Path], dict[str, dict[str, Any]]]:
    def build(path: Path) -> dict[str, dict[str, Any]]:
        return builder(path, file_finder(path))

    return build


def _build_generic_phases(
    *,
    tool_specs: list[ToolSpec],
    ts_spec: Any,
    has_treesitter: bool,
    extract_fn,
    dep_graph_fn,
    custom_phases: list[DetectorPhase] | None = None,
    file_finder: Callable[[Path], list[str]] | None = None,
) -> list[DetectorPhase]:
    from amussis.languages._framework.base.phase_builders import (
        detector_phase_security,
        detector_phase_test_coverage,
        shared_subjective_duplicates_tail,
    )

    phases = [
        make_tool_phase(
            tool["label"], tool["cmd"], tool["fmt"], tool["id"], tool["tier"],
            capabilities=tool.get("capabilities"),
            file_finder=file_finder,
            target_files=bool(tool.get("target_files", False)),
            accepted_exit_codes=tool.get("accepted_exit_codes") or (),
        )
        for tool in tool_specs
    ]
    phases.append(_make_structural_phase(ts_spec if has_treesitter else None))

    if has_treesitter and ts_spec is not None:
        from amussis.languages._framework.treesitter.phases import (
            make_ast_smells_phase,
            make_cohesion_phase,
            make_unused_imports_phase,
        )

        phases.append(make_ast_smells_phase(ts_spec))
        phases.append(make_cohesion_phase(ts_spec))
        if ts_spec.import_query:
            phases.append(make_unused_imports_phase(ts_spec))

    if extract_fn is not noop_extract_functions:
        from amussis.languages._framework.base.phase_builders import detector_phase_signature

        phases.append(detector_phase_signature())

    phases.append(detector_phase_security())
    if dep_graph_fn is not empty_dep_graph:
        phases.append(_make_coupling_phase(dep_graph_fn))
        phases.append(detector_phase_test_coverage())

    if custom_phases:
        phases.extend(custom_phases)

    phases.extend(shared_subjective_duplicates_tail())
    return phases


__all__ = [
    "GenericLangOptions",
    "_build_generic_phases",
    "_register_generic_tool_specs",
    "_resolve_generic_extractors",
]
