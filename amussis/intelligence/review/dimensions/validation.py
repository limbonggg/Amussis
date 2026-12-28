"""Validation/parsing helpers for review dimensions payloads."""

from __future__ import annotations

from amussis.base.text_utils import is_numeric
from amussis.intelligence.review.dimensions import normalize_dimension_name

_PROMPT_FIELDS = ("description", "look_for", "skip")
_PROMPT_OPTIONAL_FIELDS = ("meta",)
_MIN_SYSTEM_PROMPT_LEN = 100


def validate_canonical_dimension_name(name: str, *, context: str) -> None:
    """Refuse a dimension name whose canonical form differs from itself.

    Every door that accepts a dimension name compares normalised forms, so a
    payload could otherwise ship ``"House-Style"`` while the CLI door accepts
    only ``house_style`` (or vice versa) and the prompt lookup silently missed.
    Requiring the canonical snake_case form at load time makes the raw payload
    name and the normalised name identical, so all doors and every prompt
    lookup agree by construction. Shipped language data already satisfies
    this; a third-party override with a mixed-case or hyphenated name fails
    here with the exact fix named in the message.
    """
    if normalize_dimension_name(name) != name:
        raise ValueError(
            f"{context} uses a non-canonical dimension name: {name!r}; "
            f"use {normalize_dimension_name(name)!r} "
            "(lowercase, words joined by underscores)"
        )


def validate_payload_keys(
    payload: dict,
    *,
    required: set[str],
    context: str,
    optional: set[str] | None = None,
) -> None:
    """Validate payload has required keys and no unknown keys."""
    optional_keys = optional or set()
    allowed = set(required) | set(optional_keys)
    actual = set(payload)
    missing = sorted(required - actual)
    extra = sorted(actual - allowed)
    if missing or extra:
        raise ValueError(
            f"{context} keys invalid (missing={missing or []}, extra={extra or []})"
        )


def validate_string_list(value: object, *, context: str) -> list[str]:
    """Validate a non-empty list of non-empty strings."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"{context} must be a non-empty list of strings")

    out: list[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{context}[{idx}] must be a non-empty string")
        out.append(item)
    return out


def _validate_optional_bool(
    value: dict, key: str, *, context: str
) -> bool | None:
    raw = value.get(key)
    if raw is None:
        return None
    if not isinstance(raw, bool):
        raise ValueError(f"{context}.{key} must be a boolean")
    return raw


def _validate_display_name(value: dict, *, context: str) -> str | None:
    raw = value.get("display_name")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{context}.display_name must be a non-empty string")
    return raw.strip()


def _validate_weight(value: dict, *, context: str) -> float | None:
    raw = value.get("weight")
    if raw is None:
        return None
    if not is_numeric(raw):
        raise ValueError(f"{context}.weight must be a number")
    number = float(raw)
    if number < 0:
        raise ValueError(f"{context}.weight must be >= 0")
    return number


def validate_prompt_meta(value: object, *, context: str) -> dict[str, object]:
    """Validate optional prompt-level metadata object."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{context} must be an object")

    validate_payload_keys(
        value,
        required=set(),
        optional={"enabled_by_default", "display_name", "weight", "reset_on_scan"},
        context=context,
    )

    out: dict[str, object] = {}
    enabled = _validate_optional_bool(value, "enabled_by_default", context=context)
    if enabled is not None:
        out["enabled_by_default"] = enabled
    display_name = _validate_display_name(value, context=context)
    if display_name is not None:
        out["display_name"] = display_name
    weight = _validate_weight(value, context=context)
    if weight is not None:
        out["weight"] = weight
    reset_on_scan = _validate_optional_bool(value, "reset_on_scan", context=context)
    if reset_on_scan is not None:
        out["reset_on_scan"] = reset_on_scan
    return out


def _parse_prompt_entry(
    entry: object, *, dim_name: str, context: str
) -> dict[str, object]:
    if not isinstance(entry, dict):
        raise ValueError(f"{context}.{dim_name} must be an object")
    entry_context = f"{context}.{dim_name}"
    validate_payload_keys(
        entry,
        required=set(_PROMPT_FIELDS),
        optional=set(_PROMPT_OPTIONAL_FIELDS),
        context=entry_context,
    )
    description = entry.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"{entry_context}.description must be a non-empty string")
    parsed_entry: dict[str, object] = {
        "description": description,
        "look_for": validate_string_list(
            entry.get("look_for"), context=f"{entry_context}.look_for"
        ),
        "skip": validate_string_list(
            entry.get("skip"), context=f"{entry_context}.skip"
        ),
    }
    meta = validate_prompt_meta(entry.get("meta"), context=f"{entry_context}.meta")
    if meta:
        parsed_entry["meta"] = meta
    return parsed_entry


def _validate_prompt_dimension_name(dim_name: object, context: str) -> str:
    if not isinstance(dim_name, str) or not dim_name.strip():
        raise ValueError(
            f"{context} contains an invalid dimension name: {dim_name!r}"
        )
    validate_canonical_dimension_name(dim_name, context=context)
    return dim_name


def validate_dimension_prompts(
    value: object, *, context: str
) -> dict[str, dict[str, object]]:
    """Validate the dimension prompt map schema."""
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{context} must be a non-empty object")

    out: dict[str, dict[str, object]] = {}
    for raw_name, entry in value.items():
        dim_name = _validate_prompt_dimension_name(raw_name, context)
        out[dim_name] = _parse_prompt_entry(
            entry, dim_name=dim_name, context=context
        )
    return out


def validate_dimensions_list(value: object, *, context: str) -> list[str]:
    """Validate dimension names list."""
    dims = validate_string_list(value, context=context)
    for dim in dims:
        validate_canonical_dimension_name(dim, context=context)
    seen: set[str] = set()
    duplicates: list[str] = []
    for dim in dims:
        if dim in seen:
            duplicates.append(dim)
        seen.add(dim)
    if duplicates:
        raise ValueError(
            f"{context} contains duplicate entries: {sorted(set(duplicates))}"
        )
    return dims


def validate_system_prompt(value: object, *, context: str) -> str:
    """Validate non-trivial system prompt text."""
    if not isinstance(value, str) or len(value.strip()) < _MIN_SYSTEM_PROMPT_LEN:
        raise ValueError(
            f"{context} must be a non-empty string with at least {_MIN_SYSTEM_PROMPT_LEN} chars"
        )
    return value


def _validate_default_dimensions(payload: dict, context_prefix: str) -> list[str]:
    dims_key = "default_dimensions"
    if dims_key not in payload:
        return []
    return validate_dimensions_list(
        payload.get(dims_key), context=f"{context_prefix}.{dims_key}"
    )


def _enabled_default_dimension_names(
    prompts: dict[str, dict[str, object]],
) -> list[str]:
    names: list[str] = []
    for dim_name, entry in prompts.items():
        meta = entry.get("meta")
        if isinstance(meta, dict) and meta.get("enabled_by_default") is True:
            names.append(dim_name)
    return names


def _add_enabled_default_dimensions(
    dims: list[str], prompts: dict[str, dict[str, object]]
) -> None:
    seen = set(dims)
    for dim_name in _enabled_default_dimension_names(prompts):
        if dim_name not in seen:
            seen.add(dim_name)
            dims.append(dim_name)


def _ensure_dimension_prompts_present(
    dims: list[str],
    prompts: dict[str, dict[str, object]],
    *,
    context_prefix: str,
    dims_key: str,
) -> None:
    missing = [dim for dim in dims if dim not in prompts]
    if missing:
        raise ValueError(
            f"{context_prefix}.{dims_key} missing prompts: {sorted(missing)}"
        )


def parse_dimensions_payload(
    payload: dict,
    *,
    context_prefix: str,
) -> tuple[list[str], dict[str, dict[str, object]], str]:
    """Validate and parse a unified review dimensions payload."""
    dims_key = "default_dimensions"
    validate_payload_keys(
        payload,
        required={"dimension_prompts", "system_prompt"},
        optional={"default_dimensions"},
        context=context_prefix,
    )

    dims = _validate_default_dimensions(payload, context_prefix)
    prompts = validate_dimension_prompts(
        payload.get("dimension_prompts"),
        context=f"{context_prefix}.dimension_prompts",
    )
    system_prompt = validate_system_prompt(
        payload.get("system_prompt"),
        context=f"{context_prefix}.system_prompt",
    )
    _add_enabled_default_dimensions(dims, prompts)
    if not dims:
        raise ValueError(
            f"{context_prefix} must define at least one default dimension "
            "(either via default_dimensions or dimension_prompts.*.meta.enabled_by_default)"
        )
    _ensure_dimension_prompts_present(
        dims, prompts, context_prefix=context_prefix, dims_key=dims_key
    )
    return dims, prompts, system_prompt


__all__ = [
    "parse_dimensions_payload",
    "validate_dimension_prompts",
    "validate_prompt_meta",
    "validate_dimensions_list",
    "validate_payload_keys",
    "validate_string_list",
    "validate_system_prompt",
]
