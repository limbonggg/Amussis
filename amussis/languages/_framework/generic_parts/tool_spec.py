"""Typed tool spec contract for generic language plugin registration."""

from __future__ import annotations

from typing import Any, TypedDict


class ToolSpec(TypedDict):
    """Validated detector/fixer tool configuration."""

    label: str
    cmd: str
    fmt: str
    id: str
    tier: int
    fix_cmd: str | None
    # Declared execution capabilities for --untrusted-project mode (see
    # ``amussis.base.tool_execution_policy``). ``None`` means the raw spec
    # omitted the declaration or carried a non-iterable one; a tuple of
    # strings (possibly empty = explicitly inert, possibly containing an
    # unknown name) is preserved verbatim for the runtime gate to judge.
    # Normalization deliberately does not raise here: trusted behaviour
    # for an undeclared tool is unchanged, untrusted mode refuses it, and
    # the plugin-manifest test pins every shipped descriptor as valid.
    capabilities: tuple[str, ...] | None


def _require_tool_text(value: str, message: str) -> None:
    if not value:
        raise ValueError(message)


def _validate_tool_format(fmt: str, idx: int, supported_formats: set[str]) -> None:
    if fmt not in supported_formats:
        allowed = ", ".join(sorted(supported_formats))
        raise ValueError(
            f"tools[{idx}].fmt '{fmt}' is unsupported (expected one of: {allowed})"
        )


def _validate_tool_tier(tier_raw: object, idx: int) -> int:
    if isinstance(tier_raw, bool) or not isinstance(tier_raw, int):
        raise ValueError(f"tools[{idx}].tier must be an integer")
    if tier_raw < 1 or tier_raw > 4:
        raise ValueError(f"tools[{idx}].tier must be in range 1..4")
    return tier_raw


def _normalize_fix_cmd(raw: dict[str, Any], idx: int) -> str | None:
    fix_cmd_raw = raw.get("fix_cmd")
    if fix_cmd_raw is None:
        return None
    fix_cmd = str(fix_cmd_raw).strip()
    if not fix_cmd:
        raise ValueError(
            f"tools[{idx}].fix_cmd must be a non-empty string when provided"
        )
    return fix_cmd


def _normalize_capabilities(raw: dict[str, Any]) -> tuple[str, ...] | None:
    raw_capabilities = raw.get("capabilities")
    if isinstance(raw_capabilities, (list, tuple, set, frozenset)) and all(
        isinstance(item, str) for item in raw_capabilities
    ):
        return tuple(raw_capabilities)
    return None


def _normalize_tool_spec(
    raw: object, idx: int, supported_formats: set[str]
) -> ToolSpec:
    if not isinstance(raw, dict):
        raise ValueError(f"tools[{idx}] must be an object")

    label = str(raw.get("label", "")).strip()
    cmd = str(raw.get("cmd", "")).strip()
    fmt = str(raw.get("fmt", "")).strip()
    detector_id = str(raw.get("id", "")).strip()
    tier_raw = raw.get("tier")

    _require_tool_text(label, f"tools[{idx}].label must be a non-empty string")
    _require_tool_text(cmd, f"tools[{idx}].cmd must be a non-empty string")
    _require_tool_text(fmt, f"tools[{idx}].fmt must be a non-empty string")
    _validate_tool_format(fmt, idx, supported_formats)
    _require_tool_text(detector_id, f"tools[{idx}].id must be a non-empty string")
    tier = _validate_tool_tier(tier_raw, idx)

    return ToolSpec(
        label=label,
        cmd=cmd,
        fmt=fmt,
        id=detector_id,
        tier=tier,
        fix_cmd=_normalize_fix_cmd(raw, idx),
        capabilities=_normalize_capabilities(raw),
    )


def normalize_tool_specs(
    raw_tools: list[dict[str, Any]],
    *,
    supported_formats: set[str],
) -> list[ToolSpec]:
    """Validate and normalize generic tool specs before plugin assembly."""
    return [
        _normalize_tool_spec(raw, idx, supported_formats)
        for idx, raw in enumerate(raw_tools)
    ]


__all__ = ["ToolSpec", "normalize_tool_specs"]
