"""Distinguish cppcheck setup/parse failures from reliable code diagnostics."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult

_CONFIGURATION_IDS = frozenset({"missingInclude", "missingIncludeSystem", "unknownMacro"})
_CPP_HEADER_SUFFIXES = frozenset({".h", ".hh", ".hpp", ".hxx"})


def _is_cpp_header_as_c(message: str, file_value: object) -> bool:
    return (
        "invalid C code" in message
        and Path(str(file_value)).suffix.lower() in _CPP_HEADER_SUFFIXES
    )


def _configuration_problem_message(entry: dict) -> str | None:
    message = str(entry.get("message", ""))
    if entry.get("check_id") in _CONFIGURATION_IDS:
        return message
    if "Include file:" in message and "not found" in message:
        return message
    if "unknown macro here" in message and "configure" in message:
        return message
    if _is_cpp_header_as_c(message, entry.get("file", "")):
        return message
    return None


def configuration_checked_result(result: ToolRunResult) -> ToolRunResult:
    """Fail the invocation when cppcheck could not understand its translation units.

    Cppcheck can exit zero while reporting missing headers or unsupported macros.
    The security runner retries individual files and preserves regex security
    fallback; returning an error here activates that coverage accounting.
    """
    if result.status == "error":
        return result
    for entry in result.entries:
        message = _configuration_problem_message(entry)
        if message is not None:
            return replace(
                result,
                entries=[],
                status="error",
                error_kind="tool_configuration",
                message=(
                    "cppcheck requires include paths, macro definitions or "
                    f"language configuration: {message}"
                ),
            )
    return result
