"""Public framework facade for non-language-package consumers.

Use this module from app/engine layers instead of importing
``amussis.languages._framework`` directly.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from amussis.languages._framework.registry import discovery as _discovery_mod
from amussis.languages._framework.registry import state as _registry_state
from amussis.languages._framework.base.types import (
    BoundaryRule,
    DetectorCoverageRecord,
    DetectorCoverageStatus,
    DetectorPhase,
    FixerConfig,
    FixResult,
    LangConfig,
    LangRuntimeContract,
    LangSecurityResult,
    ScanCoverageRecord,
)
from amussis.languages._framework.base.types_shared import PHASE_FAILURE_REASON
from amussis.languages._framework.base.signal_patterns import (
    AUTH_GUARD_TOKEN_RE,
    AUTH_LOOKUP_TOKEN_RE,
    DEPRECATION_MARKER_RE,
    MIGRATION_TODO_RE,
    SERVICE_ROLE_TOKEN_RE,
)
from amussis.languages._framework.runtime_support.runtime import (
    LangRun,
    LangRunOverrides,
    make_lang_run,
)
from amussis.languages._framework.registry.resolution import (
    auto_detect_lang,
    available_langs,
    get_lang,
    make_lang_config,
)
from amussis.languages._framework.contract_validation import validate_lang_contract
from amussis.languages._framework.policy import REQUIRED_DIRS, REQUIRED_FILES
from amussis.languages._framework.registry.registration import register_lang_class
from amussis.languages._framework.structure_validation import validate_lang_structure
from amussis.languages._framework.tiers import (
    INTEGRATION_TIERS,
    TIER_DESCRIPTIONS,
    TIER_ORDER,
    IntegrationTier,
    classify_integration_tier,
    custom_phase_labels,
    format_tier_summary,
    summarize_tiers,
)
from amussis.languages._framework.base.signal_patterns import (
    AUTH_GUARD_TOKEN_RE,
    AUTH_LOOKUP_TOKEN_RE,
    DEPRECATION_MARKER_RE,
    MIGRATION_TODO_RE,
    SERVICE_ROLE_TOKEN_RE,
)

load_all = _discovery_mod.load_all


def register(name: str, cfg: LangConfig) -> None:
    """Register a language config by name."""
    _registry_state.register(name, cfg)


def get_load_errors() -> dict[str, BaseException]:
    """Return plugin load errors recorded during discovery."""
    return _registry_state.get_load_errors()


def all_items() -> list[tuple[str, LangConfig]]:
    """Return a snapshot of all registered ``(name, config)`` pairs."""
    return list(_registry_state.all_items())


def register_lang_hooks(lang_name: str, *, test_coverage: object | None = None) -> None:
    """Register optional detector hook modules for a language."""
    _registry_state.register_lang_hooks(lang_name, test_coverage=test_coverage)


def get_hook(lang_name: str, hook_name: str) -> object | None:
    """Return a previously-registered language hook, if present."""
    return _registry_state.get_hook(lang_name, hook_name)


def clear_hooks() -> None:
    """Clear all registered language hooks."""
    _registry_state.clear_hooks()


def register_clear_listener(listener: Callable[[], None]) -> None:
    """Run ``listener`` at the end of every registry :func:`clear`."""
    _registry_state.register_clear_listener(listener)


def clear() -> None:
    """Full registry reset: registrations, load flags, load errors, hooks."""
    _registry_state.clear()


def registry_epoch() -> int:
    """Return the clear epoch; every full :func:`clear` advances it."""
    return _registry_state.registry_epoch()


def shared_phase_labels() -> set[str]:
    """Return generic shared phase labels lazily to avoid import cycles."""
    from amussis.languages._framework.generic_support.capabilities import (
        SHARED_PHASE_LABELS,
    )

    return SHARED_PHASE_LABELS


def capability_report(cfg: LangRun) -> tuple[list[str], list[str]] | None:
    """Return capability report lazily without importing generic internals eagerly.

    The tree-sitter spec registry is pushed by ``_framework.treesitter``, which a
    scan need not have imported. Publish before reading, or a degraded host
    reports nothing missing -- the exact opposite of what this is for.
    """
    from amussis.languages._framework.generic_support.capabilities import (
        capability_report as _capability_report,
    )

    try:
        from amussis.languages._framework.treesitter import (
            _ensure_phases_published,
        )

        _ensure_phases_published()
    except ImportError:  # pragma: no cover - tree-sitter layer unavailable
        pass


    return _capability_report(cfg)


def treesitter_extras_coverage_records(
    cfg: LangRun,
) -> list[DetectorCoverageStatus]:
    """Reduced-coverage records for tree-sitter losses, via the facade.

    Same publish-first discipline as :func:`capability_report`: the spec
    registry must be populated before the declared surface is read, or a
    degraded host reports nothing missing.
    """
    from amussis.languages._framework.generic_support.capabilities import (
        treesitter_extras_coverage_records as _treesitter_extras_coverage_records,
    )

    try:
        from amussis.languages._framework.treesitter import (
            _ensure_phases_published,
        )

        _ensure_phases_published()
    except ImportError:  # pragma: no cover - tree-sitter layer unavailable
        pass

    return _treesitter_extras_coverage_records(cfg)


def enable_parse_cache(*, root: Path | str | None = None) -> None:
    """Enable the scan-scoped parse cache, optionally binding the scanned tree."""
    from amussis.languages._framework.treesitter import enable_parse_cache as _enable_parse_cache

    _enable_parse_cache(root=root)


def disable_parse_cache() -> None:
    """Disable tree-sitter parse cache via facade boundary."""
    from amussis.languages._framework.treesitter import disable_parse_cache as _disable_parse_cache

    _disable_parse_cache()


def reset_script_import_caches(scan_path: str | None = None) -> None:
    """Reset script import resolver caches via the public framework boundary."""
    from amussis.languages._framework.treesitter import (
        reset_script_import_caches as _reset_script_import_caches,
    )

    _reset_script_import_caches(scan_path)


def prewarm_review_phase_detectors(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    """Prime expensive shared review detectors for overlap during scan."""
    from amussis.languages._framework.base.shared_phases_prefetch import (
        prewarm_review_phase_detectors as _prewarm_review_phase_detectors,
    )

    _prewarm_review_phase_detectors(path, lang, phases)


def consume_cargo_prefetch_outcome(
    lang: LangRuntimeContract,
    phase_label: str,
    scan_root: Path | None = None,
):
    """Return the prefetched cargo outcome for one phase slot, or None.

    Imported lazily so the facade stays importable without loading the
    shared review phase tree. ``None`` means the slot runs its phase
    normally (no prefetch, failed prefetch, or no outcome recorded).
    """
    from amussis.languages._framework.base.shared_phases_prefetch import (
        _consume_cargo_prefetch_outcome,
    )

    return _consume_cargo_prefetch_outcome(lang, phase_label, scan_root=scan_root)


def clear_review_phase_prefetch(lang: object) -> None:
    """Clear in-memory shared review detector prefetch state."""
    from amussis.languages._framework.base.shared_phases_prefetch import (
        clear_review_phase_prefetch as _clear_review_phase_prefetch,
    )

    _clear_review_phase_prefetch(lang)


def record_phase_failure(
    lang: LangRuntimeContract | None,
    phase: DetectorPhase,
    exc: BaseException,
) -> None:
    """Record a crashed detector phase as reduced coverage plus one human entry.

    Imported lazily so the facade stays importable without loading the shared
    phase helper tree.
    """
    from amussis.languages._framework.base.shared_phases_helpers import (
        record_phase_failure as _record_phase_failure,
    )

    _record_phase_failure(lang, phase, exc)


def normalize_coverage_record(raw: object) -> DetectorCoverageRecord | None:
    """Normalize one detector-coverage payload through the public boundary."""
    from amussis.languages._framework.base.shared_phases_helpers import (
        normalize_coverage_record as _normalize_coverage_record,
    )

    return _normalize_coverage_record(raw)


def record_detector_coverage(
    lang: LangRuntimeContract | None,
    coverage: DetectorCoverageStatus | DetectorCoverageRecord | Mapping[str, Any] | None,
) -> None:
    """Merge one detector-coverage record through the public runtime boundary."""
    from amussis.languages._framework.base.shared_phases_helpers import (
        _record_detector_coverage,
    )

    _record_detector_coverage(lang, coverage)


def phase_detector_ids(phase: DetectorPhase) -> tuple[str, ...]:
    """Return the registered detector ids ``phase`` declares (no label fallback)."""
    from amussis.languages._framework.base.shared_phases_helpers import (
        phase_detector_ids as _phase_detector_ids,
    )

    return _phase_detector_ids(phase)


def drop_excluded_entries(
    entries: list[dict[str, Any]],
    run_path: Path,
    extra_exclusions: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Drop external-tool findings for paths the scan excludes.

    External linters read their own config, not amussis's, so a tool run at
    the project root reports on vendored and excluded directories the scan
    itself skips. ``make_tool_phase`` filters those on the way in; a direct
    ``detect <tool>`` run needs the same filter or it disagrees with the scan.
    """
    from amussis.languages._framework.generic_parts.tool_exclusions import (
        drop_excluded_entries as _drop_excluded_entries,
    )

    return _drop_excluded_entries(entries, run_path, extra_exclusions)


__all__ = [
    "AUTH_GUARD_TOKEN_RE",
    "AUTH_LOOKUP_TOKEN_RE",
    "BoundaryRule",
    "DEPRECATION_MARKER_RE",
    "DetectorCoverageRecord",
    "LangConfig",
    "LangRun",
    "LangRunOverrides",
    "DetectorCoverageStatus",
    "DetectorPhase",
    "FixerConfig",
    "FixResult",
    "LangRuntimeContract",
    "LangSecurityResult",
    "MIGRATION_TODO_RE",
    "PHASE_FAILURE_REASON",
    "SERVICE_ROLE_TOKEN_RE",
    "ScanCoverageRecord",
    "auto_detect_lang",
    "available_langs",
    "capability_report",
    "clear_review_phase_prefetch",
    "consume_cargo_prefetch_outcome",
    "disable_parse_cache",
    "drop_excluded_entries",
    "enable_parse_cache",
    "get_lang",
    "load_all",
    "REQUIRED_DIRS",
    "REQUIRED_FILES",
    "register_lang_class",
    "AUTH_GUARD_TOKEN_RE",
    "AUTH_LOOKUP_TOKEN_RE",
    "DEPRECATION_MARKER_RE",
    "MIGRATION_TODO_RE",
    "SERVICE_ROLE_TOKEN_RE",
    "validate_lang_contract",
    "validate_lang_structure",
    "make_lang_run",
    "make_lang_config",
    "prewarm_review_phase_detectors",
    "record_detector_coverage",
    "phase_detector_ids",
    "record_phase_failure",
    "reset_script_import_caches",
    "all_items",
    "clear",
    "clear_hooks",
    "registry_epoch",
    "register_clear_listener",
    "get_hook",
    "get_load_errors",
    "register",
    "register_lang_hooks",
    "shared_phase_labels",
    "treesitter_extras_coverage_records",
    "INTEGRATION_TIERS",
    "IntegrationTier",
    "TIER_DESCRIPTIONS",
    "TIER_ORDER",
    "classify_integration_tier",
    "custom_phase_labels",
    "format_tier_summary",
    "summarize_tiers",
]
