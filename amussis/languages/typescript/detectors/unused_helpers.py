"""Validation helpers for TypeScript unused-diagnostic runs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError
from amussis.base.process_runner import DEFAULT_MAX_OUTPUT_BYTES
from amussis.languages._framework.generic_parts.tool_runner import (
    output_truncated_message,
)

_DIAGNOSTIC_RE = re.compile(r"^(.+)\(\d+,\d+\): error TS\d+:")


def _project_guard_roots(config: Path, scan_root: Path | None) -> list[Path]:
    roots = [config.parent, get_project_root()]
    if scan_root is not None:
        roots.append(scan_root)
    return roots


def _ensure_complete_result(result: Any, config: Path) -> None:
    if not getattr(result, "truncated", False):
        return
    raise CommandError(
        f"TypeScript unused check failed for {config}: "
        + output_truncated_message(
            tool="tsc", max_output_bytes=DEFAULT_MAX_OUTPUT_BYTES
        )
    )


def _located_diagnostics(lines: list[str]) -> list[re.Match[str]]:
    located: list[re.Match[str]] = []
    for line in lines:
        match = _DIAGNOSTIC_RE.match(line)
        if match is not None:
            located.append(match)
    return located


def _has_config_error(located: list[re.Match[str]], config: Path) -> bool:
    return any(
        Path(match[1]).suffix in {".json", ".jsonc"}
        or (config.parent / match[1]).resolve() == config
        for match in located
    )


def _has_npm_error_line(lines: list[str]) -> bool:
    return any(
        line.startswith(("npm error", "npm ERR!"))
        or "could not determine executable" in line
        for line in lines
    )


def _npm_invocation_failed(lines: list[str], located: list[re.Match[str]]) -> bool:
    if located:
        return False
    return _has_npm_error_line(lines)


def _invocation_failed(
    result: Any, lines: list[str], located: list[re.Match[str]]
) -> bool:
    returncode = getattr(result, "returncode", None)
    if _npm_invocation_failed(lines, located):
        return True
    return (
        isinstance(returncode, int)
        and not isinstance(returncode, bool)
        and returncode != 0
        and not located
    )


def _has_compiler_error_line(lines: list[str]) -> bool:
    return any(line.startswith("error TS") for line in lines)


def _raise_for_failed_check(
    result: Any,
    lines: list[str],
    located: list[re.Match[str]],
    config: Path,
) -> None:
    config_error = _has_config_error(located, config)
    invocation_failed = _invocation_failed(result, lines, located)
    if config_error or invocation_failed or _has_compiler_error_line(lines):
        raise CommandError(
            (
                f"TypeScript unused check failed for {config}:\n"
                f"{result.stdout}{result.stderr}"
            ).strip()
        )
