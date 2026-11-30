"""Shared regex pattern-scan loop for language smell detectors."""

from __future__ import annotations

import re


def line_number(content: str, offset: int) -> int:
    """Convert character offset to 1-based line number."""
    return content.count("\n", 0, offset) + 1


def line_preview(content: str, line_number: int) -> str:
    """Get stripped preview of a specific line."""
    lines = content.splitlines()
    if 1 <= line_number <= len(lines):
        return lines[line_number - 1].strip()[:100]
    return ""


def scan_pattern_smells(
    checks: list[dict],
    filepath: str,
    raw_content: str,
    stripped_content: str,
    smell_counts: dict[str, list[dict]],
) -> None:
    """Run regex-based smell checks for one file."""
    for check in checks:
        pattern = check.get("pattern")
        if pattern is None:
            continue
        for match in re.finditer(pattern, stripped_content):
            line = line_number(stripped_content, match.start())
            smell_counts[check["id"]].append(
                {
                    "file": filepath,
                    "line": line,
                    "content": line_preview(raw_content, line),
                }
            )


__all__ = ["line_number", "line_preview", "scan_pattern_smells"]
