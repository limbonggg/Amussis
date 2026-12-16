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
    # When true, the detector command is spawned as a literal argv list
    # with absolute discovered target-file paths appended; no shell parses
    # file names and an empty file list spawns nothing.
    target_files: bool
    # Nonzero exit codes that are completed tool outcomes (for linters that
    # exit with a findings status). Every other nonzero code is an error /
    # reduced-coverage result.
    accepted_exit_codes: tuple[int, ...]
    # Explicit safe scoped-fix contract: when true, ``fix_cmd`` is spawned
    # as a direct argv command with only the selected issue files appended.
    # Default false makes generic fixers fail closed.
    fix_target_files: bool


def _normalize_accepted_exit_codes(raw: Any, *, idx: int) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or any(
        isinstance(item, bool) or not isinstance(item, int) for item in raw
    ):
        raise ValueError(
            f"tools[{idx}].accepted_exit_codes must be a list or tuple of integers"
        )
    return tuple(raw)


def _normalize_bool_field(raw: dict[str, Any], key: str, *, idx: int) -> bool:
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"tools[{idx}].{key} must be a boolean")
    return value


def normalize_tool_specs(
    raw_tools: list[dict[str, Any]],
    *,
    supported_formats: set[str],
) -> list[ToolSpec]:
    """Validate and normalize generic tool specs before plugin assembly."""
    normalized: list[ToolSpec] = []
    for idx, raw in enumerate(raw_tools):
        if not isinstance(raw, dict):
            raise ValueError(f"tools[{idx}] must be an object")

        label = str(raw.get("label", "")).strip()
        cmd = str(raw.get("cmd", "")).strip()
        fmt = str(raw.get("fmt", "")).strip()
        detector_id = str(raw.get("id", "")).strip()
        tier_raw = raw.get("tier")

        if not label:
            raise ValueError(f"tools[{idx}].label must be a non-empty string")
        if not cmd:
            raise ValueError(f"tools[{idx}].cmd must be a non-empty string")
        if not fmt:
            raise ValueError(f"tools[{idx}].fmt must be a non-empty string")
        if fmt not in supported_formats:
            allowed = ", ".join(sorted(supported_formats))
            raise ValueError(
                f"tools[{idx}].fmt '{fmt}' is unsupported (expected one of: {allowed})"
            )
        if not detector_id:
            raise ValueError(f"tools[{idx}].id must be a non-empty string")
        if isinstance(tier_raw, bool) or not isinstance(tier_raw, int):
            raise ValueError(f"tools[{idx}].tier must be an integer")
        if tier_raw < 1 or tier_raw > 4:
            raise ValueError(f"tools[{idx}].tier must be in range 1..4")

        fix_cmd_raw = raw.get("fix_cmd")
        fix_cmd: str | None = None
        if fix_cmd_raw is not None:
            fix_cmd = str(fix_cmd_raw).strip()
            if not fix_cmd:
                raise ValueError(
                    f"tools[{idx}].fix_cmd must be a non-empty string when provided"
                )

        raw_capabilities = raw.get("capabilities")
        capabilities: tuple[str, ...] | None = None
        if isinstance(raw_capabilities, (list, tuple, set, frozenset)) and all(
            isinstance(item, str) for item in raw_capabilities
        ):
            capabilities = tuple(raw_capabilities)

        target_files = _normalize_bool_field(raw, "target_files", idx=idx)
        fix_target_files = _normalize_bool_field(raw, "fix_target_files", idx=idx)
        if fix_target_files and fix_cmd is None:
            raise ValueError(
                f"tools[{idx}].fix_target_files requires fix_cmd to be provided"
            )
        accepted_exit_codes = _normalize_accepted_exit_codes(
            raw.get("accepted_exit_codes"), idx=idx
        )

        normalized.append(
            ToolSpec(
                label=label,
                cmd=cmd,
                fmt=fmt,
                id=detector_id,
                tier=tier_raw,
                fix_cmd=fix_cmd,
                capabilities=capabilities,
                target_files=target_files,
                accepted_exit_codes=accepted_exit_codes,
                fix_target_files=fix_target_files,
            )
        )
    return normalized


__all__ = ["ToolSpec", "normalize_tool_specs"]
