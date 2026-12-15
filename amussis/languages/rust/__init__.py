"""Rust language configuration for Amussis."""

from __future__ import annotations

from functools import partial

from amussis.base.discovery.paths import get_area
from amussis.engine.contracts.zones import Zone
from amussis.languages._framework.base.phase_builders import (
    detector_phase_security,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.shared_phases_review import (
    phase_signature as shared_phase_signature,
)
from amussis.languages._framework.base.types import DetectorPhase, LangConfig
from amussis.languages._framework.generic_support.capabilities import (
    UNUSED_IMPORTS_LABEL,
    declare_treesitter,
    treesitter_phase_labels,
)
from amussis.languages._framework.registry.registration import register_full_plugin
from amussis.languages._framework.registry.state import register_lang_hooks
from amussis.languages._framework.treesitter.phases import all_treesitter_phases

RUST_ENTRY_PATTERNS = [
    "src/lib.rs",
    "src/main.rs",
    "src/bin/",
    "tests/",
    "examples/",
    "benches/",
    "fuzz/",
    "build.rs",
]

from amussis.languages.rust.support_zones import RUST_ZONE_RULES


declare_treesitter(
    "rust",
    phases=treesitter_phase_labels("rust", exclude=(UNUSED_IMPORTS_LABEL,)),
    extraction_fallback=True,
)


class RustConfig(LangConfig):
    """Rust language configuration."""

    def __init__(self):
        from amussis.languages.rust._fixers import get_rust_fixers
        from amussis.languages.rust.commands import get_detect_commands
        from amussis.languages.rust.detectors.deps import (
            build_dep_graph as build_rust_dep_graph,
        )
        from amussis.languages.rust.extractors import (
            RUST_FILE_EXCLUSIONS,
            extract_functions,
            extract_signature_functions,
            find_rust_files,
        )
        from amussis.languages.rust.phases import (
            RUST_POLICY_DETECTOR_IDS,
            RUST_POLICY_LABEL,
            RUST_SIGNATURE_ALLOWLIST,
            phase_coupling,
            phase_custom_policy,
            phase_structural,
            tool_phase_check,
            tool_phase_clippy,
            tool_phase_clippy_pedantic,
            tool_phase_rustdoc,
        )
        from amussis.languages.rust.phases_smells import phase_smells
        from amussis.languages.rust.review import (
            HOLISTIC_REVIEW_DIMENSIONS,
            MIGRATION_MIXED_EXTENSIONS,
            MIGRATION_PATTERN_PAIRS,
            REVIEW_GUIDANCE,
            api_surface,
            module_patterns,
            review_abstraction_signals,
            review_sibling_imports,
        )

        tree_sitter_phases = [
            phase
            for phase in all_treesitter_phases("rust")
            if phase.label != UNUSED_IMPORTS_LABEL
        ]

        super().__init__(
            name="rust",
            extensions=[".rs"],
            exclusions=RUST_FILE_EXCLUSIONS,
            default_src="src",
            build_dep_graph=build_rust_dep_graph,
            entry_patterns=RUST_ENTRY_PATTERNS,
            barrel_names={"lib.rs"},
            phases=[
                DetectorPhase(
                    "Structural analysis",
                    phase_structural,
                    detector_ids=("structural", "flat_dirs", "satd"),
                ),
                DetectorPhase(
                    "Coupling + cycles + orphaned",
                    phase_coupling,
                    detector_ids=("single_use", "cycles", "orphaned"),
                ),
                DetectorPhase(
                    RUST_POLICY_LABEL,
                    phase_custom_policy,
                    detector_ids=RUST_POLICY_DETECTOR_IDS,
                ),
                tool_phase_clippy(),
                tool_phase_clippy_pedantic(),
                tool_phase_check(),
                tool_phase_rustdoc(),
                *tree_sitter_phases,
                DetectorPhase(
                    "Signature analysis",
                    partial(
                        shared_phase_signature,
                        ignore_names=RUST_SIGNATURE_ALLOWLIST,
                        min_occurrences=4,
                    ),
                    detector_ids=("signature",),
                ),
                detector_phase_test_coverage(),
                DetectorPhase("Code smells", phase_smells, detector_ids=("smells",)),
                detector_phase_security(),
                *shared_subjective_duplicates_tail(),
            ],
            fixers=get_rust_fixers(),
            get_area=get_area,
            detect_commands=get_detect_commands(),
            boundaries=[],
            typecheck_cmd="cargo check",
            file_finder=find_rust_files,
            large_threshold=500,
            complexity_threshold=15,
            boilerplate_min_lines=8,
            default_scan_profile="objective",
            detect_markers=["Cargo.toml"],
            external_test_dirs=["tests"],
            test_file_extensions=[".rs"],
            review_module_patterns_fn=module_patterns,
            review_api_surface_fn=api_surface,
            review_abstraction_signals_fn=review_abstraction_signals,
            review_sibling_imports_fn=review_sibling_imports,
            review_guidance=REVIEW_GUIDANCE,
            holistic_review_dimensions=HOLISTIC_REVIEW_DIMENSIONS,
            migration_pattern_pairs=MIGRATION_PATTERN_PAIRS,
            migration_mixed_extensions=MIGRATION_MIXED_EXTENSIONS,
            extract_functions=extract_functions,
            extract_signature_functions=extract_signature_functions,
            zone_rules=RUST_ZONE_RULES,
        )


def register() -> None:
    """Register Rust language config + hooks through an explicit entrypoint."""
    from amussis.languages.rust import test_coverage as rust_test_coverage_hooks

    register_full_plugin(
        "rust",
        RustConfig,
        test_coverage=rust_test_coverage_hooks,
    )


def register_hooks() -> None:
    """Register Rust hook modules without language-config bootstrap."""
    from amussis.languages.rust import test_coverage as rust_test_coverage_hooks

    register_lang_hooks("rust", test_coverage=rust_test_coverage_hooks)


Config = RustConfig

_REEXPORTED = {
    "RUST_CHECK_LABEL": ("amussis.languages.rust.phases", "RUST_CHECK_LABEL"),
    "RUST_CLIPPY_LABEL": ("amussis.languages.rust.phases", "RUST_CLIPPY_LABEL"),
    "RUST_RUSTDOC_LABEL": ("amussis.languages.rust.phases", "RUST_RUSTDOC_LABEL"),
    "RUST_POLICY_LABEL": ("amussis.languages.rust.phases", "RUST_POLICY_LABEL"),
    "HOLISTIC_REVIEW_DIMENSIONS": (
        "amussis.languages.rust.review",
        "HOLISTIC_REVIEW_DIMENSIONS",
    ),
    "MIGRATION_MIXED_EXTENSIONS": (
        "amussis.languages.rust.review",
        "MIGRATION_MIXED_EXTENSIONS",
    ),
    "MIGRATION_PATTERN_PAIRS": (
        "amussis.languages.rust.review",
        "MIGRATION_PATTERN_PAIRS",
    ),
    "REVIEW_GUIDANCE": ("amussis.languages.rust.review", "REVIEW_GUIDANCE"),
}


def __getattr__(name: str):
    target = _REEXPORTED.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module_name, attr = target
    value = getattr(importlib.import_module(module_name), attr)
    globals()[name] = value
    return value


__all__ = [
    "Config",
    "RustConfig",
    "register",
    "register_hooks",
    "RUST_CHECK_LABEL",
    "RUST_CLIPPY_LABEL",
    "RUST_ENTRY_PATTERNS",
    "RUST_POLICY_LABEL",
    "RUST_RUSTDOC_LABEL",
    "RUST_ZONE_RULES",
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_MIXED_EXTENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "REVIEW_GUIDANCE",
]
