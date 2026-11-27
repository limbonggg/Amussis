"""Runtime wrappers for per-invocation language scan state."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, Any

from amussis.languages._framework.base.types import (
    DetectorCoverageRecord,
    LangConfig,
    LangRuntimeContract,
)
from .accessors import LangRunStateAccessors

if TYPE_CHECKING:
    from amussis.engine.contracts.zones import FileZoneMap

_UNSET = object()


@dataclass
class LangRuntimeState:
    """Ephemeral, per-run state for a language config."""

    zone_map: FileZoneMap | None = None
    dep_graph: dict[str, dict[str, Any]] | None = None
    complexity_map: dict[str, float] = field(default_factory=dict)
    runtime_cache: dict[str, Any] = field(default_factory=dict)
    review_cache: dict[str, Any] = field(default_factory=dict)
    review_max_age_days: int = 30
    subjective_assessments: dict[str, Any] = field(default_factory=dict)
    runtime_settings: dict[str, Any] = field(default_factory=dict)
    runtime_options: dict[str, Any] = field(default_factory=dict)
    large_threshold_override: int = 0
    props_threshold_override: int = 0
    test_roots: list[str] = field(default_factory=list)
    external_test_file_count: int = 0
    detector_coverage: dict[str, DetectorCoverageRecord] = field(default_factory=dict)
    coverage_warnings: list[DetectorCoverageRecord] = field(default_factory=list)
    #: Ephemeral human failure records, one per crashed phase. Never persisted.
    phase_failures: list[dict[str, Any]] = field(default_factory=list)
    semantic_corrections: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass
class LangRunOverrides:
    """Override bundle for mutable per-run runtime fields."""

    zone_map: FileZoneMap | None = _UNSET
    dep_graph: dict[str, dict[str, Any]] | None = _UNSET
    complexity_map: dict[str, float] | None = _UNSET
    runtime_cache: dict[str, Any] | None = _UNSET
    review_cache: dict[str, Any] | None = _UNSET
    review_max_age_days: int | None = _UNSET
    subjective_assessments: dict[str, Any] | None = _UNSET
    runtime_settings: dict[str, Any] | None = _UNSET
    runtime_options: dict[str, Any] | None = _UNSET
    large_threshold_override: int | None = _UNSET
    props_threshold_override: int | None = _UNSET
    test_roots: list[str] | None = _UNSET
    detector_coverage: dict[str, DetectorCoverageRecord] | None = _UNSET
    coverage_warnings: list[DetectorCoverageRecord] | None = _UNSET


_LANG_RUNTIME_STATE_FIELDS = frozenset(f.name for f in fields(LangRuntimeState))
_LANG_OVERRIDE_FIELDS = tuple(f.name for f in fields(LangRunOverrides))
_LANG_OVERRIDE_DICT_FIELDS = frozenset(
    {
        "complexity_map",
        "runtime_cache",
        "review_cache",
        "subjective_assessments",
        "runtime_settings",
        "runtime_options",
        "detector_coverage",
    }
)
_LANG_OVERRIDE_LIST_FIELDS = frozenset({"coverage_warnings", "test_roots"})
_LANG_OVERRIDE_INT_FIELDS = frozenset(
    {
        "large_threshold_override",
        "props_threshold_override",
    }
)
_FORWARDED_CONFIG_ATTRS = frozenset(
    {
        # Explicit delegation surface for LangRun -> LangConfig.
        # New LangConfig fields are intentionally opt-in here; the contract
        # test in tests/lang/common/test_lang_run_config_contract.py fails
        # when a field is added but never delegated (or accessor-backed).
        # ``props_threshold`` is deliberately absent: LangRunStateAccessors
        # serves it as an override-aware property instead.
        "name",
        "extensions",
        "exclusions",
        "default_src",
        "build_dep_graph",
        "entry_patterns",
        "barrel_names",
        "phases",
        "fixers",
        "get_area",
        "detect_commands",
        "extract_functions",
        "extract_signature_functions",
        "boundaries",
        "typecheck_cmd",
        "file_finder",
        "large_threshold",
        "complexity_threshold",
        "boilerplate_min_lines",
        "default_scan_profile",
        "setting_specs",
        "runtime_option_specs",
        "detect_markers",
        "external_test_dirs",
        "test_file_extensions",
        "review_module_patterns_fn",
        "review_api_surface_fn",
        "review_guidance",
        "holistic_review_dimensions",
        "migration_pattern_pairs",
        "migration_mixed_extensions",
        "zone_rules",
        "integration_depth",
        "detect_lang_security_detailed",
        "detect_private_imports",
        "normalize_settings",
        "normalize_runtime_options",
        "scan_coverage_prerequisites",
    }
)


# LangRuntimeContract is defined in base.types to avoid an import cycle.


@dataclass
class LangRun(LangRunStateAccessors):
    """Runtime facade over an immutable LangConfig."""

    config: LangConfig
    state: LangRuntimeState = field(default_factory=LangRuntimeState)

    def __getattr__(self, name: str):
        if name in _FORWARDED_CONFIG_ATTRS:
            config = self.__dict__.get("config")
            if config is None:
                return None
            return getattr(config, name)
        raise AttributeError(
            f"{self.__class__.__name__!s} has no attribute {name!r}; "
            "access runtime state via explicit LangRun properties"
        )

    def __dir__(self):
        """Expose LangConfig + mutable runtime fields for discoverability."""
        return (
            list(super().__dir__())
            + sorted(_FORWARDED_CONFIG_ATTRS)
            + sorted(_LANG_RUNTIME_STATE_FIELDS)
        )


def _coerce_lang_override(field_name: str, value: object) -> object:
    """Normalize override values to LangRuntimeState-compatible payloads."""
    if field_name in _LANG_OVERRIDE_DICT_FIELDS:
        return value if isinstance(value, dict) else {}
    if field_name in _LANG_OVERRIDE_LIST_FIELDS:
        return value if isinstance(value, list) else []
    if field_name in _LANG_OVERRIDE_INT_FIELDS:
        return int(value or 0)
    if field_name == "review_max_age_days":
        if value is None:
            return None
        return int(value)
    return value


def _apply_lang_overrides(runtime: LangRun, overrides: LangRunOverrides) -> None:
    """Apply override bundle to runtime state via one normalized loop."""
    for field_name in _LANG_OVERRIDE_FIELDS:
        value = getattr(overrides, field_name)
        if value is _UNSET:
            continue
        coerced = _coerce_lang_override(field_name, value)
        if field_name == "review_max_age_days" and coerced is None:
            continue
        setattr(runtime, field_name, coerced)


def make_lang_run(
    lang: LangConfig | LangRun,
    overrides: LangRunOverrides | None = None,
) -> LangRun:
    """Build a fresh LangRun for a command invocation."""

    if isinstance(lang, LangRun):
        runtime = lang
    else:
        runtime = LangRun(config=lang)

    resolved = overrides if overrides is not None else LangRunOverrides()
    _apply_lang_overrides(runtime, resolved)
    return runtime


__all__ = [
    "LangRuntimeContract",
    "LangRun",
    "LangRunOverrides",
    "LangRuntimeState",
    "make_lang_run",
]
