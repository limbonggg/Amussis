"""Go language configuration for Amussis.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.
Upgraded from generic_lang to full class-based plugin.
"""

from __future__ import annotations

from amussis.base.discovery.paths import get_area
from amussis.languages._framework.base.phase_builders import (
    detector_phase_security,
    detector_phase_signature,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.types import DetectorPhase, LangConfig
from amussis.languages._framework.generic_support.core import make_tool_phase
from amussis.languages._framework.registry.registration import register_full_plugin
from amussis.languages._framework.registry.state import register_lang_hooks
from amussis.languages._framework.treesitter.phases import all_treesitter_phases
from amussis.languages.go import test_coverage as go_test_coverage_hooks
from amussis.languages.go._zones import GO_ZONE_RULES
from amussis.languages.go.commands import get_detect_commands
from amussis.languages.go.detectors.deps import build_dep_graph as build_go_dep_graph
from amussis.languages.go.extractors import (
    GO_FILE_EXCLUSIONS,
    extract_functions,
    find_go_files,
)
from amussis.languages.go.phases import phase_coupling, phase_structural
from amussis.languages.go.review import (
    HOLISTIC_REVIEW_DIMENSIONS,
    MIGRATION_MIXED_EXTENSIONS,
    MIGRATION_PATTERN_PAIRS,
    REVIEW_GUIDANCE,
    api_surface,
    module_patterns,
)

GO_ENTRY_PATTERNS = ["/main.go", "/cmd/"]


class GoConfig(LangConfig):
    """Go language configuration."""

    def __init__(self):
        super().__init__(
            name="go",
            extensions=[".go"],
            exclusions=GO_FILE_EXCLUSIONS,
            default_src=".",
            build_dep_graph=build_go_dep_graph,
            entry_patterns=GO_ENTRY_PATTERNS,
            barrel_names=set(),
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
                make_tool_phase(
                    "golangci-lint",
                    "golangci-lint run --output.json.path stdout --show-stats=false",
                    "golangci",
                    "golangci_lint",
                    tier=2,
                    capabilities=("reads_project_config", "executes_project_build"),
                ),
                make_tool_phase(
                    "go vet", "go vet ./...", "gnu", "vet_error", tier=3,
                    capabilities=("reads_project_config", "executes_project_build"),
                ),
                *all_treesitter_phases("go"),
                detector_phase_signature(),
                detector_phase_test_coverage(),
                detector_phase_security(),
                *shared_subjective_duplicates_tail(),
            ],
            fixers={},
            get_area=get_area,
            detect_commands=get_detect_commands(),
            boundaries=[],
            typecheck_cmd="go vet ./...",
            file_finder=find_go_files,
            large_threshold=500,
            complexity_threshold=15,
            default_scan_profile="objective",
            detect_markers=["go.mod"],
            external_test_dirs=[],
            test_file_extensions=[".go"],
            review_module_patterns_fn=module_patterns,
            review_api_surface_fn=api_surface,
            review_guidance=REVIEW_GUIDANCE,
            holistic_review_dimensions=HOLISTIC_REVIEW_DIMENSIONS,
            migration_pattern_pairs=MIGRATION_PATTERN_PAIRS,
            migration_mixed_extensions=MIGRATION_MIXED_EXTENSIONS,
            extract_functions=extract_functions,
            zone_rules=GO_ZONE_RULES,
        )


def register() -> None:
    """Register Go language config + hooks through an explicit entrypoint."""
    register_full_plugin(
        "go",
        GoConfig,
        test_coverage=go_test_coverage_hooks,
    )


def register_hooks() -> None:
    """Register Go hook modules without language-config bootstrap."""
    register_lang_hooks("go", test_coverage=go_test_coverage_hooks)


Config = GoConfig


__all__ = [
    "Config",
    "GoConfig",
    "register",
    "register_hooks",
    "GO_ENTRY_PATTERNS",
    "GO_ZONE_RULES",
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_MIXED_EXTENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "REVIEW_GUIDANCE",
]
