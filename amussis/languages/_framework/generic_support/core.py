"""Generic language plugin system — run external tools, parse output, emit issues.

Provides `generic_lang()` to register a language plugin from a list of tool specs.
Each tool runs a shell command at scan time, parses the output into issues, and
gracefully degrades when the tool is not installed or times out.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.engine.contracts.zones import ZoneRule
from amussis.languages._framework.base.types import DetectorPhase, LangConfig
from .capabilities import (
    SHARED_PHASE_LABELS,
    capability_report,
    generic_zone_rules,
    make_file_finder,
    record_spec_ownership,
    record_tool_labels,
)
from amussis.languages._framework.generic_parts.parsers import (
    PARSERS as _PARSERS,
)
from amussis.languages._framework.generic_parts.parsers import (
    parse_cargo,
    parse_eslint,
    parse_gnu,
    parse_golangci,
    parse_json,
    parse_ktlint,
    parse_rubocop,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    make_detect_fn,
    make_tool_phase,
)
from amussis.languages._framework.generic_parts.tool_spec import (
    normalize_tool_specs,
)
from .registration import (
    GenericLangOptions,
    _build_generic_phases,
    _register_generic_tool_specs,
    _resolve_generic_extractors,
)


def _build_generic_phases_for_language(
    *,
    tool_specs: list[Any],
    opts: GenericLangOptions,
    extract_fn: Any,
    dep_graph_fn: Any,
    has_treesitter: bool,
    ts_spec: Any,
) -> list[DetectorPhase]:
    return _build_generic_phases(
        tool_specs=tool_specs,
        ts_spec=ts_spec,
        has_treesitter=has_treesitter,
        extract_fn=extract_fn,
        dep_graph_fn=dep_graph_fn,
        custom_phases=opts.custom_phases,
    )


def _default_external_test_dirs(opts: GenericLangOptions) -> list[str]:
    if opts.external_test_dirs is not None:
        return opts.external_test_dirs
    return ["tests", "test"]


def _default_test_file_extensions(
    opts: GenericLangOptions, extensions: list[str]
) -> list[str]:
    if opts.test_file_extensions is not None:
        return opts.test_file_extensions
    return extensions


def _default_zone_rules(
    opts: GenericLangOptions, extensions: list[str]
) -> list[ZoneRule]:
    if opts.zone_rules is not None:
        return opts.zone_rules
    return generic_zone_rules(extensions)


def _build_generic_config(
    *,
    name: str,
    extensions: list[str],
    tool_specs: list[Any],
    opts: GenericLangOptions,
    fixers: dict[str, Any],
    file_finder: Any,
    extract_fn: Any,
    dep_graph_fn: Any,
    phases: list[DetectorPhase],
) -> LangConfig:
    return LangConfig(
        name=name,
        extensions=extensions,
        exclusions=opts.exclude or [],
        default_src=opts.default_src,
        build_dep_graph=dep_graph_fn,
        entry_patterns=opts.entry_patterns or [],
        barrel_names=set(),
        phases=phases,
        fixers=fixers,
        get_area=None,
        detect_commands={
            tool["id"]: make_detect_fn(
                tool["cmd"],
                _PARSERS[tool["fmt"]],
                capabilities=tool.get("capabilities"),
            )
            for tool in tool_specs
        },
        extract_functions=extract_fn,
        boundaries=[],
        typecheck_cmd="",
        file_finder=file_finder,
        large_threshold=500,
        complexity_threshold=15,
        default_scan_profile="objective",
        detect_markers=opts.detect_markers or [],
        external_test_dirs=_default_external_test_dirs(opts),
        test_file_extensions=_default_test_file_extensions(opts, extensions),
        zone_rules=_default_zone_rules(opts, extensions),
    )


def _apply_framework_phases(
    cfg: LangConfig, name: str, *, frameworks: bool
) -> None:
    if not frameworks:
        return
    from amussis.languages._framework.frameworks.phases import framework_phases

    phases = list(cfg.phases)
    fw_phases = framework_phases(name)
    insert_at = len(phases)
    for idx, phase in enumerate(phases):
        if getattr(phase, "label", "") == "Structural analysis":
            insert_at = idx + 1
            break
    phases[insert_at:insert_at] = fw_phases
    cfg.phases = phases


def _collect_tool_labels(tool_specs: list[Any], *, frameworks: bool) -> list[str]:
    tool_labels = [tool["label"] for tool in tool_specs]
    if not frameworks:
        return tool_labels
    from amussis.languages._framework.frameworks.registry import (
        ensure_builtin_specs_loaded,
        list_framework_specs,
    )

    ensure_builtin_specs_loaded()
    tool_labels.extend(
        tool.label
        for spec in list_framework_specs().values()
        for tool in spec.tools
    )
    return tool_labels


def _register_test_coverage_hooks(name: str, opts: GenericLangOptions) -> None:
    if opts.test_coverage_module is None:
        return
    from amussis.languages._framework.registry.state import register_lang_hooks

    register_lang_hooks(name, test_coverage=opts.test_coverage_module)


def generic_lang(
    name: str,
    extensions: list[str],
    tools: list[dict[str, Any]],
    *,
    exclude: list[str] | None = None,
    depth: str = "shallow",
    detect_markers: list[str] | None = None,
    default_src: str = ".",
    treesitter_spec=None,
    zone_rules: list[ZoneRule] | None = None,
    test_coverage_module: Any | None = None,
    entry_patterns: list[str] | None = None,
    external_test_dirs: list[str] | None = None,
    test_file_extensions: list[str] | None = None,
    frameworks: bool = False,
    custom_phases: list[DetectorPhase] | None = None,
    dep_graph_builder: Callable[[Path, list[str]], dict[str, dict[str, Any]]] | None = None,
) -> LangConfig:
    """Build and register a generic language plugin from tool specs.

    Each entry in `tools` is::

        {"label": str, "cmd": str, "fmt": str, "id": str, "tier": int,
         "fix_cmd": str | None, "capabilities": list[str]}

    ``capabilities`` is every shipped plugin's explicit execution-capability
    declaration for ``--untrusted-project`` mode (see
    ``amussis.base.tool_execution_policy``; empty list = explicitly inert).

    When ``treesitter_spec`` is provided and ``tree-sitter-language-pack`` is
    installed, the plugin gains function extraction (enables duplicate
    detection), and optionally import analysis (enables coupling/orphan/cycle
    detection and test-coverage analysis) for no additional configuration.

    Configuration is keyword-only: there is no options bundle, so every
    parameter above is honored exactly as passed.

    Returns the built LangConfig (also registered in the language registry).
    """

    opts = GenericLangOptions(
        exclude=exclude,
        depth=depth,
        detect_markers=detect_markers,
        default_src=default_src,
        treesitter_spec=treesitter_spec,
        zone_rules=zone_rules,
        test_coverage_module=test_coverage_module,
        entry_patterns=entry_patterns,
        external_test_dirs=external_test_dirs,
        test_file_extensions=test_file_extensions,
        custom_phases=custom_phases,
        dep_graph_builder=dep_graph_builder,
    )

    from amussis.languages import register_generic_lang

    tool_specs = normalize_tool_specs(tools, supported_formats=set(_PARSERS))
    fixers = _register_generic_tool_specs(tool_specs)
    extractors = _resolve_generic_extractors(
        path_extensions=extensions,
        opts=opts,
        frameworks=frameworks,
    )
    file_finder, extract_fn, dep_graph_fn, has_treesitter, ts_spec = extractors
    record_spec_ownership(name, ts_spec)
    phases = _build_generic_phases_for_language(
        tool_specs=tool_specs,
        opts=opts,
        extract_fn=extract_fn,
        dep_graph_fn=dep_graph_fn,
        has_treesitter=has_treesitter,
        ts_spec=ts_spec,
    )
    cfg = _build_generic_config(
        name=name,
        extensions=extensions,
        tool_specs=tool_specs,
        opts=opts,
        fixers=fixers,
        file_finder=file_finder,
        extract_fn=extract_fn,
        dep_graph_fn=dep_graph_fn,
        phases=phases,
    )
    _apply_framework_phases(cfg, name, frameworks=frameworks)
    record_tool_labels(name, _collect_tool_labels(tool_specs, frameworks=frameworks))
    cfg.integration_depth = opts.depth
    _register_test_coverage_hooks(name, opts)
    register_generic_lang(name, cfg)
    return cfg


__all__ = [
    "GenericLangOptions",
    "SHARED_PHASE_LABELS",
    "capability_report",
    "generic_lang",
    "generic_zone_rules",
    "make_file_finder",
    "make_tool_phase",
    "parse_cargo",
    "parse_eslint",
    "parse_gnu",
    "parse_golangci",
    "parse_json",
    "parse_ktlint",
    "parse_rubocop",
]
