"""Runtime contract validation for LangConfig plugins."""

from __future__ import annotations

from typing import cast

from amussis.languages._framework.base.types import (
    DetectorPhase,
    FixerConfig,
    LangConfig,
    LangValueSpec,
)
from amussis.languages._framework.generic_support.capabilities import (
    tool_phase_labels,
)
from amussis.languages._framework.policy import ALLOWED_SCAN_PROFILES


def _append_core_callable_errors(errors: list[str], cfg: LangConfig) -> None:
    if not callable(cast(object, cfg.build_dep_graph)):
        errors.append("build_dep_graph must be callable")
    if not callable(cast(object, cfg.file_finder)):
        errors.append("file_finder must be callable")
    if not callable(cast(object, cfg.extract_functions)):
        errors.append("extract_functions must be callable")
    signature_extractor = cast(object, cfg.extract_signature_functions)
    if signature_extractor is not None and not callable(signature_extractor):
        errors.append("extract_signature_functions must be callable when provided")


def _validate_core_identity(name: str, cfg: LangConfig) -> list[str]:
    errors: list[str] = []
    if cfg.name != name:
        errors.append(f"config name mismatch: expected '{name}', got '{cfg.name}'")
    if not cfg.extensions:
        errors.append("extensions must be non-empty")
    _append_core_callable_errors(errors, cfg)
    if cfg.default_scan_profile not in ALLOWED_SCAN_PROFILES:
        allowed = ", ".join(sorted(ALLOWED_SCAN_PROFILES))
        errors.append(f"default_scan_profile must be one of: {allowed}")
    return errors


def _validate_phases(cfg: LangConfig) -> list[str]:
    errors: list[str] = []
    raw_phases = cast(object, cfg.phases)
    if not isinstance(raw_phases, list) or not raw_phases:
        errors.append("phases must be non-empty")
        return errors

    for idx, phase in enumerate(raw_phases):
        if not isinstance(phase, DetectorPhase):
            errors.append(f"phase[{idx}] is not DetectorPhase")
            continue
        if not isinstance(phase.label, str) or not phase.label.strip():
            errors.append(f"phase[{idx}] has empty label")
        if not callable(cast(object, phase.run)):
            errors.append(f"phase[{idx}] run must be callable")
    return errors


def _is_lowercase_snake_case(key: str) -> bool:
    if key != key.lower() or "-" in key:
        return False
    return all(ch.isalnum() or ch == "_" for ch in key)


def _append_detect_command_key_errors(errors: list[str], key: object) -> None:
    if not isinstance(key, str) or not key.strip():
        errors.append("detect_commands has empty/non-string key")
        return
    if _is_lowercase_snake_case(key):
        return
    errors.append(f"detect command '{key}' must use lowercase snake_case")


def _validate_detect_commands(cfg: LangConfig) -> list[str]:
    errors: list[str] = []
    raw_commands = cast(object, cfg.detect_commands)
    if not isinstance(raw_commands, dict):
        errors.append("detect_commands must be a dict")
        return errors
    # Only an explicitly tool-less plugin registers no detect commands; a
    # plugin with tools, or a hand-built plugin with no tool table, must not
    # sail through this fail-fast check with an accidentally empty table.
    if not raw_commands and tool_phase_labels(cfg) != ():
        errors.append(
            "detect_commands must be non-empty unless the plugin declares no tools"
        )

    for key, fn in raw_commands.items():
        _append_detect_command_key_errors(errors, key)
        if not callable(fn):
            errors.append(f"detect command '{key}' is not callable")
    return errors


def _validate_fixers(cfg: LangConfig) -> list[str]:
    errors: list[str] = []
    raw_fixers = cast(object, cfg.fixers)
    if not isinstance(raw_fixers, dict):
        errors.append("fixers must be a dict")
        return errors

    for key, fixer in raw_fixers.items():
        if not isinstance(fixer, FixerConfig):
            errors.append(f"fixer '{key}' is not FixerConfig")
    return errors


def _validate_setting_specs(cfg: LangConfig) -> list[str]:
    errors: list[str] = []
    raw_specs = cast(object, cfg.setting_specs)
    if not isinstance(raw_specs, dict):
        errors.append("setting_specs must be a dict")
        return errors

    for key, spec in raw_specs.items():
        if not isinstance(key, str) or not key.strip():
            errors.append("setting_specs has empty/non-string key")
        if not isinstance(spec, LangValueSpec):
            errors.append(f"setting_specs['{key}'] is not LangValueSpec")
    return errors


def _validate_runtime_option_specs(cfg: LangConfig) -> list[str]:
    errors: list[str] = []
    raw_specs = cast(object, cfg.runtime_option_specs)
    if not isinstance(raw_specs, dict):
        errors.append("runtime_option_specs must be a dict")
        return errors

    for key, spec in raw_specs.items():
        if not isinstance(key, str) or not key.strip():
            errors.append("runtime_option_specs has empty/non-string key")
        if not isinstance(spec, LangValueSpec):
            errors.append(f"runtime_option_specs['{key}'] is not LangValueSpec")
    return errors


def _validate_zone_rules(cfg: LangConfig) -> list[str]:
    return [] if cfg.zone_rules else ["zone_rules must be non-empty"]


def validate_lang_contract(name: str, cfg: object) -> None:
    """Validate LangConfig runtime contract so broken plugins fail fast.

    ``cfg`` is deliberately typed as ``object``: this is the boundary where
    external plugin output is checked before the framework trusts it.
    """
    errors: list[str] = []

    if not isinstance(cfg, LangConfig):
        errors.append(f"plugin class for '{name}' must return LangConfig")
    else:
        errors.extend(_validate_core_identity(name, cfg))
        errors.extend(_validate_phases(cfg))
        errors.extend(_validate_detect_commands(cfg))
        errors.extend(_validate_fixers(cfg))
        errors.extend(_validate_setting_specs(cfg))
        errors.extend(_validate_runtime_option_specs(cfg))
        errors.extend(_validate_zone_rules(cfg))

    if errors:
        raise ValueError(
            f"Language plugin '{name}' has invalid LangConfig contract:\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
