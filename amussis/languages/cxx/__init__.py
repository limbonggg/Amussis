"""C/C++ language configuration for Amussis."""

from __future__ import annotations

from amussis.base.discovery.paths import get_area
from amussis.languages._framework.base.phase_builders import (
    detector_phase_security,
    detector_phase_signature,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.types import (
    DetectorPhase,
    LangConfig,
    LangSecurityResult,
)
from amussis.languages._framework.generic_support.capabilities import (
    UNUSED_IMPORTS_LABEL,
    declare_treesitter,
)
from amussis.languages._framework.registry.registration import register_full_plugin
from amussis.languages._framework.registry.state import register_lang_hooks
from amussis.languages._framework.treesitter import C_SPEC, CPP_SPEC
from amussis.languages.cxx import test_coverage as cxx_test_coverage_hooks
from amussis.languages.cxx._helpers import build_cxx_dep_graph
from amussis.languages.cxx._zones import CXX_ENTRY_PATTERNS, CXX_ZONE_RULES
from amussis.languages.cxx.commands import get_detect_commands
from amussis.languages.cxx.detectors.security import detect_cxx_security
from amussis.languages.cxx.extractors import (
    CXX_EXTENSIONS,
    CXX_FILE_EXCLUSIONS,
    CXX_SOURCE_EXTENSIONS,
    extract_all_cxx_functions,
    find_cxx_files,
)
from amussis.languages.cxx.phases import phase_coupling, phase_cppcheck_issue, phase_structural
from amussis.languages.cxx.review import (
    HOLISTIC_REVIEW_DIMENSIONS,
    MIGRATION_MIXED_EXTENSIONS,
    MIGRATION_PATTERN_PAIRS,
    REVIEW_GUIDANCE,
    api_surface,
    module_patterns,
)
from amussis.languages.cxx.treesitter import make_cxx_treesitter_phases

# C/C++ borrows the shared AST phases across two grammars (C_SPEC/CPP_SPEC), so
# the declaration is keyed on the spec objects themselves -- nothing registers a
# spec under "cxx" for a name lookup to find. Unused imports are excluded
# because ``make_cxx_treesitter_phases()`` builds only the AST-smells and
# cohesion factories; no unused-imports phase is ever registered.
declare_treesitter(
    "cxx",
    specs=(C_SPEC, CPP_SPEC),
    exclude=(UNUSED_IMPORTS_LABEL,),
)


class CxxConfig(LangConfig):
    """C/C++ language configuration."""

    def detect_lang_security_detailed(self, files, zone_map) -> LangSecurityResult:
        return detect_cxx_security(files, zone_map)

    def __init__(self):
        super().__init__(
            name="cxx",
            extensions=CXX_EXTENSIONS,
            exclusions=CXX_FILE_EXCLUSIONS,
            default_src=".",
            build_dep_graph=build_cxx_dep_graph,
            entry_patterns=CXX_ENTRY_PATTERNS,
            barrel_names=set(),
            phases=[
                DetectorPhase(
                    "Structural analysis",
                    phase_structural,
                    detector_ids=("structural", "flat_dirs"),
                ),
                DetectorPhase(
                    "Coupling + cycles + orphaned",
                    phase_coupling,
                    detector_ids=("single_use", "cycles", "orphaned"),
                ),
                DetectorPhase(
                    "cppcheck",
                    phase_cppcheck_issue,
                    detector_ids=("cppcheck_issue",),
                ),
                *make_cxx_treesitter_phases(),
                detector_phase_signature(),
                detector_phase_test_coverage(),
                detector_phase_security(),
                *shared_subjective_duplicates_tail(),
            ],
            fixers={},
            get_area=get_area,
            detect_commands=get_detect_commands(),
            boundaries=[],
            typecheck_cmd="cppcheck --enable=all --quiet .",
            file_finder=find_cxx_files,
            large_threshold=500,
            complexity_threshold=15,
            default_scan_profile="objective",
            detect_markers=["CMakeLists.txt", "Makefile"],
            external_test_dirs=["tests", "test"],
            test_file_extensions=list(CXX_SOURCE_EXTENSIONS),
            review_module_patterns_fn=module_patterns,
            review_api_surface_fn=api_surface,
            review_guidance=REVIEW_GUIDANCE,
            holistic_review_dimensions=HOLISTIC_REVIEW_DIMENSIONS,
            migration_pattern_pairs=MIGRATION_PATTERN_PAIRS,
            migration_mixed_extensions=MIGRATION_MIXED_EXTENSIONS,
            extract_functions=extract_all_cxx_functions,
            zone_rules=CXX_ZONE_RULES,
        )


def register() -> None:
    """Register the C/C++ language config and hook modules."""
    register_full_plugin(
        "cxx",
        CxxConfig,
        test_coverage=cxx_test_coverage_hooks,
    )


def register_hooks() -> None:
    """Register C/C++ hook modules without language-config bootstrap."""
    register_lang_hooks("cxx", test_coverage=cxx_test_coverage_hooks)


Config = CxxConfig


__all__ = [
    "Config",
    "CXX_ENTRY_PATTERNS",
    "CXX_ZONE_RULES",
    "CxxConfig",
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_MIXED_EXTENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "REVIEW_GUIDANCE",
    "register",
    "register_hooks",
]
