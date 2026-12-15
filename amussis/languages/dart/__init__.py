"""Dart/Flutter language configuration for Amussis."""

from __future__ import annotations

from amussis.base.discovery.paths import get_area
from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule
from amussis.languages._framework.base.phase_builders import (
    detector_phase_security,
    detector_phase_signature,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.types import DetectorPhase, LangConfig
from amussis.languages._framework.registry.registration import register_full_plugin
from amussis.languages._framework.registry.state import register_lang_hooks
from amussis.languages._framework.treesitter.phases import all_treesitter_phases
from amussis.languages.dart import test_coverage as dart_test_coverage_hooks
from amussis.languages.dart.commands import get_detect_commands
from amussis.languages.dart.detectors.deps import (
    build_dep_graph as build_dart_dep_graph,
)
from amussis.languages.dart.extractors import (
    DART_FILE_EXCLUSIONS,
    extract_functions,
    find_dart_files,
)
from amussis.languages.dart.phases import phase_coupling, phase_structural
from amussis.languages.dart.signatures import extract_signature_functions
from amussis.languages.dart.review import (
    HOLISTIC_REVIEW_DIMENSIONS,
    MIGRATION_MIXED_EXTENSIONS,
    MIGRATION_PATTERN_PAIRS,
    REVIEW_GUIDANCE,
    api_surface,
    module_patterns,
)

DART_ENTRY_PATTERNS = [
    "/main.dart",
    "/bin/",
    "/tool/",
    "/web/",
    "/test/",
    "/integration_test/",
]

DART_ZONE_RULES = [
    ZoneRule(Zone.TEST, ["/test/", "/integration_test/", "_test.dart"]),
    ZoneRule(
        Zone.CONFIG,
        ["/pubspec.yaml", "/analysis_options.yaml", "/l10n.yaml", "/build.yaml"],
    ),
    ZoneRule(
        Zone.GENERATED,
        [".g.dart", ".freezed.dart", ".mocks.dart", "/.dart_tool/", "/build/"],
    ),
] + COMMON_ZONE_RULES

class DartConfig(LangConfig):
    """Dart/Flutter language configuration."""

    def __init__(self):
        super().__init__(
            name="dart",
            extensions=[".dart"],
            exclusions=DART_FILE_EXCLUSIONS,
            default_src="lib",
            build_dep_graph=build_dart_dep_graph,
            entry_patterns=DART_ENTRY_PATTERNS,
            barrel_names={"index.dart"},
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
                *all_treesitter_phases("dart"),
                detector_phase_signature(),
                detector_phase_test_coverage(),
                detector_phase_security(),
                *shared_subjective_duplicates_tail(),
            ],
            fixers={},
            get_area=get_area,
            detect_commands=get_detect_commands(),
            boundaries=[],
            typecheck_cmd="dart analyze",
            file_finder=find_dart_files,
            large_threshold=500,
            complexity_threshold=16,
            default_scan_profile="objective",
            detect_markers=["pubspec.yaml"],
            external_test_dirs=["test", "integration_test"],
            test_file_extensions=[".dart"],
            review_module_patterns_fn=module_patterns,
            review_api_surface_fn=api_surface,
            review_guidance=REVIEW_GUIDANCE,
            holistic_review_dimensions=HOLISTIC_REVIEW_DIMENSIONS,
            migration_pattern_pairs=MIGRATION_PATTERN_PAIRS,
            migration_mixed_extensions=MIGRATION_MIXED_EXTENSIONS,
            extract_functions=extract_functions,
            extract_signature_functions=extract_signature_functions,
            zone_rules=DART_ZONE_RULES,
        )


def register() -> None:
    """Register Dart language config + hooks through an explicit entrypoint."""
    register_full_plugin(
        "dart",
        DartConfig,
        test_coverage=dart_test_coverage_hooks,
    )


def register_hooks() -> None:
    """Register Dart hook modules without language-config bootstrap."""
    register_lang_hooks("dart", test_coverage=dart_test_coverage_hooks)


Config = DartConfig


__all__ = [
    "Config",
    "DartConfig",
    "register",
    "register_hooks",
    "DART_ENTRY_PATTERNS",
    "DART_ZONE_RULES",
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_MIXED_EXTENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "REVIEW_GUIDANCE",
]
