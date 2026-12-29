"""Normalization helpers used by LangConfig runtime settings/options."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping

from .types_shared import LangValueSpec


def _is_numeric(value: object) -> bool:
    """Return True for int/float values, excluding bool."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def clone_default(default: object) -> object:
    """Deep-copy a setting default to preserve mutability boundaries."""
    return copy.deepcopy(default)


def _coerce_bool_value(raw: object, fallback: object) -> object:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        return fallback
    if _is_numeric(raw):
        return bool(raw)
    return fallback


def _coerce_int_value(raw: object, fallback: object) -> object:
    if isinstance(raw, bool):
        return fallback
    if isinstance(raw, (int, float)):
        return int(raw)
    if isinstance(raw, (str, bytes)):
        try:
            return int(raw)
        except (TypeError, ValueError):
            return fallback
    return fallback


def _coerce_float_value(raw: object, fallback: object) -> object:
    if isinstance(raw, bool):
        return fallback
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, (str, bytes)):
        try:
            return float(raw)
        except (TypeError, ValueError):
            return fallback
    return fallback


def _coerce_str_value(raw: object, _fallback: object) -> object:
    return raw if isinstance(raw, str) else str(raw)


def _coerce_list_value(raw: object, fallback: object) -> object:
    return raw if isinstance(raw, list) else fallback


def _coerce_dict_value(raw: object, fallback: object) -> object:
    return raw if isinstance(raw, dict) else fallback


_TYPE_COERCERS: dict[type, Callable[[object, object], object]] = {
    bool: _coerce_bool_value,
    int: _coerce_int_value,
    float: _coerce_float_value,
    str: _coerce_str_value,
    list: _coerce_list_value,
    dict: _coerce_dict_value,
}


def coerce_value(raw: object, expected: type, default: object) -> object:
    """Best-effort coercion for config/CLI values."""
    fallback = clone_default(default)
    if raw is None:
        return fallback
    coercer = _TYPE_COERCERS.get(expected)
    if coercer is None:
        return raw if isinstance(raw, expected) else fallback
    return coercer(raw, fallback)


def normalize_spec_values(
    values: dict[str, object] | None,
    specs: Mapping[str, LangValueSpec],
    *,
    strict: bool = False,
    owner_name: str = "",
) -> dict[str, object]:
    """Normalize config/runtime values against a LangValueSpec mapping."""
    values = values if isinstance(values, dict) else {}
    if strict:
        unknown = sorted(set(values) - set(specs))
        if unknown:
            owner = owner_name or "language"
            raise KeyError(
                f"Unknown runtime option(s) for {owner}: {', '.join(unknown)}"
            )
    normalized: dict[str, object] = {}
    for key, spec in specs.items():
        raw = values.get(key, spec.default)
        normalized[key] = coerce_value(raw, spec.type, spec.default)
    return normalized


__all__ = [
    "clone_default",
    "coerce_value",
    "normalize_spec_values",
]
