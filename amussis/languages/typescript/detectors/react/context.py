"""React Context provider nesting detector."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.source import find_tsx_files
from amussis.languages.typescript.detectors.source_lines import read_source_lines

logger = logging.getLogger(__name__)


def _open_providers_on_line(
    line: str,
    pattern: re.Pattern[str],
    provider_stack: list[str],
    depth: int,
    max_depth: int,
) -> tuple[int, int, list[str] | None]:
    snapshot: list[str] | None = None
    for match in pattern.finditer(line):
        depth += 1
        provider_stack.append(match.group(1))
        if depth > max_depth:
            max_depth = depth
            snapshot = list(provider_stack)
    return depth, max_depth, snapshot


def _close_providers_on_line(
    line: str,
    pattern: re.Pattern[str],
    provider_stack: list[str],
    depth: int,
) -> int:
    for match in pattern.finditer(line):
        if provider_stack and provider_stack[-1] == match.group(1):
            provider_stack.pop()
            depth -= 1
    return depth


def _max_provider_depth(
    lines: list[str],
    provider_open: re.Pattern[str],
    provider_close: re.Pattern[str],
) -> tuple[int, list[str]]:
    depth = 0
    max_depth = 0
    providers_at_max: list[str] = []
    provider_stack: list[str] = []
    for line in lines:
        depth, max_depth, snapshot = _open_providers_on_line(
            line,
            provider_open,
            provider_stack,
            depth,
            max_depth,
        )
        if snapshot is not None:
            providers_at_max = snapshot
        depth = _close_providers_on_line(line, provider_close, provider_stack, depth)
    return max_depth, providers_at_max


def detect_context_nesting(path: Path) -> tuple[list[dict], int]:
    """Find deeply nested React Context provider trees (>5 levels in one file)."""
    entries = []
    total_files = 0
    provider_open = re.compile(r"<(\w+Provider)\b(?!.*/>)")
    provider_close = re.compile(r"</(\w+Provider)\s*>")

    for filepath in find_tsx_files(path):
        total_files += 1
        lines = read_source_lines(
            filepath,
            logger,
            f"Skipping unreadable TSX file {filepath} in context-nesting pass",
        )
        if lines is None:
            continue
        max_depth, providers_at_max = _max_provider_depth(
            lines, provider_open, provider_close
        )
        if max_depth > 5:
            entries.append(
                {"file": filepath, "depth": max_depth, "providers": providers_at_max}
            )

    return sorted(entries, key=lambda e: -e["depth"]), total_files


__all__ = ["detect_context_nesting"]
