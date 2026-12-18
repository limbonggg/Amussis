"""Core language-framework dataclasses and contracts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.lang_config_runtime import (
    normalize_spec_values,
)
from amussis.languages._framework.base.types_shared import (
    BoundaryRule,
    CoverageStatus,
    DetectorCoverageRecord,
    DetectorCoverageStatus,
    DetectorEntry,
    FixerConfig,
    FixResult,
    LangSecurityResult,
    LangValueSpec,
    ScanCoverageRecord,
)

if TYPE_CHECKING:
    from amussis.engine.contracts.issues import Issue
    from amussis.engine.contracts.zones import FileZoneMap, ZoneRule

DepGraphBuilder = Callable[[Path], dict[str, dict[str, Any]]]
FunctionExtractor = Callable[[Path], list[FunctionInfo]]
FileFinder = Callable[[Path], list[str]]


class SignatureExtractionUnavailable(RuntimeError):
    """A signature extractor cannot safely identify declarations this run."""


@dataclass
class DetectorPhase:
    """A single phase in the scan pipeline.

    Each phase runs one or more detectors and returns normalized issues.
    The `run` function handles both detection AND normalization (converting
    raw detector output to issues with tiers/confidence): it returns
    ``(issues, potentials)`` where ``issues`` are normalized ``Issue`` dicts,
    never raw ``DetectorEntry`` rows. After the phase returns,
    ``amussis/engine/scan.py::_stamp_issue_context`` adds ``lang``
    and ``zone`` and reads the detector id.

    `detector_ids` lists every registered detector id the phase can emit. It is
    additive and optional, so third-party phase constructors keep working; a
    phase that omits it keeps the legacy label-keyed coverage record if it
    crashes.

    `tool_capabilities` is the external-tool phase's declared execution
    capabilities (see ``amussis.base.tool_execution_policy``): a tuple for
    a tool-backed phase (empty tuple = explicitly inert), ``None`` for a
    purely internal phase — and, for a tool phase built without a
    declaration, ``None`` too, which the untrusted-project gate refuses.

    `parallel_safe` opts a phase into concurrent wave execution in
    ``amussis/engine/scan.py::_run_phases``. Only mark a phase
    ``parallel_safe=True`` when it does not write shared ``lang`` fields read
    by sibling phases (such as ``complexity_map`` or ``dep_graph``); phases
    with ``parallel_safe=False`` act as sequential barriers.
    """

    label: str
    run: Callable[[Path, LangRuntimeContract], tuple[list[Issue], dict[str, int]]]
    slow: bool = False
    detector_ids: tuple[str, ...] = ()
    tool_capabilities: tuple[str, ...] | None = None
    parallel_safe: bool = False


class LangRuntimeContract(Protocol):
    """Explicit runtime interface consumed by detector phases.

    This Protocol lives here (rather than in runtime.py) to avoid an import
    cycle: runtime.py imports concrete types from this module, and
    DetectorPhase.run references LangRuntimeContract in its signature.
    """

    name: str
    extensions: list[str]
    entry_patterns: list[str]
    barrel_names: set[str]
    external_test_dirs: list[str]
    test_file_extensions: list[str]
    file_finder: FileFinder | None
    extract_functions: FunctionExtractor | None
    extract_signature_functions: FunctionExtractor | None
    get_area: Callable[[str], str] | None
    build_dep_graph: DepGraphBuilder
    detect_lang_security_detailed: Callable[[list[str], FileZoneMap | None], LangSecurityResult]
    detect_private_imports: Callable[
        [dict, FileZoneMap | None], tuple[list[DetectorEntry], int]
    ]
    large_threshold: int
    complexity_threshold: int
    props_threshold: int
    test_roots: list[str]
    external_test_file_count: int
    zone_rules: list[ZoneRule]

    zone_map: FileZoneMap | None
    dep_graph: dict[str, dict[str, Any]] | None
    complexity_map: dict[str, float]
    runtime_cache: dict[str, Any]
    review_cache: dict[str, Any]
    review_max_age_days: int
    subjective_assessments: dict[str, Any]
    detector_coverage: dict[str, DetectorCoverageRecord]
    coverage_warnings: list[DetectorCoverageRecord]
    phase_failures: list[dict[str, Any]]
    semantic_corrections: dict[str, dict[str, str]]

    def runtime_setting(self, key: str, default: Any = None) -> Any: ...

    def runtime_option(self, key: str, default: Any = None) -> Any: ...

    def scan_coverage_prerequisites(self) -> list[DetectorCoverageStatus]: ...


@dataclass
class LangConfig:
    """Language configuration — everything the pipeline needs to scan a codebase."""

    name: str
    extensions: list[str]
    exclusions: list[str]
    default_src: str

    build_dep_graph: DepGraphBuilder

    entry_patterns: list[str]
    barrel_names: set[str]

    phases: list[DetectorPhase] = field(default_factory=list)

    fixers: dict[str, FixerConfig] = field(default_factory=dict)

    get_area: Callable[[str], str] | None = None

    detect_commands: dict[str, Callable[..., Any]] = field(default_factory=dict)

    extract_functions: FunctionExtractor | None = None

    boundaries: list[BoundaryRule] = field(default_factory=list)

    typecheck_cmd: str = ""

    file_finder: FileFinder | None = None

    large_threshold: int = 500
    complexity_threshold: int = 15
    props_threshold: int = 14
    boilerplate_min_lines: int = 4
    default_scan_profile: str = "full"

    setting_specs: dict[str, LangValueSpec] = field(default_factory=dict)
    runtime_option_specs: dict[str, LangValueSpec] = field(default_factory=dict)

    detect_markers: list[str] = field(default_factory=list)

    external_test_dirs: list[str] = field(default_factory=lambda: ["tests", "test"])
    test_file_extensions: list[str] = field(default_factory=list)

    review_module_patterns_fn: Callable[[str], list[str]] | None = None
    # review_api_surface_fn(file_contents) returns a dict of API summary
    # lists. Implementations may include a ``definition_files`` key:
    # project-relative paths of files defining the public API surface,
    # consumed as evidence by the testing_api collector. Existing keys
    # are unchanged (additive contract).
    review_api_surface_fn: Callable[[dict[str, str]], dict] | None = None
    # review_abstraction_signals_fn(file_contents) returns additive
    # collector-shaped abstraction signals (``wrappers_by_file``,
    # ``delegation_classes``, ``facade_modules``, ``trait_declarations``,
    # ``trait_implementations``, ``type_shapes``,
    # ``function_signatures``) merged into _abstractions_context before
    # derived counts/sub-axes. Rust fills the parts the python-AST
    # collectors cannot see; absent hook keeps the generic behavior.
    review_abstraction_signals_fn: Callable[[dict[str, str]], dict] | None = None
    # review_sibling_imports_fn(file_contents) returns
    # {filepath: [imported names]} unioned into sibling_behavior_context's
    # python-shaped extraction. Rust contributes crate::/super::/self::
    # use leaves.
    review_sibling_imports_fn: Callable[[dict[str, str]], dict] | None = None
    review_guidance: dict = field(default_factory=dict)
    holistic_review_dimensions: list[str] = field(default_factory=list)
    migration_pattern_pairs: list[tuple[str, object, object]] = field(
        default_factory=list
    )
    migration_mixed_extensions: set[str] = field(default_factory=set)

    zone_rules: list[ZoneRule] = field(default_factory=list)

    integration_depth: str = "full"

    extract_signature_functions: FunctionExtractor | None = None

    def normalize_settings(self, values: dict[str, object] | None) -> dict[str, object]:
        return normalize_spec_values(values, self.setting_specs)

    def normalize_runtime_options(
        self,
        values: dict[str, object] | None,
        *,
        strict: bool = False,
    ) -> dict[str, object]:
        return normalize_spec_values(
            values,
            self.runtime_option_specs,
            strict=strict,
            owner_name=self.name,
        )

    def detect_lang_security_detailed(
        self,
        files: list[str],
        zone_map: FileZoneMap | None,
    ) -> LangSecurityResult:
        """Language-specific security checks with optional coverage metadata."""
        return LangSecurityResult(entries=[], files_scanned=0)

    def detect_private_imports(
        self, graph: dict, zone_map: FileZoneMap | None
    ) -> tuple[list[DetectorEntry], int]:
        """Language-specific private-import detection. Override in subclasses."""
        return [], 0

    def scan_coverage_prerequisites(self) -> list[DetectorCoverageStatus]:
        """Optional preflight checks that can reduce scan confidence."""
        return []


__all__ = [
    "BoundaryRule",
    "CoverageStatus",
    "DepGraphBuilder",
    "DetectorEntry",
    "DetectorCoverageRecord",
    "DetectorCoverageStatus",
    "DetectorPhase",
    "FileFinder",
    "FixerConfig",
    "FixResult",
    "FunctionExtractor",
    "LangConfig",
    "LangRuntimeContract",
    "SignatureExtractionUnavailable",
    "LangSecurityResult",
    "LangValueSpec",
    "ScanCoverageRecord",
]
